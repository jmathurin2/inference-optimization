# Production vLLM audit — Qwen3.8-27B-NVFP4 @ 192.0.2.41:30000 (2026-08-27, updated 08-28)

Question (user): is the prod setup optimal for max tokens / concurrency / speed — **speed
especially**? Originally derived from the live view (`/v1/models`, `/metrics`, no root on
the box). `data/prod-metrics-snapshot-1.txt` is the frozen metric source (8.6 h window since
restart); `data/prom-snapshot-20260827-160153.txt` is the 7d/24h Prometheus axis (08-28).

> **08-28 update.** Gaps G1–G4 all closed with user-supplied data (Prometheus location,
> LXC-101 access + full engine cmdline, planned post-bench restore, client-side
> `max_tokens` ownership). The cross-checks produced **three substantive revisions**:
> 1. **The KV pool is structurally saturated, not reservation-pressured.** `--max-num-seqs 4`
>    × mean 52.8k-token request ≈ **211k > 184k pool** at 4 full slots; 7d
>    `kv_cache_usage_perc` max = **1.0**; preemptions 6,257/7d ≈ 1.3/request (chronic,
>    matches the 8.6 h window's 829). Pool *expansion* (08-27 lever 4,
>    `--kv-offloading-size`) is now the **primary** lever.
> 2. **The `max_tokens` histogram was misread on 08-27** ("75% reserve 50k–100k" was a
>    cumulative-bucket mis-read). Measured: **21.8% of requests reserve >100k** max_tokens
>    (140/643) vs a **p99 generation of 4,755 tok** — the reservation is ≈76× realized,
>    and realistic.
> 3. **`max_model_len 160000` is NOT over-provisioned — revised.** **17.9% of requests
>    carry prompts > 100k** (115/643 in (100k, 160k]) — real W-class long-context demand.
>    Do **not** shrink below 128k without the long-context owners' sign-off; keep 160k.
>    Spec-decode identity confirmed as **MTP×3 native** (§1) ⇒ a DSpark switch is a *method
>    swap* with a measured cost (≤1 slot, ≤~120k ctx) ⇒ **HOLD** (lever 5).
> Levers are renumbered accordingly (§4).

## 1. Engine fingerprint (verified from the LXC-101 cmdline, 08-28)

Source: engine cmdline pulled read-only via `ssh <proxmox-host> → pct exec 101` (closed
old gap G2), cross-checked against `vllm:cache_config_info` + the metric schema.

| field | value | verdict |
|---|---|---|
| host/topology | `.41` "Ultra" = **Proxmox LXC 101** on host `.40`; vLLM in a docker container, socat 127.0.0.1:8000 → .41:30000 | config of record: `/root/vllm/docker-compose.yaml` (LXC 101) |
| LXC 101 resources | 32 cores, **200 GiB memory, swap 0** (host 256 G) | lever-1 (offload) sizing basis |
| model / quant | `/models/Qwen3.8-27B-NVFP4` served as `local-model`, `--quantization compressed-tensors` | ✓ model of record |
| max_model_len | **160000** | **NOT over-provisioned** — 17.9% of prompts >100k (§3-C, revised) |
| slots | **`--max-num-seqs 4`** | hard ceiling; 7d max running = **4** (peak hits it) |
| prefill slices | **`--max-num-batched-tokens 4096`** | conservative; TTFT A/B candidate (lever 6) |
| KV dtype | **fp8** (`--kv-cache-dtype fp8`) | ✓ (2× token KV) |
| mem util | **0.97** | at ceiling |
| block / pool | 1600 × **115** = **184k-token KV pool** | **binding constraint** (§3-A) |
| scheduling | `--scheduling-policy priority` | clients don't set priority → single class (inert today) |
| prefix cache | on (sha256) | measured 79.6–82% ✓ |
| KV offloading | **none configured** — no `--kv-offloading-size` flag; cache_config `kv_offloading_backend=native`, `num_cpu_blocks=None` | backend present ⇒ lever 1 is a **new flag, sized restart** |
| speculative decode | **`{"method":"mtp","num_speculative_tokens":3}`** — native MTP head, γ=3, **not** a third-party draft | old G2 closed; 1.62–1.65 tok/step stable over window (§3-B) |
| reasoning / tools | `--reasoning-parser qwen3`, `--enable-auto-tool-choice`, `--tool-call-parser qwen3_coder` | thinking/tool-calls already parsed; clients still control binary `enable_thinking` |

## 2. Workload profile

Window: 8.6 h since the restart at **process_start epoch 1.787831e9 s = 2026-08-27
11:49:36 UTC (06:49:36 CDT)** — matches the user-reported restart minute 11:48:24 (~72 s,
TZ-label off by ~5 h); a planned **production restore to Qwen3.8-27B-NVFP4 after the
Flash-Next bench** (deliberate, no crash, no scheduler). Since restart (user read, 08-28
12:10 CDT): **696 requests — 650 stop / 46 length (6.6% length-stop**, consistent with the
window's 7.2%).

| measure | 8.6 h window @ snapshot | steady-state (Prom 24h/7d, 08-28) |
|---|---|---|
| requests | 643 (stop 92.5% / length 7.2% / error 0%) | bursty: burst-hour ~75 req/h; 24h ≈ 29–35k gen tok/h ≈ 9.7 tok/s wall average |
| prompt/request | mean **52.1k** (33.5M total; 80.2% cache) — **p50 50.1k, p90 100k, p99 100k+; 17.9% (115/643) prompts > 100k** | prefix 79.6% hit 24h ✓ |
| generation/request | mean **711** — p50 450, p90 1,792, **p99 4,755; window max ≈ 10k** | gen 836.6k tok / 24h |
| `max_tokens` reserved | mean **54.2k** (34.86M/643) — **>100k: 140 (21.8%)**, (20k,50k]: 366 (56.9%), (50k,100k]: 21 (3.3%), ≤20k: 116 (18.0%) | ⇒ reservation ≈ **76× realized** (711) |
| TTFT | mean **4.39 s** — p50 1.2 s, p90 5.9 s, **p99 70 s** | 24h avg 4.38 s ✓ |
| ITL (decode) | mean **0.0346 s/token ≈ 29 t/s/stream** — p50 0.038, p90 0.048, p99 0.21 s | 24h 0.0333 s ⇒ 30 t/s ✓ stable |
| queue | mean **0.75 s** — p50/p90 0.3 s, **p99 25.1 s** | 24h 0.65 s ✓ |
| e2e | mean **13.6 s** — p50 7.3 s, p90 32.7 s, **p99 109 s** | 24h 15.4 s |
| concurrency | ≈ 2.9 concurrent during burst hours (e2e-minutes basis; window estimate) | 7d max **running 4** (ceiling), **waiting 8**; 9h read user: 3; overnight ≈ 0 |
| KV pool | (gauge 0 at snapshot instant) | **7d max 100%** — saturated |
| preemptions | **829 / 643 req = 1.3/request** | **6,257 / 7d ≈ 1.3/request (chronic)** |
| spec (MTP×3) | pos0/1/2 accept 69.3/52.1/41.7%; 1.62 tok/step | 24h 520.9k acc / 315.9k drafts = **1.65 tok/step** ✓ |
| prefill compute | 6.5M local-computed tokens (20% of prompt total) | |

**Shape:** long-context agent loops (p50 prompt 50k, 18% past 100k), short answers
(~700 tok median 450), **bursty in working hours** (overnight ≈ idle), nothing
interactive-bound.

## 3. Diagnosis (revised 08-28)

The GPU side is near-optimal (fp8 KV, 0.97, prefix ~80%, MTP×3 spec, ~135 t/s-in prefill).
The losses are shape mismatches between a **fixed 184k-token pool** and a **4-slot,
long-prompt, bursty** workload:

### A. Structural KV-pool saturation (dominant loss — revised)
Mean request footprint = 52.1k prompt + 0.7k gen ≈ **52.8k tok**. At `--max-num-seqs 4`,
saturated demand ≈ **4 × 52.8k ≈ 211k tok > 184k pool** ⇒ once 4 slots converge mid-burst,
eviction is *unavoidable even with perfect admission*. The 100k–160k prompt tail (17.9% of
requests) can push simultaneous demand toward **~400k tok**. Evidence:
`kv_cache_usage_perc` max **1.0** (7d), **6,257 preemptions / 7d**, queue **p99 25 s**,
**TTFT p99 ~70 s** (≈ a full ~100k prompt re-prefill after eviction — the p99 prefill is
45 s). Paged KV allocates on demand, so the 100k+ `max_tokens` reservations are not the
primary preemption driver — they are the *admission squeeze* (queue) and the unrealized
worst-case (4 live monster gens = 400k tok of pool consumption). **Fix: expand the
effective pool (lever 1).** 08-27's "100k reservations vs 184k pool" framing is hereby
superseded by this.

### B. Spec decode = MTP×3 (identity confirmed) — 1.62–1.65 tok/step
The `{"method":"mtp"}` config means the draft is the model's **native MTP head**, not a
swappable sidecar — the 08-27 "which draft?" question (old G2) is moot. Cascade
69/52/42% per position = MTP quality on this workload; net **≈1.62× the single-step rate**
(window) / 1.65× (Prom 24h) ⇒ stable regime. Any speed upgrade here is a **method swap**
(e.g. `mtp` → DSpark-served draft). Measured operating point of DSpark on this exact
family + 5090 (user bench): **~116–123k ctx at `max_running_requests=1`** ⇒ trading the 4
slots and the 160k window for a per-stream gain; the 08-20 auto-promote gate failed 1/2
precisely because it does not lift the concurrency ceiling; the ~120k ctx operating point
would also clip the 18% >100k-prompt tail. **HOLD** — re-price after levers 1–3 (lever 5).

### C. `max_model_len 160000` carries real demand (revised — do NOT shrink)
p90/p99 prompt ≈ **100k**, and **115/643 requests sit in (100k, 160k]**. A 96k cap would
hard-break 17.9% of traffic; a 128k cap must not clip the (100k, 160k] tail (not
measurable without a finer histogram — treat as risky). Pool size is mem-util-driven
(orthogonal to max_model_len), so shrinking buys no pool and costs tail traffic. The only
residual value is accidental-request protection, which the clients can self-impose.
**Verdict: keep 160k.** (08-27's "2.5× over-provisioned" verdict is withdrawn.)

## 4. Ranked levers (renumbered 08-28)

| # | lever | where | est. effect | risk / notes | status |
|---|---|---|---|---|---|
| **1** | **`--kv-offloading-size 64` + `--enable-cumem-allocator` + `--gpu-memory-utilization 0.97`→`0.98`** (Window-5 delta (W5 — 2026-08-28): the three W4 components PLUS `shm_size 512m` → `70g`, derived over four boot-measured failures (W1 argparse; W2 validation; W3 pool 5.77<5.97; W4 /dev/shm cap — W4 also PASSED the pool it unlocked, measured 6.08 GiB): value is a **float in GiB** only — `64g` crash-looped, window 1; offloading requires the cumem allocator co-enabled or validation rejects it — window 2; the cuMem path carries ≈0.20 GiB extra GPU-side profile overhead at the same gmu → measured `Available KV cache memory: 5.77 GiB` < `5.97 GiB` needed for 160000 max-len — window 3, log line, independently confirming §2's KV ≈5.97 GiB plan. **Rejected,** logged: `--max-model-len 153600` (clips the prod prompt tail — 17.9% of prompts >100k; re-opens the 08-28 keep-160k precision verdict) and offload `64→32` (shortfall is GPU-side profile overhead, not CPU buffer size); the `expandable_segments` env line is inert under cumem and stays) — native offload backend is the image default | engine (1 restart) | **kills the structural preemptions**: deficit at 4 full slots ≈ 27k tok mean, ≈216k tail; at the pool's measured ≈60 KiB/tok fp8, 64 GiB ≈ ~1M-token CPU page (≈7× the pool), i.e. 8–46× the deficit | 64 GiB = 32% of LXC-101 RAM (200 G) with **swap 0** (settled); single restart. **Paid cost (W4):** VRAM margin ≈3.0 → ≈2.7 GB static (= +0.32 GiB pool headroom bought at 0.98 against the cuMem path's 0.20 GiB overhead — explicit, verified at boot + by T24 counters· W4-corrected S1 check step 7: region is resident tmpfs. MemFree 177 → ≈113 G post-boot. /dev/shm ≈69 G used) | **PRIMARY — ready**; bundle with a window; re-measure kv_pct peak < 0.9 after — **LANDED 08-28 22:07 CDT (window 5 of 5; compose `84d7c207…`): S1 PASS (15-min stable; MemFree 113 G; /dev/shm 64/70 G); two gated 21/21 post-runs: G1 p95 TTFT −4.6%/−13.2%, G3 PASS both; G2 single-round fails confined to T5b 4-wide parallel phase, non-deterministic cross-run → owner judgment: variance-dominated, not judged a regression; T5b phase-mean elevation (1.93/2.61 vs 1.52) folded into the T24 read; T0 23:46 CDT, T24 fires 08-28 ≈23:48—00:06** |
| **2** | `max_tokens` cap **8–16k** app-side (dsh fill-the-window class + Hindsight 20–40k → 16k; Hermes already 8192) + `finish_reason=length → retry ×2` | app (zero GPU change) | removes the 140 >100k + 21 (50k,100k] reservations (25% of reqs): killer monster-gen exposure (4× 100k gen = 400k pool-consumption tail), API hygiene, mean reservation 54.2k → ~8–12k | none to engine; ~6.6% length-hits are the ≤5k class (p99 gen 4.8k) → retry +<1% compute; preemption **fallthrough** is only marginal (structural §3-A) — do not expect it here | **owner: Homelab (wiring) — verify via histogram tail (§5)** |
| **3** | `--max-num-seqs 4 → 8` **after** offload lands (A/B) | engine (restart) | the true concurrency lever: 4 → up-to-8 concurrent; wall burst ~53k tok/h → ~80–100k tok/h (non-interactive agent loops tolerate per-stream ITL stretch 30 → ~15–18 t/s) | per-stream speed halves vs concurrency — a deliberate trade for this workload; A/B with ITL p99 check | option, user call after #1 |
| **4** | **keep `--max_model_len 160000`** — no change, no dsh `contextWindow` move | — | avoids clipping the 17.9% >100k-prompt tail | 08-27 "shrink to 96–128k" **withdrawn** (§3-C) | closed |
| **5** | MTP → DSpark NVFP4 **method swap** (same sidecar family) | engine (restart) | single-stream-focused speed only | **cost: slots 4 → 1 (−75% ceiling), ctx ≤ ~116–123k vs 160k** (clips the >100k tail); user 08-20 gate failed 1/2 | **HOLD** — re-price after 1–3 if per-stream speed still binds |
| **6** | `--max-num-batched-tokens 4096 → 8192/16384` A/B | engine (same restart) | bigger prefill slices ⇒ lower TTFT tails on long prompts | slightly shrinks KV pool (activation mem) — measure pool block-count delta before committing | low priority; same window |

Explicitly **not** recommended: sliding-window (loses agent-history context), dropping fp8
KV (already best), raising gpu_mem (already 0.97), 2-GPU placement (GPU1 5060 Ti is the
test rail — the FT variant is a separate program, sister folder `free-token-research/`).

**Expected combined state after #1 + #2 (+ #3 if adopted):** preemptions ≤ ~5% of requests
(vs 1.3/request), queue < 0.15 s mean / < 2 s p99 (vs 0.75/25), TTFT p99 < 10 s (vs ~70),
concurrency at the 4-slot ceiling in bursts (2.9 observed → 3.5–4; 6–8 with #3), per-stream
ITL ≈ 29–30 t/s held (MTP 1.62×), kv usage peak < 0.9, wall burst throughput +~30–50%.
The per-stream "speed" ask resolves to: queue/TTFT tails go away with #1; raw per-stream
decode is MTP-bound and only lever 5 moves it (and only for single-stream-focused use).

## 5. Verification protocol (when the changes land)

1. Baselines frozen: `data/prod-metrics-snapshot-1.txt` (8.6 h window) and
   `data/prom-snapshot-20260827-160153.txt` (7d/24h Prom axis).
2. After each change: re-run `scripts/prod-metrics-snapshot.sh` AND `scripts/prom-snapshot.sh`;
   diff against the baselines. Do **not** judge a change from a single pull — the counters
   decrement at restarts.
3. Pass/fail reference (24 h post-change):

| metric | baseline | expected after #1 (offload) | expected after #2 (cap) |
|---|---|---|---|
| preemptions / request | 1.3 | **≤ ~0.2** | marginal (structural) |
| queue mean / p99 | 0.75 s / 25.1 s | < 0.15 s / < 2 s | n/a |
| TTFT mean / p99 | 4.4 s / ~70 s | ~4 s / < 10 s | n/a |
| kv usage peak (7d) | 1.0 | < 0.9 | n/a |
| ITL mean | 0.0346 s/tok | ~0.034 (held) | n/a |
| max_tokens histogram | 140 req >100k; mean 54.2k | n/a | **>100k → ≈0**; mean → ~8–12k |
| concurrency (burst) | 2.9 obs / 4 ceiling | 3.5–4 | n/a |

4. Plus one 16-token completion probe for drift (gate ≤10%), same pattern as
   `free-token-research/scripts/prd-liveness.sh` (built in as pre/post-flight of the
   replay wrapper, `scripts/prod-drift.sh`).

5. **Request-side replay harness (frozen, lever-verifiable — built 08-28).**
   Replays the 2026-08-02 T-cell structure (`free-token-research/scripts/ttft_replay.py`)
   against prod as **Qwen-native text** — the original corpus was DSV4-Flash token IDs and
   does not transfer; the 08-02 llama.cpp numbers are structural reference only, so the
   **first labeled run of this harness IS the numeric baseline**:
   - Corpus: `data/corpora-qwen.json` (seed 20260828, pure function → byte-identical),
     sized at the measured **1.89 tok/word** (naive 1.35 came in ~30% short). Lengths
     **verified via prod `/tokenize`** — exact per-cell counts in
     `data/corpus-manifest-qwen.json` (T1/T2 30,914 · T3 31,802/32,590/32,601 ·
     T4 32,236/32,210 · T5 30,914/30,032 ×4 · T6 36,571).
   - Run: `scripts/prod-replay-bench.sh <label> [base,ins,parallel]` — pre-flight
     `/health` + model + **last-1h real requests < 15** (Prometheus) + 16-token drift;
     `max_tokens 64`, `temperature 0`, ≤ 4 concurrent (= prod slot ceiling); post-flight
     drift. Output: one JSONL line per cell with vLLM's own `usage.prompt_tokens`.
   - Compare: `scripts/diff-replays.py <before.jsonl> <after.jsonl>` — gates
     **G1** p95 TTFT(after) ≤ 1.25× before · **G2** no cell with TTFT and total both
     > +50% · **G3** zero stream failures.
   - Per-lever read-out: **#1 (offload)** — counter-side table above is primary;
     request-side, the T1/T3/T6 long-prompt TTFT *tails* flatten (no eviction-driven
     re-prefill); queue drops under the T5b parallel phase. **#3 (max-num-seqs 8)** —
     the T5b parallel phase is the ceiling test (ITL/queue under 4 concurrent).
     **#2 (client cap)** — not visible to this harness (replay itself is `max_tokens 64`);
     verified by the 24 h `max_tokens` histogram in the pass/fail table.
   - Same corpus for every before/after pair (sha pinned in the manifest); regenerating
     the corpus invalidates the baseline → re-run the pre-lever quiet-hour baseline.

## 6. Gaps / asks — all CLOSED 08-28
- **G1 (Grafana/Prometheus)** — closed. Not on .40/.41 (that's why :3000 404'd). Lives on
  **192.0.2.50**: Grafana **:3032** (container 3000→host 3032), Prometheus **:9090**
  `/api/v1/query` (native scrape of the vLLM target, up). Our 7d cross-check (our
  `scripts/prom-snapshot.sh`): max running **4**, max waiting **8**, kv max **1.0**,
  preemptions **6,257**, spec 1.65 tok/step — user's 9h read (max running 3) is a
  sub-peak window.
- **G2 (root @ 192.0.2.41)** — closed without direct root: `.41` = **LXC 101** (Proxmox).
  Path: `ssh <proxmox-host>` → `pct exec 101` (used read-only: status/config). Full
  cmdline + LXC sizing + compose path captured in §1.
- **G3 (counter reset trigger)** — closed: deliberate production restore to
  Qwen3.8-27B-NVFP4 **after the Flash-Next bench** (planned, no crash, no scheduler).
  Epoch arithmetic in §2.
- **G4 (spec counters undercounted)** — closed as semantics, not a bug: identity is the
  native MTP counters; the 24h (Prom) vs window ratios agree (1.65× vs 1.62× ⇒ stable
  regime); the ITL-sample count (176k) < realized generation tokens (457k) is first-token /
  non-spec / re-observe-window under-observation in the metric family. **Action:** latency
  claims anchor on the e2e/queue/TTFT histograms (fully authoritative) first and on the ITL
  mean second.
- **Pending (user-owned):** #2 client `max_tokens` wiring (Homelab); a maintenance window
  for #1 (+ optional #3/#6 A/B in the same restart). DSpark (#5) stays on hold per the
  08-20 gate until re-priced post #1–#3.
