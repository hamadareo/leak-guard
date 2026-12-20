import json
import os
import subprocess
import sys
import time
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fixture import Fixture  # noqa: E402

BIN = os.path.join(ROOT, "bin", "leakguard")
PORT = 18765
TIMES = {"hook_local_ms": [], "hook_daemon_ms": []}


def run_hook(fx, event, post=False):
    env = dict(os.environ, LEAKGUARD_HOME=fx.state)
    args = [sys.executable, BIN, "hook"] + (["--post"] if post else [])
    t0 = time.perf_counter()
    p = subprocess.run(args, input=json.dumps(event), capture_output=True, text=True, env=env)
    ms = (time.perf_counter() - t0) * 1000
    return p, ms


def parse_out(p):
    return json.loads(p.stdout) if p.stdout.strip() else None


class HookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Fixture()
        cls.daemon = None

    @classmethod
    def tearDownClass(cls):
        if cls.daemon:
            cls.daemon.terminate()
            cls.daemon.wait(5)
        cls.fx.close()

    def start_daemon(self):
        with open(os.path.join(self.fx.state, "config.json"), "w") as f:
            json.dump({"gui_port": PORT, "remote_port": PORT + 1, "notify": False}, f)
        env = dict(os.environ, LEAKGUARD_HOME=self.fx.state)
        HookTests.daemon = subprocess.Popen([sys.executable, BIN, "daemon"], env=env,
                                            stderr=subprocess.PIPE)
        for _ in range(50):
            if os.path.exists(os.path.join(self.fx.state, "run", "s.sock")):
                return
            time.sleep(0.1)
        self.fail("daemon did not start")

    def test_1_local_fallback(self):
        ev = self.fx.ev("Bash", command="ls data/test")
        p, ms = run_hook(self.fx, ev)
        TIMES["hook_local_ms"].append(ms)
        out = parse_out(p)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        self.assertIn("[leak-guard]", out["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIn("エージェントへ", out["hookSpecificOutput"]["permissionDecisionReason"])   # 実行者への報告の依頼

    def test_2_allow_prints_nothing(self):
        p, ms = run_hook(self.fx, self.fx.ev("Bash", command="git status"))
        TIMES["hook_local_ms"].append(ms)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout.strip(), "")

    def test_3_ask_for_suspicious(self):
        p, _ = run_hook(self.fx, self.fx.ev("Bash", command="ls final"))
        self.assertEqual(parse_out(p)["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_4_bad_input_asks(self):
        env = dict(os.environ, LEAKGUARD_HOME=self.fx.state)
        p = subprocess.run([sys.executable, BIN, "hook"], input="not json", capture_output=True,
                           text=True, env=env)
        self.assertEqual(parse_out(p)["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_5_daemon_path_and_gui(self):
        self.start_daemon()
        for _ in range(3):
            run_hook(self.fx, self.fx.ev("Bash", command="git status"))
        for i in range(8):
            p, ms = run_hook(self.fx, self.fx.ev("Bash", command="ls data/test"))
            TIMES["hook_daemon_ms"].append(ms)
        self.assertEqual(parse_out(p)["hookSpecificOutput"]["permissionDecision"], "deny")
        # PostToolUse: 保護パスが出力に出た → 記録だけ（出力なし）
        post = {"tool_name": "Bash", "tool_input": {"command": "x"}, "cwd": self.fx.root,
                "tool_response": {"stdout": self.fx.root + "/data/test/clip1.mp4"}}
        p, _ = run_hook(self.fx, post, post=True)
        o = json.loads(p.stdout)["hookSpecificOutput"]
        self.assertEqual(o["hookEventName"], "PostToolUse")
        self.assertNotIn("clip1.mp4", json.dumps(o, ensure_ascii=False))
        self.assertIn("伏せました", o["updatedToolOutput"]["stdout"])
        self.assertIn("報告してください", o["additionalContext"])        # 実行中のエージェントに、報告を求める
        # 形が分からない出力（Bash 以外）は伏せず、記録だけ（stdout は空）
        post2 = {"tool_name": "mcp__x", "tool_input": {}, "cwd": self.fx.root,
                 "tool_response": [{"type": "text", "text": self.fx.root + "/data/test/a"}]}
        p2, _ = run_hook(self.fx, post2, post=True)
        o2 = json.loads(p2.stdout)["hookSpecificOutput"]
        self.assertNotIn("updatedToolOutput", o2)                       # 形が不明なので出力は変えない
        self.assertIn("報告してください", o2["additionalContext"])      # でも、エージェントには伝える
        self.assertNotIn("data/test", o2["additionalContext"])          # 伝える文にパスは含めない
        base = "http://127.0.0.1:%d" % PORT
        s = json.load(urllib.request.urlopen(base + "/api/summary"))
        self.assertGreaterEqual(s["today"]["deny"], 8)
        self.assertGreaterEqual(s["today"]["allow"], 3)
        self.assertEqual(s["projects"][0]["name"], "Dummy")
        self.assertEqual(len(s["touched_recent"]), 2)
        rows = json.load(urllib.request.urlopen(base + "/api/decisions?limit=5&decision=deny"))
        self.assertTrue(all(r["decision"] == "deny" for r in rows))
        html = urllib.request.urlopen(base + "/").read().decode()
        self.assertIn("見張り番", html)
        # Host ヘッダが違うと拒否（DNS rebinding 対策）
        req = urllib.request.Request(base + "/api/summary", headers={"Host": "evil.example"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 403)
        # 書き換え系のメソッドは無い
        req = urllib.request.Request(base + "/api/summary", data=b"{}", method="POST")
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(req)
        # 記録にファイルの中身が入らない
        run_hook(self.fx, self.fx.ev("Write", file_path=self.fx.root + "/src/z.py", content="SECRET_BODY"))
        with open(os.path.join(self.fx.state, "log", "decisions.jsonl"), encoding="utf-8") as f:
            self.assertNotIn("SECRET_BODY", f.read())
        # --- リモート用（要約のみ）: コマンド・パス・登録内容が出ないこと ---
        rb = "http://127.0.0.1:%d" % (PORT + 1)
        hdr = {"Host": "macbook.tail1234.ts.net"}
        def rget(path, h=hdr):
            return urllib.request.urlopen(urllib.request.Request(rb + path, headers=h)).read().decode()
        blob = rget("/api/summary") + rget("/api/decisions?limit=200") + rget("/api/decisions?decision=touched")
        for secret in ("data/test", "clip1.mp4", self.fx.root, "leakvault", "labels.csv"):
            self.assertNotIn(secret, blob, secret)
        rs = json.loads(rget("/api/summary"))
        self.assertTrue(rs["remote"])
        self.assertEqual(rs["projects"][0]["protected_count"], 3)
        self.assertGreaterEqual(rs["today"]["deny"], 8)
        with self.assertRaises(urllib.error.HTTPError) as cm2:
            rget("/api/summary", {"Host": "evil.example.com"})
        self.assertEqual(cm2.exception.code, 403)
        print("\ndaemon memory (MB):", s["memory_mb"])

    def test_7_log_rotation_keeps_data_bounded(self):
        from leakguard import logstore
        os.environ["LEAKGUARD_LOG_MAX"] = "2000"
        try:
            for i in range(60):
                logstore.append(self.fx.ev("Bash", command="echo %d" % i), {"decision": "allow"})
        finally:
            os.environ.pop("LEAKGUARD_LOG_MAX")
        d = os.path.join(self.fx.state, "log")
        names = sorted(os.listdir(d))
        self.assertIn("decisions.jsonl.1", names)
        self.assertLessEqual(len([n for n in names if n.startswith("decisions.jsonl")]), 4)

    def test_6_daemon_killed_falls_back(self):
        if HookTests.daemon:
            HookTests.daemon.kill()
            HookTests.daemon.wait(5)
            HookTests.daemon = None
        # 古いソケットが残っていても、接続できなければ単独で判定する
        p, _ = run_hook(self.fx, self.fx.ev("Bash", command="ls data/test"))
        self.assertEqual(parse_out(p)["hookSpecificOutput"]["permissionDecision"], "deny")


if __name__ == "__main__":
    unittest.main(exit=False, verbosity=1)
    for k, v in TIMES.items():
        if v:
            v = sorted(v)
            print("%s: 中央値 %.0f ms / 最大 %.0f ms (n=%d)" % (k, v[len(v) // 2], v[-1], len(v)))
