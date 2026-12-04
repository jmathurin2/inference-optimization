#!/usr/bin/env python3
"""diff-replays.py — before/after T-cell replay diff + pass gates.

Parses two prod-vllm-replay jsonl files (same phase set), matches cells by
(test,label) [last row wins], prints per-cell TTFT/total deltas, applies:
  G1  p95 TTFT(after) <= p95 TTFT(before) * 1.25
  G2  no single cell with ttft delta > +50% AND total delta > +50%
  G3  no post row with ttft_ms null (stream failure)
Kv/queue/preemption gates are counter-side (prod-metrics-snapshot +
prom-snapshot diffs); this tool covers request-side latency only.

Usage: diff-replays.py <before.jsonl> <after.jsonl>
Exit: 0 = PASS (or ok with stale/no-match warnings), 1 = GATE FAIL.
"""
import json, sys

def load(path):
    rows = [json.loads(l) for l in open(path) if l.strip()]
    want = {}
    for r in rows:
        if r.get("test") and r.get("label"):
            want[(r["test"], r["label"])] = r
    return want

def p95(vals):
    vs = sorted(v for v in vals if v is not None)
    if not vs:
        return None
    k = max(0, min(len(vs) - 1, int(round(0.95 * (len(vs) - 1)))))
    return vs[k]

def main():
    if len(sys.argv) != 3:
        print(__doc__); sys.exit(2)
    b, a = load(sys.argv[1]), load(sys.argv[2])

    # Added 2026-11-23 (W6): a before/after pair is only comparable if both runs sent the
    # same prompts the same way. Chat mode wraps the corpus in a chat template (+52 tokens
    # on this model) while text mode does not, so a mixed pair silently compares different
    # prompts. Rule #5 is about a frozen fixture; this enforces it instead of trusting it.
    def modes(rows):
        return {r.get("mode", "text") for r in rows.values()} if isinstance(rows, dict) \
            else {r.get("mode", "text") for r in rows}
    mb, ma = modes(b), modes(a)
    if len(mb | ma) > 1:
        print(f"REFUSED: replay modes differ (before={sorted(mb)}, after={sorted(ma)}). "
              f"Re-run the pair in one mode; a mixed pair compares different prompts.")
        sys.exit(2)
    def reas(rows):
        it = rows.values() if isinstance(rows, dict) else rows
        return {r.get("reasoning", "default") for r in it}
    rb, ra = reas(b), reas(a)
    if len(rb | ra) > 1:
        print(f"REFUSED: reasoning settings differ (before={sorted(rb)}, after={sorted(ra)}). "
              f"With thinking on, a small max_tokens is spent on reasoning_content and the "
              f"cells never answer, so the two runs measure different things.")
        sys.exit(2)
    keys = sorted(set(b) & set(a))
    if not keys:
        print("no matching (test,label) cells"); sys.exit(2)
    fails = []
    print(f"{'cell':36s} {'before':>10s} {'after':>10s} {'d%':>7s}  {'before_tot':>10s} {'after_tot':>10s} {'d%':>7s}")
    dt, dtot = [], []
    for k in keys:
        rb, ra = b[k], a[k]
        tb, ta = rb.get("ttft_ms"), ra.get("ttft_ms")
        xb, xa = rb.get("total_ms"), ra.get("total_ms")
        if ra.get("ttft_ms") is None:
            fails.append(f"G3: {k} post-row has no ttft (stream failure)")
        if tb and ta and xb and xa:
            dt.append(ta / tb - 1); dtot.append(xa / xb - 1)
            print(f"{k[0]+' '+str(k[1]):36s} {tb/1000:9.2f}s {ta/1000:9.2f}s {(ta/tb-1)*100:+6.1f}  {xb/1000:9.2f}s {xa/1000:9.2f}s {(xa/xb-1)*100:+6.1f}")
            if ta / tb - 1 > 0.5 and xa / xb - 1 > 0.5:
                fails.append(f"G2: {k} ttft+total both > +50%")
        else:
            print(f"{k[0]+' '+str(k[1]):36s} {str(tb):>10s} {str(ta):>10s}     —")
    pb, pa = p95([b[k]["ttft_ms"] for k in keys if b[k].get("ttft_ms")]), \
             p95([a[k]["ttft_ms"] for k in keys if a[k].get("ttft_ms")])
    if pb and pa:
        d = pa / pb - 1
        print(f"\np95 TTFT: before {pb/1000:.2f}s -> after {pa/1000:.2f}s ({d*100:+.1f}%)")
        if d > 0.25:
            fails.append(f"G1: p95 TTFT {d*100:+.1f}% > +25%")
    n_tt = int(100 * len(dt) / len(dt)) if dt else 0
    print(f"cells compared: {len(keys)}  ({len(dt)} with both ttft pairs)")
    if fails:
        print("\nGATE FAIL:"); [print("  -", f) for f in fails]; sys.exit(1)
    print("\nGATE PASS (request-side latency)")

if __name__ == "__main__":
    main()
