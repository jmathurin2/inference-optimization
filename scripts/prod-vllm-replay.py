#!/usr/bin/env python3
"""prod-vllm-replay.py — T-cell workload replay against the prod serving engine.

Recreates the 2026-08-02 TTFT cell structure (T1-T6, "base"/"ins"/"parallel" phases from
ttft_replay.py) against any OpenAI-compatible serving endpoint; designed for
http://192.0.2.41:30000/v1 ('local-model'). The 08-02 token-ID corpus is DSV4-tokenizer
and does not transfer to Qwen, so prompts come from scripts/corpus-generator.py +
data/corpus-manifest-*.json.

Safety: max_tokens 64, temperature 0, sequential within a phase; the parallel phase
mirrors the prod slot ceiling. Run INSIDE a user-approved window / verified quiet hour
only (see scripts/prod-replay-bench.sh).

REPAIRED 2026-11-23 (W6). Three fixes; cells, phases, thresholds and the row schema are
otherwise unchanged:

 1. TTFT IS NOW THE FIRST NON-EMPTY CONTENT CHUNK. The original set ttft on the first SSE
    line of ANY kind, before testing for content. Engines that open the stream with a
    role/empty frame (Strata does) were therefore timed at ~20-40 ms regardless of prompt
    size: on a 31k cold prefill it reported 0.01-0.04 s where the engine's own first-token
    figure was 6.25 s. That made the G1 p95 TTFT gate in scripts/diff-replays.py pass
    trivially for any arm. `ttfb_ms` (first frame of any kind) is now recorded alongside
    so the two can never be conflated again.
 2. --mode chat|text. Strata serves /v1/chat/completions, /v1/messages and /v1/responses
    but NOT /v1/completions (404). Chat mode sends the corpus text as a single user
    message; the corpus BYTES are untouched (rule #5 fixture), but the chat template adds
    a constant wrapper (measured: 52 tokens on this model), so `mode` is recorded in every
    row and diff-replays.py refuses to compare runs taken in different modes.
 3. --api-key / Authorization header (prod has api_key enabled; without it every call 401s).

Usage:
  python3 prod-vllm-replay.py --endpoint http://192.0.2.41:30000/v1 \
      --model local-model --corpus data/corpora-qwen.json \
      --phase base --out data/prod-replay-<label>-<ts>.jsonl [--max-out 64] [--concurrent 4]
"""
import argparse, json, sys, time, concurrent.futures as cf, urllib.request

def post(url, payload, key=None, timeout=1800):
    body = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=body, headers=headers)
    t0 = time.perf_counter(); ttft = None; ttfb = None; usage = None; n_chunks = 0
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            line = line[5:].strip()
            if line == "[DONE]":
                break
            try:
                d = json.loads(line)
            except Exception:
                continue
            if ttfb is None:
                ttfb = time.perf_counter() - t0      # first frame of ANY kind (diagnostic)
            try:
                if d.get("usage"):
                    usage = d["usage"]
                for ch in d.get("choices", []):
                    delta = ch.get("delta") or {}
                    # A reasoning model emits its thinking as `reasoning_content` deltas
                    # BEFORE any `content`. Those are real generated tokens, so the first
                    # one of either kind is the true time-to-first-token. Counting only
                    # `content` (as this driver did between the first W6 repair and
                    # 2026-11-24) reports ttft=None whenever the whole max_tokens budget
                    # goes to thinking -- which is exactly what happened to every cell of
                    # the first 120g baseline at max_tokens 64.
                    think = delta.get("reasoning_content") or ""
                    piece = delta.get("content") or ch.get("text") or ""
                    if (piece or think) and ttft is None:
                        ttft = time.perf_counter() - t0
                    if piece:
                        n_chunks += 1
            except Exception:
                pass
    total = time.perf_counter() - t0
    return dict(ttft_ms=(ttft * 1e3) if ttft else None,
                ttfb_ms=(ttfb * 1e3) if ttfb else None,
                total_ms=total * 1e3,
                n_stream_chunks=n_chunks, usage=usage or {})

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", default="http://127.0.0.1:30000/v1")
    ap.add_argument("--model", default="local-model")
    ap.add_argument("--api-key", default="ollama")
    ap.add_argument("--reasoning", default="none", choices=["none", "default"],
                    help="none = suppress thinking so the cells measure the serving path "
                         "and actually answer; default = leave the model's own effort")
    ap.add_argument("--mode", default="chat", choices=["chat", "text"],
                    help="chat = /v1/chat/completions (what prod serves); "
                         "text = /v1/completions (vLLM-era)")
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--phase", required=True, choices=["base", "ins", "parallel"])
    ap.add_argument("--max-out", type=int, default=64)
    ap.add_argument("--concurrent", type=int, default=4)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    C = json.load(open(a.corpus))

    cells = {
        "base": [("T1", "cold_P_A", ["P_A"]),
                 ("T2", "exact_resend_P_A", ["P_A"]),
                 ("T3", "agent_turn_1", ["P_A", "TAIL1"]),
                 ("T3", "agent_turn_2", ["P_A", "TAIL2"]),
                 ("T3", "agent_turn_3", ["P_A", "TAIL3"]),
                 ("T4", "edit_at_10k", ["P_A_edit10k"]),
                 ("T4", "edit_at_25k", ["P_A_edit25k"]),
                 ("T5a", "thrash_P_A_r0", ["P_A"]), ("T5a", "thrash_P_B_r0", ["P_B"]),
                 ("T5a", "thrash_P_A_r1", ["P_A"]), ("T5a", "thrash_P_B_r1", ["P_B"])],
        "ins": [("T6", "prime_P_A", ["P_A"]), ("T6", "insert_5k", ["P_A_ins5k"])],
        "parallel": [("T5b", "par_A_r0", ["P_A"]), ("T5b", "par_B_r0", ["P_B"]),
                     ("T5b", "par_A_r1", ["P_A"]), ("T5b", "par_B_r1", ["P_B"]),
                     ("T5b", "par_A_r2", ["P_A"]), ("T5b", "par_B_r2", ["P_B"]),
                     ("T5b", "par_A_r3", ["P_A"]), ("T5b", "par_B_r3", ["P_B"])],
    }[a.phase]

    url = a.endpoint.rstrip("/") + ("/chat/completions" if a.mode == "chat"
                                   else "/completions")

    def run_one(tag, label, refs):
        text = "".join(C[r] for r in refs)
        if a.mode == "chat":
            payload = dict(model=a.model, messages=[{"role": "user", "content": text}],
                           max_tokens=a.max_out, temperature=0.0, stream=True,
                           stream_options={"include_usage": True})
            if a.reasoning == "none":
                # Verified on this engine: reasoning_effort "none" suppresses thinking
                # (28 -> 2 completion tokens, no reasoning_content), while
                # {"reasoning":{"enabled":false}} is silently ignored.
                payload["reasoning_effort"] = "none"
        else:
            payload = dict(model=a.model, prompt=text, max_tokens=a.max_out,
                           temperature=0.0, stream=True,
                           stream_options={"include_usage": True})
        base = dict(test=tag, label=label, prompt_chars=len(text), phase=a.phase,
                    mode=a.mode, reasoning=a.reasoning, model=a.model, ts=int(time.time()))
        try:
            r = post(url, payload, a.api_key)
        except Exception as e:
            row = dict(base, ttft_ms=None, ttfb_ms=None, total_ms=None,
                       n_stream_chunks=0, usage={}, error=f"{type(e).__name__}: {e}")
            print(json.dumps(row), file=sys.stderr)
            return row
        row = dict(base, ttft_ms=r["ttft_ms"], ttfb_ms=r["ttfb_ms"], total_ms=r["total_ms"],
                   n_stream_chunks=r["n_stream_chunks"], usage=r["usage"])
        if row["ttft_ms"] is None:
            row["error"] = "no content chunk in stream"
            print(json.dumps(row), file=sys.stderr)
        tt = row["ttft_ms"]; tot = row["total_ms"]
        print("  %-4s %-20s ttft=%s total=%s pt=%s" % (
            tag, label,
            ("%.2fs" % (tt / 1000)) if tt else "n/a",
            ("%.2fs" % (tot / 1000)) if tot else "n/a",
            (row["usage"] or {}).get("prompt_tokens")), file=sys.stderr)
        return row

    rows = []
    if a.phase == "parallel":
        with cf.ThreadPoolExecutor(max_workers=a.concurrent) as ex:
            rows = list(ex.map(lambda c: run_one(*c), cells))
    else:
        for c in cells:
            rows.append(run_one(*c))

    with open(a.out, "a") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n"); fh.flush()
    print("wrote", a.out, f"({len(rows)} cells)", file=sys.stderr)

if __name__ == "__main__":
    main()
