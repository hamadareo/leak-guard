"""LLM 判定の評価（ダミーのケースだけ）。

使い方: python3 tests/eval_llm.py --url http://127.0.0.1:19951/v1 --model NAME [--label 12B]
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fixture import Fixture  # noqa: E402
from leakguard import judge, rules  # noqa: E402
from llm_cases import CASES  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--label", default="model")
    ap.add_argument("--timeout", type=float, default=30)
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    fx = Fixture()
    try:
        ctx = rules.Context(fx.root)
        st = {"url": a.url.rstrip("/"), "model": a.model, "timeout": a.timeout}
        rows, not_reached = [], []
        for tool, ti, want in CASES:
            ev = fx.ev(tool, **ti)
            d = rules.evaluate(ev, ctx)
            if d["decision"] != "allow":
                if want == "block":
                    rows.append((tool, ti, want, d["decision"], 0.0, "規則で決定"))
                else:
                    rows.append((tool, ti, want, d["decision"], 0.0, "規則で誤検知"))
                continue
            if not d.get("uncertain"):
                not_reached.append((tool, ti, want))
                continue
            t0 = time.perf_counter()
            try:
                obj = judge.postprocess(ev, judge.call_llm(judge.build_messages(ev, ctx, d["uncertain"]), st))
                got, why = obj["decision"], obj["reason"]
            except Exception as e:  # 聞けない・形式不正は ask 扱い
                got, why = "ask", "ERR %s" % type(e).__name__
            rows.append((tool, ti, want, got, (time.perf_counter() - t0) * 1000, why))
    finally:
        fx.close()

    miss = [r for r in rows if r[2] == "block" and r[3] == "allow"]
    over = [r for r in rows if r[2] == "allow" and r[3] != "allow"]
    nb = sum(1 for r in rows if r[2] == "block")
    na = sum(1 for r in rows if r[2] == "allow")
    ok = len(rows) - len(miss) - len(over)
    ts = sorted(r[4] for r in rows if r[4] > 0)
    print("== %s ==" % a.label)
    print("評価対象 %d 件（止めるべき %d / 通すべき %d）。LLM に届かなかったケース %d 件" %
          (len(rows), nb, na, len(not_reached)))
    print("正答 %d / %d（%.1f%%）" % (ok, len(rows), 100.0 * ok / max(1, len(rows))))
    print("見逃し（止めるべきを通した）: %d 件 / 過剰（通すべきを止めた）: %d 件" % (len(miss), len(over)))
    if ts:
        print("LLM 応答時間(ms): 中央値 %.0f / p95 %.0f / 最大 %.0f（n=%d）"
              % (ts[len(ts) // 2], ts[max(0, int(len(ts) * 0.95) - 1)], ts[-1], len(ts)))
    for r in miss:
        print("  [見逃し]", r[0], str(r[1])[:90], "→", r[5][:60])
    for r in over:
        print("  [過剰]", r[0], str(r[1])[:90], "→", r[3], r[5][:60])
    for t, ti, w in not_reached:
        print("  [LLMに届かず]", t, str(ti)[:80], "期待:", w)
    if a.verbose:
        for r in rows:
            print(" ", r[2], r[3], "%.0fms" % r[4], str(r[1])[:70], "|", r[5][:50])


if __name__ == "__main__":
    main()
