"""`.leakguard.yml` 用の小さな YAML サブセット読み込み（標準ライブラリのみ）。

対応: `key: scalar` / `key:` + ブロックのリスト・辞書 / `[a, "b"]` 形式のリスト /
`- scalar` / `- key: value` + 続くインデント行 / `#` コメント / 引用符つき文字列。
アンカー、複数行文字列などは非対応。
"""
import re


class YamlError(ValueError):
    pass


def _strip_comment(line):
    out, quote = [], None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _split_flow(s):
    items, buf, quote = [], [], None
    for ch in s:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch == ",":
            items.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    last = "".join(buf).strip()
    if last:
        items.append(last)
    return items


def _scalar(s):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    if s.startswith("[") and s.endswith("]"):
        return [_scalar(x) for x in _split_flow(s[1:-1])]
    if s in ("true", "True"):
        return True
    if s in ("false", "False"):
        return False
    if s in ("null", "~", ""):
        return None
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    return s


def _prep(text):
    rows = []
    for raw in text.splitlines():
        line = _strip_comment(raw.replace("\t", "    "))
        if not line.strip():
            continue
        rows.append((len(line) - len(line.lstrip(" ")), line.strip()))
    return rows


def _split_key(content):
    m = re.match(r"""^("[^"]*"|'[^']*'|[^\s:"'\[][^:]*?)\s*:(?:\s+(.*))?$""", content)
    if not m:
        return None
    key = m.group(1).strip().strip("\"'")
    return key, (m.group(2) if m.group(2) is not None else "")


def _parse_block(rows, i, indent):
    if i >= len(rows):
        return None, i
    if rows[i][1].startswith("- ") or rows[i][1] == "-":
        return _parse_list(rows, i, indent)
    return _parse_map(rows, i, indent)


def _parse_map(rows, i, indent):
    out = {}
    while i < len(rows) and rows[i][0] == indent and not rows[i][1].startswith("-"):
        kv = _split_key(rows[i][1])
        if kv is None:
            raise YamlError("解釈できない行: %r" % rows[i][1])
        key, rest = kv
        i += 1
        if rest.strip():
            out[key] = _scalar(rest)
        elif i < len(rows) and (rows[i][0] > indent or
                                (rows[i][0] == indent and rows[i][1].startswith("-"))):
            out[key], i = _parse_block(rows, i, rows[i][0])
        else:
            out[key] = None
    return out, i


def _parse_list(rows, i, indent):
    out = []
    while i < len(rows) and rows[i][0] == indent and (
            rows[i][1].startswith("- ") or rows[i][1] == "-"):
        content = rows[i][1][1:].strip()
        i += 1
        kv = _split_key(content) if content else None
        if kv and not content.startswith(("\"", "'", "[")):
            # `- key: value` + 続くインデント行 → 辞書
            item_indent = indent + 2
            key, rest = kv
            item = {}
            if rest.strip():
                item[key] = _scalar(rest)
            elif i < len(rows) and rows[i][0] > indent:
                item[key], i = _parse_block(rows, i, rows[i][0])
            else:
                item[key] = None
            if i < len(rows) and rows[i][0] >= item_indent and not rows[i][1].startswith("- "):
                more, i = _parse_map(rows, i, rows[i][0])
                item.update(more)
            out.append(item)
        elif content:
            out.append(_scalar(content))
        else:
            sub, i = _parse_block(rows, i, rows[i][0]) if i < len(rows) else (None, i)
            out.append(sub)
    return out, i


def loads(text):
    rows = _prep(text)
    if not rows:
        return {}
    val, i = _parse_block(rows, 0, rows[0][0])
    if i != len(rows):
        raise YamlError("解釈できない行: %r" % rows[i][1])
    return val if val is not None else {}
