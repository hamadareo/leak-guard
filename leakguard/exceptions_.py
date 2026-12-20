"""「この種類の確認は出さない」という例外。LLM が確認とした操作（規則では決められなかったもの）だけが対象。
規則で止める・確認する操作（保護対象のパスなど）は、例外にしても変わらない。
保存先: ~/.leakguard/exceptions.json（デーモンだけが書く。解除せず追加のみの運用は想定せず、削除は画面から）。
"""
import json
import os
import threading
import time

from . import config as cfg, discovery, shellparse

_LOCK = threading.Lock()


def path():
    return os.path.join(cfg.state_dir(), "exceptions.json")


def load():
    try:
        with open(path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def _save(items):
    tmp = path() + ".tmp"
    os.makedirs(os.path.dirname(tmp), mode=0o700, exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path())


def work_root(cwd):
    return discovery.project_root(cwd) or os.path.realpath(cwd or "")


def signature(event):
    """操作の「種類」: ツール名 + （Bash は実効コマンド名、ssh は接続先も）。引数や中身は含めない。"""
    tool = event.get("tool_name") or ""
    if tool in ("Bash", "PowerShell"):
        try:
            cmds = shellparse.parse((event.get("tool_input") or {}).get("command") or "",
                                    event.get("cwd") or "", {}, cfg.homes())
        except Exception:
            cmds = []
        names = []
        for c in cmds:
            names.append(("ssh→" + str(c.host)) if c.name == "ssh" and c.host else c.name)
        uniq = sorted(set(n for n in names if n))
        return "Bash:" + (",".join(uniq[:4]) if uniq else "?")
    return tool


def match(event):
    root, sig = work_root(event.get("cwd")), signature(event)
    return any(e["root"] == root and e["sig"] == sig for e in load())


def add(root, sig, label=""):
    with _LOCK:
        items = load()
        if not any(e["root"] == root and e["sig"] == sig for e in items):
            items.append({"root": root, "sig": sig, "label": label or sig, "added": time.time()})
            _save(items)
    return True


def remove(root, sig):
    with _LOCK:
        items = [e for e in load() if not (e["root"] == root and e["sig"] == sig)]
        _save(items)
    return True
