"""健康診断・報告書・通知のテスト（ダミーのデータだけ）。"""
import datetime, json, os, shutil, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = os.path.realpath(tempfile.mkdtemp(prefix="lg_extra_"))
os.environ["LEAKGUARD_HOME"] = TMP + "/state"
from leakguard import daemon, discovery, doctor, logstore, report, rules
from leakguard import exceptions_ as exc


class T(unittest.TestCase):
    def test_doctor_detects_missing_hooks(self):
        good, bad = TMP + "/good.json", TMP + "/bad.json"
        h = lambda c: {"hooks": {"PreToolUse": [{"hooks": [{"command": c}]}], "PostToolUse": [{"hooks": [{"command": c}]}]}}
        json.dump(h("python3 x/leakguard hook"), open(good, "w"))
        json.dump({"hooks": {"PreToolUse": [{"hooks": [{"command": "other"}]}]}}, open(bad, "w"))
        doctor.settings_files = lambda: [good, bad]
        st = doctor.hooks_status()
        self.assertEqual([(x["pre"], x["post"]) for x in st], [(True, True), (False, False)])
        self.assertEqual(doctor.summary()["ok"], 1)
        self.assertEqual(len(doctor.summary()["missing"]), 1)

    def test_report_counts_and_no_commands(self):
        now = datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")
        os.makedirs(TMP + "/state/log", exist_ok=True)
        with open(TMP + "/state/log/decisions.jsonl", "w") as f:
            for d, inp in [("allow", "git status"), ("deny", "ls SECRETCMD_dir"), ("touched", "cat x")]:
                f.write(json.dumps({"ts": now, "kind": "post" if d == "touched" else "pre", "decision": d, "input": inp,
                                    "reason": "理由テスト", "cwd": TMP, "engine": "rule"}, ensure_ascii=False) + "\n")
        doctor.report = lambda: (["✔ x"], 0)
        md = report.build(1)
        self.assertIn("| 止めた | 1 |", md)
        self.assertIn("| 触れた可能性 | 1 |", md)
        self.assertIn("SECRETCMD_dir", md)
        md2 = report.build(1, commands=False)
        self.assertNotIn("SECRETCMD_dir", md2)

    def test_notify_is_rate_limited_and_can_be_disabled(self):
        sent = []
        daemon._mac_notify = lambda t, x: sent.append((t, x))
        ev = {"cwd": TMP}
        daemon._LAST_NOTE.clear()
        daemon._notify_event("deny", {"reason": "r"}, ev)
        daemon._notify_event("deny", {"reason": "r"}, ev)      # 20秒以内は出さない
        daemon._notify_event("touched", {"reason": "r"}, ev)
        self.assertEqual(len(sent), 2)
        os.makedirs(TMP + "/state", exist_ok=True)
        json.dump({"notify": False}, open(TMP + "/state/config.json", "w"))
        daemon._LAST_NOTE.clear()
        daemon._notify_event("deny", {"reason": "r"}, ev)
        self.assertEqual(len(sent), 2)


class Mask(unittest.TestCase):
    def test_log_does_not_keep_protected_paths(self):
        discovery.BANNED = []
        root = TMP + "/home/proj"
        os.makedirs(root + "/.git"); os.makedirs(root + "/secret_eval_dir")
        os.environ["HOME"] = TMP + "/home"
        discovery.connect(root, ["secret_eval_dir"])
        ev = {"tool_name": "Bash", "tool_input": {"command": "ls %s/secret_eval_dir" % root}, "cwd": root}
        ctx = rules.Context(root)
        rec = logstore.append(ev, {"decision": "deny", "rule": "path-protected",
                                   "reason": "%s/secret_eval_dir に触れる" % root},
                              redactor=lambda t: rules.mask_paths(ctx, t))
        self.assertNotIn("secret_eval_dir", rec["input"])
        self.assertNotIn("secret_eval_dir", rec["reason"])
        self.assertIn("［保護パス］", rec["input"])


class Exceptions(unittest.TestCase):
    def test_exception_by_kind_and_suggestions(self):
        root = TMP + "/home/proj"
        ev = {"tool_name": "Bash", "tool_input": {"command": "ssh u@10.0.0.9 'cat a.py'"}, "cwd": root}
        sig = exc.signature(ev)
        self.assertFalse(exc.match(ev))
        for _ in range(3):
            logstore.append(ev, {"decision": "ask", "rule": "llm", "engine": "llm:x"},
                            extra={"sig": sig, "root": exc.work_root(root)})
        sg = daemon.Gui._suggest(None)
        self.assertTrue(any(x["sig"] == sig and x["n"] >= 3 for x in sg))
        exc.add(exc.work_root(root), sig)
        self.assertTrue(exc.match(ev))
        other = dict(ev, tool_input={"command": "ssh u@10.0.0.9 'rm -rf x'"})
        self.assertFalse(exc.match(other))                     # 別の種類（rm）は例外にならない
        self.assertFalse(any(x["sig"] == sig for x in daemon.Gui._suggest(None)))
        exc.remove(exc.work_root(root), sig)
        self.assertFalse(exc.match(ev))


if __name__ == "__main__":
    try:
        unittest.main(verbosity=1)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
