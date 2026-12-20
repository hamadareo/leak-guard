"""プロジェクト自動検出のテスト（ダミーのフォルダだけを使う）。"""
import json, os, shutil, sys, tempfile, unittest, urllib.request, urllib.error, subprocess, time, socket
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = os.path.realpath(tempfile.mkdtemp(prefix="lg_disc_"))
os.environ["LEAKGUARD_HOME"] = TMP + "/state"
os.environ["HOME"] = TMP + "/home"
from leakguard import config as cfg, discovery, rules
discovery.BANNED = []      # テストの一時フォルダ（/var 配下）も対象にする


def mk(root, dirs):
    for d in dirs:
        os.makedirs(os.path.join(root, d))
    os.makedirs(os.path.join(root, ".git"))


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = TMP + "/home/work/proj"
        mk(cls.root, ["data/test", "data/train", "eval_set", "src", "node_modules/x/test", "docs/final"])

    def test_candidates_are_names_only_and_skip_train(self):
        c = discovery.scan_candidates(self.root)
        self.assertEqual(c, ["data/test", "docs/final", "eval_set"])

    def test_pending_is_ask_then_approve_is_deny(self):
        discovery.note(self.root + "/src")
        pend = discovery.pending()
        self.assertEqual(len(pend), 1)
        ev = {"tool_name": "Bash", "tool_input": {"command": "ls eval_set"}, "cwd": self.root}
        self.assertEqual(rules.evaluate(ev)["decision"], "ask")          # 承認前は確認
        ok_ev = {"tool_name": "Bash", "tool_input": {"command": "ls data/train"}, "cwd": self.root}
        self.assertEqual(rules.evaluate(ok_ev)["decision"], "allow")
        self.assertTrue(discovery.approve(pend[0]["id"]))
        self.assertEqual(rules.evaluate(ev)["decision"], "deny")         # 承認後は止める
        self.assertEqual(discovery.pending(), [])

    def test_home_and_tmp_are_not_projects(self):
        self.assertIsNone(discovery.project_root(TMP + "/home"))
        self.assertIsNone(discovery.project_root("/tmp"))

    def test_self_protect_not_softened(self):
        ev = {"tool_name": "Bash", "tool_input": {"command": "rm ~/.leakguard/discovery.json"}, "cwd": self.root}
        self.assertEqual(rules.evaluate(ev)["decision"], "deny")


class Connect(unittest.TestCase):
    def test_connect_registers_and_adds_extra(self):
        root = TMP + "/home/work/proj3"
        mk(root, ["src", "kekka_yoko"])
        r = discovery.connect(root + "/src", ["kekka_yoko", "/data/other_disk/eval"])
        self.assertTrue(r["ok"])
        self.assertEqual(r["root"], root)
        self.assertIn("kekka_yoko", r["protected"])
        ev = {"tool_name": "Bash", "tool_input": {"command": "ls kekka_yoko"}, "cwd": root}
        self.assertEqual(rules.evaluate(ev)["decision"], "deny")
        ev2 = {"tool_name": "Bash", "tool_input": {"command": "ls /data/other_disk/eval"}, "cwd": root}
        self.assertEqual(rules.evaluate(ev2)["decision"], "deny")
        r2 = discovery.connect(root, ["kekka_yoko"])             # 2回目は何も増えない
        self.assertEqual(r2["added"], [])

    def test_connect_refuses_bad_input_and_home(self):
        self.assertFalse(discovery.connect(TMP + "/home", [])["ok"])
        self.assertFalse(discovery.connect(TMP + "/home/work/proj3", ["../x"])["ok"])
        self.assertFalse(discovery.connect(TMP + "/home/work/proj3", ['a"b'])["ok"])


class Ticker(unittest.TestCase):
    def test_ticker_local_has_reason_remote_has_no_command(self):
        from leakguard import daemon, logstore
        ev = {"tool_name": "Bash", "tool_input": {"command": "ls SECRET_eval_dir | wc -l"}, "cwd": TMP}
        logstore.append(ev, {"decision": "deny", "rule": "path-protected", "reason": "保護対象の一覧です"})
        local = daemon._ticker()
        remote = daemon._ticker(remote=True)
        self.assertTrue(any("原因：保護対象の一覧です" in i["text"] and "SECRET_eval_dir" in i["text"] for i in local))
        self.assertFalse(any("SECRET_eval_dir" in i["text"] or "保護対象の一覧です" in i["text"] for i in remote))
        self.assertTrue(all(i["d"] in ("deny", "ask", "touched") for i in local))


class GuiApi(unittest.TestCase):
    def test_post_needs_header_and_dialog_for_decline(self):
        root = TMP + "/home/work/proj2"
        mk(root, ["eval"])
        discovery.note(root)
        pid = discovery.pending()[0]["id"]
        from leakguard import daemon
        daemon._confirm_dialog = lambda t: False        # ダイアログで「やめる」
        import http.server, threading
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), daemon.Gui)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        def post(path, hdr=True):
            rq = urllib.request.Request("http://127.0.0.1:%d%s?id=%s" % (port, path, pid), method="POST",
                                        headers={"X-LG": "1"} if hdr else {})
            try:
                return json.load(urllib.request.urlopen(rq))
            except urllib.error.HTTPError as e:
                return e.code
        self.assertEqual(post("/api/approve", hdr=False), 403)
        self.assertTrue(post("/api/decline")["cancelled"])
        self.assertEqual(discovery.find_by_id(pid)[1]["status"], "pending")   # 変わっていない
        daemon._confirm_dialog = lambda t: True
        self.assertTrue(post("/api/decline")["ok"])
        self.assertEqual(discovery.find_by_id(pid)[1]["status"], "declined")
        srv.shutdown()


if __name__ == "__main__":
    try:
        unittest.main(verbosity=1)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
