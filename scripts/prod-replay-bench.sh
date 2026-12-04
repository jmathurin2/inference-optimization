#!/bin/bash
# prod-replay-bench.sh — SAFETY WRAPPER for prod workload replay (T-cells).
# Wraps scripts/prod-vllm-replay.py with pre-flight + drift gates.
# Prod = 192.0.2.41:30000 ('local-model').
# Run only inside a user-approved window OR a verified quiet hour:
# the pre-flight below aborts if the last hour carried > 15 real requests.
#
# Usage: prod-replay-bench.sh <label> [phases=base,ins,parallel]
#   label  : run label, e.g. "pre-lever1", "post-lever1", "quiet-baseline"
#   phases : comma list: base,ins,parallel (default: all three)
# Output : data/prod-replay-<label>-<ts>.jsonl  (+ gate log, + engine ring dump)
#
# REPAIRED 2026-11-23 (W6). Gate SUBSTANCE is unchanged - health 200, local-model served,
# <15 real requests in the last hour, drift probe pre+post - and one gate was ADDED
# (engine must be idle). Two source fixes, both strengthening:
#
#   1. Load-gate source: Prometheus -> the engine's own /metrics ring. Prometheus has held
#      ZERO vllm:* series since prod enabled api_key (its scrape of :30000/metrics is DOWN
#      with 401), so the original query returned no series => N1H=-1 => abort-before-work.
#      The dead query is still executed and its result recorded as evidence in every run.
#   2. /metrics -> /metrics?requests=all. serve/server.py truncates the request array to
#      the newest 12 entries without it while the ring keeps 500, so a ">15" condition
#      could never fire - the gate was structurally unable to fail (measured 2026-11-23
#      05:52Z: capped view 12, full view 280).
#
# NO exclusion of the harness's own traffic is applied: every finished request in the
# window counts, exactly as the rule reads. If the gate aborts, wait for a quiet hour -
# do not filter the count.
set -u
cd "$(dirname "$0")/.."
LABEL="${1:?usage: prod-replay-bench.sh <label> [phases=base,ins,parallel]}"
PHASES="${2:-base,ins,parallel}"
EP="${PROD_ENDPOINT:-http://127.0.0.1:30000}"
PROM="${PROM_ENDPOINT:-http://127.0.0.1:9090}"
KEY="${PROD_API_KEY:-ollama}"
MODE="${REPLAY_MODE:-chat}"
TS=$(date +%Y%m%d-%H%M%S)
OUT="data/prod-replay-${LABEL}-${TS}.jsonl"
GATELOG="data/replay-gate-${LABEL}-${TS}.txt"
RING="data/replay-ring-${LABEL}-${TS}.json"
exec > >(tee -a "$GATELOG") 2>&1

abort() { echo "!!! ABORT: $*" >&2; exit 1; }
echo "=== prod-replay-bench $LABEL @ $(date -Is) (mode=$MODE) ==="

echo "[preflight] health + model ..."
code=$(curl -s -o /tmp/prb-health.json -w '%{http_code}' --max-time 10 "$EP/health")
[ "$code" = "200" ] || abort "prod /health = $code (not 200)"
cat /tmp/prb-health.json; echo
curl -s --max-time 10 -H "Authorization: Bearer $KEY" "$EP/v1/models" | grep -q '"local-model"' \
  || abort "model 'local-model' not served"
echo "model present: ok"

echo "[preflight] legacy Prometheus load query (evidence only; empty while the scrape 401s) ..."
curl -s --max-time 10 "$PROM/api/v1/query?query=sum(increase(vllm%3Ae2e_request_latency_seconds_count%5B1h%5D))"; echo

echo "[preflight] load check from the engine's own FULL request ring ..."
curl -s --max-time 25 -H "Authorization: Bearer $KEY" "$EP/metrics?requests=all" > "$RING" \
  || abort "metrics fetch failed"
python3 scripts/engine-load.py "$RING" || abort "load report failed"
N1H=$(python3 scripts/engine-load.py "$RING" --count) || abort "load parse failed"
echo "last-1h requests: $N1H"
[ "$N1H" -gt 15 ] && abort "busy hour ($N1H req/1h > 15) — pick a quiet hour or get user ok"
live=$(python3 -c "import json;print((json.load(open('$RING')).get('live') or {}).get('state'))")
[ "$live" = "idle" ] || abort "engine not idle (state=$live)"
echo "engine idle: ok"

echo "[preflight] drift baseline (3x 16-token probes) ..."
bash scripts/prod-drift.sh 3 "pre-${LABEL}" || abort "drift pre-flight failed"

echo "[replay] phases: $PHASES -> $OUT"
CORPUS="data/corpora-qwen.json"
[ -f "$CORPUS" ] || abort "corpus file missing: $CORPUS (run: python3 scripts/corpus-generator.py --out $CORPUS)"
sha1sum "$CORPUS"
IFS=',' read -ra PH <<EOI
$PHASES
EOI
for ph in "${PH[@]}"; do
  echo "--- phase $ph ---"
  python3 scripts/prod-vllm-replay.py --endpoint "$EP/v1" --model local-model \
    --api-key "$KEY" --mode "$MODE" --corpus "$CORPUS" --phase "$ph" \
    --concurrent 4 --max-out 64 --out "$OUT" \
    || abort "replay phase $ph failed"
  sleep 2
done

echo "[post] engine-side ring harvest (the engine's OWN per-request records) ..."
curl -s --max-time 25 -H "Authorization: Bearer $KEY" "$EP/metrics?requests=all" \
  > "data/replay-ring-${LABEL}-${TS}-post.json" \
  && echo "  -> data/replay-ring-${LABEL}-${TS}-post.json"

echo "[post] drift check (3x 16-token probes) ..."
bash scripts/prod-drift.sh 3 "post-${LABEL}" || abort "drift post-flight failed"
echo "DONE: $OUT"
echo "next: scripts/diff-replays.py <before.jsonl> $OUT"
