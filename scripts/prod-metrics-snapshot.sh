#!/usr/bin/env bash
# prod-metrics-snapshot.sh — prod /metrics snapshot + live summary. Read-only; safe anytime.
# Usage: prod-metrics-snapshot.sh [endpoint]   (default http://192.0.2.41:30000)
# Output: data/prod-metrics-snapshot-<ts>.txt  (raw body, whatever format the engine serves)
#
# REPAIRED 2026-11-23 (W6): sends Authorization, and handles BOTH metric formats.
# Prod served vLLM Prometheus TEXT until 2026-10-20; it now serves Strata JSON and
# requires api_key, so every capture since had been a 401 body with an empty summary.
# The vLLM text summary below is unchanged; the JSON branch is new.
set -uo pipefail
EP="${1:-${PROD_ENDPOINT:-http://127.0.0.1:30000}}"
KEY="${PROD_API_KEY:-ollama}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
TS="$(date +%Y%m%d-%H%M%S)"
F="$HERE/data/prod-metrics-snapshot-$TS.txt"
# requests=all so the ring is not truncated to 12 (see scripts/engine-load.py)
curl -s --max-time 25 -H "Authorization: Bearer $KEY" "$EP/metrics?requests=all" > "$F"
echo "== snapshot $F =="

if head -c1 "$F" | grep -q '{'; then
  echo "-- format: engine JSON (Strata-class)"
  python3 - "$F" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
if "error" in d and len(d) <= 2:
    print("   !! engine returned an error body:", d); raise SystemExit(1)
def block(name):
    b = d.get(name)
    if isinstance(b, dict) and b:
        print("-- %s" % name)
        for k, v in b.items():
            if isinstance(v, (str, int, float, bool)) or v is None:
                print("   %-28s %s" % (k, v))
for name in ("engine", "live", "totals", "model", "server"):
    block(name)
r = d.get("requests") or []
print("-- ring: %d returned, kept=%s" % (len(r), d.get("requests_kept")))
if r:
    now = d.get("time", 0)
    print("   last1h=%d  newest=%.0fs ago" % (
        sum(1 for x in r if now - x.get("time", 0) <= 3600),
        now - max(x.get("time", 0) for x in r)))
print("note: counters reset at engine restart — diff two labelled snapshots, never judge"
      " from a single pull (rule #4).")
PY
else
  echo "-- format: Prometheus text (vLLM-class)"
  awk '
    { name=$1; sub(/\{.*/, "", name); v=$2+0 }
    name=="vllm:time_to_first_token_seconds_sum"   { tts_sum=v }
    name=="vllm:time_to_first_token_seconds_count" { tts_n=v }
    name=="vllm:inter_token_latency_seconds_sum"   { itl_sum=v }
    name=="vllm:inter_token_latency_seconds_count" { itl_n=v }
    name=="vllm:request_queue_time_seconds_sum"    { q_sum=v }
    name=="vllm:request_queue_time_seconds_count"  { q_n=v }
    name=="vllm:e2e_request_latency_seconds_sum"   { e_sum=v }
    name=="vllm:e2e_request_latency_seconds_count" { e_n=v }
    name=="vllm:num_preemptions_total"             { pre=v }
    name=="vllm:num_requests_running"              { run=v }
    name=="vllm:num_requests_waiting"              { wait=v }
    name=="vllm:kv_cache_usage_perc"               { kvu=v }
    name=="vllm:spec_decode_num_accepted_tokens_total" { acc=v }
    name=="vllm:spec_decode_num_drafts_total"      { drs=v }
    name=="vllm:spec_decode_num_draft_tokens_total"{ drt=v }
    name=="vllm:prefix_cache_hits_total"           { h=v }
    name=="vllm:prefix_cache_queries_total"        { qq=v }
    name=="vllm:generation_tokens_total"           { gen=v }
    END {
      if (tts_n>0) printf "TTFT mean   : %.2f s over %.0f reqs\n", tts_sum/tts_n, tts_n
      if (itl_n>0) printf "ITL mean    : %.4f s/token = %.1f t/s\n", itl_sum/itl_n, itl_n/itl_sum
      if (q_n>0)   printf "queue mean  : %.3f s (e2e mean %.2f s)\n", q_sum/q_n, (e_n>0? e_sum/e_n : 0)
      printf "preempts    : %.0f   running %.0f / waiting %.0f   kvcache %.1f%%\n", pre, run, wait, kvu*100
      if (drs>0)   printf "spec        : %.2f tok/step (accepted %.0f / steps %.0f, drafts %.2f/step)\n", acc/drs, acc, drs, drt/drs
      if (qq>0)    printf "prefix cache: %.1f%% hit | generation tokens %.0f\n", 100*h/qq, gen
    }' "$F"
fi
