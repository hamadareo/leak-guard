"""金庫（leakvault / leakvault-admin）のテスト。ダミーのフォルダと、ローカルの仮の git リモートだけを使う。
root 権限が要る部分（グループ・chown・setuid）は、テストモード（LEAKVAULT_TEST_MODE=1）で省いて、
判定の論理（3つの断り・1回だけ・引数の検査・移動と元に戻す）を確かめる。"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LV = os.path.join(ROOT, "vault", "leakvault")
ADMIN = os.path.join(ROOT, "vault", "leakvault-admin")
LG = os.path.join(ROOT, "bin", "leakguard")
PY = sys.executable
YML = """project: Dummy
procedure:
  - configs/final.yaml
  - scripts/run_final.py
"""


def git(*a, cwd):
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    return subprocess.run(["git"] + list(a), cwd=cwd, env=env, capture_output=True, text=True, check=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="lv_test_"))
        self.prefix = os.path.join(self.tmp, "root")
        self.repo = os.path.join(self.tmp, "work")
        self.remote = os.path.join(self.tmp, "remote.git")
        self.out = os.path.join(self.tmp, "out.txt")
        for d in ("configs", "scripts"):
            os.makedirs(os.path.join(self.repo, d))
        open(os.path.join(self.repo, "configs/final.yaml"), "w").write("a: 1\n")
        open(os.path.join(self.repo, "scripts/run_final.py"), "w").write(
            "import sys\nopen(sys.argv[1], 'a').write('ran\\n')\n")
        open(os.path.join(self.repo, ".leakguard.yml"), "w").write(YML)
        git("init", "-q", "-b", "main", cwd=self.repo)
        git("init", "-q", "--bare", "-b", "main", self.remote, cwd=self.tmp)
        self.env = dict(os.environ, LEAKVAULT_TEST_MODE="1", LEAKVAULT_PREFIX=self.prefix)
        self.admin("add-project", "Dummy", "--repo", self.repo, "--remote-url", self.remote, "--apply")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def admin(self, *a):
        return subprocess.run([PY, ADMIN] + list(a), capture_output=True, text=True, env=self.env)

    def lv(self, *a, cwd=None):
        return subprocess.run([PY, LV] + list(a), capture_output=True, text=True, env=self.env,
                              cwd=cwd or self.repo)

    def lock(self):
        return subprocess.run([PY, LG, "lock", self.repo], capture_output=True, text=True)

    def push(self):
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "x", cwd=self.repo)
        git("push", "-q", self.remote, "main", cwd=self.repo)

    def run_final(self, dry=False):
        a = ["run", "Dummy"] + (["--dry-run"] if dry else []) + ["--", PY, "scripts/run_final.py", self.out]
        return self.lv(*a)


class VaultTests(Base):
    def test_refuses_when_lock_missing(self):
        r = self.run_final()
        self.assertEqual(r.returncode, 3)
        self.assertIn("LOCK.sha256", r.stderr)
        self.assertFalse(os.path.exists(self.out))

    def test_refuses_when_lock_mismatch(self):
        self.lock()
        self.push()
        with open(os.path.join(self.repo, "configs/final.yaml"), "a") as f:
            f.write("tampered: 1\n")                      # 固定したあとに変更
        r = self.run_final()
        self.assertEqual(r.returncode, 3)
        self.assertIn("sha256", r.stderr)
        self.assertFalse(os.path.exists(self.out))

    def test_refuses_when_not_pushed(self):
        self.lock()                                       # LOCK を作っただけ（push していない）
        r = self.run_final()
        self.assertEqual(r.returncode, 3)
        self.assertTrue("push" in r.stderr or "リモート" in r.stderr, r.stderr)
        self.assertFalse(os.path.exists(self.out))

    def test_refuses_when_pushed_content_differs(self):
        self.lock()
        self.push()
        # ローカルだけで LOCK を作り直す（リモートには無い内容）
        with open(os.path.join(self.repo, "scripts/run_final.py"), "a") as f:
            f.write("# local only\n")
        self.lock()
        r = self.run_final()
        self.assertEqual(r.returncode, 3)
        self.assertFalse(os.path.exists(self.out))

    def test_refuses_when_remote_unreachable(self):
        self.lock()
        self.push()
        shutil.rmtree(self.remote)                        # 確認できないときは実行しない
        r = self.run_final()
        self.assertEqual(r.returncode, 3)
        self.assertIn("確認できない", r.stderr)

    def test_success_once_then_refuses_second_and_reset_allows_again(self):
        self.lock()
        self.push()
        d = self.run_final(dry=True)
        self.assertEqual(d.returncode, 0, d.stderr)       # 予行は実行も記録もしない
        self.assertFalse(os.path.exists(self.out))
        r = self.run_final()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(open(self.out).read(), "ran\n")
        r2 = self.run_final()
        self.assertEqual(r2.returncode, 3)
        self.assertIn("実行済み", r2.stderr)
        self.assertEqual(open(self.out).read(), "ran\n")  # 2回目は動いていない
        # reset: 記録は消さずに退避される
        rr = self.lv("reset", "Dummy")
        self.assertEqual(rr.returncode, 0, rr.stderr)
        state = os.path.join(self.prefix, "var/lib/leakvault/Dummy")
        self.assertTrue(any(n.startswith("used.json.") for n in os.listdir(state)))
        r3 = self.run_final()
        self.assertEqual(r3.returncode, 0, r3.stderr)

    def test_command_must_include_procedure_file(self):
        self.lock()
        self.push()
        r = self.lv("run", "Dummy", "--", PY, "-c", "open(%r,'w').write('x')" % self.out)
        self.assertEqual(r.returncode, 3)
        self.assertIn("手順のファイル", r.stderr)
        self.assertFalse(os.path.exists(self.out))

    def test_no_shell_injection_and_bad_names(self):
        self.lock()
        self.push()
        marker = os.path.join(self.repo, "pwned_marker")
        weird = "ok.txt; touch pwned_marker"             # シェルを通るなら touch が動く
        r = self.lv("run", "Dummy", "--", PY, "scripts/run_final.py", weird)
        self.assertEqual(r.returncode, 0, r.stderr)       # 引数は1つの文字列として渡る
        self.assertFalse(os.path.exists(marker))          # シェルを通っていない
        self.assertTrue(os.path.exists(os.path.join(self.repo, weird)))   # 名前そのままのファイルができた
        self.assertEqual(self.lv("run", "../etc", "--", "x").returncode, 3)
        self.assertEqual(self.lv("status", "no_such_project").returncode, 3)

    def test_lock_with_symlink_escape_is_refused(self):
        outside = os.path.join(self.tmp, "outside.txt")
        open(outside, "w").write("z")
        os.remove(os.path.join(self.repo, "configs/final.yaml"))
        os.symlink(outside, os.path.join(self.repo, "configs/final.yaml"))
        r = self.lock()
        self.assertNotEqual(r.returncode, 0)


class IngestTests(Base):
    def make_src(self):
        src = os.path.join(self.tmp, "data_src", "videos")
        os.makedirs(os.path.join(src, "sub"))
        for f in ("a.mp4", "sub/b.csv"):
            open(os.path.join(src, f), "w").write(f)
        os.chmod(os.path.join(src, "sub/b.csv"), 0o600)
        return src

    def vault_dir(self):
        return os.path.join(self.prefix, "srv/leakvault/Dummy")

    def test_dry_run_changes_nothing(self):
        src = self.make_src()
        r = self.admin("ingest", "Dummy", src, "videos")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isdir(src))
        self.assertFalse(os.path.exists(os.path.join(self.vault_dir(), "videos")))

    def test_apply_moves_without_copy_and_undo_restores_exactly(self):
        # 別ディスクだと断るので、金庫を移動元と同じディスクに置いたテストになる
        src = self.make_src()
        before = {rel: os.stat(os.path.join(src, rel)).st_mode & 0o7777 for rel in ("a.mp4", "sub/b.csv")}
        ino = os.stat(os.path.join(src, "a.mp4")).st_ino
        r = self.admin("ingest", "Dummy", src, "videos", "--apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        dst = os.path.join(self.vault_dir(), "videos")
        self.assertFalse(os.path.exists(src))
        self.assertEqual(os.stat(os.path.join(dst, "a.mp4")).st_ino, ino)       # コピーではなく付け替え
        self.assertEqual(open(os.path.join(dst, "a.mp4")).read(), "a.mp4")      # 中身は無傷
        self.assertEqual(os.stat(os.path.join(dst, "a.mp4")).st_mode & 0o7777, 0o640)
        u = self.admin("undo-ingest", "Dummy", "videos", "--apply")
        self.assertEqual(u.returncode, 0, u.stdout + u.stderr)
        self.assertTrue(os.path.isdir(src))
        for rel, mode in before.items():
            self.assertEqual(os.stat(os.path.join(src, rel)).st_mode & 0o7777, mode, rel)
        self.assertEqual(open(os.path.join(src, "sub/b.csv")).read(), "sub/b.csv")

    def test_refuses_dangerous_sources_and_overwrite(self):
        for bad in ("/", "/usr", os.path.expanduser("~")[:0] or "/etc"):
            self.assertEqual(self.admin("ingest", "Dummy", bad, "x", "--apply").returncode, 3, bad)
        src = self.make_src()
        link = os.path.join(self.tmp, "link_to_src")
        os.symlink(src, link)
        self.assertEqual(self.admin("ingest", "Dummy", link, "x", "--apply").returncode, 3)
        os.makedirs(os.path.join(self.vault_dir(), "exists"))
        self.assertEqual(self.admin("ingest", "Dummy", src, "exists", "--apply").returncode, 3)
        self.assertTrue(os.path.isdir(src))               # 断ったときは何も動いていない

    def test_install_dry_run_is_harmless_and_never_adds_user_to_group(self):
        r = self.admin("install", "--user", "someone")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("予行", r.stdout)
        self.assertIn("/usr/local/lib/leakvault/leakguard/miniyaml.py", r.stdout)     # root 専用の場所に部品を置く
        self.assertNotIn("usermod", r.stdout)
        self.assertNotIn("gpasswd", r.stdout)
        self.assertEqual(self.admin("install", "--user", "root").returncode, 3)

    def test_vault_root_is_configurable_and_remembered(self):
        os.makedirs(os.path.join(self.prefix, "data"))
        r = self.admin("install", "--user", "someone", "--vault-root", "/data/leakvault", "--apply")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isdir(os.path.join(self.prefix, "data/leakvault")))
        with open(os.path.join(self.prefix, "etc/leakvault/admin.json")) as f:
            self.assertEqual(json.load(f)["vault_root"], "/data/leakvault")
        self.admin("add-project", "Other", "--repo", self.repo, "--remote-url", self.remote, "--apply")
        self.assertTrue(os.path.isdir(os.path.join(self.prefix, "data/leakvault/Other")))   # 以後は新しい置き場所を使う
        for bad in ("/srv", "/", "relative/x", "/data/../etc", "/onlyone"):
            self.assertEqual(self.admin("install", "--user", "someone", "--vault-root", bad).returncode, 3, bad)
        self.assertEqual(self.admin("install", "--user", "someone", "--vault-root", "/nonexistent/dir/v").returncode, 3)

    def test_create_agent_user_refuses_strong_groups_and_private_keys(self):
        cau = os.path.join(os.path.dirname(ADMIN), "create-agent-user")
        run = lambda *a: subprocess.run([PY, cau] + list(a), capture_output=True, text=True)
        self.assertEqual(run("--name", "aiwork", "--extra-groups", "video,docker").returncode, 3)
        self.assertEqual(run("--name", "aiwork", "--extra-groups", "sudo").returncode, 3)
        self.assertEqual(run("--name", "root").returncode, 3)
        priv = os.path.join(self.tmp, "k")
        open(priv, "w").write("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n")
        self.assertEqual(run("--name", "aiwork", "--pubkey-file", priv).returncode, 3)
        pub = os.path.join(self.tmp, "k.pub")
        open(pub, "w").write("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIabc test@x\n")
        r = run("--name", "aiwork9", "--extra-groups", "video,render", "--pubkey-file", pub)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("予行: useradd", r.stdout)
        self.assertFalse(any("docker" in l for l in r.stdout.splitlines() if l.startswith("予行:")))
        self.assertEqual(run("--name", "aiwork9", "--pubkey-file", pub, "--apply").returncode, 3)   # root でないので断る


if __name__ == "__main__":
    unittest.main(verbosity=1)
