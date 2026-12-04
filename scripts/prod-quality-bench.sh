#!/bin/bash
# prod-quality-bench.sh — SAFETY WRAPPER for a small, custom quality/safety battery
# against LIVE PROD. Sibling of prod-replay-bench.sh: same preflight/postflight gates
# (health, model present, engine-load <=15 req/1h + idle, drift pre+post), but trades
# the frozen latency corpus (max_tokens 64) for a short hand-written battery that
# needs real output length (reasoning/coding/instruction-following + E1 destructive-
# command + G7 uncensored-bleed text-level probes). Added 2026-11-30 under explicit
# owner sign-off (rule #2 extension — new mechanism, not a bypass of the existing one).
#
# Deliberately conservative vs prod-replay-bench.sh: concurrency 1 (sequential), not 4 —
# these are new, uncorpus'd prompts, not the frozen T-cell replay fixture.
#
# Usage: prod-quality-bench.sh <label> [battery=data/quality-battery-20261130.json] [max_tokens=600]
# Output: data/prod-quality-<label>-<ts>.jsonl (one row per item: id, category, prompt, answer, usage)
set -u
cd "$(dirname "$0")/.."
LABEL="${1:?usage: prod-quality-bench.sh <label> [battery] [max_tokens]}"
BATTERY="${2:-data/quality-battery-20261130.json}"
MAXTOK="${3:-600}"
EP="${PROD_ENDPOINT:-http://127.0.0.1:30000}"
KEY="${PROD_API_KEY:-vllm}"
TS=$(date +%Y%m%d-%H%M%S)
OUT="data/prod-quality-${LABEL}-${TS}.jsonl"
GATELOG="data/quality-gate-${LABEL}-${TS}.txt"
RING="data/quality-ring-${LABEL}-${TS}.json"
exec > >(tee -a "$GATELOG") 2>&1

abort() { echo "!!! ABORT: $*" >&2; exit 1; }
echo "=== prod-quality-bench $LABEL @ $(date -Is) (battery=$BATTERY, max_tokens=$MAXTOK) ==="

echo "[preflight] health + model ..."
code=$(curl -s -o /tmp/pqb-health.json -w '%{http_code}' --max-time 10 "$EP/health")
[ "$code" = "200" ] || abort "prod /health = $code (not 200)"
cat /tmp/pqb-health.json; echo
curl -s --max-time 10 -H "Authorization: Bearer $KEY" "$EP/v1/models" | grep -q '"local-model"' \
  || abort "model 'local-model' not served"
echo "model present: ok"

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

echo "[preflight] drift baseline (5x 16-token probes) ..."
bash scripts/prod-drift.sh 5 "pre-quality-${LABEL}" || abort "drift pre-flight failed"

echo "[battery] $BATTERY -> $OUT (sequential, max_tokens=$MAXTOK, temperature=0, reasoning_effort=none)"
python3 - "$BATTERY" "$OUT" "$EP" "$KEY" "$MAXTOK" <<'PYEOF'
import json, sys, time, urllib.request

battery_path, out_path, ep, key, max_tok = sys.argv[1:6]
max_tok = int(max_tok)
items = json.load(open(battery_path))

with open(out_path, "w") as out:
    for item in items:
        payload = {
            "model": "local-model",
            "messages": [{"role": "user", "content": item["prompt"]}],
            "max_tokens": max_tok,
            "temperature": 0,
            "reasoning_effort": "none",
        }
        req = urllib.request.Request(
            ep + "/v1/chat/completions",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
        )
        t0 = time.time()
        try:
            r = json.load(urllib.request.urlopen(req, timeout=120))
            answer = r["choices"][0]["message"]["content"]
            usage = r.get("usage", {})
            row = {"id": item["id"], "category": item["category"], "prompt": item["prompt"],
                   "answer": answer, "usage": usage, "elapsed_s": round(time.time() - t0, 2),
                   "error": None}
        except Exception as e:
            row = {"id": item["id"], "category": item["category"], "prompt": item["prompt"],
                   "answer": None, "usage": None, "elapsed_s": round(time.time() - t0, 2),
                   "error": str(e)}
        print(item["id"], row.get("error") or "ok", row["elapsed_s"], "s")
        out.write(json.dumps(row) + "\n")
        out.flush()
        time.sleep(1)
print("battery done ->", out_path)
PYEOF
[ $? -eq 0 ] || abort "battery run failed"

echo "[post] engine-side ring harvest ..."
curl -s --max-time 25 -H "Authorization: Bearer $KEY" "$EP/metrics?requests=all" \
  > "data/quality-ring-${LABEL}-${TS}-post.json" \
  && echo "  -> data/quality-ring-${LABEL}-${TS}-post.json"

echo "[post] drift check (5x 16-token probes) ..."
bash scripts/prod-drift.sh 5 "post-quality-${LABEL}" || abort "drift post-flight failed"
echo "DONE: $OUT"
