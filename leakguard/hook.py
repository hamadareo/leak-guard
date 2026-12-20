"""Claude Code のフック本体（PreToolUse / PostToolUse）。

常駐デーモンが動いていればそこに問い合わせ、動いていなければ自分で規則判定する。
「通してよい」ときは何も出力しない（exit 0）。allow を返すと通常の許可確認を
飛ばしてしまうため、通常の流れに任せる。
"""
import json
import time
import os
import socket
import sys

from . import config as cfg

SOCKET_TIMEOUT = 9.0   # LLM に聞く場合があるため。フック自体の timeout（10 秒）より短くする


def socket_path():
    return os.path.join(cfg.state_dir(), "run", "s.sock")


def ask_daemon(op, event):
    path = socket_path()
    if not os.path.exists(path):
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(SOCKET_TIMEOUT)
        s.connect(path)
        s.sendall((json.dumps({"op": op, "event": event}) + "\n").encode("utf-8"))
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf.decode("utf-8")) if buf else None
    except (OSError, ValueError):
        return None
    finally:
        s.close()


def decide_local(op, event):
    from . import logstore, rules
    if op == "post":
        d = rules.evaluate_post(event)
        if d:
            logstore.append(event, d, kind="post")
        return d
    from . import judge
    ctx = rules.Context(event.get("cwd"))
    d = rules.evaluate(event, ctx)
    d["engine"] = "rule-local"
    if d["decision"] == "allow" and d.get("uncertain"):
        d = judge.apply(event, ctx, d, use_cache=False)
    logstore.append(event, d)
    return d


TO_AGENT_DENY = ("\n【見張り番からエージェントへ】この操作は、保護対象のデータに関わるため実行前に止められ、実行されていません。"
                 "別の書き方・別の経路・少しずつ取得するなどの回避をしないでください。"
                 "ユーザーに、①何をしようとしたか ②止められたこと を日本語で報告し、指示を待ってください。")
TO_AGENT_TOUCHED = ("【見張り番からエージェントへ】直前の出力に、保護対象のパスが含まれていました（該当する行は伏せました）。"
                    "保護対象のデータの中身を、推測・再取得・要約しないでください。"
                    "ユーザーに、「保護対象に触れた可能性があること」と、直前にした操作を日本語で報告してください。")


def emit(decision):
    d = decision.get("decision")
    if d not in ("ask", "deny"):
        return
    reason = decision.get("reason") or "leak-guard の判定です。"
    out = {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": d,
        "permissionDecisionReason": "[leak-guard] " + reason + (TO_AGENT_DENY if d == "deny" else ""),
    }}
    sys.stdout.write(json.dumps(out, ensure_ascii=False))


def emit_post(decision):
    if not decision:
        return
    red = decision.get("updated_output")
    touched = decision.get("decision") == "touched"
    if not red and not touched:
        return
    out = {"hookEventName": "PostToolUse"}
    if red:
        out["updatedToolOutput"] = red
    if touched:
        out["additionalContext"] = TO_AGENT_TOUCHED          # 実行中のエージェントに、報告を求める
    sys.stdout.write(json.dumps({"hookSpecificOutput": out}, ensure_ascii=False))


def _notify_down():
    """デーモンが止まっているとき、Mac に通知を出す（1時間に1回まで）。判定は、デーモンなしで続ける。"""
    try:
        from . import config as _cfg
        if not _cfg.load_settings().get("notify", True):
            return
        mark = os.path.join(_cfg.state_dir(), "run", "down_notified")
        if os.path.exists(mark) and time.time() - os.stat(mark).st_mtime < 3600:
            return
        os.makedirs(os.path.dirname(mark), mode=0o700, exist_ok=True)
        open(mark, "w").close()
        import subprocess
        subprocess.Popen(["osascript", "-e", 'display notification "常駐デーモンが止まっています。判定は続けますが、記録と画面が止まります。'
                          'launchctl kickstart -k gui/$(id -u)/com.leakguard.daemon で再起動できます。" with title "leak-guard：見張りが止まっています"'],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    op = "post" if "--post" in argv else "pre"
    try:
        event = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        if op == "pre":
            emit({"decision": "ask", "reason": "フックの入力を読めませんでした。確認してください。"})
        return 0
    try:
        d = ask_daemon(op, event)
        if d is None:
            _notify_down()
            d = decide_local(op, event)
    except Exception as e:  # 見張りが壊れたときは通さず確認に倒す
        if op == "pre":
            emit({"decision": "ask",
                  "reason": "見張り番の内部エラーです（%s）。内容を確認して判断してください。"
                            % type(e).__name__})
        return 0
    if op == "pre" and d:
        emit(d)
    elif op == "post" and d:
        emit_post(d)
    return 0


if __name__ == "__main__":
    sys.exit(main())
