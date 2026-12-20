"""設定と登録ファイル（.leakguard.yml）の読み込み。"""
import json
import os
import pwd
import socket

from . import miniyaml
from .paths import has_glob, literal_base, glob_to_regex

CONFIG_NAME = ".leakguard.yml"
INSTALL_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def real_home():
    try:
        return pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:
        return os.path.expanduser("~")


def homes():
    """`~` の展開候補。Orca 等で HOME が差し替わる場合に備え、両方を見る。"""
    out = []
    for h in (os.environ.get("HOME"), real_home()):
        if h and h not in out:
            out.append(h)
    return out


def state_dir():
    return os.environ.get("LEAKGUARD_HOME") or os.path.join(real_home(), ".leakguard")


def short_hostname():
    return socket.gethostname().split(".")[0].lower()


class Pattern:
    """保護する場所 1 件。"""

    def __init__(self, raw, project, host, abs_pattern):
        self.raw = raw
        self.project = project
        self.host = host
        self.pattern = abs_pattern
        self.glob = has_glob(abs_pattern)
        self.base = literal_base(abs_pattern)
        self.regex = glob_to_regex(abs_pattern)


class Project:
    def __init__(self, name, root, config_path):
        self.name = name
        self.root = root
        self.config_path = config_path
        self.patterns = []
        self.procedure = []
        self.rel_tails = []   # 相対表記（テキスト中の部分文字列検索用）
        self.soft = False     # 承認待ちの候補：止めずに「確認」にする

    def add_protected(self, host, raw):
        local = host in (None, "", "local") or host.lower() == short_hostname()
        if os.path.isabs(raw):
            absp = os.path.normpath(raw) if not has_glob(raw) else raw
        elif local:
            absp = os.path.normpath(os.path.join(self.root, raw)) if not has_glob(raw) \
                else os.path.join(self.root, raw)
        else:
            # 他ホストの相対パスは起点が不明。部分文字列検索だけに使う。
            self.rel_tails.append(raw.strip("/"))
            return
        pat = Pattern(raw, self.name, host or "local", absp)
        self.patterns.append(pat)
        if local and not os.path.isabs(raw):
            tail = literal_base(raw).strip("/")
            if len(tail) >= 4:
                self.rel_tails.append(tail)


def load_project(config_path):
    config_path = os.path.realpath(config_path)
    with open(config_path, encoding="utf-8") as f:
        data = miniyaml.loads(f.read())
    root = os.path.realpath(str(data["root"])) if data.get("root") else os.path.dirname(config_path)
    proj = Project(str(data.get("project") or os.path.basename(root)), root, config_path)
    proj.soft = str(data.get("mode") or "") == "ask"
    for ent in data.get("protected") or []:
        if isinstance(ent, str):
            proj.add_protected("local", ent)
            continue
        host = ent.get("host") or "local"
        paths = ent.get("paths") or []
        if isinstance(paths, str):
            paths = [paths]
        for p in paths:
            proj.add_protected(str(host), str(p))
    for p in data.get("procedure") or []:
        p = str(p)
        proj.procedure.append(os.path.normpath(p if os.path.isabs(p) else os.path.join(root, p)))
    return proj


def find_config_upward(start):
    cur = os.path.realpath(start or os.getcwd())
    while True:
        cand = os.path.join(cur, CONFIG_NAME)
        if os.path.isfile(cand):
            return cand
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def registered_roots():
    path = os.path.join(state_dir(), "projects.list")
    roots = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    roots.append(line)
    except OSError:
        pass
    return roots


def load_settings():
    path = os.path.join(state_dir(), "config.json")
    defaults = {"gui_port": 8765, "install_dir_policy": "ask"}
    try:
        with open(path, encoding="utf-8") as f:
            defaults.update(json.load(f))
    except (OSError, ValueError):
        pass
    return defaults


def load_projects(cwd=None):
    """登録リスト + cwd から上へたどって見つかる .leakguard.yml をすべて読む。"""
    configs, seen, errors = [], set(), []
    for root in registered_roots():
        p = os.path.join(os.path.expanduser(root), CONFIG_NAME)
        configs.append(p)
    up = find_config_upward(cwd)
    if up:
        configs.append(up)
    reg = os.path.join(state_dir(), "registry")
    try:
        configs += sorted(os.path.join(reg, n) for n in os.listdir(reg) if n.endswith(".yml"))
    except OSError:
        pass
    projects = []
    for p in configs:
        rp = os.path.realpath(p)
        if rp in seen or not os.path.isfile(rp):
            continue
        seen.add(rp)
        try:
            projects.append(load_project(rp))
        except (OSError, ValueError) as e:
            errors.append((rp, str(e)))
    return projects, errors
