"""Bash コマンド文字列の簡易解析。

cd の連鎖、変数代入、ssh / sh -c / eval / $(...) の中身、リダイレクトを追い、
「どのディレクトリで、どのコマンドが、どの引数を取るか」を平らな一覧にする。
完全なシェル解釈ではない。迷うときは保守的（見つけやすい側）に倒す。
"""
import os
import re
import shlex

WRAPPERS = {"sudo", "doas", "env", "nohup", "time", "command", "exec", "nice", "ionice",
            "timeout", "xargs", "setsid", "stdbuf", "caffeinate", "builtin", "watch"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
SEPS = {";", "&&", "||", "|", "&", "|&", "\n", "(", ")", ";;"}
REDIR_OPS = {">", ">>", "<", "<<", "<<<", ">&", "&>", "&>>", ">|", "<&", "<>"}
SSH_OPTS_WITH_ARG = set("pilFJLRDbcEeIMmOoQSWw") - set()
MAX_DEPTH = 5


class Cmd:
    def __init__(self, argv, name, cwd, remote, redirs, host=None, raw=""):
        self.argv = argv          # ラッパー除去前の全引数（展開済み）
        self.name = name          # 実効コマンド名（ラッパー除去後の basename）
        self.args = []            # 実効コマンドの引数
        self.cwd = cwd            # ローカルの cwd。リモートなら None
        self.remote = remote
        self.redirs = redirs      # [(op, target)]
        self.host = host          # ssh 先ホスト（ssh 自身の Cmd のみ）
        self.raw = raw


def tokenize(s):
    lex = shlex.shlex(s, posix=True, punctuation_chars=";&|<>()\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        return list(lex), True
    except ValueError:
        return s.replace("\n", " ; ").split(), False


def expand_vars(tok, env):
    def sub(m):
        name = m.group(1) or m.group(2)
        return env.get(name, m.group(0))
    return re.sub(r"\$\{(\w+)\}|\$(\w+)", sub, tok)


def brace_expand(tok, limit=32):
    m = re.search(r"\{([^{}]*,[^{}]*)\}", tok)
    if not m:
        return [tok]
    out = []
    for alt in m.group(1).split(","):
        out.extend(brace_expand(tok[:m.start()] + alt + tok[m.end():], limit))
        if len(out) >= limit:
            break
    return out[:limit]


def _subcommands(s):
    subs = re.findall(r"\$\(([^()]*)\)", s) + re.findall(r"`([^`]*)`", s)
    return subs


def _groups(tokens):
    cur = []
    for t in tokens:
        if t in SEPS:
            if cur:
                yield cur
            cur = []
        else:
            cur.append(t)
    if cur:
        yield cur


def _strip_wrappers(argv):
    i = 0
    while i < len(argv):
        base = os.path.basename(argv[i])
        if base not in WRAPPERS:
            break
        i += 1
        while i < len(argv) and (argv[i].startswith("-") or "=" in argv[i].split("/")[0]
                                 or re.fullmatch(r"\d+[smhd]?", argv[i])):
            i += 1
    return argv[i:]


def _ssh_split(args):
    """ssh の引数から (host, 残りコマンド) を取り出す。"""
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("-") and len(a) >= 2:
            if len(a) == 2 and a[1] in SSH_OPTS_WITH_ARG:
                i += 2
            else:
                i += 1
            continue
        host = a.split("@")[-1]
        return host, args[i + 1:]
    return None, []


# 本文が「実行される」ヒアドキュメントを受け取るコマンド。これらの本文は、コマンドとして解析し続ける。
HEREDOC_EXEC = {"bash", "sh", "zsh", "dash", "ksh", "fish", "python", "python3", "node", "perl", "ruby", "php",
                "ssh", "eval", "source", ".", "xargs", "sudo", "env", "su", "osascript", "expect", "awk", "sqlite3"}
_HD_RX = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")


def strip_data_heredocs(text):
    """cat > file <<EOF のような、本文がただのデータになるヒアドキュメントの本文を取り除く。
    実行されうるもの（bash/ssh/python など）と、閉じの行が見つからないものは、そのまま残す。"""
    lines = text.split("\n")
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        m = None if "<<<" in line else _HD_RX.search(line)
        if m:
            head = line[:m.start()]
            words = re.findall(r"[A-Za-z0-9_./-]+", head)
            execs = any(os.path.basename(w) in HEREDOC_EXEC for w in words)
            delim, dash = m.group(3), bool(m.group(1))
            j = i + 1
            while j < len(lines) and (lines[j].strip() if dash else lines[j]) != delim:
                j += 1
            if not execs and j < len(lines):            # 閉じの行が見つかったときだけ、本文を取り除く
                out.append(lines[j])
                i = j + 1
                continue
        i += 1
    return "\n".join(out)


def parse(command, cwd, env, homes, remote=False, depth=0):
    """Cmd のリストを返す。"""
    if depth == 0:
        command = strip_data_heredocs(command)
    out = []
    if depth > MAX_DEPTH:
        return out
    env = dict(env)
    for sub in _subcommands(command):
        out.extend(parse(sub, cwd, env, homes, remote, depth + 1))
    tokens, _ok = tokenize(command)
    for group in _groups(tokens):
        redirs, words, i = [], [], 0
        while i < len(group):
            t = group[i]
            if t in REDIR_OPS and i + 1 < len(group):
                redirs.append((t, group[i + 1]))
                i += 2
                continue
            words.append(t)
            i += 1
        # 先頭の NAME=value は環境変数の代入
        while words and re.fullmatch(r"[A-Za-z_]\w*=.*", words[0]):
            k, v = words[0].split("=", 1)
            env[k] = expand_vars(v, env)
            words = words[1:]
        if not words:
            continue
        argv = []
        for w in words:
            w = expand_vars(w, env)
            if w == "~" or w.startswith("~/"):
                argv.extend(h + w[1:] for h in homes[:1])
                argv.extend(h + w[1:] for h in homes[1:])
            else:
                argv.extend(brace_expand(w))
        eff = _strip_wrappers(argv)
        name = os.path.basename(eff[0]) if eff else ""
        cmd = Cmd(argv, name, cwd, remote, redirs, raw=" ".join(words))
        cmd.args = eff[1:]
        out.append(cmd)

        if name == "export":
            for a in cmd.args:
                if "=" in a:
                    k, v = a.split("=", 1)
                    env[k] = v
        elif name in ("cd", "pushd"):
            tgt = next((a for a in cmd.args if not a.startswith("-")), None)
            if remote:
                if tgt and os.path.isabs(tgt):
                    cwd = os.path.normpath(tgt)
                elif tgt and cwd and not tgt.startswith("~"):
                    cwd = os.path.normpath(os.path.join(cwd, tgt))
                else:
                    cwd = None       # リモートの ~ や直前の場所は不明
            elif tgt is None or tgt == "-":
                cwd = homes[0]
            else:
                tgt = os.path.expanduser(tgt) if tgt.startswith("~") else tgt
                cwd = os.path.normpath(tgt if os.path.isabs(tgt) else os.path.join(cwd, tgt))
        elif name in SHELLS:
            for j, a in enumerate(cmd.args):
                if re.fullmatch(r"-[a-z]*c", a) and j + 1 < len(cmd.args):
                    out.extend(parse(cmd.args[j + 1], cwd, env, homes, remote, depth + 1))
                    break
        elif name == "eval":
            out.extend(parse(" ".join(cmd.args), cwd, env, homes, remote, depth + 1))
        elif name == "ssh":
            host, rest = _ssh_split(cmd.args)
            cmd.host = host
            if rest:
                out.extend(parse(" ".join(rest), None, env, homes, True, depth + 1))
        elif name in ("xargs", "watch") and cmd.args:
            out.extend(parse(" ".join(cmd.args), cwd, env, homes, remote, depth + 1))
    return out
