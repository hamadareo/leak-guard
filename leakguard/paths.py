"""パスの正規化と、保護パターンとの重なり判定。"""
import os
import re

GLOB_CHARS = "*?["


def has_glob(s):
    return any(c in s for c in GLOB_CHARS)


def literal_base(pattern):
    """最初の glob 文字より前の、ディレクトリ境界までの部分。"""
    idx = len(pattern)
    for c in GLOB_CHARS:
        i = pattern.find(c)
        if i != -1:
            idx = min(idx, i)
    lit = pattern[:idx]
    if idx < len(pattern):
        lit = lit[: lit.rfind("/") + 1] if "/" in lit else ""
    lit = lit.rstrip("/") if len(lit) > 1 else lit
    return lit or "/"


def glob_to_regex(pat):
    """`**` は / をまたぐ。`*` と `?` は / をまたがない。壊れた指定でも例外を出さない。"""
    try:
        return _glob_to_regex(pat, True)
    except re.error:
        return _glob_to_regex(pat, False)      # `[` を文字クラスとして扱わず、文字そのものとして扱う


def _glob_to_regex(pat, brackets):
    i, n, out = 0, len(pat), []
    while i < n:
        c = pat[i]
        if c == "*":
            if pat[i:i + 2] == "**":
                i += 2
                if pat[i:i + 1] == "/":
                    out.append("(?:.*/)?")
                    i += 1
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = pat.find("]", i + 1) if brackets else -1
            if j == -1:
                out.append(re.escape(c))
            else:
                body = pat[i + 1:j]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\").replace("[", "\\[") + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$")


def expand_user(tok, homes):
    """`~` を展開した候補を返す（HOME 差し替えに備えて複数）。"""
    if tok == "~" or tok.startswith("~/"):
        return [h + tok[1:] for h in homes]
    return [tok]


def normalize(path, cwd):
    """絶対パスの字句正規化（シンボリックリンクは解決しない）。"""
    if not os.path.isabs(path):
        path = os.path.join(cwd, path)
    return os.path.normpath(path)


def real(path):
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return path


def under(path, base):
    return path == base or path.startswith(base.rstrip("/") + "/")


def _candidates(base, tok):
    suffix = ""
    last = tok.rfind("*")
    if last != -1:
        tail = tok[last + 1:]
        if "/" not in tail:
            suffix = tail
    cands = [base, base + "/a", base + "/a/b"]
    last = tok.rsplit("/", 1)[-1]
    if last and not has_glob(last):
        cands += [base + "/" + last, base + "/a/" + last]
    if suffix:
        cands += [base + "/a" + suffix, base + "/a/b" + suffix]
    return cands


def hits_pattern(path, pat, recursive=False):
    """path（絶対。glob を含んでもよい）が保護パターン 1 件に触れるか。"""
    base = pat.base
    if has_glob(path):
        rx = glob_to_regex(path)
        return any(rx.match(c) for c in _candidates(base, path))
    p = path.rstrip("/") or "/"
    if under(p, base):
        return True
    if pat.regex.match(p):
        return True
    if recursive and under(base, p):
        return True
    return False
