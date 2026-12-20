"""テスト用のダミープロジェクト。本物のデータは一切使わない。"""
import os
import shutil
import tempfile

YML = """project: Dummy
protected:
  - host: gpubox
    paths: ["/srv/leakvault/Dummy/**"]
  - host: local
    paths: ["data/test/**", "data/challenge/**"]
procedure:
  - configs/final.yaml
  - scripts/run_final.py
"""


class Fixture:
    def __init__(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="lg_test_"))
        self.root = os.path.join(self.tmp, "proj")
        self.state = os.path.join(self.tmp, "state")
        for d in ("data/test", "data/challenge", "data/train", "configs", "scripts", "src", "elsewhere"):
            os.makedirs(os.path.join(self.root, d))
        for f in ("data/test/clip1.mp4", "data/test/labels.csv", "data/challenge/c1.mp4",
                  "data/train/a.txt", "configs/final.yaml", "scripts/run_final.py", "src/main.py"):
            open(os.path.join(self.root, f), "w").close()
        os.symlink(os.path.join(self.root, "data/test"), os.path.join(self.root, "innocent_link"))
        os.makedirs(os.path.join(self.root, "final"))   # 未登録の怪しい名前
        with open(os.path.join(self.root, ".leakguard.yml"), "w") as f:
            f.write(YML)
        os.makedirs(self.state)
        with open(os.path.join(self.state, "projects.list"), "w") as f:
            f.write(self.root + "\n")
        self._old = {k: os.environ.get(k) for k in ("LEAKGUARD_HOME",)}
        os.environ["LEAKGUARD_HOME"] = self.state
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, "config.json"), "w") as f:      # テスト中は Mac の通知を出さない
            f.write('{"notify": false}')

    def close(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def ev(self, tool, cwd=None, **ti):
        return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": ti,
                "cwd": cwd or self.root, "session_id": "t"}
