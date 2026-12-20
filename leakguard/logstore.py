"""判定記録（JSONL）。内容（ファイルの中身）は決して記録しない。"""
import datetime
import json
import os

from . import config as cfg

MAX_CMD = 1500


def log_path():
    return os.path.join(cfg.state_dir(), "log", "decisions.jsonl")


def _summarize_input(tool, ti):
    ti = ti or {}
    if tool in ("Bash", "PowerShell"):
        return (ti.get("command") or "")[:MAX_CMD]
    if tool in ("Read", "Edit", "Write", "NotebookEdit", "MultiEdit"):
        return ti.get("file_path") or ti.get("notebook_path") or ""
    if tool == "Grep":
        return "%s  path=%s" % (ti.get("pattern", ""), ti.get("path", ""))
    if tool == "Glob":
        return "%s  path=%s" % (ti.get("pattern", ""), ti.get("path", ""))
    if tool in ("Agent", "Task"):
        return (ti.get("description") or "")[:200]
    keys = ",".join(sorted(ti.keys()))[:200] if isinstance(ti, dict) else ""
    return "(keys: %s)" % keys


def _max_bytes():
    try:
        return int(os.environ.get("LEAKGUARD_LOG_MAX") or 50_000_000)
    except ValueError:
        return 50_000_000


def _rotate(path, keep=3):
    """記録が上限を超えたら世代交代する。古い世代は keep 個まで残し、それより古いものだけ消える。"""
    try:
        if os.path.getsize(path) < _max_bytes():
            return
    except OSError:
        return
    try:
        for i in range(keep, 0, -1):
            src = path if i == 1 else "%s.%d" % (path, i - 1)
            dst = "%s.%d" % (path, i)
            if os.path.exists(src):
                os.replace(src, dst)
    except OSError:
        pass


def append(event, decision, kind="pre", extra=None, redactor=None):
    rec = {
        "ts": datetime.datetime.now().astimezone().isoformat(timespec="milliseconds"),
        "kind": kind,
        "project": decision.get("project"),
        "tool": event.get("tool_name"),
        "input": _summarize_input(event.get("tool_name"), event.get("tool_input")),
        "decision": decision.get("decision"),
        "rule": decision.get("rule"),
        "engine": decision.get("engine", "rule"),
        "reason": (decision.get("reason") or "")[:400],
        "touched": decision.get("touched"),
        "uncertain": decision.get("uncertain"),
        "llm_ms": decision.get("llm_ms"),
        "cwd": event.get("cwd"),
        "session": event.get("session_id"),
    }
    if extra:
        rec.update(extra)
    if redactor:
        for k in ("input", "reason"):
            rec[k] = redactor(rec.get(k))
    path = log_path()
    _rotate(path)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        line = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    except OSError:
        pass
    return rec


def _since_path():
    return os.path.join(cfg.state_dir(), "view_since")


def view_since():
    try:
        with open(_since_path(), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def reset_view():
    """画面の表示だけをゼロに戻す。記録（decisions.jsonl）は消さず、この時刻以降だけを表示する。"""
    ts = datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")
    with open(_since_path(), "w", encoding="utf-8") as f:
        f.write(ts)
    return ts


def read_recent(limit=200, decision=None, all_time=False):
    since = "" if all_time else view_since()
    path = log_path()
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 2_000_000))
            data = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(data):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if since and (rec.get("ts") or "") < since:
            break
        if decision and rec.get("decision") != decision:
            continue
        out.append(rec)
        if len(out) >= limit:
            break
    return out


def counts_today():
    today = datetime.date.today().isoformat()
    c = {"allow": 0, "ask": 0, "deny": 0, "touched": 0}
    for rec in read_recent(100000):
        if (rec.get("ts") or "")[:10] != today:
            continue
        d = rec.get("decision")
        if d in c:
            c[d] += 1
    return c


def stats(hours=24):
    """集計だけ（コマンドやパスは含まない）。直近 N 時間の時間別の件数と、決めたもの別の件数。"""
    now = datetime.datetime.now()
    keys = [(now - datetime.timedelta(hours=i)).strftime("%Y-%m-%dT%H") for i in range(hours - 1, -1, -1)]
    buckets = {k: {"allow": 0, "ask": 0, "deny": 0, "touched": 0} for k in keys}
    engines = {"rule": 0, "llm": 0, "llm_ask": 0}
    today = now.date().isoformat()
    for rec in read_recent(100000):
        ts = rec.get("ts") or ""
        d = rec.get("decision")
        b = buckets.get(ts[:13])
        if b is not None and d in b:
            b[d] += 1
        if ts[:10] == today and rec.get("kind") != "post":
            eng = rec.get("engine") or ""
            if eng.startswith("llm"):
                engines["llm"] += 1
            elif d in ("allow", "ask", "deny"):
                engines["rule"] += 1
    return {"hours": [dict(h=k[11:13], **buckets[k]) for k in keys], "engines": engines}
