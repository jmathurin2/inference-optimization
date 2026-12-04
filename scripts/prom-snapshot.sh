#!/usr/bin/env bash
# prom-snapshot.sh — READ-ONLY 7d/24h snapshot of prod vLLM aggregates from Prometheus.
#
#   Prometheus: 192.0.2.50:9090 (monitoring-host; native scrape of the vLLM /metrics
#               endpoint on 192.0.2.41:30000). Grafana UI: 192.0.2.50:3032
#               (container 3000 → host 3032; that is why :3000 404'd on .40/.41).
#
# No auth. Every query is an aggregate (max_over_time / increase / sum) — no raw series
# are stored, nothing is written to the prod box.
#
# HISTORY: the `vllm` scrape was DOWN with 401 from the 2026-10-20 Strata promotion until the
# owner fixed it on 2026-11-23 (W6). It is now health=up and both namespaces are exposed:
# vllm:* (20 compat names) and strata:* (17 gauges/counters).
#
# THREE THINGS TO KNOW BEFORE TRUSTING A NUMBER FROM HERE (all verified 2026-11-23):
#  1. `vllm:kv_cache_usage_perc` and `vllm:num_preemptions_total` read a hard 0 on this
#     engine - Strata has no paged-KV preemption. The audit §5.3 counter-side pass/fail
#     table (preemptions/req 1.3 -> <=0.2, kv peak -> <0.9) was written for vLLM and DOES
#     NOT TRANSFER. `vllm:request_queue_time_seconds_*` and `spec_decode_num_drafts_total`
#     are absent entirely, so those rows will read "(no series)".
#  2. `increase(...[1h])` and friends EXTRAPOLATE across a short series. Minutes after the
#     scrape came back, increase([1h]) of the request counter read 116 while the engine's
#     own ring held 39 real requests in that hour. Give the scrape >=1h (24h for the 24h
#     rows) of continuous history before reading a rate, and cross-check against
#     scripts/engine-load.py, which counts per-request records directly.
#  3. The Prometheus counters are a RE-EXPORT of the engine's own /metrics `totals` block,
#     not an independent series. Measured at one instant on 2026-11-23: totals.requests =
#     1073 and vllm:request_success_total = 1073; strata:totals_decode_seconds_total =
#     totals.decode_ms/1000. So BOTH axes zero together when the engine subprocess restarts
#     (`totals.since`), neither survives an engine swap, and a T24 read must come from a
#     continuous post-restart run. An earlier reading that looked like a ~1.5x
#     server-lifetime offset was an artefact of the scrape being reconfigured mid-fix: the
#     first surviving sample is 13:06:34Z and queries at 06:30/07:30/10:00/13:00Z return no
#     data. Rule #4 still applies: diff two labelled snapshots, never judge from one pull,
#     and say which axis a number came from.
#
# Usage:   scripts/prom-snapshot.sh
# Output:  data/prom-snapshot-<ts>.txt (raw responses + parsed values) and stdout.
set -euo pipefail
cd "$(dirname "$0")/.."

PROM="${PROM:-http://127.0.0.1:9090/api/v1/query}"
TS="$(date +%Y%m%d-%H%M%S)"
OUT="data/prom-snapshot-$TS.txt"
mkdir -p data
: > "$OUT"
{
  echo "prometheus snapshot @ $(date -Is)  target=$PROM"
} >> "$OUT"

# Preflight: is the vllm scrape target actually up? (see the header note)
TGT="$(curl -s --max-time 10 "${PROM%/api/v1/query}/api/v1/targets?state=any" || true)"
printf '%s' "$TGT" | python3 -c '
import json,sys
try: d=json.load(sys.stdin)
except Exception: print("  target check: Prometheus unreachable or returned non-JSON"); raise SystemExit
act=(d.get("data") or {}).get("activeTargets") or []
rows=[t for t in act if "vllm" in json.dumps(t.get("labels") or {})]
if not rows:
    print("  target check: NO scrape target labelled vllm — every vllm:* query will be empty")
for t in rows:
    print("  target check: job=%s health=%s  %s" % (
        (t.get("labels") or {}).get("job"), t.get("health"),
        (t.get("lastError") or "")[:90]))
    if t.get("health") != "up":
        print("  -> this snapshot carries NO vllm data; fix the scrape (see header) before"
              " using it as a counter-side reference")
' | tee -a "$OUT"

PY='import json,sys
raw=sys.stdin.read()
try:
    d=json.loads(raw)
except Exception as e:
    print("PARSE-FAIL", e, raw[:200]); sys.exit()
if d.get("status")!="success":
    print("PROM-ERROR:", d.get("error")); sys.exit()
res=d["data"]["result"]
if not res:
    print("(no series)")
for r in res[:3]:
    print(r["value"][1], r["metric"].get("instance",""), r["metric"].get("job",""))
'

q() {
  local name="$1" expr="$2"
  {
    echo
    echo "### $name"
    echo "### expr: $expr"
    curl -sG --max-time 20 "$PROM" --data-urlencode "query=$expr" \
      | python3 -c "$PY" || echo "CURL-FAIL"
  } >> "$OUT"
}

# --- 7d axes (state / ceilings) ---
q max_running_7d    'max_over_time(vllm:num_requests_running[7d])'
q max_waiting_7d    'max_over_time(vllm:num_requests_waiting[7d])'
q kv_pct_max_7d     'max_over_time(vllm:kv_cache_usage_perc[7d])'
q preempts_24h      'sum(increase(vllm:num_preemptions_total[24h]))'
q preempts_7d       'sum(increase(vllm:num_preemptions_total[7d]))'

# --- 24h rates / averages (steady-state profile) ---
q spec_acc_24h      'sum(increase(vllm:spec_decode_num_accepted_tokens_total[24h]))'
q spec_drafts_24h   'sum(increase(vllm:spec_decode_num_drafts_total[24h]))'
q spec_drafttok_24h 'sum(increase(vllm:spec_decode_num_draft_tokens_total[24h]))'
q queue_avg_24h     'sum(increase(vllm:request_queue_time_seconds_sum[24h]))/sum(increase(vllm:request_queue_time_seconds_count[24h]))'
q ttft_avg_24h      'sum(increase(vllm:time_to_first_token_seconds_sum[24h]))/sum(increase(vllm:time_to_first_token_seconds_count[24h]))'
q itl_avg_24h       'sum(increase(vllm:inter_token_latency_seconds_sum[24h]))/sum(increase(vllm:inter_token_latency_seconds_count[24h]))'
q e2e_avg_24h       'sum(increase(vllm:e2e_request_latency_seconds_sum[24h]))/sum(increase(vllm:e2e_request_latency_seconds_count[24h]))'
q prefix_ratio_24h  'sum(increase(vllm:prefix_cache_hits_total[24h]))/sum(increase(vllm:prefix_cache_queries_total[24h]))'
q gen_tok_24h       'sum(increase(vllm:generation_tokens_total[24h]))'

# --- latency HISTOGRAM quantiles: the rule-#7 anchor, engine-side ---
# These are the engine's own timings, so they are immune to the harness-side SSE-frame bug
# that made the replay driver's TTFT meaningless before 2026-11-23. Empty until the scrape
# has the range's worth of history.
q ttft_p95_1h       'histogram_quantile(0.95, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket[1h])))'
q ttft_p95_24h      'histogram_quantile(0.95, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket[24h])))'
q e2e_p95_24h       'histogram_quantile(0.95, sum by (le) (rate(vllm:e2e_request_latency_seconds_bucket[24h])))'
q itl_p95_24h       'histogram_quantile(0.95, sum by (le) (rate(vllm:inter_token_latency_seconds_bucket[24h])))'
q req_count_total   'vllm:request_success_total'
q prompt_tok_total  'vllm:prompt_tokens_total'

# --- strata:* namespace (engine gauges; no vLLM equivalent) ---
q strata_decode_tok_s   'strata:last_decode_tok_s'
q strata_hit_rate       'strata:last_hit_rate'
q strata_gpu_mem_used   'strata:gpu_mem_used_bytes'
q strata_ram_used       'strata:ram_used_bytes'
q strata_max_context    'strata:engine_max_context'
q strata_decode_s_total 'strata:totals_decode_seconds_total'
q strata_prompt_s_total 'strata:totals_prompt_seconds_total'

echo "-> $OUT"
cat "$OUT"
