"""プロジェクトの自動検出と、保護の候補づくり。

- Claude Code の作業フォルダから、プロジェクトのルート（.git などの目印）を割り出して記録する。
- 保護の候補は、**フォルダの名前だけ**で作る（深さ3まで・フォルダのみ）。ファイルの中身は読まず、数えもしない。
- 状態は ~/.leakguard/discovery.json（常駐デーモンだけが書く。エージェントは書き換えられない場所）。
  pending（候補あり・承認待ち。確認扱いで守る） / registered / declined / ignored / none（候補なし）
"""
import hashlib
import json
import os
import re
import threading
import time

from . import config as cfg

MARKERS = (".git", "pyproject.toml", "package.json", "Cargo.toml", "Makefile", "requirements.txt")
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".tox", "build", "dist", ".cache",
             "site-packages", ".mypy_cache", ".pytest_cache", "target", ".idea", ".next"}
ALWAYS_RX = re.compile(r"^(eval|evaluation|holdout|hold_out|hold-out|final|finals|challenge|challenges|"
                       r"private_test|private-test|hidden_test|test_data|testdata|test_set|testset|"
                       r"eval_set|evalset|holdout_set|ground_truth|groundtruth)$"
                       r"|holdout|private_test|private-test|hidden_test|challenge", re.I)
TESTISH_RX = re.compile(r"^(test|testing|val|valid|validation|gt)$", re.I)
DATA_PARENTS = {"data", "dataset", "datasets", "videos", "video", "images", "image", "annotations",
                "labels", "raw", "inputs", "input", "corpus", "samples", "clips", "frames", "photos"}
BANNED = ["/tmp", "/private/tmp", "/var", "/private/var", "/usr", "/etc", "/System", "/Library"]
MAX_DEPTH = 3
RESCAN_NONE_SEC = 6 * 3600
_LOCK = threading.Lock()
_CACHE = {"mtime": None, "data": None}


def path():
    return os.path.join(cfg.state_dir(), "discovery.json")


def registry_dir():
    return os.path.join(cfg.state_dir(), "registry")


def load():
    p = path()
    try:
        m = os.stat(p).st_mtime
        if _CACHE["mtime"] == m and _CACHE["data"] is not None:
            return _CACHE["data"]
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        _CACHE.update(mtime=m, data=data)
        return data
    except (OSError, ValueError):
        return {"projects": {}}


def save(data):
    p = path()
    os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    _CACHE.update(mtime=None, data=None)


def project_root(cwd):
    """作業フォルダ → プロジェクトのルート。目印がなければ None。ホームや /tmp などは対象にしない。"""
    if not cwd:
        return None
    cur = os.path.realpath(cwd)
    homes = [os.path.realpath(h) for h in cfg.homes()]
    banned = BANNED + [os.path.realpath(cfg.state_dir())]
    banned = banned + [os.path.join(h, d) for h in homes
                       for d in ("Library", ".claude", ".leakguard", ".cache", ".config")]
    for b in banned:
        if cur == b or cur.startswith(b + os.sep):
            return None
    start = cur
    while True:
        if cur in homes or cur == "/" or cur.count(os.sep) < 2:
            return None
        if any(os.path.exists(os.path.join(cur, m)) for m in MARKERS):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def scan_candidates(root):
    """フォルダの名前だけで、保護の候補（root からの相対パス）を作る。"""
    root = os.path.realpath(root)
    out = []
    for dirpath, dirnames, _files in os.walk(root, followlinks=False):
        rel = os.path.relpath(dirpath, root)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        if depth >= MAX_DEPTH:
            dirnames[:] = []
        parent = os.path.basename(dirpath).lower()
        for d in list(dirnames):
            full_rel = d if rel == "." else os.path.join(rel, d)
            is_cand = bool(ALWAYS_RX.search(d)) or (
                bool(TESTISH_RX.match(d)) and (parent in DATA_PARENTS or depth >= 1 and
                                               any(p in DATA_PARENTS for p in full_rel.lower().split(os.sep))))
            if is_cand and not os.path.islink(os.path.join(dirpath, d)):
                out.append(full_rel)
                dirnames.remove(d)           # 入れ子の候補は、親にまとめる
    return sorted(out)


def _pid(root):
    return hashlib.sha1(root.encode("utf-8")).hexdigest()[:10]


def note(cwd, notify=None):
    """作業フォルダを記録する。新しいプロジェクトなら候補を作る。変化があれば True。"""
    root = project_root(cwd)
    if not root:
        return False
    now = time.time()
    with _LOCK:
        data = load()
        projects = data.setdefault("projects", {})
        ent = projects.get(root)
        if ent is None:
            ent = {"id": _pid(root), "name": os.path.basename(root), "first": now, "status": "new",
                   "candidates": [], "scanned": 0}
            projects[root] = ent
        ent["last"] = now
        changed = False
        if ent["status"] in ("new",) or (ent["status"] == "none" and now - ent.get("scanned", 0) > RESCAN_NONE_SEC):
            if _already_registered(root):
                ent["status"] = "registered"
            else:
                cands = scan_candidates(root)
                ent["candidates"], ent["scanned"] = cands, now
                ent["status"] = "pending" if cands else "none"
                changed = bool(cands)
                if cands:
                    _write_yaml("pending-" + slug(root) + ".yml", root, ent["name"], cands, True)
        elif ent["status"] in ("pending", "registered", "declined", "ignored", "none"):
            if now - ent.get("saved", 0) > 300:       # 最終確認時刻は5分に1回だけ書く
                ent["saved"] = now
            else:
                return False
        save(data)
    if changed and notify:
        try:
            notify(ent)
        except Exception:
            pass
    return changed


def _already_registered(root):
    try:
        projects, _e = cfg.load_projects(root)
    except Exception:
        return False
    return any(os.path.realpath(p.root) == root and p.patterns for p in projects)


def pending():
    return [dict(root=r, **e) for r, e in load().get("projects", {}).items() if e.get("status") == "pending"]


def _write_yaml(fname, root, name, cands, soft):
    lines = ["project: %s" % name, "root: %s" % root]
    if soft:
        lines.append("mode: ask")
    lines += ["protected:", "  - host: local", "    paths:"] + ['      - "%s/**"' % c for c in cands]
    os.makedirs(registry_dir(), mode=0o700, exist_ok=True)
    p = os.path.join(registry_dir(), fname)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(p + ".tmp", p)


def _rm_pending(root):
    try:
        os.remove(os.path.join(registry_dir(), "pending-" + slug(root) + ".yml"))
    except OSError:
        pass


def find_by_id(pid):
    for r, e in load().get("projects", {}).items():
        if e.get("id") == pid:
            return r, e
    return None, None


def slug(root):
    return re.sub(r"[^A-Za-z0-9_.\-]", "_", os.path.basename(root))[:40] + "-" + _pid(root)[:6]


def approve(pid):
    """候補を本登録にする（レジストリに書く。リポジトリには何も書かない）。"""
    root, e = find_by_id(pid)
    if not e or e.get("status") != "pending":
        return False
    _write_yaml(slug(root) + ".yml", root, e["name"], e["candidates"], False)
    _rm_pending(root)
    with _LOCK:
        data = load()
        data["projects"][root]["status"] = "registered"
        save(data)
    return True


def set_status(pid, status):
    root, e = find_by_id(pid)
    if not e or status not in ("declined", "ignored"):
        return False
    if status in ("declined", "ignored"):
        _rm_pending(root)
    with _LOCK:
        data = load()
        data["projects"][root]["status"] = status
        save(data)
    return True


def connect(cwd, extra=()):
    """ユーザーの「つないで」の一言で、このプロジェクトを即座に登録する（承認の1回を兼ねる）。
    extra: 追加で保護する場所（相対ならプロジェクトのルートから、絶対パスも可）。保護を増やすだけで、外す操作はしない。"""
    root = project_root(cwd)
    if not root:
        base = os.path.realpath(cwd or "")
        if not base or any(base == b or base.startswith(b + os.sep) for b in BANNED) \
                or base in [os.path.realpath(h) for h in cfg.homes()] or base == "/":
            return {"ok": False, "error": "ここはプロジェクトのフォルダとして登録できません（ホーム・一時フォルダなど）。プロジェクトのフォルダで実行してください。"}
        root = base                      # 目印（.git など）がなくても、明示された作業フォルダは登録する
    add = []
    for x in extra:
        x = str(x).strip()
        if not x or any(c in x for c in '"\n\r\\') or ".." in x.split("/"):
            return {"ok": False, "error": "保護する場所の指定が正しくありません: %r" % x}
        add.append(x.rstrip("/"))
    with _LOCK:
        data = load()
        projects = data.setdefault("projects", {})
        now = time.time()
        ent = projects.get(root)
        if ent is None:
            ent = {"id": _pid(root), "name": os.path.basename(root), "first": now, "last": now,
                   "status": "new", "candidates": [], "scanned": 0}
            projects[root] = ent
        before = set(ent.get("candidates", []))
        cands = list(ent.get("candidates", []))
        for c in scan_candidates(root) + add:
            if c not in cands:
                cands.append(c)
        ent["candidates"], ent["scanned"], ent["status"] = cands, now, "registered"
        if not cands:
            ent["status"] = "registered"
        save(data)
    _write_yaml(slug(root) + ".yml", root, ent["name"], cands, False)
    _rm_pending(root)
    return {"ok": True, "root": root, "name": ent["name"], "protected": cands,
            "added": [c for c in cands if c not in before], "no_candidates": not cands}
