"""常駐デーモン leakguardd。

- Unix ソケットでフックからの問い合わせに答える（規則判定 + 記録）
- 127.0.0.1 の閲覧用 GUI（読み取り専用。書き換え用の API は持たない）
"""
import json
import os
import resource
import socketserver
import sys
import threading
import time
import http.server
from urllib.parse import parse_qs, urlparse

from . import __version__
from . import config as cfg
from . import discovery, doctor, judge, logstore, mirror, rules
from . import exceptions_ as exc
import subprocess

STARTED = time.time()
HERE = os.path.dirname(os.path.abspath(__file__))


_LAST_NOTE = {}


def _notify_event(kind, d, event):
    """止めた・触れた可能性を Mac の通知で知らせる（同じ種類は20秒に1回まで。設定 notify=false で無効）。"""
    if not cfg.load_settings().get("notify", True):
        return
    now = time.time()
    if now - _LAST_NOTE.get(kind, 0) < 20:
        return
    _LAST_NOTE[kind] = now
    work = _work(event.get("cwd"))
    why = _short(d.get("reason"), 60)
    if kind == "deny":
        _mac_notify("leak-guard：止めました", "%s｜%s" % (work, why))
    else:
        _mac_notify("leak-guard：触れた可能性", "%s｜出力の該当行を伏せました" % work)


_HEALTH = {"at": 0, "val": None}


def _health():
    now = time.time()
    if _HEALTH["val"] is None or now - _HEALTH["at"] > 60:
        try:
            _HEALTH.update(at=now, val=doctor.summary())
        except Exception:
            _HEALTH.update(at=now, val={"total": 0, "ok": 0, "missing": []})
    return _HEALTH["val"]


def _mac_notify(title, text):
    def run():
        try:
            subprocess.run(["osascript", "-e", 'display notification "%s" with title "%s"'
                            % (text.replace('"', "'"), title.replace('"', "'"))], timeout=10,
                           capture_output=True)
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()


_WORK = {}


def _work(cwd):
    """作業の名前（プロジェクトのルートのフォルダ名。なければ作業フォルダ名）。"""
    if not cwd:
        return ""
    w = _WORK.get(cwd)
    if w is None:
        try:
            root = discovery.project_root(cwd)
        except Exception:
            root = None
        base = os.path.basename((root or cwd).rstrip("/")) or "/"
        w = base if root else ("（%s）" % base)
        if len(_WORK) > 2000:
            _WORK.clear()
        _WORK[cwd] = w
    return w


def _with_work(rows):
    for r in rows:
        r["work"] = _work(r.get("cwd"))
    return rows


MODEL_NAMES = {"lg-12b": "Gemma 3 12B（QAT 4bit）", "lg-4b": "Gemma 3 4B"}
_LLM = {"at": 0, "val": None}


def _llm_info():
    """判定に使うローカル LLM の表示用の情報。接続できるかも確かめる（20秒に1回だけ）。"""
    now = time.time()
    if _LLM["val"] is not None and now - _LLM["at"] < 20:
        return _LLM["val"]
    st = cfg.load_settings()
    model = str(st.get("llm_model") or "")
    info = {"enabled": bool(st.get("llm_enabled")), "model": model,
            "label": MODEL_NAMES.get(model, model or "（未設定）"), "reachable": None}
    if info["enabled"] and st.get("llm_url"):
        try:
            import urllib.request
            with urllib.request.urlopen(str(st["llm_url"]).rstrip("/") + "/models", timeout=1.5) as r:
                info["reachable"] = r.status == 200
        except Exception:
            info["reachable"] = False
    _LLM.update(at=now, val=info)
    return info


ACTION_JA = {"touched": "対応：出力の該当行を伏せて、エージェントに見せていません",
             "deny": "対応：実行前に止めました（実行されていません）",
             "ask": "対応：あなたの確認待ちにしました"}


def _short(t, n):
    t = " ".join(str(t or "").split())
    return t if len(t) <= n else t[:n - 1] + "…"


def _ticker(limit=14, remote=False):
    """流れる表示バー用。触れた・止めた・確認の出来事を、原因と対応つきの1文にする。"""
    out, last = [], None
    for rec in logstore.read_recent(600):
        d = rec.get("decision")
        if d not in ("touched", "deny", "ask"):
            continue
        work = _work(rec.get("cwd"))
        if remote:
            why = RULE_JA.get(rec.get("rule"), rec.get("rule") or "")
            op = ""
        else:
            why = _short(rec.get("reason"), 90) or RULE_JA.get(rec.get("rule"), "")
            op = _short(rec.get("input"), 48)
        text = "｜".join(x for x in [
            work, ("原因：" + why) if why else "", ("操作：" + op) if op else "", ACTION_JA[d]] if x)
        key = (d, text)
        if key == last:
            continue
        last = key
        out.append({"d": d, "t": (rec.get("ts") or "")[11:19], "text": text})
        if len(out) >= limit:
            break
    return out


def _on_new_candidates(ent):
    _mac_notify("leak-guard 見張り番", "「%s」に保護の候補が %d 件あります。管理画面で確認してください（確認が出るだけで、作業は止まりません）。"
                % (ent["name"], len(ent["candidates"])))


def _confirm_dialog(text, ok_label="外す"):
    """Mac のネイティブなダイアログ。ユーザー本人が押したときだけ True（エージェントは押せない）。"""
    try:
        r = subprocess.run(["osascript", "-e",
                            'display dialog "%s" buttons {"やめる", "%s"} default button "やめる" '
                            'with icon caution giving up after 120' % (text.replace('"', "'"), ok_label)],
                           capture_output=True, text=True, timeout=130)
        return r.returncode == 0 and ok_label in r.stdout and "gave up:true" not in r.stdout
    except Exception:
        return False


def _sock_path():
    return os.path.join(cfg.state_dir(), "run", "s.sock")


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            line = self.rfile.readline(4_000_000)
            req = json.loads(line.decode("utf-8"))
            event, op = req.get("event") or {}, req.get("op")
            try:
                discovery.note(event.get("cwd"), _on_new_candidates)
            except Exception:
                pass
            if op == "connect":
                res = discovery.connect(event.get("cwd"), event.get("protect") or [])
                self.wfile.write((json.dumps(res, ensure_ascii=False) + "\n").encode("utf-8"))
                return
            if op == "post":
                d = rules.evaluate_post(event)
                if d:
                    logstore.append(event, d, kind="post",
                                    redactor=lambda t: rules.mask_paths(rules.Context(event.get("cwd")), t))
                    if d.get("decision") == "touched":
                        _notify_event("touched", d, event)
                out = d or {"decision": "allow"}
            else:
                ctx = rules.Context(event.get("cwd"))
                d = rules.evaluate(event, ctx)
                d["engine"] = "rule"
                extra = {}
                if d["decision"] == "allow" and d.get("uncertain"):
                    if exc.match(event):                       # 「この種類は確認しない」の例外
                        d["engine"] = "exception"
                    else:
                        d = judge.apply(event, ctx, d)
                        if d.get("decision") == "ask" and str(d.get("engine", "")).startswith("llm"):
                            extra = {"sig": exc.signature(event), "root": exc.work_root(event.get("cwd"))}
                logstore.append(event, d, extra=extra, redactor=lambda t: rules.mask_paths(ctx, t))
                if d.get("decision") == "deny":
                    _notify_event("deny", d, event)
                out = d
        except Exception as e:
            out = {"decision": "ask", "rule": "daemon-error",
                   "reason": "見張り番の内部エラーです（%s）。" % type(e).__name__}
        self.wfile.write((json.dumps(out, ensure_ascii=False) + "\n").encode("utf-8"))


class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def _projects_summary():
    out = []
    projects, errors = cfg.load_projects(None)
    for p in projects:
        out.append({"name": p.name, "root": p.root,
                    "protected": [{"host": x.host, "path": x.raw} for x in p.patterns],
                    "procedure": [os.path.relpath(x, p.root) for x in p.procedure]})
    return out, [{"file": f, "error": e} for f, e in errors]


class Gui(http.server.BaseHTTPRequestHandler):
    server_version = "leakguardd"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _suggest(self):
        """LLM が確認とした操作を、（作業, 種類）ごとに数える。3 件以上のものだけ、例外の候補にする。"""
        have = {(e["root"], e["sig"]) for e in exc.load()}
        cnt = {}
        for r in logstore.read_recent(5000, "ask"):
            if r.get("sig") and r.get("root") and (r["root"], r["sig"]) not in have:
                k = (r["root"], r["sig"])
                cnt[k] = cnt.get(k, 0) + 1
        out = [{"root": k[0], "sig": k[1], "work": os.path.basename(k[0].rstrip("/")), "n": n}
               for k, n in sorted(cnt.items(), key=lambda kv: -kv[1]) if n >= 3]
        return out[:5]

    def _discovery(self):
        d = discovery.load().get("projects", {})
        return [{"id": e["id"], "name": e["name"], "root": r, "status": e["status"],
                 "candidates": e.get("candidates", [])}
                for r, e in sorted(d.items(), key=lambda kv: -kv[1].get("last", 0))
                if e["status"] in ("pending", "registered", "declined", "ignored")][:30]

    def do_POST(self):
        """承認（保護を増やす）はボタン1回。解除（保護を外す）は Mac のダイアログでの確認が要る。"""
        port = self.server.server_address[1]
        host = (self.headers.get("Host") or "").lower()
        if host not in ("127.0.0.1:%d" % port, "localhost:%d" % port) or self.headers.get("X-LG") != "1":
            return self._send(403, "forbidden", "text/plain")
        origin = self.headers.get("Origin")
        if origin and origin not in ("http://127.0.0.1:%d" % port, "http://localhost:%d" % port):
            return self._send(403, "forbidden", "text/plain")
        u = urlparse(self.path)
        if u.path == "/api/reset-view":          # 表示だけのリセット（記録は消さない）
            return self._send(200, json.dumps({"ok": True, "since": logstore.reset_view()}), "application/json")
        q = parse_qs(u.query)
        if u.path in ("/api/allow-kind", "/api/remove-exception"):
            root, sig = (q.get("root") or [""])[0], (q.get("sig") or [""])[0]
            if not root or not sig:
                return self._send(404, "not found", "text/plain")
            if u.path == "/api/allow-kind":
                msg = ("「%s」の作業で、「%s」の種類の操作は、確認を出さなくします。保護対象への操作は、これまでどおり止めます。"
                       % (os.path.basename(root.rstrip("/")), sig))
            else:
                msg = "例外を取り消して、「%s」の種類の操作を、また確認するようにします。" % sig
            if not _confirm_dialog(msg, ok_label="実行"):
                return self._send(200, json.dumps({"ok": False, "cancelled": True}), "application/json")
            ok = exc.add(root, sig) if u.path == "/api/allow-kind" else exc.remove(root, sig)
            return self._send(200, json.dumps({"ok": bool(ok)}), "application/json")
        pid = (q.get("id") or [""])[0]
        root, ent = discovery.find_by_id(pid)
        if not ent:
            return self._send(404, "not found", "text/plain")
        if u.path == "/api/approve":
            ok = discovery.approve(pid)
        elif u.path in ("/api/decline", "/api/ignore"):
            what = "保護しない" if u.path.endswith("decline") else "このプロジェクトを対象外にする"
            if not _confirm_dialog("「%s」を『%s』にします。保護が外れます。よろしいですか？" % (ent["name"], what)):
                return self._send(200, json.dumps({"ok": False, "cancelled": True}), "application/json")
            ok = discovery.set_status(pid, "declined" if u.path.endswith("decline") else "ignored")
        else:
            return self._send(404, "not found", "text/plain")
        return self._send(200, json.dumps({"ok": bool(ok)}), "application/json")

    def do_GET(self):
        port = self.server.server_address[1]
        host = (self.headers.get("Host") or "").lower()
        if host not in ("127.0.0.1:%d" % port, "localhost:%d" % port):
            return self._send(403, "forbidden", "text/plain")
        u = urlparse(self.path)
        if u.path == "/":
            with open(os.path.join(HERE, "gui.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/api/summary":
            projects, errors = _projects_summary()
            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            rss_mb = rss / 1048576 if sys.platform == "darwin" else rss / 1024
            body = {"version": __version__, "uptime_s": int(time.time() - STARTED),
                    "memory_mb": round(rss_mb, 1), "today": logstore.counts_today(),
                    "projects": projects, "config_errors": errors,
                    "touched_recent": logstore.read_recent(20, "touched"), "llm": _llm_info(), "health": _health(), "mirror": mirror.summary()}
            return self._send(200, json.dumps(body, ensure_ascii=False), "application/json")
        if u.path == "/api/stats":
            return self._send(200, json.dumps(logstore.stats(), ensure_ascii=False), "application/json")
        if u.path == "/api/ticker":
            return self._send(200, json.dumps(_ticker(), ensure_ascii=False), "application/json")
        if u.path == "/api/suggest":
            return self._send(200, json.dumps({"suggest": self._suggest(),
                                               "exceptions": [{"root": e["root"], "sig": e["sig"],
                                                               "work": os.path.basename(e["root"].rstrip("/"))}
                                                              for e in exc.load()]}, ensure_ascii=False), "application/json")
        if u.path == "/api/discovery":
            return self._send(200, json.dumps(self._discovery(), ensure_ascii=False), "application/json")
        if u.path == "/api/decisions":
            q = parse_qs(u.query)
            limit = min(int((q.get("limit") or ["100"])[0]), 500)
            dec = (q.get("decision") or [None])[0]
            return self._send(200, json.dumps(_with_work(logstore.read_recent(limit, dec)), ensure_ascii=False),
                              "application/json")
        return self._send(404, "not found", "text/plain")


RULE_JA = {
    "path-protected": "保護対象のパスに触れる操作", "text-protected": "文字列に保護パスが含まれる操作",
    "cwd-protected": "保護フォルダの中での実行", "leakvault-reset": "leakvault reset の実行",
    "leakvault-run": "leakvault run（本番の1回）", "vault-privilege": "金庫の権限を変える操作",
    "self-disable": "見張り番を止める操作", "self-protect": "見張り番の設定・本体の書き換え",
    "suspicious-name": "未登録の評価用らしい名前", "post-output": "出力に保護パスが出ていた",
    "daemon-error": "見張り番の内部エラー", "none": "",
}


def _redact(rec):
    """リモート用: コマンド・パス・理由の本文は出さず、要約だけにする。"""
    return {"ts": rec.get("ts"), "project": rec.get("project"), "tool": rec.get("tool"),
            "work": _work(rec.get("cwd")),
            "decision": rec.get("decision"), "input": "（リモートでは非表示）",
            "reason": RULE_JA.get(rec.get("rule"), rec.get("rule") or ""), "rule": None,
            "engine": rec.get("engine")}


class RemoteGui(Gui):
    """Tailscale 経由の閲覧用（件数と要約のみ・読み取り専用）。127.0.0.1 で待ち受け、
    `tailscale serve` が tailnet 内の端末にだけ中継する。"""
    server_version = "leakguardd-remote"

    def do_POST(self):
        return self._send(501, "not implemented", "text/plain")

    def _host_ok(self, host, port):
        host = host.lower()
        if host in ("127.0.0.1:%d" % port, "localhost:%d" % port):
            return True
        h = host.split(":")[0]
        return h.endswith(".ts.net")

    def do_GET(self):
        port = self.server.server_address[1]
        if not self._host_ok(self.headers.get("Host") or "", port):
            return self._send(403, "forbidden", "text/plain")
        u = urlparse(self.path)
        if u.path == "/":
            with open(os.path.join(HERE, "gui.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if u.path == "/api/summary":
            projects, errors = _projects_summary()
            body = {"version": __version__, "uptime_s": int(time.time() - STARTED),
                    "memory_mb": None, "today": logstore.counts_today(), "remote": True,
                    "projects": [{"name": p["name"], "root": None, "protected_count": len(p["protected"]),
                                  "procedure_count": len(p["procedure"]), "protected": [],
                                  "procedure": []} for p in projects],
                    "config_errors": [{"file": "（非表示）", "error": "登録ファイルを読めません"} for _ in errors],
                    "touched_recent": [_redact(r) for r in logstore.read_recent(20, "touched")],
                    "llm": _llm_info(), "health": {"total": _health()["total"], "ok": _health()["ok"], "missing": []},
                    "mirror": dict(mirror.summary(), error=bool(mirror.STATUS["error"]))}
            return self._send(200, json.dumps(body, ensure_ascii=False), "application/json")
        if u.path == "/api/ticker":
            return self._send(200, json.dumps(_ticker(remote=True), ensure_ascii=False), "application/json")
        if u.path == "/api/stats":
            return self._send(200, json.dumps(logstore.stats(), ensure_ascii=False), "application/json")
        if u.path == "/api/decisions":
            q = parse_qs(u.query)
            limit = min(int((q.get("limit") or ["100"])[0]), 200)
            dec = (q.get("decision") or [None])[0]
            rows = [_redact(r) for r in logstore.read_recent(limit, dec)]
            return self._send(200, json.dumps(rows, ensure_ascii=False), "application/json")
        return self._send(404, "not found", "text/plain")


def serve(gui_port=None):
    sd = cfg.state_dir()
    os.makedirs(os.path.join(sd, "run"), mode=0o700, exist_ok=True)
    os.makedirs(os.path.join(sd, "log"), mode=0o700, exist_ok=True)
    path = _sock_path()
    if os.path.exists(path):
        os.unlink(path)
    srv = UnixServer(path, Handler)
    os.chmod(path, 0o600)
    port = gui_port or cfg.load_settings().get("gui_port", 8765)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), Gui)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    rport = cfg.load_settings().get("remote_port", 8766)
    if rport:
        rhttpd = http.server.ThreadingHTTPServer(("127.0.0.1", rport), RemoteGui)
        threading.Thread(target=rhttpd.serve_forever, daemon=True).start()
    def _mirror_loop():
        time.sleep(5)
        while True:
            try:
                mirror.sync()
            except Exception:
                pass
            time.sleep(120)
    threading.Thread(target=_mirror_loop, daemon=True).start()
    sys.stderr.write("leakguardd %s: socket=%s gui=http://127.0.0.1:%d/\n" % (__version__, path, port))
    try:
        srv.serve_forever()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


if __name__ == "__main__":
    serve()
