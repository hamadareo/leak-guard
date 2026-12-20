"""健康診断：見張りが実際に効く状態かを調べる。設定ファイルは読むだけで、書き換えない。"""
import glob
import json
import os
import socket

from . import config as cfg


def settings_files():
    """Claude Code の設定ファイル（通常の ~/.claude と、Orca の各プロファイル）。"""
    cands = []
    for h in cfg.homes():
        cands.append(os.path.join(h, ".claude", "settings.json"))
    rh = cfg.real_home()
    cands += glob.glob(os.path.join(rh, "Library", "Application Support", "orca", "claude-profiles", "*", "home", "settings.json"))
    out, seen = [], set()
    for c in cands:
        r = os.path.realpath(c)
        if os.path.isfile(r) and r not in seen:
            seen.add(r)
            out.append(r)
    return out


def _label(path):
    if "/claude-profiles/" in path:
        return "Orca " + path.split("/claude-profiles/")[1].split("/")[0][:8]
    return "通常（~/.claude）"


def hooks_status():
    res = []
    for f in settings_files():
        try:
            with open(f, encoding="utf-8") as fh:
                hooks = (json.load(fh).get("hooks") or {})
        except (OSError, ValueError):
            res.append({"label": _label(f), "file": f, "pre": False, "post": False, "error": True})
            continue
        def has(ev):
            return any("leakguard" in h.get("command", "") for e in hooks.get(ev, []) for h in e.get("hooks", []))
        res.append({"label": _label(f), "file": f, "pre": has("PreToolUse"), "post": has("PostToolUse")})
    return res


def daemon_up():
    p = os.path.join(cfg.state_dir(), "run", "s.sock")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(1.5)
    try:
        s.connect(p)
        return True
    except OSError:
        return False
    finally:
        s.close()


def summary():
    """画面用の要約（パスは含めない）。"""
    hs = hooks_status()
    bad = [h["label"] for h in hs if not (h["pre"] and h["post"])]
    return {"total": len(hs), "ok": len(hs) - len(bad), "missing": bad}


def report():
    """端末用の診断。(行のリスト, 問題の数)"""
    lines, problems = [], 0
    up = daemon_up()
    lines.append(("✔" if up else "✘") + " 常駐デーモン: " + ("稼働中" if up else "止まっています  → launchctl kickstart -k gui/$(id -u)/com.leakguard.daemon"))
    problems += 0 if up else 1
    for h in hooks_status():
        ok = h["pre"] and h["post"]
        msg = "フック OK" if ok else ("設定を読めません" if h.get("error") else
                                    "フックが入っていません  → python3 ~/leak-guard/bin/install-hooks \"%s\" --apply" % h["file"])
        lines.append(("✔" if ok else "✘") + " " + h["label"] + ": " + msg)
        problems += 0 if ok else 1
    st = cfg.load_settings()
    if st.get("llm_enabled"):
        try:
            import urllib.request
            with urllib.request.urlopen(str(st["llm_url"]).rstrip("/") + "/models", timeout=2) as r:
                ok = r.status == 200
        except Exception:
            ok = False
        lines.append(("✔" if ok else "✘") + " ローカル LLM: " + ("接続できています" if ok else "接続できません（曖昧な操作は「確認」になります）"))
        problems += 0 if ok else 1
    else:
        lines.append("– ローカル LLM: 使わない設定（規則のみ）")
    projects, errors = cfg.load_projects(None)
    lines.append("– 登録中のプロジェクト: %d 件%s" % (len(projects), "（読めない登録ファイルが %d 件）" % len(errors) if errors else ""))
    problems += len(errors)
    return lines, problems
