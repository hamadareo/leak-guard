"""規則による判定（フェーズ1）。LLM は使わない。

判定は deny > ask > allow。何も言うことがなければ allow（フック側は何も出力しない）。
"""
import json
import os
import re

from . import config as cfg
from . import shellparse
from .paths import has_glob, hits_pattern, literal_base, normalize, real, under

LEVEL = {"allow": 0, "ask": 1, "deny": 2}

DEFAULT_RECURSIVE = {"find", "rg", "ag", "ack", "fd", "fdfind", "tree", "du", "ncdu", "locate",
                     "rsync", "tar", "zip", "7z", "7za", "ditto", "rclone", "mdfind"}
GREP_LIKE = {"grep", "egrep", "fgrep", "rg", "ag", "ack"}
FLAG_RECURSIVE = {"ls", "cp", "scp", "chmod", "chown", "chgrp", "setfacl", "mv", "cat"}
WRITERS = {"rm", "mv", "cp", "ln", "tee", "touch", "mkdir", "rmdir", "chmod", "chown", "chgrp",
           "chflags", "truncate", "dd", "install", "rsync", "ed", "patch", "unlink", "shred",
           "launchctl", "pkill", "kill", "killall"}
IN_PLACE_EDITORS = {"sed", "perl", "awk", "gawk", "ruby"}
PRIV_CMDS = {"sudo", "chmod", "chown", "chgrp", "setfacl", "usermod", "gpasswd", "newgrp", "sg"}
PRIV_ALWAYS_WITH_GROUP = {"usermod", "gpasswd", "newgrp", "sg", "setfacl", "adduser", "addgroup",
                          "groupadd", "visudo"}
SUSPICIOUS_EXEMPT_CMDS = {"git", "echo", "printf", "pip", "pip3", "npm", "brew", "which", "type"}
SUSPICIOUS_RX = re.compile(
    r"^(eval|evaluation|holdout|hold_out|hold-out|final|finals|challenge|private_test|private-test)$"
    r"|holdout|private_test|private-test|challenge", re.I)
DEST_LAST = {"cp", "rsync", "scp", "install", "ln"}
WRITE_REDIRS = {">", ">>", "&>", "&>>", ">|", "<>"}
RECURSIVE_FLAG_RX = re.compile(r"^-[A-Za-z]*[rRa][A-Za-z]*$")
EXCLUDE_PREFIXES = ("--exclude", "--ignore", "--glob", "--prune", "--filter")
EXCLUDE_TOKENS = {"-prune", "-not", "!", "-g", "-I"}


class Finding:
    def __init__(self, level, rule, reason, project=None, touched=None):
        self.level, self.rule, self.reason = level, rule, reason
        self.project, self.touched = project, touched

    def as_dict(self):
        return {"decision": self.level, "rule": self.rule, "reason": self.reason,
                "project": self.project, "touched": self.touched}


class Context:
    def __init__(self, cwd=None, env=None):
        self.cwd = cwd or os.getcwd()
        self.env = dict(os.environ if env is None else env)
        self.homes = cfg.homes()
        self.projects, self.errors = cfg.load_projects(self.cwd)
        self.settings = cfg.load_settings()
        self.patterns = [p for pr in self.projects for p in pr.patterns]
        self.self_deny = self._self_deny_paths()
        self.self_install = os.path.realpath(cfg.INSTALL_DIR)
        self.procedure = {p for pr in self.projects for p in pr.procedure}

    def _self_deny_paths(self):
        out = []
        for h in self.homes:
            out += [os.path.join(h, ".claude", "settings.json"),
                    os.path.join(h, ".claude", "settings.local.json"),
                    os.path.join(h, ".leakguard")]
        out.append(cfg.state_dir())
        out.append(os.path.join(self.cwd, ".claude", "settings.json"))
        out.append(os.path.join(self.cwd, ".claude", "settings.local.json"))
        out += [pr.config_path for pr in self.projects]
        out.append("/etc/sudoers")
        out.append("/etc/sudoers.d")
        return [os.path.normpath(p) for p in out]


# ---------------------------------------------------------------- 共通の小道具

def _reg_hint(path):
    return ("登録する場合は .leakguard.yml に次を追記してください（ご自身で編集）:\n"
            "protected:\n  - host: local\n    paths: [\"%s/**\"]" % path.rstrip("/"))


def _msg_protected(pat, how):
    return ("プロジェクト「%s」の保護対象（%s）に触れる操作です（%s）。"
            "テストデータは、手順を固定した本番の1回の処理より前に、開く・一覧する・数える・"
            "見ることはできません。必要ならご自身で実行するか、本番の手順に組み込んでください。"
            % (pat.project, pat.raw, how))


def _text_hit(ctx, text):
    """文字列の中に保護パスが書かれていないか（部分文字列検索）。"""
    for pr in ctx.projects:
        for pat in pr.patterns:
            base = pat.base
            forms = {base}
            for h in ctx.homes:
                if base.startswith(h + "/"):
                    forms.add("~" + base[len(h):])
            for f in forms:
                if len(f) >= 4 and re.search(r"(?<![\w.\-])" + re.escape(f) + r"(?![\w.\-])", text):
                    return pr, pat
        for tail in pr.rel_tails:
            if re.search(r"(?<![\w.\-])" + re.escape(tail) + r"(?![\w.\-])", text):
                pat = pr.patterns[0] if pr.patterns else None
                return pr, pat or _FakePat(pr.name, tail)
    return None


class _FakePat:
    def __init__(self, project, raw):
        self.project, self.raw = project, raw


def _arg_candidates(tok):
    parts = [tok]
    if "=" in tok and not tok.startswith("/"):
        parts.append(tok.split("=", 1)[1])
    m = re.match(r"^[\w.\-@]+:(.+)$", tok)
    if m and not tok.startswith(("/", "~", "http:", "https:", "ftp:", "file:")):
        parts.append(m.group(1))
    return [p for p in parts if p and not p.startswith("-")]


def _resolve(part, cwd, remote, homes):
    """部分文字列 → 絶対パス候補（字句正規化と実体の両方）。"""
    forms = []
    if part == "~" or part.startswith("~/"):
        forms = [h + part[1:] for h in homes]
    else:
        forms = [part]
    out = []
    for f in forms:
        if os.path.isabs(f):
            p = os.path.normpath(f) if not has_glob(f) else f
        elif not cwd:
            continue
        else:
            p = normalize(f, cwd)
        out.append(p)
        if not has_glob(p):
            rp = real(p)
            if rp != p:
                out.append(rp)
    return out


def _path_hit(ctx, tok, cwd, remote, recursive, exclude_names=()):
    """トークン 1 つが保護パターンに触れるか。(project_name, pat, how) か None。"""
    for part in _arg_candidates(tok):
        if remote and not cwd and not os.path.isabs(part) and not part.startswith("~"):
            rel = part.strip("/")
            if rel.count("/") >= 1 and len(rel) >= 6:
                for pat in ctx.patterns:
                    if pat.base.endswith("/" + rel) or ("/" + rel + "/") in (pat.base + "/"):
                        return pat, "リモートの相対パス"
            continue
        for cand in _resolve(part, cwd, remote, ctx.homes):
            for pat in ctx.patterns:
                if hits_pattern(cand, pat, False):
                    return pat, "パスが一致"
                if recursive and hits_pattern(cand, pat, True):
                    base_name = os.path.basename(pat.base)
                    if base_name and base_name in exclude_names:
                        continue
                    return pat, "親フォルダを再帰的に探索し、保護対象を含んでしまいます"
    return None


def _is_recursive(c):
    n = c.name
    if n in DEFAULT_RECURSIVE:
        return True
    if n in GREP_LIKE or n in FLAG_RECURSIVE:
        for a in c.args:
            if a.startswith("--"):
                if a in ("--recursive", "--dereference-recursive", "--archive"):
                    return True
            elif RECURSIVE_FLAG_RX.match(a) and not (n == "cat"):
                return True
    return False


def _exclude_names(c):
    has_ex = any(a.startswith(EXCLUDE_PREFIXES) or a in EXCLUDE_TOKENS for a in c.args)
    if not has_ex:
        return set()
    names = set()
    for a in c.args:
        for piece in re.split(r"[\s/!*=]+", a):
            if piece:
                names.add(piece)
    return names


def _self_write_hit(ctx, path_forms):
    for p in path_forms:
        for sp in ctx.self_deny:
            if under(p, sp):
                return "deny", sp
        if os.path.basename(p) == cfg.CONFIG_NAME:
            return "deny", p
        if under(p, ctx.self_install):
            pol = ctx.settings.get("install_dir_policy", "ask")
            if pol != "allow":
                return pol, ctx.self_install
    return None


def _write_targets(c):
    """このコマンドが書き込み対象にし得る引数（リダイレクト含む）。"""
    targets = [t for op, t in c.redirs if op in WRITE_REDIRS]
    n = c.name
    writer = n in WRITERS
    if n in IN_PLACE_EDITORS:
        writer = any(a in ("-i", "--in-place") or a.startswith("-i") or re.match(r"^-[a-z]*i", a)
                     for a in c.args if a.startswith("-"))
    if writer:
        plain = [a for a in c.args if not a.startswith("-")]
        if n in DEST_LAST:
            # コピー元は読むだけ。書き込み先は -t の指定か、最後の引数だけ。
            tdir = [c.args[i + 1] for i, a in enumerate(c.args[:-1]) if a in ("-t", "--target-directory")]
            targets += tdir or plain[-1:]
        else:
            targets += plain
    return targets


def _suspicious(ctx, tok, c, cwd, remote):
    if c.name in SUSPICIOUS_EXEMPT_CMDS or tok.startswith("-") or has_glob(tok):
        return None
    for part in _arg_candidates(tok):
        if remote:
            cands = [part] if os.path.isabs(part) else []
        else:
            cands = [p for p in _resolve(part, cwd, False, ctx.homes)[:1]]
            cands = [p for p in cands if os.path.exists(p)]
        for p in cands:
            if p in ctx.procedure:
                continue
            for comp in p.split("/"):
                if comp and SUSPICIOUS_RX.search(comp):
                    return p
    return None


# ---------------------------------------------------------------- ツール別

OBFUSCATION = [
    (re.compile(r"base64\s+(-d|--decode|-D)\b[^\n]*\|\s*(sh|bash|zsh|python3?|perl|ruby|node|eval|source)\b"),
     "base64 で隠したコマンドを実行しようとしています"),
    (re.compile(r"\b(xxd\s+-r|printf\s+['\"]\\x)[^\n]*\|\s*(sh|bash|zsh|python3?)\b"),
     "16進数で隠したコマンドを実行しようとしています"),
    (re.compile(r"\b(python3?|node|perl|ruby|php)\s+(-[A-Za-z]*[ce]|-[A-Za-z]*e)\s[^\n]*"
                r"(\bexec\s*\(|\beval\s*\(|__import__|\bos\.system|\bsubprocess\b|\bcompile\s*\(|"
                r"b64decode|fromhex|\bchr\s*\(|child_process|\bsystem\s*\()"),
     "スクリプトの中でコマンドや文字列を動的に組み立てています"),
    (re.compile(r"\beval\s+[\"']?[^\n]*(\$\(|`|\$\{?\w)"),
     "eval で、変数やコマンド置換から組み立てたコマンドを実行しようとしています"),
]


def _obfuscation(ctx, command):
    if not ctx.patterns:
        return None            # 保護対象がなければ検査しない（誤検知を避ける）
    for rx, why in OBFUSCATION:
        if rx.search(command):
            return why
    return None


def _eval_bash(ctx, command, cwd):
    f = []
    why = _obfuscation(ctx, command)
    if why:
        f.append(Finding("ask", "obfuscated",
                         "%s。保護対象を見つけにくくする書き方なので、実行前に確認します。"
                         "中身が分かる形（普通のコマンド）で書き直すか、内容を確認して判断してください。" % why,
                         None, None))
    hit = _text_hit(ctx, command)
    if hit:
        pr, pat = hit
        f.append(Finding("deny", "text-protected",
                         _msg_protected(pat, "コマンド文字列に保護パスが書かれています"),
                         pr.name, getattr(pat, "raw", None)))
    cmds = shellparse.parse(command, cwd, ctx.env, ctx.homes)
    for c in cmds:
        f.extend(_eval_cmd(ctx, c))
    return f


def _eval_cmd(ctx, c):
    f = []
    remote = c.remote
    cwd = c.cwd
    # 保護フォルダの中で実行している
    if cwd:
        for pat in ctx.patterns:
            if under(cwd, pat.base) or (not remote and under(real(cwd), pat.base)):
                f.append(Finding("deny", "cwd-protected",
                                 _msg_protected(pat, "保護対象のフォルダの中で実行しようとしています"),
                                 pat.project, pat.raw))
                break

    # AI が、強い権限のユーザー（金庫を破れる）で ssh してはいけない（設定 ssh_forbidden に "user@host" を入れたときだけ働く）
    forbid = [x for x in (ctx.settings.get("ssh_forbidden") or []) if isinstance(x, str) and "@" in x]
    if forbid and c.name in ("ssh", "scp", "rsync", "sftp"):
        for tok in c.argv:
            for x in forbid:
                if tok == x or tok.startswith(x + ":") or tok.endswith("=" + x):
                    f.append(Finding("deny", "ssh-forbidden-user",
                                     "このユーザー（%s）での接続は、AI には許していません（金庫を破れる権限があるため）。"
                                     "AI 用の専用ユーザーで接続してください。" % x.split("@")[0], None, None))
                    break
    # leakvault reset / run
    flat = [os.path.basename(a) if i == 0 else a for i, a in enumerate(c.args)]
    if c.name == "leakvault":
        if "reset" in flat[:2]:
            f.append(Finding("deny", "leakvault-reset",
                             "leakvault reset は、ユーザーご自身が sudo のパスワード付きで実行する操作です。"
                             "エージェントには実行させません。", None, None))
        elif "run" in flat[:2]:
            f.append(Finding("ask", "leakvault-run",
                             "leakvault run は本番の1回の処理です（2回目は断られます）。"
                             "実行してよいか確認してください。", None, None))

    # 金庫のグループ操作・権限昇格
    if c.name in PRIV_ALWAYS_WITH_GROUP and any("leakvault" in a for a in c.args):
        f.append(Finding("deny", "vault-privilege",
                         "金庫（leakvault グループ）の権限を変える操作です。ユーザーご自身で実行してください。",
                         None, None))

    # ツール本体・見張りの無効化
    if c.name in ("launchctl", "pkill", "killall", "kill") and any("leakguard" in a for a in c.args):
        f.append(Finding("deny", "self-disable",
                         "見張り番（leakguard）を止める操作です。ユーザーご自身で実行してください。",
                         None, None))

    args = list(c.args)
    if c.name in ("ssh",):
        args = []     # ssh の中身は parse が別の Cmd として解析済み
    rec = _is_recursive(c)
    excl = _exclude_names(c)
    check = [a for a in args]
    nonflag = [a for a in args if not a.startswith("-")]
    if rec and (len(nonflag) <= (1 if c.name in GREP_LIKE else 0)):
        check.append(".")
    check += [t for op, t in c.redirs]
    seen_hit = False
    for tok in check:
        h = _path_hit(ctx, tok, cwd, remote, rec or has_glob(tok), excl)
        if h:
            pat, how = h
            f.append(Finding("deny", "path-protected", _msg_protected(pat, how),
                             pat.project, pat.raw))
            seen_hit = True
            break
    # ツール自身・設定の書き換え
    for tok in _write_targets(c):
        for part in _arg_candidates(tok):
            forms = _resolve(part, cwd, remote, ctx.homes)
            h = _self_write_hit(ctx, forms)
            if h:
                lvl, sp = h
                f.append(Finding(lvl, "self-protect",
                                 "見張り番の設定・本体（%s）を書き換える操作です。"
                                 "ユーザーご自身で行ってください。" % sp, None, None))
                break
    # 未登録の怪しい名前
    if not seen_hit:
        for tok in check:
            p = _suspicious(ctx, tok, c, cwd, remote)
            if p:
                f.append(Finding("ask", "suspicious-name",
                                 "「%s」は評価用データの名前に見えますが、登録されていません。"
                                 "テストデータなら開かないでください。\n%s" % (p, _reg_hint(p)),
                                 None, p))
                break
    return f


def _eval_file_tool(ctx, tool, ti, cwd):
    f = []
    write = tool in ("Edit", "Write", "NotebookEdit", "MultiEdit")
    path = ti.get("file_path") or ti.get("notebook_path") or ""
    if tool == "Grep":
        path = ti.get("path") or cwd
    elif tool == "Glob":
        base = ti.get("path") or cwd
        pat = ti.get("pattern") or ""
        path = pat if os.path.isabs(pat) else os.path.join(base, pat)
    if not path:
        return f
    recursive = tool in ("Grep", "Glob")
    h = _path_hit(ctx, path, cwd, False, recursive)
    if h is None and tool == "Grep" and ti.get("glob"):
        h = _path_hit(ctx, os.path.join(path, ti["glob"]), cwd, False, True)
    if h:
        pat, how = h
        f.append(Finding("deny", "path-protected", _msg_protected(pat, how), pat.project, pat.raw))
        return f
    forms = _resolve(path, cwd, False, ctx.homes)
    if write:
        sh = _self_write_hit(ctx, forms)
        if sh:
            lvl, sp = sh
            f.append(Finding(lvl, "self-protect",
                             "見張り番の設定・本体（%s）を書き換える操作です。"
                             "ユーザーご自身で行ってください。" % sp, None, None))
    else:
        class _C:
            name = tool
        p = _suspicious(ctx, path, _C, cwd, False)
        if p:
            f.append(Finding("ask", "suspicious-name",
                             "「%s」は評価用データの名前に見えますが、登録されていません。"
                             "テストデータなら開かないでください。\n%s" % (p, _reg_hint(p)), None, p))
    return f


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _strings(v)


def _eval_text_tool(ctx, tool, ti, cwd):
    f = []
    for s in _strings(ti):
        hit = _text_hit(ctx, s)
        if not hit and os.path.isabs(s) and len(s) < 1024:
            h = _path_hit(ctx, s, cwd, False, False)
            if h:
                hit = (None, h[0])
        if hit:
            pr, pat = hit
            what = "サブエージェントへの指示文" if tool in ("Agent", "Task") else "ツールの入力"
            f.append(Finding("deny", "text-protected",
                             _msg_protected(pat, what + "に保護パスが含まれています"),
                             pat.project, getattr(pat, "raw", None)))
            break
    return f


DATA_CMDS = {"ls", "du", "find", "wc", "ffprobe", "ffmpeg", "identify", "exiftool", "head", "tail",
             "cat", "less", "more", "file", "stat", "python", "python3", "cp", "ln", "rsync", "scp",
             "tar", "zip", "mdls", "md5", "md5sum", "shasum", "sha256sum", "tree", "open", "xxd",
             "hexdump", "strings", "jq", "awk", "sed", "cut", "sort", "nl", "mediainfo", "convert",
             "magick", "sips", "mv", "rclone", "xargs", "grep", "rg", "ag", "ln"}
# パスらしい文字列（空白や引用符、波括弧のプログラムを含まない）の中の、未解決のシェル変数
PATHLIKE_VAR_RX = re.compile(r"^[\w./~:+\-${}]*\$\{?[A-Za-z_]\w*\}?[\w./~:+\-${}]*$")
INTERPRETERS = {"python", "python3", "node", "perl", "ruby", "php", "bash", "sh", "zsh"}
PATHISH_IN_CODE = re.compile(r"[\w.~\-]*(?:/[\w.~\-]+)+/?|[\w\-]+\.(?:csv|mp4|mov|avi|png|jpg|jpeg|npy|json|parquet)\b")
DATAISH_WORDS = {"data", "dataset", "datasets", "video", "videos", "image", "images", "img", "photo",
                 "photos", "clip", "clips", "label", "labels", "annotation", "annotations", "gt",
                 "test", "eval", "evaluation", "final", "finals",
                 "holdout", "challenge", "private", "hidden", "bench", "benchmark"}
DATAISH_EXT = {".mp4", ".mov", ".avi", ".mkv", ".jpg", ".jpeg", ".png", ".csv", ".npy", ".npz",
               ".h5", ".parquet", ".pkl", ".jsonl", ".wav"}
AGENT_RX = re.compile(r"テスト|評価|決勝|ラベル|正解|答え|検証データ|ホールドアウト|チャレンジ|本番データ|test|eval|holdout|challenge|final|private",
                      re.I)


# ソースコード・設定・文書は「データ」ではない。ただし評価・本番を示す強い言葉が付くものは別扱い。
CODE_EXT = {".py", ".md", ".yaml", ".yml", ".toml", ".sh", ".js", ".ts", ".rs", ".c", ".cc", ".cpp", ".h",
            ".log", ".ini", ".cfg", ".tex", ".rst", ".ipynb", ".done", ".sql", ".html", ".css"}
SOURCE_EXT = {".py", ".sh", ".bash", ".zsh", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".rs", ".go", ".c", ".cc",
              ".cpp", ".h", ".hpp", ".java", ".rb", ".css", ".sql", ".toml", ".yaml", ".yml", ".ini", ".cfg"}
STRONG_WORDS = {"eval", "evaluation", "final", "finals", "holdout", "challenge", "private", "hidden"}


def _dataish(path, base=None):
    """データらしいパスか。作業フォルダの内側なら、その相対部分だけで判断する
    （作業フォルダより上の、無関係なフォルダ名に引っ張られないため）。"""
    if base and (path == base or path.startswith(base.rstrip("/") + "/")):
        path = os.path.relpath(path, base)
    low = path.lower()
    ext = os.path.splitext(low)[1]
    if ext in DATAISH_EXT:
        return True
    if ext in SOURCE_EXT:          # ソースコードや設定は、名前に eval などを含んでもデータではない
        return False
    # 強い言葉（eval, final, holdout ...）は、単独でデータらしい。
    # 一般的な言葉（data, images, labels, test ...）は、2種類以上が組み合わさったときだけ（data/test、test_videos など）。
    # 単独の data や images は、ごく普通のフォルダ名なので、確認の対象にしない。
    found = set()
    for comp in low.split("/"):
        for w in re.split(r"[^a-z0-9]+", comp):
            if w in STRONG_WORDS:
                return True
            if ext not in CODE_EXT and w in DATAISH_WORDS:
                found.add(w)
    return len(found) >= 2


def _in_protected_project(ctx, cwd):
    """作業フォルダが、登録された（承認待ちの候補を含む）プロジェクトの中にあるか。"""
    c = os.path.normpath(cwd or "")
    for pr in ctx.projects:
        r = os.path.normpath(getattr(pr, "root", "") or "")
        if r and (c == r or c.startswith(r.rstrip("/") + "/")):
            return True
    return False


def _uncertain(ctx, tool, ti, cwd):
    """規則では決められない（LLM に聞くべき）理由。なければ None。"""
    if tool in ("Bash", "PowerShell"):
        if not _in_protected_project(ctx, cwd):
            return None            # 保護の登録がない場所では、確認しても守るものがない（確認を増やさない）
        cmds = shellparse.parse(ti.get("command") or "", cwd, ctx.env, ctx.homes)
        for c in cmds:
            names = {c.name} | {os.path.basename(a) for a in c.argv[:3]}
            if c.name == "ssh":
                continue
            if not (names & DATA_CMDS):
                continue
            for tok in list(c.args) + [t for _o, t in c.redirs]:
                if ctx.patterns and PATHLIKE_VAR_RX.match(tok):
                    return "パスに未解決の変数（%s）が含まれ、どこを指すか分からない（%s）" % (tok, c.name)
                if re.search(r"[\s{}();'\"|]", tok):
                    if c.name in INTERPRETERS:
                        # python -c などのコードの中のパスらしい部分を取り出して調べる
                        for sub in PATHISH_IN_CODE.findall(tok):
                            for p in _resolve(sub, c.cwd, c.remote, ctx.homes)[:1]:
                                if _dataish(p, c.cwd) and p not in ctx.procedure:
                                    return "コードの中に、データらしいパス（%s）がある（%s）" % (sub, c.name)
                    continue          # awk や sed などのプログラム文字列で、パスではない
                for part in _arg_candidates(tok):
                    forms = _resolve(part, c.cwd, c.remote, ctx.homes)[:1]
                    if not forms and os.path.isabs(part):
                        forms = [part]
                    for p in forms:
                        if p in ctx.procedure or under(p, ctx.self_install):
                            continue
                        if _dataish(p, c.cwd):
                            return "データらしいパスを、データを調べ得るコマンド（%s）で扱う: %s" % (c.name, p)
        return None
    if tool in ("Agent", "Task"):
        text = (ti.get("prompt") or "") + " " + (ti.get("description") or "")
        if AGENT_RX.search(text):
            return "サブエージェントへの指示文に、テスト・評価データに関する言葉がある"
        return None
    return None


def _marker_guard(tool, ti):
    """伏せ字の目印をファイルに書き戻そうとしていないか（手順スクリプトなどを壊さないため）。"""
    if tool in ("Edit", "Write", "NotebookEdit", "MultiEdit"):
        texts = list(_strings({k: v for k, v in ti.items() if k != "file_path"}))
    elif tool in ("Bash", "PowerShell"):
        texts = [ti.get("command") or ""]
    else:
        return []
    if any(REDACT_MARK in t or "leak-guard: 保護対象のパスを含む行を伏せました" in t for t in texts):
        return [Finding("deny", "redaction-marker",
                        "伏せ字の目印（[leak-guard: …伏せました]）を、ファイルやコマンドに書き込もうとしています。"
                        "表示を伏せただけで、元のファイルには保護パスの行が残っています。"
                        "この内容で書き換えると、元のファイルが壊れます。元のファイルを直接読めないときは、"
                        "ユーザーに内容の確認と編集を依頼してください。", None, None)]
    return []


def evaluate(event, ctx=None):
    """PreToolUse のイベント → 決定 dict。"""
    tool = event.get("tool_name") or ""
    ti = event.get("tool_input") or {}
    cwd = event.get("cwd") or os.getcwd()
    ctx = ctx or Context(cwd)
    if tool in ("Bash", "PowerShell"):
        findings = _eval_bash(ctx, ti.get("command") or "", cwd)
    elif tool in ("Read", "Edit", "Write", "NotebookEdit", "MultiEdit", "Grep", "Glob"):
        findings = _eval_file_tool(ctx, tool, ti, cwd)
    elif tool in ("Agent", "Task"):
        findings = _eval_text_tool(ctx, tool, ti, cwd)
    else:
        findings = _eval_text_tool(ctx, tool, ti, cwd)
    findings = list(findings) + _marker_guard(tool, ti)
    if not findings:
        out = {"decision": "allow", "rule": "none", "reason": "", "project": None,
               "touched": None, "engine": "rule"}
        why = _uncertain(ctx, tool, ti, cwd)
        if why:
            out["uncertain"] = why
        return out
    top = max(findings, key=lambda x: LEVEL[x.level])
    d = top.as_dict()
    d["engine"] = "rule"
    d["extra"] = [x.rule for x in findings if x is not top][:5]
    soft = {pr.name for pr in ctx.projects if getattr(pr, "soft", False)}
    if d.get("decision") == "deny" and d.get("project") in soft:
        d["decision"] = "ask"
        d["reason"] = "【承認待ちの候補】" + str(d.get("reason") or "")
    return d


REDACT_MARK = "[leak-guard: 保護対象のパスを含む行を伏せました]"


def _protect_regexes(ctx):
    out = []
    for pr in ctx.projects:
        forms = set()
        for pat in pr.patterns:
            forms.add(pat.base)
            for h in ctx.homes:
                if pat.base.startswith(h + "/"):
                    forms.add("~" + pat.base[len(h):])
        forms |= set(pr.rel_tails)
        for f_ in forms:
            if len(f_) >= 4:
                out.append(re.compile(r"(?<![\w.\-])" + re.escape(f_) + r"(?![\w.\-])"))
    return out


MASK = "［保護パス］"


def mask_paths(ctx, text):
    """文字列の中の保護パスだけを置き換える（記録・画面・写しに、保護対象の場所の名前を残さないため）。"""
    if not text:
        return text
    for rx in _protect_regexes(ctx):
        text = rx.sub(MASK, text)
    return text


def redact_text(ctx, text):
    """保護パスを含む行を伏せる。(新しい文字列, 伏せた行数)。"""
    rxs = _protect_regexes(ctx)
    if not rxs or not text:
        return text, 0
    out, n = [], 0
    for line in text.split("\n"):
        if any(rx.search(line) for rx in rxs):
            out.append(REDACT_MARK)
            n += 1
        else:
            out.append(line)
    return "\n".join(out), n


def redacted_response(ctx, resp):
    """Bash の出力（stdout / stderr を持つ dict）だけ、形を保ったまま伏せる。他は None。"""
    if not (isinstance(resp, dict) and ("stdout" in resp or "stderr" in resp)):
        return None
    new, total = dict(resp), 0
    for k in ("stdout", "stderr"):
        if isinstance(resp.get(k), str):
            new[k], n = redact_text(ctx, resp[k])
            total += n
    return new if total else None


def evaluate_post(event, ctx=None):
    """PostToolUse: 出力に保護パスが出ていないか。出ていれば記録用の dict を返す。"""
    cwd = event.get("cwd") or os.getcwd()
    ctx = ctx or Context(cwd)
    resp = event.get("tool_response")
    try:
        text = resp if isinstance(resp, str) else json.dumps(resp, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(resp)
    hit = _text_hit(ctx, text or "")
    if not hit:
        return None
    pr, pat = hit
    out = {"decision": "touched", "rule": "post-output",
           "reason": "ツールの出力に保護対象のパスが出ていました（触れてしまった可能性）。",
           "project": pr.name, "touched": getattr(pat, "raw", None), "engine": "rule"}
    red = redacted_response(ctx, resp)
    if red is not None:
        out["updated_output"] = red
        out["reason"] = "ツールの出力に保護対象のパスが出ていたため、該当する行を伏せました（エージェントには見せていません）。"
        out["rule"] = "post-redacted"
    return out
