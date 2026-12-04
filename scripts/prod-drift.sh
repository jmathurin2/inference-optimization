#!/bin/bash
# prod-drift.sh — 16-token completion drift probe against prod (one-shot).
# N probes (default 3); appends rows to data/drift-[<label>-]<ts>.jsonl; compares against
# the most recent EARLIER drift file (drift gate: mean TTFT <= +10%, else the
# runner must stop prod poking). Pattern source: free-token-research/scripts/
# prd-liveness.sh (same discipline; this one is one-shot, .41:30000).
#
# REPAIRED 2026-11-23 (W6): sends Authorization. Prod enabled api_key at the 2026-10-20
# promotion, so every probe had been returning 401 and the parser reported
# "ALL PROBES FAILED" - i.e. the drift gate could not pass, whatever prod was doing.
# GATE STATISTIC CHANGED 2026-11-23 (W6b), threshold unchanged at +10%: the gate now
# compares MEDIANS, not means, and the default probe count rises 3 -> 5.
# Why: four reads taken against an UNCHANGED engine while prod was under real load gave
# means of 255, 105, 100 and 272 ms - a +160% swing with nothing to detect - because the
# first probe after any idle gap costs ~500-570 ms while every later probe lands at
# 95-136 ms. The medians over the same four reads were 136, 102, 103 and 129 ms: stable.
# A mean-based gate on 3 probes is therefore one cold probe away from a false GATE FAIL,
# which after an engine swap would trigger a rollback of a perfectly good change. The mean
# and every raw value are still printed, and the first probe is labelled, so nothing is
# hidden - only the decision statistic changes.
# Usage: prod-drift.sh [n=5] [label]
set -u
cd "$(dirname "$0")/.."
N="${1:-5}"
LBL="${2:-}"
KEY="${PROD_API_KEY:-ollama}"
URL="${PROD_ENDPOINT:-http://127.0.0.1:30000}/v1/chat/completions"
OUT="data/drift-${LBL:+${LBL}-}$(date +%Y%m%d-%H%M%S).jsonl"
: > "$OUT"
for i in $(seq 1 "$N"); do
  T0=$(date +%s%3N)
  CODE=$(curl -s -o /tmp/prdprobe.json -w '%{http_code}' --max-time 30 \
    -X POST "$URL" -H 'Content-Type: application/json' \
    -H "Authorization: Bearer $KEY" \
    -d '{"model":"local-model","messages":[{"role":"user","content":"Reply with exactly: ok"}],"max_tokens":16,"temperature":0,"stream":false}' \
    2>/dev/null) || CODE=000
  EL=$(($(date +%s%3N) - T0))
  echo "{\"n\":$i,\"ts\":$(date +%s),\"http\":$CODE,\"ttft_ms\":$EL}" >> "$OUT"
done
python3 - "$OUT" <<'PY'
import json, sys, glob, statistics
cur = sys.argv[1]
rows = [json.loads(l) for l in open(cur)]
ok   = [r for r in rows if r["http"] == 200]
bad  = [r for r in rows if r["http"] != 200]
vals = [r["ttft_ms"] for r in ok]
if not vals:
    print("DRIFT: ALL PROBES FAILED — stop prod poking, report now"); sys.exit(1)

def med(v): return statistics.median(v)
mean = sum(vals) / len(vals)
median = med(vals)
first = vals[0]
rest = vals[1:]
print(f"DRIFT: ok={len(ok)}/{len(rows)}  median={median:.0f}ms  mean={mean:.0f}ms  "
      f"max={max(vals)}ms  file={cur}")
print(f"       values={vals}  (probe 1 = {first:.0f}ms"
      + (f", cold-gap artefact: {first/med(rest):.1f}x the median of the rest"
         if rest and first > 2 * med(rest) else "") + ")")

older = sorted(p for p in glob.glob("data/drift-*.jsonl") if p != cur)
if older:
    prev  = [json.loads(l) for l in open(older[-1])]
    pvals = [p["ttft_ms"] for p in prev if p["http"] == 200]
    if pvals:
        pm = med(pvals); d = median / pm - 1
        pmean = sum(pvals) / len(pvals)
        print(f"       vs {older[-1]}: median {pm:.0f}ms -> {median:.0f}ms ({d*100:+.1f}%)"
              + ("  -> GATE FAIL (>+10%): stop prod poking, report"
                 if d > 0.10 else "  -> gate ok (<=+10%)"))
        print(f"       (mean, for reference only: {pmean:.0f}ms -> {mean:.0f}ms "
              f"{(mean/pmean-1)*100:+.1f}%)")
if bad:
    print(f"       WARNING: {len(bad)} non-200 probes: {[r['http'] for r in bad]}")
PY
