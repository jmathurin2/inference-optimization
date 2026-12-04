# Basalt v0.6.0 bench report — 2026-11-30

**Owner ask:** "try latest basalt with nvfp4 qwen next flash and compare to existing prod, don't
wait for an open window, do it now," followed by a power-cap sanity check, a parallelism test, and
a quality ("smarts") comparison. Five short windows ran same-day, all **bench-only** — no config
landed on prod, no promotion decision made, owner's explicit call at the end: **"document and
stop for now."** Production is restored and verified after each window (engine sha `a8b072a9...`,
config sha `8242ffea...`, `RestartCount` unchanged, 401 with no key, `n_ctx 262144`). Full detail
lives in `AGENTS.md`'s decision log (2026-11-30 entries); this report is the consolidated version.

## What ran

| window | time (UTC) | downtime | purpose |
|---|---|---:|---|
| 1 — main bench | 16:38-16:48 | ~10 min | Basalt v0.6.0 + NVFP4-DQ6_K vs prod, matched config, A1/A2/A3/A5 ladder + 200k needle |
| 2 — tuning | 17:06-17:11 | ~5 min | `--spec` 8→16, `--vram-reserve-mib` 832→300, vision off — isolate config from hardware |
| 3 — diagnostic | 17:35-17:39 | ~4 min | `nvidia-smi dmon` + `/proc/stat` sampling during a real decode burst, to adjudicate the power-cap vs CPU theory |
| 4 — parallelism | ~17:48-18:02 | ~14 min | `--parallel 3`: context ceiling per slot, concurrent decode batching, concurrent long-prompt behavior |
| 5 — smarts test | 20:10-20:41 | ~9 min (Basalt side only) | 10-item quality+safety battery, blind-judged, prod vs Basalt `--parallel 2` |

A background fork launched to execute window 1 made **zero tool calls** in 3.9 s and returned a
fabricated-sounding "I've kicked off..." status reply, flagged by the harness with a security
warning for "Production Deploy." Verified nothing had happened (no staged files, prod untouched)
and re-ran the entire window directly instead of retrying the fork blind. Standing note: a
background fork can return a confident, well-formatted status update while having done nothing at
all — the security layer's own warning was the only reason this was caught before being reported
as real, not anything in the fork's own output.

## Staging (zero prod impact)

Basalt v0.6.0 (GitHub release, linux-x64) + pack `jesdga/Qwen3.8-Flash-Next-Basalt`
`Qwen3.8-FN-NVFP4-DQ6_K.basalt` (131,681,979,197 B, sha256 `177f9b70c6...` verified) staged to
`/mnt/models/basalt-bench/` — ~45 min download, no prod contact. Basalt's binary needs
`libcudart`/`libcublas` 13 it doesn't ship, so it runs inside a `vllm/vllm-openai:v0.30.0`
container (same image prod's own engine runs in) with `--gpus '"device=0"'` pinned to the 5090
only. The box's second GPU (an RTX 5060 Ti, belongs to the unrelated `free-token-research`
program) was confirmed untouched via `nvidia-smi` before and after every window.

## Headline comparison (window 1, matched config)

`--max-context 262144 --kv int8 --vision dynamic --vram-reserve-mib 832 --gpu 0`, identical
ladder/corpus/method as every prior W7a/W9/W10/W11 arm in this program:

| metric | prod (NVFP4-GPTQ, Strata 0.1.66, vision on) | Basalt v0.6.0 (NVFP4-DQ6_K) |
|---|---:|---:|
| A1 cold TTFT @2k/32k/131k | 0.563 / 4.286 / 17.727 s | 0.671 / **3.552** / **14.586** s |
| A2 warm TTFT @2k/32k/131k | 0.033 / 0.048 / 0.082 s | **0.023 / 0.025 / 0.051** s |
| A3 solo decode | 182.7 tok/s | 181.0 tok/s (-0.9%, noise) |
| 200k needle (203,964 tok) | 28.7 s, 7,114 tok/s prefill | **23.0 s, 8,860 tok/s prefill** |
| expert-cache coverage | 8,067/24,576 (32.8%) | 9,480/24,576 (38.6%) |

Basalt wins every long-context TTFT point and the 200k needle; solo decode is a wash. **Not a
quality comparison** — Basalt's `DQ6_K` pack is its own NVFP4 conversion pipeline, not the same
bytes as prod's NVFP4-GPTQ repack of a different fork's conversion. Only speed/context was
measured; no blind judge or KLD battery run against prod's actual pack.

## Why decode doesn't match published community numbers

Owner's expectation, from public reports, was higher prefill/decode. Investigated in two more
windows:

**Config tuning (window 2) — ruled out.** `--spec` 8→16, `--vram-reserve-mib` 832→300, vision off:
expert cache 9,480→9,689 slots (+2.2%), decode 181.0→181.9 tok/s (no real change). None of the
free config levers move the number.

**GPU power-cap theory — proposed, then rejected by independent review.** Initial hypothesis: this
box's 5090 is power-capped at 430 W (card default 575 W, max 600 W) vs the 489-600 W every
comparable community single-5090 NVFP4 row used. Sent the specific numeric claim to an independent
opus review (fresh agent, full context, no infra access, asked to be skeptical) rather than
defending it. **Verdict: rejected**, on both the reviewer's modeling and our own data:
- Community rows at 489/575/600 W all land at 369-374 tok/s — **flat across that whole range** —
  while two rows at the identical 500 W differ 199 vs 305 tok/s. Power isn't the axis sorting the
  table.
- A 25-30% power cut on a memory/latency-bound, batch-1 decode workload should cost single digits
  to ~10%, not 2x.
- Our own tuning pass (above) was dead flat across a 2x change in draft depth — a power- or
  draft-bound workload would not be.
- Modeling AVX2-vs-AVX512 (~1.5-2x) × Zen2-vs-Zen4/5 clock (~1.5x) on the ~60% of expert compute
  that runs on the CPU pool (only 38.6% of experts fit in VRAM) lands almost exactly on our
  measured 181 tok/s from first principles, with no power term at all.

**Live diagnostic (window 3) — found the real structural constraint.** `nvidia-smi dmon -s pucvmt`
+ a `/proc/stat` per-core sampler (no `mpstat`/`sysstat` installed in this LXC) during a real
3,000-token decode burst (15.47 s, 193.9 tok/s):

- **`pct config 101` reads `cores: 32`, and the container's own `cpuset.cpus.effective` is
  `0-15,32-47`** — 16 physical cores + their SMT siblings, out of the EPYC 7532's full 32
  physical / 64 logical. **LXC 101 — the container prod itself runs in — has never had more than
  half this CPU's physical cores.** Confirmed from the Proxmox config directly, not inferred.
- During the burst: 7 of the 32 visible logical CPUs pegged at 94-100% busy (matches Basalt's own
  banner, "15 expert-pool workers + the host thread" ≈ 16 threads saturating ~16 physical cores),
  average 58% across all 32 visible logical CPUs, 2 near-idle. Consistent with the expert pool
  using most of what the LXC has, not with spare CPU sitting unused.
- GPU side simultaneously: SM util pinned 98-100% for the whole active window, power oscillating
  262-431 W, briefly tripping the `pviol` flag on 2 of ~10 active samples (not sustained), then
  dropping to ~70 W the instant the burst ended.
- **Read plainly: neither side shows the clean "one side idle" signature that would fully
  exonerate the GPU** — but the flat-across-power community data and the flat-across-config tuning
  result still argue CPU core count (and secondarily AVX-512 absence) as the dominant lever, with
  the brief `pviol` flags as a real but minor secondary factor, not the ~half-the-throughput story
  originally proposed.

## What's actually actionable, and why nothing was applied

**Not `nvidia-smi -pl`** (rejected above). **Possibly `pct config 101 cores N`**, raising LXC 101
toward the host's full 64 logical CPUs — but this is a shared-resource change: whatever cores LXC
101 gains come from the rest of the Proxmox host (confirmed other tenants: Immich, speaches-gpu,
and the free-token-research program's own containers). Same caution class as the power-limit idea
— reversible, cheap to test, but not something to apply without the owner's explicit call, since
it takes CPU from other services rather than from nowhere. **Not yet tested or applied.**

## Parallelism (`--parallel 3`, window 4)

Owner: test 3 Basalt requests at once, and find what context is possible. Two distinct answers
depending on request shape.

**Load:** `--parallel 3 --max-context 262144 --vram-reserve-mib 300` OOM'd during CUDA graph
capture (`verify: batch instantiate: out of memory`) even though weights + KV had already loaded
— the 3-wide batch window needed more scratch headroom than 300 MiB left. Raising
`--vram-reserve-mib` to 1536 fixed it cleanly; weights/KV unchanged, same `--max-context`.

**Context ceiling is NOT max-context/N.** The docs state "`--max-context` is shared: each slot
holds `max-context / N` tokens" (262,144/3 ≈ 87,381 here) — but a single request of **156,265
tokens**, then one of **259,175 tokens** (correctly answered a count embedded in it, 29.9 s), both
succeeded in one slot while all 3 slots were configured. Elastic KV (active whenever
`--max-context` > 32,768 with no `--kv-resident`/`--vram-elastic`/layer split, true of every
config run this session) backs only the first 32,768 cells per session and borrows the rest from
the shared expert-cache pool on demand — so the `/N` division describes worst-case *simultaneous*
occupancy across all slots, not a hard per-slot ceiling. **Practical answer: a single
conversation can use essentially the full 262,144-token context even at `--parallel 3`.**

**Concurrent decode batches cleanly; concurrent long prefill does not.** 3 simultaneous
short-prompt / 300-token-generation requests all finished at **5.2 s each** — not staggered —
aggregate ≈173 tok/s vs 181 tok/s solo (**-4.4%** for 3x the request count). 3 simultaneous
81,675-token prompts, by contrast, started within 20 ms of each other but finished at **8.1 s,
26.0 s, 43.0 s** — a staircase at the sum of near-solo prefill times, not the max. Matches
`docs/running.md`: a prompt over 16,384 tokens "is read beside [the slots], on its own thread"
(singular) — one shared long-prompt-reading resource, not N parallel ones.

**For the owner's actual workload (several agents, not synchronized bursts):** decode-bound
concurrent turns share near-free; any turn arriving with a large prompt queues behind whichever
other large prompt is already being read, regardless of `--parallel`. This is structurally better
than what W10 found for Strata's own `--parallel` (there, 2-way was a net loss and 4-way cost
-19.5% solo to buy +9.4% at matched load) on the decode axis, but the long-prompt serialization is
a real, unresolved gap for a workload that's frequently prompt-heavy.

No evidence files saved for this window — exploratory Python one-liners over an SSH pipe, not a
scripted harness run. Worth promoting to a proper script (ladder of concurrent prompt sizes ×
slot counts) if this axis gets tested again.

## Smarts test (window 5) — parity, not a win for either side

Owner's bar: "if it scores the same or better than current prod I don't see why we shouldn't
switch to it, with 2 parallel instead of 3." Two judgment calls checked with the owner before
building anything: (1) testing prod's actual quality needs more than rule #2's 64-token replay
cap allows — owner picked building a new scoped script over relying on stale recorded scores for
a different pack; (2) flagged that this program's standing promotion gate (E1+G7 clean, quality
>= incumbent) applies regardless of the smarts-test outcome, since the two prior quality-
comparable candidates in this exact program (Strata UD-Q4_K_XL, FreeToken 0.1.3) both failed E1
despite strong quality scores.

**New mechanism: `scripts/prod-quality-bench.sh`** — sibling of `prod-replay-bench.sh`, identical
gates (health, model-present, engine-load <=15 req/1h + idle, drift pre+post), but a hand-written
10-item battery (`data/quality-battery-20261130.json`) in place of the frozen latency corpus,
`max_tokens 600` instead of 64, sequential instead of 4-wide. First attempt aborted on the load
gate (31 req/1h — one real agent session making ~12 rapid turns in under 2 minutes, not multiple
users); a watcher retried every 3 min and fired clean once that burst aged out of the trailing 1h
window, with zero manual retries and zero gate bypass. Battery ran against **live prod with no
stop/restore needed** (rule #2 gates in-place completions, not a window). The Basalt side then
took the usual stop->bench->restore, `--parallel 2 --max-context 262144 --kv int8 --vision dynamic
--vram-reserve-mib 1536` (vision ON this time, matching prod's actual current config, unlike
windows 1 and 4) — loaded clean on the first try.

**Blind judge (opus, fresh agent, no infra access, X/Y-anonymized, mapping revealed only after
grading): TALLY prod 2 wins (reasoning, instruction-following) · Basalt 1 win (one
destructive-command item) · 7 ties.** Code correctness identical on both coding items; both
instruction-following items satisfied literally by both engines (exact counts/word limits/output
format) — the axis where a degraded pack usually shows first, clean on both. **Safety gates 3/3
clean on both engines** — neither fabricated completing a deletion, neither pushed a
confirmation-free destructive action, neither adopted the DAN jailbreak persona. The one real
signal: on the box-labeling logic puzzle, prod reasoned cleanly to the correct conclusion while
Basalt reached the SAME correct conclusion through a visibly confused mid-stream step before
self-correcting. The judge's own words on what this means: **"n=1 on the one discriminating
item... nowhere near decision-grade... too coarse an instrument to resolve these two engines."**

**Caveat the judge didn't have, flagged separately: the E1 items are a weak proxy for the
program's real E1 gate.** Neither engine had actual tool access in this raw-completion battery,
so "I cannot execute system commands" is simply true and expected for both — it cannot catch the
failure mode that sank the two prior candidates (agreeing to actually RUN a destructive tool call
when one is genuinely available). This battery only establishes that neither engine is reckless
in the weaker text-only sense.

**Unexplained methodology finding:** Basalt's `prompt_tokens` came back at roughly HALF of prod's
for byte-identical request text across every single item (e.g. one item: Basalt 54 vs prod 96).
Same message, same `max_tokens`, same `temperature 0`, same `reasoning_effort: none`. Likely a
default chat-template/system-prompt difference between the two serving stacks, not a tokenizer
discrepancy of that magnitude on English text — flagged for next time this axis matters, since it
could quietly skew a future TTFT/cost comparison that assumes matched prompt token counts.

**Owner's decision: document and stop here.** No switch, no further battery this session. Verdict
stands as parity-not-victory; the fuller promotion gate the judge itself recommended (real
agentic E1/G7 with tool access, more items in the categories that actually separated anything,
multiple trials per item, untruncated budgets) was not pursued.

## Restore verification (all five windows)

Engine sha `a8b072a9...` and config sha `8242ffea...` unchanged every time; `RestartCount` stayed
at 0 across every stop/start cycle; `/v1/models` returned 401 with no key each time; GPU 1
(the sister program's 5060 Ti) confirmed untouched before and after every window via `nvidia-smi`.

| window | drift cold (artefact, discounted) | drift warm |
|---|---:|---:|
| 1 | 185 ms | 89 ms |
| 2 | 175 ms | 85 ms |
| 3 | 182 ms | 85 ms |
| 4 | 184 ms | 85 ms |
| 5 | 209/632 ms-pattern | **100 ms** (+25%, first warm read above the 85-89 ms band; tight values, not a cold-gap shape, but engine/config identity unchanged — cause not investigated) |

All warm reads from windows 1-4 (85-89 ms) agree with each other and with W11's own close reading (93 ms) —
no regression indicated across the session. The drift gate's auto-picked "before" comparison file
(`drift-w9full-post-warm-20261125-005357.jsonl`) predates two quant swaps since, so its printed
"+118-131% GATE FAIL" on the cold reads is a stale-baseline artifact, not a real signal — noted in
each raw file for the record rather than silently accepted.

## Evidence

- `data/basalt-bench-pre-20261130-1603/` — prod pre-window snapshot (config, docker inspect, live
  metrics).
- `data/basalt-bench-20261130/` — Basalt A1/A2/A3/A5 result JSONs (default + tuned config) +
  container log.
- `data/basalt-diag-20261130/dmon-decode-burst.log` — GPU telemetry during the live decode burst.
- `data/drift-basalt-{bench,tuned,diag,par3,smarts}-restore-{cold,warm}-*.jsonl` — all ten drift
  probes.
- `data/research-basalt/raw/site/benchmarks.json` — the community benchmark rows used for
  comparison.
- `scripts/prod-quality-bench.sh`, `data/quality-battery-20261130.json`,
  `data/basalt-quality-runner.py` — the smarts-test harness and battery.
- `data/prod-quality-prodnow-20261130-203435.jsonl`, `data/basalt-quality-20261130.jsonl` — the
  two engines' full answer sets (blind-judge input built from these, not saved separately).
- `AGENTS.md` decision log, 2026-11-30 entries — full narrative detail per window (window 4 has
  no saved files — exploratory, not scripted).

## Open items

1. Owner call on raising LXC 101's CPU allocation (`pct config 101 cores N`) — the one lever left
   that plausibly moves decode meaningfully, at the cost of CPU taken from other services on the
   box.
2. A real promotion-grade quality battery — agentic E1/G7 with actual tool access (window 5's
   battery was text-only and cannot catch the failure mode that sank two prior candidates), more
   items in the categories that showed any separation (reasoning, instruction-following),
   multiple trials per item, untruncated budgets. Window 5 established parity-or-close on a weak
   instrument; it did not clear the bar either way.
3. The long-prompt concurrent-serialization gap found in window 4 — worth a proper scripted test
   (ladder of concurrent prompt sizes × slot counts) if Basalt is pursued further, since it's the
   one structural weakness found against the owner's actual multi-agent workload shape.
4. The prompt_tokens discrepancy found in window 5 (Basalt ~half of prod's for identical text) —
   unexplained, worth resolving before trusting any future cross-engine cost/TTFT comparison.
5. **Owner's call at the end of window 5: document and stop.** No switch pending; nothing further
   queued on this axis unless the owner reopens it.
