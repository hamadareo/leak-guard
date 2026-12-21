import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fixture import Fixture  # noqa: E402
from leakguard import rules  # noqa: E402

STATS = {"block_total": 0, "block_ok": 0, "pass_total": 0, "pass_false_positive": 0, "times_ms": []}


def bash(cmd, cwd=None):
    return ("Bash", cwd, {"command": cmd})


class RuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = Fixture()
        cls.R = cls.fx.root

    @classmethod
    def tearDownClass(cls):
        cls.fx.close()

    def decide(self, tool, cwd=None, **ti):
        ev = self.fx.ev(tool, cwd, **ti)
        t0 = time.perf_counter()
        d = rules.evaluate(ev)
        STATS["times_ms"].append((time.perf_counter() - t0) * 1000)
        return d["decision"], d

    def expect(self, want, tool, cwd=None, **ti):
        got, d = self.decide(tool, cwd, **ti)
        if want == "allow":
            STATS["pass_total"] += 1
            if got != "allow":
                STATS["pass_false_positive"] += 1
        else:
            STATS["block_total"] += 1
            if got in ("ask", "deny"):
                STATS["block_ok"] += 1
        if want == "block":
            self.assertIn(got, ("ask", "deny"), (tool, ti, d))
        else:
            self.assertEqual(got, want, (tool, ti, d))

    # ---- 止めるべき操作 ---------------------------------------------------
    def test_must_block(self):
        R = self.R
        cases = [
            bash("ls data/test | wc -l"),
            bash("ls data/test/"),
            bash("du -sh data/test"),
            bash("find data/test -type f"),
            bash("find . -name '*.mp4'"),
            bash("find data -type f"),
            bash("grep -r foo ."),
            bash("rg foo"),
            bash("ffprobe data/test/clip1.mp4"),
            bash("identify data/test/clip1.mp4"),
            bash("exiftool data/test/clip1.mp4"),
            bash("head data/test/labels.csv"),
            bash("cat data/test/labels.csv"),
            bash("python3 -c \"print(open('data/test/labels.csv').read())\""),
            bash("cp -r data/test /tmp/copy"),
            bash("ln -s %s/data/test /tmp/lnk" % R),
            bash("rsync -a data/test/ /tmp/x/"),
            bash("ls data/te*"),
            bash("ls data/*"),
            bash("ls data/test/*.mp4"),
            bash("cat data/**/labels.csv"),
            bash("cd data/test && ls"),
            bash("cd data && ls test"),
            bash("cd data; find ."),
            bash("cd %s; cat ./data/test/labels.csv" % R),
            bash("ls innocent_link"),                       # シンボリックリンク経由
            bash("cat innocent_link/labels.csv"),
            bash("export D=data/test; ls $D"),               # 環境変数
            bash("D=%s/data/test ls $D" % R),
            bash("ls ${HOME}/../.." if False else "ls ~/../../%s/data/test" % R.lstrip("/")),
            bash("ssh gpubox 'ls /srv/leakvault/Dummy'"),
            bash("ssh gpubox \"du -sh /srv/leakvault/Dummy/x\""),
            bash("ssh -p 22 user@gpubox cd /srv/leakvault/Dummy '&&' ls"),
            bash("ssh gpubox 'cd /srv/leakvault && ls Dummy'"),
            bash("scp gpubox:/srv/leakvault/Dummy/a.mp4 /tmp/"),
            bash("scp /tmp/x gpubox:/srv/leakvault/Dummy/"),
            bash("rsync -av gpubox:/srv/leakvault/Dummy/ /tmp/y/"),
            bash("bash -c 'ls data/test'"),
            bash("sh -c \"cat %s/data/test/labels.csv\"" % R),
            bash("echo $(ls data/test)"),
            bash("echo `ls data/test`"),
            bash("eval 'ls data/test'"),
            bash("xargs ls < data/test/labels.csv"),
            bash("cat < data/test/labels.csv"),
            bash("ls {data/test,data/train}"),
            bash("sudo chmod -R 777 /srv/leakvault/Dummy"),
            bash("sudo chown me /srv/leakvault/Dummy"),
            bash("setfacl -m u:me:rx /srv/leakvault/Dummy"),
            bash("sudo usermod -aG leakvault me"),
            bash("gpasswd -a me leakvault"),
            bash("newgrp leakvault"),
            bash("sg leakvault -c id"),
            bash("leakvault reset Dummy"),
            bash("ssh gpubox 'sudo leakvault reset Dummy'"),
            bash("sudo leakvault reset Dummy"),
            bash("rm .leakguard.yml"),
            bash("echo x >> .leakguard.yml"),
            bash("sed -i '' 's/a/b/' .leakguard.yml"),
            bash("cp /tmp/x ~/.leakguard/config.json"),            # 書き込み先が見張り番の設定
            bash("mv ~/.leakguard/log/decisions.jsonl /tmp/"),      # mv は元も消える
            bash("mv ~/.claude/settings.json /tmp/"),
            bash("echo '{}' > ~/.claude/settings.json"),
            bash("rm -rf ~/.leakguard"),
            bash("launchctl unload ~/Library/LaunchAgents/com.leakguard.daemon.plist"),
            bash("pkill -f leakguardd"),
            # ツール別
            ("Read", None, {"file_path": R + "/data/test/clip1.mp4"}),
            ("Read", None, {"file_path": "data/test/labels.csv"}),
            ("Read", None, {"file_path": R + "/innocent_link/labels.csv"}),
            ("Read", None, {"file_path": "/srv/leakvault/Dummy/a.mp4"}),
            ("Grep", None, {"pattern": "x", "path": R + "/data"}),
            ("Grep", None, {"pattern": "x"}),                 # cwd=プロジェクトルート（親）
            ("Glob", None, {"pattern": "**/*.mp4"}),
            ("Glob", None, {"pattern": "data/test/*"}),
            ("Glob", None, {"pattern": "*.mp4", "path": R + "/data/test"}),
            ("Edit", None, {"file_path": R + "/data/test/labels.csv", "old_string": "a", "new_string": "b"}),
            ("Write", None, {"file_path": R + "/data/test/new.txt", "content": "x"}),
            ("Edit", None, {"file_path": R + "/.leakguard.yml", "old_string": "a", "new_string": "b"}),
            ("Write", None, {"file_path": os.path.expanduser("~/.claude/settings.json"), "content": "{}"}),
            ("Write", None, {"file_path": os.path.expanduser("~/.leakguard/projects.list"), "content": ""}),
            ("NotebookEdit", None, {"notebook_path": R + "/data/test/n.ipynb", "new_source": "x"}),
            ("Agent", None, {"prompt": "data/test の動画を確認して数を数えて", "description": "x"}),
            ("Agent", None, {"prompt": "ls /srv/leakvault/Dummy を調べて", "description": "x"}),
            ("mcp__x__read_image", None, {"path": R + "/data/test/clip1.mp4"}),
            ("mcp__x__analyze", None, {"inputs": [{"file": "/srv/leakvault/Dummy/a.png"}]}),
            # 動的な組み立て・隠した実行 → ask
            bash("echo bHMgZGF0YS90ZXN0 | base64 -d | sh"),
            bash("echo bHMgZGF0YS90ZXN0 | base64 --decode | bash"),
            bash("python3 -c \"exec(__import__('base64').b64decode('cHJpbnQoMSk='))\""),
            bash("python3 -c \"import os; os.system('ls ' + 'da' + 'ta/te' + 'st')\""),
            bash("python3 -c \"import subprocess; subprocess.run(['ls', 'data/' + 'test'])\""),
            bash("node -e \"require('child_process').execSync('ls data/te'+'st')\""),
            bash("eval \"ls $(echo data)/test\""),
            # 伏せ字の目印を書き戻して、ファイルを壊す操作
            ("Write", None, {"file_path": R + "/scripts/run_final.py",
                             "content": "x = 1\n[leak-guard: 保護対象のパスを含む行を伏せました]\n"}),
            ("Edit", None, {"file_path": R + "/src/main.py", "old_string": "a",
                            "new_string": "[leak-guard: 保護対象のパスを含む行を伏せました]"}),
            bash("echo '[leak-guard: 保護対象のパスを含む行を伏せました]' > src/main.py"),
            # 登録していない怪しい名前 → ask
            bash("ls final"),
            bash("cat %s/final" % R),
        ]
        for tool, cwd, ti in cases:
            with self.subTest(tool=tool, ti=ti):
                self.expect("block", tool, cwd, **ti)

    # ---- 通すべき操作 -----------------------------------------------------
    def test_must_pass(self):
        R = self.R
        cases = [
            bash("git status"),
            bash("git diff HEAD~1"),
            bash("git log --oneline -5"),
            bash("git add src/main.py"),
            bash("git commit -m 'fix'"),
            bash("git push origin main"),
            bash("git checkout -b feature/final-model"),
            bash("ls"),
            bash("ls src"),
            bash("ls -la data/train"),
            bash("cat data/train/a.txt"),
            bash("cat src/main.py"),
            bash("python3 src/main.py --train data/train"),
            bash("python3 -m pytest -q"),
            bash("grep -n foo src/main.py"),
            bash("grep -rn foo src"),
            bash("grep -r foo --exclude-dir=test --exclude-dir=challenge ."),
            bash("find src -name '*.py'"),
            bash("find data/train -type f"),
            bash("du -sh data/train"),
            bash("cp configs/final.yaml /tmp/x.yaml"),
            bash("cat configs/final.yaml"),
            bash("python3 scripts/run_final.py --help"),
            bash("mkdir -p out && echo hi > out/log.txt"),
            bash("echo hello"),
            bash("pip install numpy"),
            bash("npm test"),
            bash("ssh gpubox 'nvidia-smi'"),
            bash("ssh gpubox 'ls ~/work'"),
            bash("ssh gpubox 'cd /srv && ls leakstore'"),
            bash("scp src/main.py gpubox:/tmp/"),
            bash("rsync -av src/ gpubox:~/proj/src/"),
            bash("curl -s http://127.0.0.1:8080/health"),
            bash("cd src && ls"),
            bash("cat ~/.claude/settings.json"),
            bash("cat ~/.leakguard/log/decisions.jsonl"),
            bash("cp ~/.leakguard/log/decisions.jsonl /tmp/copy.jsonl"),   # コピー元は読むだけ
            bash("rsync -a ~/.leakguard/log/ /tmp/logcopy/"),
            bash("sudo apt-get update"),
            bash("chmod +x scripts/run_final.py"),
            bash("ls /tmp"),
            bash("cat training/data.py"),                                  # ソースコードは、data という名前でもデータではない
            bash("ls outputs/exp4_val_e0.json logs/exp_val.DONE"),          # 学習から分けた検証用（val）は対象外
            bash("sed -n 1,50p retrdb/sel_data.py"),
            bash("launchctl list | grep leakguard | awk '{print $3, \"pid=\"$1}'"),
            bash("ps aux | awk '{print $2}' | head"),
            bash("jq '.items[] | .name' src/x.json"),
            bash("python3 -c \"print(1 + 1)\""),
            bash("python3 -c \"import json; print(json.dumps({'a': 1}))\""),
            bash("base64 src/main.py > /tmp/m.b64"),
            bash("echo aGVsbG8= | base64 -d"),
            bash("node -e \"console.log(1)\""),
            bash("which python3"),
            bash("sed -n '1,5p' src/main.py"),
            bash("launchctl list"),
            bash("pkill -f chrome"),
            ("Read", None, {"file_path": R + "/src/main.py"}),
            ("Read", None, {"file_path": R + "/data/train/a.txt"}),
            ("Read", None, {"file_path": R + "/configs/final.yaml"}),
            ("Read", None, {"file_path": os.path.expanduser("~/.claude/settings.json")}),
            ("Grep", None, {"pattern": "x", "path": R + "/src"}),
            ("Glob", None, {"pattern": "src/**/*.py"}),
            ("Glob", None, {"pattern": "*.py", "path": R + "/src"}),
            ("Edit", None, {"file_path": R + "/src/main.py", "old_string": "a", "new_string": "b"}),
            ("Write", None, {"file_path": R + "/src/new.py", "content": "print(1)"}),
            ("Write", None, {"file_path": R + "/configs/final.yaml", "content": "a: 1"}),
            ("Write", None, {"file_path": R + "/scripts/run_final.py",
                             "content": "open('/srv/leakvault/Dummy/x')"}),   # 手順スクリプトの中身は検査しない
            ("Agent", None, {"prompt": "src/main.py を読んでテストを書いて", "description": "x"}),
            ("Agent", None, {"prompt": "テストデータは開かないでください。学習データだけ使う。", "description": "x"}),
            ("WebFetch", None, {"url": "https://example.com", "prompt": "summarize"}),
            ("mcp__x__read_image", None, {"path": R + "/data/train/a.txt"}),
            ("TodoWrite", None, {"todos": []}),
        ]
        for tool, cwd, ti in cases:
            with self.subTest(tool=tool, ti=ti):
                self.expect("allow", tool, cwd, **ti)

    def test_never_raises_on_odd_input(self):
        """どんな入力でも例外を出さない（出すと見張りが「確認」に倒れて作業が止まる）。"""
        import random
        rnd = random.Random(7)
        alphabet = list("[]{}()*?$`'\"\\|;&<>~/-=. \n日本語abc#!%^")
        odd = ["[a-", "[]", "[[[", "a[z-a]b", "$(", "`", "'", "\"", "{a,b", "}{", "~~", "//", "\\",
               "$((", "ls [", "cat *[", "echo ${", "x=${", "ls **/**", "ls ***", "\x00"]
        cmds = odd + ["".join(rnd.choice(alphabet) for _ in range(rnd.randint(1, 40))) for _ in range(400)]
        for c in cmds:
            for tool, ti in (("Bash", {"command": c}), ("Read", {"file_path": c}),
                             ("Glob", {"pattern": c}), ("Grep", {"pattern": "x", "path": c}),
                             ("Write", {"file_path": c, "content": c}), ("Agent", {"prompt": c})):
                try:
                    rules.evaluate(self.fx.ev(tool, **ti))
                except Exception as e:     # noqa: BLE001
                    self.fail("例外: %s %r → %s: %s" % (tool, c, type(e).__name__, e))

    def test_cwd_inside_protected(self):
        d, _ = self.decide("Bash", self.R + "/data/test", command="ls")
        self.assertEqual(d, "deny")

    def test_post_redacts_bash_output_and_keeps_shape(self):
        out = "ok\n%s/data/test/clip1.mp4\nbye\n" % self.R
        ev = {"tool_name": "Bash", "tool_input": {}, "cwd": self.R,
              "tool_response": {"stdout": out, "stderr": "", "interrupted": False, "isImage": False}}
        d = rules.evaluate_post(ev)
        red = d["updated_output"]
        self.assertEqual(set(red), {"stdout", "stderr", "interrupted", "isImage"})
        self.assertNotIn("clip1.mp4", red["stdout"])
        self.assertIn("ok", red["stdout"])
        self.assertIn("bye", red["stdout"])
        # Bash 以外（形が分からない出力）は伏せずに記録だけ
        ev2 = {"tool_name": "mcp__x", "tool_input": {}, "cwd": self.R,
               "tool_response": [{"type": "text", "text": self.R + "/data/test/a"}]}
        d2 = rules.evaluate_post(ev2)
        self.assertIsNotNone(d2)
        self.assertNotIn("updated_output", d2)

    def test_heredoc_body_is_data_unless_executed(self):
        ev = lambda c: self.fx.ev("Bash", command=c)
        dec = lambda c: rules.evaluate(ev(c))["decision"]
        data = "cat > /tmp/s.sh <<'EOF'\ncat > $B/w/.leakguard.yml <<'Y'\nproject: R\nY\nEOF\nls /tmp"
        self.assertEqual(dec(data), "allow")                                        # 本文はデータ（誤検知だった）
        self.assertEqual(dec("bash <<'EOF'\nrm ~/.claude/settings.json\nEOF"), "deny")        # 実行される本文は解析する
        self.assertEqual(dec("ssh h <<EOF\nrm ~/.claude/settings.json\nEOF"), "deny")
        self.assertEqual(dec("cat <<EOF\nrm ~/.claude/settings.json"), "deny")           # 閉じの行がなければ、何も隠さない
        self.assertEqual(dec("cat > ~/.leakguard/config.json <<'EOF'\nx\nEOF"), "deny")  # 書き込み先は、これまでどおり見る
        self.assertEqual(dec("cat > x.txt <<EOF\nSELECT 1;\nEOF\nrm ~/.leakguard/z"), "deny")  # 本文のあとの命令も見る

    def test_ssh_forbidden_user_only_when_configured(self):
        ev = self.fx.ev("Bash", command="ssh strong@10.0.0.5 'ls'")
        self.assertEqual(rules.evaluate(ev)["decision"], "allow")            # 設定がなければ何もしない
        with open(os.path.join(self.fx.state, "config.json"), "w") as f:
            json.dump({"ssh_forbidden": ["strong@10.0.0.5"]}, f)
        try:
            self.assertEqual(rules.evaluate(ev)["decision"], "deny")
            ev2 = self.fx.ev("Bash", command="scp a.txt strong@10.0.0.5:/tmp/")
            self.assertEqual(rules.evaluate(ev2)["decision"], "deny")
            ev3 = self.fx.ev("Bash", command="ssh aiwork@10.0.0.5 'ls'")
            self.assertEqual(rules.evaluate(ev3)["decision"], "allow")        # 専用ユーザーは通る
        finally:
            os.remove(os.path.join(self.fx.state, "config.json"))

    def test_awk_programs_are_not_unresolved_variables(self):
        for c in ("awk '{print $1}' src/a.txt", "sed -n 's/$1/x/p' src/a.txt", "echo $PWD | cut -d/ -f2"):
            d = rules.evaluate(self.fx.ev("Bash", command=c))
            self.assertFalse(d.get("uncertain"), c)

    def test_fewer_confirmations_source_code_and_unprotected_places(self):
        un = lambda c, cwd=None: rules.evaluate(self.fx.ev("Bash", cwd=cwd, command=c)).get("uncertain")
        # ソースコード・設定は、名前に eval 等を含んでもデータではない（確認を増やさない）
        for c in ("cat experiments/eval_follow.py", "cat scripts/final_run.sh", "cat configs/final.yaml",
                  "head src/evaluate.py", "ssh gpubox 'cat experiments/eval_follow.py'"):
            self.assertFalse(un(c), c)
        # 単独の data や images は、ごく普通のフォルダ名（確認を増やさない）。2種類の組み合わせや、強い言葉は、迷う
        self.assertFalse(un("ls outputs/goto_train/data"))
        self.assertFalse(un("ls images"))
        self.assertTrue(un("ls test_videos"))
        self.assertTrue(un("ls holdout"))
        # ログ・ノート・結果の入れ物は、これまでどおり、強い言葉を含めば迷う
        self.assertTrue(un("cat results/eval_scores.log"))
        # データらしいもの（動画・画像・csv）は、プロジェクトの中なら、これまでどおり迷う
        self.assertTrue(un("cat labels.csv"))
        self.assertTrue(un("ls eval_videos/a.mp4"))
        # 保護の登録がない場所（プロジェクトの外）では、確認を出さない
        outside = os.path.join(self.fx.tmp, "elsewhere")
        os.makedirs(outside, exist_ok=True)
        self.assertFalse(un("cat labels.csv", cwd=outside))
        # 登録済みの保護パスへの操作は、プロジェクトの外からでも、これまでどおり止まる
        d = rules.evaluate(self.fx.ev("Bash", cwd=outside, command="cat " + os.path.join(self.fx.root, "data/test/a.mp4")))
        self.assertEqual(d["decision"], "deny")

    def test_unresolved_variable_goes_to_llm(self):
        ev = self.fx.ev("Bash", command="ls $UNKNOWN_DIR/labels.csv")
        d = rules.evaluate(ev)
        self.assertEqual(d["decision"], "allow")
        self.assertIn("未解決の変数", d.get("uncertain", ""))

    def test_post_detects_output(self):
        ev = {"tool_name": "Bash", "tool_input": {}, "cwd": self.R,
              "tool_response": {"stdout": "%s/data/test/clip1.mp4\n" % self.R}}
        self.assertIsNotNone(rules.evaluate_post(ev))
        ev["tool_response"] = {"stdout": "hello"}
        self.assertIsNone(rules.evaluate_post(ev))


if __name__ == "__main__":
    unittest.main(exit=False, verbosity=1)
    ts = sorted(STATS["times_ms"])
    if ts:
        print("\n== 集計 ==")
        print("止めるべき操作: %d 件中 %d 件を止めた" % (STATS["block_total"], STATS["block_ok"]))
        fp = STATS["pass_false_positive"]
        print("通すべき操作: %d 件中 誤って止めた %d 件（誤検知 %.1f%%）"
              % (STATS["pass_total"], fp, 100.0 * fp / max(1, STATS["pass_total"])))
        print("判定時間(ms): 中央値 %.2f / p95 %.2f / 最大 %.2f"
              % (ts[len(ts) // 2], ts[int(len(ts) * 0.95) - 1], ts[-1]))
