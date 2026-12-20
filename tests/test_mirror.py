"""gpubox への記録の写し（"local:" で同じ Mac 内に写して試す。ダミーのデータだけ）。"""
import json, os, shutil, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TMP = os.path.realpath(tempfile.mkdtemp(prefix="lg_mirror_"))
os.environ["LEAKGUARD_HOME"] = TMP + "/state"
from leakguard import logstore, mirror

REMOTE_DIR = TMP + "/remote"


def add(n, tag="x"):
    ev = {"tool_name": "Bash", "tool_input": {"command": "echo %s%d" % (tag, n)}, "cwd": TMP}
    for i in range(n):
        logstore.append(ev, {"decision": "allow", "rule": "none"})


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(TMP + "/state/log", exist_ok=True)
        json.dump({"mirror_ssh": "local:", "mirror_dir": REMOTE_DIR}, open(TMP + "/state/config.json", "w"))

    def test_1_sync_incremental_and_verify(self):
        add(5)
        self.assertGreater(mirror.sync(), 0)
        self.assertIsNone(mirror.STATUS["error"])
        self.assertEqual(mirror.sync(), 0)                 # 新しい行がなければ送らない
        add(3)
        self.assertGreater(mirror.sync(), 0)
        ok, msgs = mirror.verify()
        self.assertTrue(ok, msgs)
        with open(REMOTE_DIR + "/decisions.jsonl") as f:
            self.assertEqual(len(f.readlines()), 8)
        self.assertEqual(open(REMOTE_DIR + "/decisions.jsonl", "rb").read(), open(logstore.log_path(), "rb").read())

    def test_2_tamper_is_detected(self):
        p = REMOTE_DIR + "/decisions.jsonl"
        data = open(p, "rb").read()
        open(p, "wb").write(data.replace(b'"allow"', b'"deny "', 1))      # 1か所だけ書き換え
        ok, msgs = mirror.verify()
        self.assertFalse(ok)
        self.assertTrue(any("食い違い" in m for m in msgs))
        open(p, "wb").write(data + b'{"x":1}\n')                           # 末尾への余分な追記
        ok, msgs = mirror.verify()
        self.assertFalse(ok)
        open(p, "wb").write(data)
        self.assertTrue(mirror.verify()[0])

    def test_3_rotation_loses_nothing(self):
        add(2, "r")
        mirror.sync()
        lp = logstore.log_path()
        os.rename(lp, lp + ".1")                                          # ローテーション相当
        add(4, "n")
        mirror.sync()
        mirror.sync()
        self.assertTrue(mirror.verify()[0])
        n = sum(1 for _ in open(REMOTE_DIR + "/decisions.jsonl"))
        self.assertEqual(n, 8 + 2 + 4)

    def test_5_remote_path_expands_home(self):
        self.assertEqual(mirror._remote_path("~/a b/mac", "chain.jsonl"), '"$HOME"/\'a b/mac/chain.jsonl\'')
        self.assertEqual(mirror._remote_path("/srv/x", "c"), "/srv/x/c")

    def test_4_unreachable_is_recorded_not_raised(self):
        json.dump({"mirror_ssh": "nobody@127.0.0.1:1", "mirror_dir": REMOTE_DIR}, open(TMP + "/state/config.json", "w"))
        add(1, "u")
        self.assertEqual(mirror.sync(), 0)
        self.assertTrue(mirror.STATUS["error"])
        json.dump({"mirror_ssh": "local:", "mirror_dir": REMOTE_DIR}, open(TMP + "/state/config.json", "w"))
        mirror.sync()
        self.assertIsNone(mirror.STATUS["error"])
        self.assertTrue(mirror.verify()[0])


if __name__ == "__main__":
    try:
        unittest.main(verbosity=1)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
