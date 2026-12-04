#!/usr/bin/env python3
"""corpus-generator.py — frozen prod-replay corpus (Qwen3.8-27B, text mode).

Pure deterministic function of SEED: byte-identical output on every run.
Recreates the 2026-08-02 TTFT cell structure (T1-T6) as TEXT, because the
original corpora.json token IDs belong to the DSV4-Flash tokenizer and do
not transfer to prod vLLM's Qwen3.8-27B tokenizer.

Cells (targets verified against /tokenize; actuals in data/corpus-manifest-*.json):
  P_A            ~30,000 tok  agent conversation (system + 40 tool-loop turns)
  P_B            ~30,000 tok  DISTINCT conversation (different repo/hosts)
  TAIL1/2/3      ~500/1,000/1,500 tok turn continuations
                 (P_A+TAILk cell lengths 30,500 / 31,000 / 31,500 = original cell lengths)
  P_A_edit10k    P_A with a correction block spliced at ~token 10k (total ~30,500)
  P_A_edit25k    same, spliced at ~token 25k
  P_A_ins5k      P_A with a ~5,000 tok mid-conversation insert (total ~35,000)

Same corpus text in every before/after run makes deltas comparable across
lever changes; vLLM reports exact prompt_tokens in `usage` on each request.

Usage: python3 corpus-generator.py --out /path/corpora-qwen.json [seed]
"""
import argparse, hashlib, json, random

SEED_DEFAULT = 20260828
TOKENS_PER_WORD = 1.89  # measured vs vLLM /tokenize on generated segment (see corpus manifest)

DOMAIN = {
    "modules": ["kv-cache", "scheduler", "prefix-store", "block-manager", "attention",
                "mma-kernel", "paged-allocator", "stream-coordinator", "priority-queue",
                "spec-decoder", "mtp-head", "prefix-hash", "radix-index", "gpu-pool",
                "cpu-offload", "transfer-worker", "batch-builder", "sampling-layer"],
    "hosts": ["gateway-01", "gateway-02", "edge-cn1", "edge-us2", "storefront-api",
              "billing-core", "search-svc", "notif-hub", "auth-svc", "ingest-relay"],
    "ops": ["resized", "evicted", "promoted", "demoted", "re-queued", "re-fetched",
            "recompiles", "spilled", "restored", "coalesced", "fragmented", "defragged"],
    "obs": ["latency tail degraded", "queue depth spiked", "hit ratio dropped",
            "memory watermark warning", "contention on the pool", "retry storm observed",
            "decode batch starved", "prefill slice undersized", "tail p99 breached SLO",
            "eviction churn detected", "cache admission stalled", "decoding stalled on peer wait",
            "recompute fallback engaged"],
}

def _bank(key, rng, n):
    pool = DOMAIN[key]
    return [pool[rng.randrange(len(pool))] for _ in range(n)]

def _para(rng, lead, ns):
    w = []
    for _ in range(ns):
        w += [rng.choice(DOMAIN["modules"]), rng.choice(DOMAIN["hosts"]),
              rng.choice(DOMAIN["ops"]), rng.choice(DOMAIN["obs"])]
    return f"{lead} " + " ".join(w)

def conversation(rng, name, target_words, code_freq, repo):
    out = []
    out.append(f"SYSTEM: You operate {repo}. Reply with tool calls; keep state in working memory; "
               f"prioritize p99 latency. Tools: search, read_file, run_query, log_tail, grep_repo. "
               f"Session id {name}-{rng.randrange(10**6)}. Protocol: plan -> call -> observe -> revise. "
               "ALL FOLLOWING CONTENT IS A SYNTHETIC BENCHMARK CORPUS (deterministic, seeded).")
    t = 0
    while len(" ".join(out).split()) < int(target_words * 0.99):
        t += 1
        mod = rng.choice(DOMAIN["modules"]); h = rng.choice(DOMAIN["hosts"]); ob = rng.choice(DOMAIN["obs"])
        out.append(f"USER (turn {t+1}): investigate why {mod} on {h} started misbehaving at 02:1x. "
                   f"Recent windows: p99 up, retries up. Focus on the last 3 deploys.")
        out.append(_para(rng, f"ASSISTANT plan {t+1}:", 44))
        out.append(f"TOOL CALL: run_query(service={h}, view=latency_p99, window=4h) "
                   f"AND grep_repo(term='{mod}', scope=deploy/).")
        dur = rng.randrange(120, 900)
        out.append(_para(rng, f"OBSERVATION ({dur}s read):", 60))
        out.append(_para(rng, f"OBSERVATION detail: {ob};", 46))
        if t % code_freq == 0:
            out.append("CODE EXCERPT (reproduced from log):\n" +
                       "\n".join(f"  {i:04d}  {rng.randrange(2**31)}  {rng.choice(DOMAIN['modules'])} "
                                 f"{rng.choice(DOMAIN['ops'])}  delta={rng.randrange(1,9999)}"
                                 for i in range(24)))
        out.append(f"REVISION: tighten the probe for {mod}; next window 45 min; "
                   f"note correlation with {rng.choice(DOMAIN['hosts'])}.")
    return "\n\n".join(out)

def sized_tail(rng, name, target_words):
    out = [f"USER (follow-up): extend the probe window and check "
           + " ".join(_bank("hosts", rng, 8)) + " for cascade effects; "
           + "also pull the second dataset (billing-core p99) into every correlation."]
    while len(" ".join(out).split()) < target_words:
        out.append(_para(rng, f"analysis step {len(out)} for {name}:", 72))
    return "\n\n".join(out)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("seed", nargs="?", type=int, default=SEED_DEFAULT)
    a = ap.parse_args()
    rng = random.Random(a.seed)

    P_A = conversation(rng, "pkt-alpha", int(30000 / TOKENS_PER_WORD), 7,
                       "repo-pkt (payment-kernel mesh)")
    P_B = conversation(rng, "pkt-beta", int(30000 / TOKENS_PER_WORD), 9,
                       "repo-frt (storefront-router)")

    TAILS = {f"TAIL{i}": sized_tail(rng, f"pkt-alpha-tail{i}", int(500 * i / TOKENS_PER_WORD))
             for i in (1, 2, 3)}

    def splice(text, at_frac, block):
        ws = text.split()
        i = int(len(ws) * at_frac)
        return " ".join(ws[:i]) + "\n\n" + block + "\n\n" + " ".join(ws[i:])

    P_A_edit10k = splice(P_A, 0.33,
        "USER CORRECTION (spliced at ~10k): disregard the earlier hypothesis window; the incident window "
        "is actually 03:40-04:05. Re-run all probes for that window and restate the findings.\n\n"
        + _para(rng, "assistant re-plan:", 150))
    P_A_edit25k = splice(P_A, 0.83,
        "USER CORRECTION (spliced at ~25k): also add the second dataset (billing-core p99) to every "
        "query above; restate the correlation with the " + rng.choice(DOMAIN["modules"]) + ".\n\n"
        + _para(rng, "assistant re-plan:", 150))

    ins = ["INSERTED CONTEXT (5k tok, mid-conversation): the following archived incident notes apply —"]
    i = 0
    while len(" ".join(ins).split()) < int(5000 / TOKENS_PER_WORD):
        i += 1
        ins.append(_para(rng, f"INCIDENT NOTE {i:02d}:", 180))
    P_A_ins5k = splice(P_A, 0.45, "\n\n".join(ins)
                       + "\n\nEND INSERTED CONTEXT. Resume the investigation where you left off.")

    corpora = {"P_A": P_A, "P_B": P_B,
               "P_A_edit10k": P_A_edit10k, "P_A_edit25k": P_A_edit25k,
               "P_A_ins5k": P_A_ins5k, **{k: v for k, v in TAILS.items()}}
    with open(a.out, "w") as f:
        json.dump(corpora, f)
    for k, v in corpora.items():
        print(f"  {k:12s} {len(v)//1024:5d} KiB  (~{len(v.split())/TOKENS_PER_WORD:7.0f} tok est.)")
    print("wrote", a.out, "seed", a.seed, "sha:",
          hashlib.sha256(json.dumps(corpora, sort_keys=True).encode()).hexdigest()[:16])

if __name__ == "__main__":
    main()
