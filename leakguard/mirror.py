"""判定の記録を サーバー へ写す（追記のみ）。バッチごとのハッシュの鎖で、あとからの書き換えを検出できる。

- 送るのは decisions.jsonl（操作の要約と判定。ファイルの中身は含まない）の新しい行だけ。
- 鎖: h_i = sha256(h_{i-1} + sha256(batch_i))。サーバー 側に chain.jsonl として保存する。
- 接続先は ~/.leakguard/config.json の mirror_ssh（"user@host"）。リポジトリには書かない。
  "local:" を指定すると、同じ Mac 内で動かす（テスト用）。
- 限界: サーバー に ssh できる者（同じ鍵を持つエージェントを含む）は、写しを書き換えうる。
  鎖の先頭（head）を、別の場所（GitHub のコミットなど）に控えておけば、書き換えを検出できる。
"""
import hashlib
import json
import os
import shlex
import subprocess
import time

from . import config as cfg, logstore

GENESIS = "0" * 64
MAX_BATCH = 2_000_000

REMOTE = r'''
import fcntl, hashlib, json, os, sys
d = os.path.expanduser(sys.argv[1]); meta = json.loads(sys.argv[2])
os.makedirs(d, mode=0o700, exist_ok=True)
data = sys.stdin.buffer.read()
lock = open(os.path.join(d, ".lock"), "a"); fcntl.flock(lock, fcntl.LOCK_EX)
chain = os.path.join(d, "chain.jsonl"); logp = os.path.join(d, "decisions.jsonl")
last = None
if os.path.exists(chain):
    with open(chain, encoding="utf-8") as f:
        for line in f:
            if line.strip(): last = json.loads(line)
if meta.get("op") == "head":
    print(json.dumps({"ok": True, "last": last})); sys.exit(0)
if hashlib.sha256(data).hexdigest() != meta["batch_sha"]:
    print(json.dumps({"ok": False, "error": "受信した内容のハッシュが合いません"})); sys.exit(0)
if last and meta["seq"] <= last["seq"]:
    print(json.dumps({"ok": True, "already": True, "last": last})); sys.exit(0)
exp_seq = (last["seq"] + 1) if last else 1
if meta["seq"] != exp_seq or meta["prev"] != (last["hash"] if last else "0" * 64):
    print(json.dumps({"ok": False, "error": "鎖が合いません（seq/prev）", "last": last})); sys.exit(0)
start = os.path.getsize(logp) if os.path.exists(logp) else 0
with open(logp, "ab") as f:
    f.write(data); f.flush(); os.fsync(f.fileno())
rec = dict(meta); rec["remote_start"] = start; rec["remote_end"] = start + len(data)
with open(chain, "a", encoding="utf-8") as f:
    f.write(json.dumps(rec) + "\n"); f.flush(); os.fsync(f.fileno())
print(json.dumps({"ok": True, "last": rec}))
'''

STATUS = {"last_ok": 0, "error": None, "head": None, "seq": 0, "pending_bytes": 0}


def state_path():
    return os.path.join(cfg.state_dir(), "mirror_state.json")


def load_state():
    try:
        with open(state_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"seq": 0, "prev": GENESIS, "ino": None, "offset": 0}


def save_state(st):
    tmp = state_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f)
    os.replace(tmp, state_path())


def settings():
    st = cfg.load_settings()
    return st.get("mirror_ssh"), st.get("mirror_dir") or "~/leakguard_mirror/mac"


def _remote_path(rdir, name):
    """リモートのシェルで ~ が展開されるように、先頭の ~ だけ $HOME にして、残りは引用符で守る。"""
    path = rdir.rstrip("/") + "/" + name
    if path.startswith("~/"):
        return '"$HOME"/' + shlex.quote(path[2:])
    return shlex.quote(path)


def _remote(target, rdir, meta, data=b"", timeout=30):
    cmd = "python3 -c %s %s %s" % (shlex.quote(REMOTE), shlex.quote(rdir), shlex.quote(json.dumps(meta)))
    if target == "local:":
        argv = ["sh", "-c", cmd]
    else:
        argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=10", target, cmd]
    r = subprocess.run(argv, input=data, capture_output=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError("接続または実行に失敗（%s）" % r.stderr.decode("utf-8", "replace").strip()[:120])
    return json.loads(r.stdout.decode("utf-8").strip().splitlines()[-1])


def _read_new(st):
    """未送信の新しい行（完全な行だけ）を返す。(bytes, 次の offset, 次の ino, ローテーション中か)"""
    path = logstore.log_path()
    try:
        cur = os.stat(path)
    except OSError:
        return b"", st["offset"], st["ino"], False
    old = path + ".1"
    if st["ino"] is not None and cur.st_ino != st["ino"]:
        # ローテーションされた。前の世代（.1）の残りを先に送る。
        try:
            if os.stat(old).st_ino == st["ino"]:
                with open(old, "rb") as f:
                    f.seek(st["offset"])
                    chunk = f.read(MAX_BATCH)
                cut = chunk.rfind(b"\n") + 1
                if cut > 0:
                    return chunk[:cut], st["offset"] + cut, st["ino"], True
                return b"", 0, cur.st_ino, False          # 残りなし → 新しい世代の先頭へ
        except OSError:
            pass
        return b"", 0, cur.st_ino, False
    with open(path, "rb") as f:
        f.seek(st["offset"])
        chunk = f.read(MAX_BATCH)
    cut = chunk.rfind(b"\n") + 1
    return chunk[:cut], st["offset"] + cut, cur.st_ino, False


def sync():
    """新しい行を サーバー へ送る。戻り値: 送ったバイト数（0 なら何もなし）。失敗は例外ではなく STATUS に残す。"""
    target, rdir = settings()
    if not target:
        STATUS["error"] = None
        return 0
    sent = 0
    try:
        st = load_state()
        for _ in range(20):
            data, nxt, ino, rotated = _read_new(st)
            if st["ino"] is None and ino is not None and not data:
                st["ino"] = ino
            if not data:
                if nxt != st["offset"] or ino != st["ino"]:
                    st.update(offset=nxt, ino=ino)
                    save_state(st)
                break
            meta = {"seq": st["seq"] + 1, "prev": st["prev"], "batch_sha": hashlib.sha256(data).hexdigest(),
                    "lines": data.count(b"\n"), "ts": time.time()}
            meta["hash"] = hashlib.sha256((meta["prev"] + meta["batch_sha"]).encode()).hexdigest()
            res = _remote(target, rdir, meta, data)
            if not res.get("ok"):
                raise RuntimeError(res.get("error") or "サーバー が受け付けませんでした")
            st.update(seq=meta["seq"], prev=meta["hash"], offset=nxt, ino=(st["ino"] if rotated else ino))
            save_state(st)
            sent += len(data)
        STATUS.update(last_ok=time.time(), error=None, head=st["prev"], seq=st["seq"])
    except Exception as e:
        STATUS["error"] = str(e)[:160]
    try:
        STATUS["pending_bytes"] = max(0, os.path.getsize(logstore.log_path()) - load_state()["offset"])
    except OSError:
        pass
    return sent


def verify():
    """サーバー の写しを検証する。(ok, 説明のリスト)。鎖と内容の整合を、サーバー から取り寄せて再計算する。"""
    target, rdir = settings()
    if not target:
        return False, ["写しの接続先が未設定です（leakguard mirror-setup）"]
    if target == "local:":
        base = os.path.expanduser(rdir)
        rd = lambda n: open(os.path.join(base, n), "rb").read()
    else:
        def rd(n):
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", target,
                                "cat " + _remote_path(rdir, n)], capture_output=True, timeout=60)
            if r.returncode != 0:
                raise RuntimeError("サーバー のファイルを読めません: " + n)
            return r.stdout
    chain = [json.loads(x) for x in rd("chain.jsonl").decode("utf-8").splitlines() if x.strip()]
    data = rd("decisions.jsonl")
    msgs, prev, ok = [], GENESIS, True
    for i, m in enumerate(chain, 1):
        seg = data[m["remote_start"]:m["remote_end"]]
        bsha = hashlib.sha256(seg).hexdigest()
        h = hashlib.sha256((prev + bsha).encode()).hexdigest()
        if m["seq"] != i or m["prev"] != prev or m["batch_sha"] != bsha or m["hash"] != h:
            ok = False
            msgs.append("✘ %d 番目のバッチで食い違い（書き換えまたは欠損の疑い）" % i)
            break
        prev = h
    if chain and ok and chain[-1]["remote_end"] != len(data):
        ok = False
        msgs.append("✘ 記録の末尾に、鎖に含まれない余分なデータがあります")
    if ok:
        msgs.append("✔ 鎖は一貫しています（%d バッチ、%d 行、先頭 %s…）" % (len(chain), sum(m["lines"] for m in chain), prev[:12]))
    return ok, msgs


def summary():
    target, _ = settings()
    if not target:
        return {"configured": False}
    ago = int(time.time() - STATUS["last_ok"]) if STATUS["last_ok"] else None
    return {"configured": True, "ago_s": ago, "error": STATUS["error"], "head": (STATUS["head"] or "")[:12],
            "pending_bytes": STATUS["pending_bytes"]}
