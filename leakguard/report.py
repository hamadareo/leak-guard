"""報告書（Markdown）。判定の記録（ファイルの中身は含まない）から、期間の要約と、止めた・触れた一覧を作る。"""
import collections
import datetime
import json
import os
import sys

from . import config as cfg, doctor, logstore, discovery

DEC_JA = {"allow": "通した", "ask": "確認", "deny": "止めた", "touched": "触れた可能性"}


def _load(since):
    rows = []
    for rec in logstore.read_recent(1_000_000, all_time=True):
        if (rec.get("ts") or "") >= since:
            rows.append(rec)
    rows.reverse()
    return rows


def _work(rec):
    cwd = rec.get("cwd") or ""
    root = discovery.project_root(cwd) if cwd else None
    return os.path.basename((root or cwd).rstrip("/")) or "-"


def build(days=7, project=None, commands=True):
    now = datetime.datetime.now().astimezone()
    since = (now - datetime.timedelta(days=days)).isoformat(timespec="seconds")
    rows = _load(since)
    if project:
        rows = [r for r in rows if project in (_work(r), r.get("project") or "")]
    c = collections.Counter(r.get("decision") for r in rows)
    by_work = collections.defaultdict(collections.Counter)
    eng = collections.Counter()
    for r in rows:
        by_work[_work(r)][r.get("decision")] += 1
        if r.get("kind") != "post":
            eng["LLM" if str(r.get("engine") or "").startswith("llm") else "規則"] += 1
    L = []
    L.append("# leak-guard 報告書")
    L.append("")
    L.append("- 作成: %s" % now.strftime("%Y-%m-%d %H:%M"))
    L.append("- 期間: 直近 %d 日（%s 〜 %s）" % (days, since[:10], now.strftime("%Y-%m-%d")))
    if project:
        L.append("- 対象: %s" % project)
    L.append("- この報告書は、見張り番の判定の記録に基づく。見張りを通らない操作（端末から直接の実行など）は含まれない。")
    L.append("- 記録には、ファイルの中身は残していない。")
    L.append("")
    L.append("## 要約")
    L.append("")
    L.append("| 判定 | 件数 |")
    L.append("|---|---:|")
    for k in ("allow", "ask", "deny", "touched"):
        L.append("| %s | %d |" % (DEC_JA[k], c.get(k, 0)))
    pre = sum(v for k, v in eng.items())
    L.append("")
    L.append("判定した主体（操作の前）: 規則 %d 件 / ローカル LLM %d 件（合計 %d 件）" % (eng["規則"], eng["LLM"], pre))
    L.append("")
    L.append("## 作業ごとの件数")
    L.append("")
    L.append("| 作業 | 通した | 確認 | 止めた | 触れた可能性 |")
    L.append("|---|---:|---:|---:|---:|")
    for w, cc in sorted(by_work.items(), key=lambda kv: -sum(kv[1].values())):
        L.append("| %s | %d | %d | %d | %d |" % (w, cc["allow"], cc["ask"], cc["deny"], cc["touched"]))
    for key, title in (("touched", "触れた可能性"), ("deny", "止めた操作"), ("ask", "確認した操作")):
        sel = [r for r in rows if r.get("decision") == key]
        L.append("")
        L.append("## %s（%d 件）" % (title, len(sel)))
        L.append("")
        if not sel:
            L.append("なし。")
            continue
        L.append("| 日時 | 作業 | 原因 |" + (" 操作 |" if commands else ""))
        L.append("|---|---|---|" + ("---|" if commands else ""))
        for r in sel[-60:]:
            why = " ".join(str(r.get("reason") or "").split())[:100].replace("|", "/")
            line = "| %s | %s | %s |" % ((r.get("ts") or "")[:19].replace("T", " "), _work(r), why)
            if commands:
                line += " `%s` |" % " ".join(str(r.get("input") or "").split())[:80].replace("|", "/").replace("`", "'")
            L.append(line)
        if len(sel) > 60:
            L.append("")
            L.append("（新しい 60 件のみ表示。全体は %d 件）" % len(sel))
    L.append("")
    L.append("## 見張りの状態")
    L.append("")
    lines, problems = doctor.report()
    for x in lines:
        L.append("- " + x.split("  →")[0])
    L.append("")
    L.append("## 記録の写し（サーバー）")
    L.append("")
    try:
        from . import mirror
        if mirror.settings()[0]:
            ok, msgs = mirror.verify()
            L += ["- " + m for m in msgs]
            L.append("- この「先頭」を、GitHub のコミットや論文に控えておくと、あとから写しが書き換えられていないことを示せる。")
        else:
            L.append("- 未設定（`leakguard mirror-setup`）。")
    except Exception as e:
        L.append("- 検証できませんでした: %s" % e)
    L.append("")
    L.append("## 金庫（サーバー）")
    L.append("")
    L.append("金庫の実行記録は サーバー の `/var/log/leakvault/<project>.jsonl` と `leakvault status <project>` で確認する"
             "（この Mac からは読まない）。本番の1回の日時、sha256、終了コードが残る。")
    return "\n".join(L) + "\n"


def main(argv):
    days, project, commands, out = 7, None, True, None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--days" and i + 1 < len(argv):
            days = int(argv[i + 1]); i += 2
        elif a == "--project" and i + 1 < len(argv):
            project = argv[i + 1]; i += 2
        elif a == "--out" and i + 1 < len(argv):
            out = argv[i + 1]; i += 2
        elif a == "--no-commands":
            commands = False; i += 1
        else:
            print("使い方: leakguard report [--days N] [--project 名前] [--no-commands] [--out FILE]")
            return 1
    md = build(days, project, commands)
    if out:
        with open(os.path.expanduser(out), "w", encoding="utf-8") as f:
            f.write(md)
        print("書きました:", out)
    else:
        sys.stdout.write(md)
    return 0
