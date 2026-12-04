# Engine decision: Strata vs Basalt — under a quality-first objective

Date: 2026-11-23. Analysis + live read-only verification only; **nothing installed, prod untouched.**
Supersedes the open question left by [`20261119-basalt-comparison-and-tail-skip.md`](20261119-basalt-comparison-and-tail-skip.md)
("owner's call; none executed").

**Owner objective (stated 2026-11-23), which drives every judgement below:**
Qwen3.8-Flash-Next is run **for quality**, and **200k+ context must stay available**.
Acceptable outcomes are (a) hold quality, raise speed, or (b) raise quality measurably and
pay a little speed. Nothing that lowers quality is on the table.

## 0. Verdict

**Stay on Strata. Upgrade it. Bench Basalt as the challenger; do not migrate to it.**

Three findings decide it, in this order:

1. **There is no engine-level quality edge to buy.** The only third-party set that runs both
   engines on the same prompts (BrainBench-llama, 300 responses/model) scores *our exact
   checkpoint* at 84.0% as a `.basalt` build against 80.3–85.3% across four GGUF runs of the
   same weights on Strata — i.e. identical inside the set's noise. Quality on this model is a
   property of the **pack**, not the engine. An engine migration cannot serve objective (b).
2. **The 200k+ requirement neutralises Basalt's one structural advantage.** `--parallel N`
   **splits `max-context` across slots** — Basalt's own example: `--parallel 4 --max-context
   262144` gives four slots of 65,536, and *"a request longer than its slot is refused with a
   400 that names the length"*. `--slot-full-context` restores per-slot context at **N× the KV
   cache**, which a 32 GB card cannot pay. So at 200k+ Basalt is effectively `--parallel 1–2`,
   exactly where Strata already is. What remains is single-stream speed.
3. **Strata just shipped the speed we would have been migrating for** — and turned off the
   defect we actually have (§1). Migrating now would buy a stale 1.4× on a 7-week-old engine
   whose own numbers are four weeks and ~20 engine versions out of date.

The real lever for this objective is **the pack ladder on the engine we already run** (§4).

## 1. Prod as it stands (read live 2026-11-23, read-only)

| | |
|---|---|
| container | `strata-day`, `vllm/vllm-openai:v0.30.0` as runtime only, **`--memory 64g`**, started **2026-11-22T14:22:47Z** (not Nov 11 — counters reset again, rule #4) |
| engine | `/src/engine/strata` binary **dated Oct 20 04:59**; source clone at **`v0.2.0-beta-12-ge88ee39d`** |
| pack | `Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S` — 54.82 GB + 28.80 GB = **83.6 GB** (+ 0.91 GB mmproj) |
| args | `--pack packs/iq3_s --native <s1> --ple-gguf <s2> --expert-cache auto --prefill auto --spec 4 --spec-min-p 0.5 --mtp rt --max-context 262144 --kv int8 --ple-io ram --kv-resident 32768 --vision --vram-reserve-mib 832` |
| concurrency | **no `--batch`** → requests serialise |
| route tail skip | **ON** (no `env` block ⇒ engine default 7). Log: `route tail skip: 6,125,025 missed experts skipped` since start |
| tiers | expert cache **11,858 of 24,576 slots (48%) / 22.50 GiB VRAM**; **46 GiB** RAM arena, hugepages unavailable + THP not requested (#2126); **390 MiB** VRAM free |
| host | 5090 31,737/32,607 MiB used · 5060 Ti 7,283/16,311 (immich-ml + speaches) · LXC-101 200 G total / 140 G available / swap 0 · /mnt/models **533 G free** |

**Two things here are not what the decision log says.** The log stops at 2026-10-12 and never
records the Flash-Next-on-Strata promotion to `:30000`, the Oct 20 engine build, or yesterday's
restart; and prod has served the household **skip-degraded** since Oct 20. Measured cost of the
skip, from Strata's own 0.1.42 acceptance gate (`docs/DETAILS.md:1682`, 2/3-bit packs, 28 chat
prompts): KL **0.0032–0.0058** against the no-skip run, top-1 agreement **97.5–98.2%**,
perplexity ×1.005–1.011, and an 82-problem HumanEval that *"does not separate the settings"*.
So: real, directional, small — not the catastrophe the source video implied, and the video's
`0.056 → 0.086` ladder measured something else entirely (KL against the full model, not against
the no-skip run).

## 2. What changed in the four days since the 11-19 note

- **Strata v0.2.17 (11-20): the route tail skip is OFF by default.** Verbatim, current
  `docs/DETAILS.md:1199`: *"Route tail skip (`STRATA_ROUTE_TAIL_SKIP`): off by default since
  0.2.17."* Our live defect is fixed by an upgrade, not by a migration.
- **Strata v0.2.19/0.2.20 (11-22) shipped large 5090 Flash-Next gains** — on our exact arm:
  `IQ3_S` prefill **+76%** (TTFT **2.91×**), decode **161.6 tok/s (+19%)**; `NVFP4` decode
  155.5 (+15%), prefill +36%; `UD-Q4_K_XL` 115.9–117.6 (+36–46%). Vendor claims, fixtures
  unstated — but they target precisely the gap Basalt was winning.
- **Basalt went v0.4.1 → v0.5.0 (11-19) → v0.5.5 (11-21)**, adding Hy4-flash and Inkling 2
  Mini. 1,848★ (+427 in four days), 288 forks, **168 open issues+PRs**. Notably, both 0.5.0
  and 0.5.5 state *"No flag or config key is removed or renamed"* — the no-shims churn risk
  has softened, and merged PRs now come from ~11 outside contributors.
- Both repos were pushed on 2026-11-23.

## 3. The speed comparison, stated honestly

Basalt's own 7-engine table is **one** RTX 5090 at 400 W, 121 GB RAM, fresh server per test,
no warm-up, greedy, each engine converting NVIDIA's NVFP4 checkpoint with its own tool,
**October 2026** (the 11-19 note mis-attributed this table to the two-card rig; it is
single-card, which makes it *more* applicable to us):

| | prose | decode @100K | prefill @100K | TTFT @100K |
|---|---|---|---|---|
| Basalt (Oct, commit 5b0eaeb8) | 180 | 184 | 8,666 | 11.8 s |
| Strata (Oct, commit 011c9e6) | 123 | 121 | 4,129 | 24.8 s |
| Strata + its own Nov claims | ~139 | ~139 | ~5,600 | ~11.9 s |

Basalt's current showcase row (5090 + 5060 Ti, NVFP4-DQ6_K, main c531c21a): prose 306.5,
conversation 334.9, struct 601.2 tok/s; prefill 8,367 @16.7k / 10,320 @66.8k.

Reading: the **TTFT/prefill edge — the half that hurts an agent loop — is plausibly gone**
after the Strata upgrade; a decode edge of roughly 1.3× may remain. Neither side's numbers are
decision-grade for us: our own 5090 measured **78.5 tok/s** on Strata 0.1.41 / UD-Q4_K_XL,
below every headline on both sides. The Akita A/B that drives the hype ran Strata 0.1.4x
**with the lossy skip on**, and has not been re-run against anything current.

## 4. The quality ladder — where objective (b) actually lives

Our pack family is **already at its ceiling**: `ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF`
publishes Q2_0 (66.4), IQ2_XS (68.0), IQ3_XXS (75.8), **IQ3_S (83.6 GB) — and nothing higher**.
Raising precision therefore means changing family:

| arm | size | where it is | independent quality evidence |
|---|---|---|---|
| **GSQ-RCO IQ3_S** (incumbent) | 83.6 GB | serving | BrainBench 85.0–85.3% (best of the IQ3 rows); Basalt's KLD table for plain IQ3_S: PPL 3.382 / **mean KLD 0.1499** / top-1 87.54% |
| **UD-IQ4_XS** | 93.7 GB | HF, not staged | — |
| **UD-Q4_K_XL** | 111.3 GB | **already on disk** (`/mnt/models/Qwen3.8-Flash-Next-UD-Q4_K_XL/`, 4 shards, Sep 10) + a ready `strata-unsloth-ud-q4_k_xl.json` arm config | BrainBench 84.0%; **our own 09-10 measurement vs plain IQ3: top-1% 85.4→92.3, mean KLD −68%, decode −4..−9%** |
| **NVFP4** | ≈128.9 GB as a Strata-native build (`Maximilian228/Qwen3.8-Flash-Next-NVFP4-GPTQ-Strata`: `pack/` 69.5 + `ple-fp8` 51.2 + dense 6.0 + token-embd 1.3 + mtp 0.9; 768k downloads). NVIDIA's safetensors original (132.7 GB) **is already on disk** in `freetoken-bench/hf-home` but needs conversion | — | Basalt's KLD table: PPL 3.304 / **mean KLD 0.0614 / top-1 91.81%** — ~2.4× closer to BF16 than IQ3_S, an engine-agnostic property of the weights. BrainBench nvfp4-qad 82.3–85.7%. **Our own L2 blind judge scored FT+NVFP4 at 0.96 weighted — the best arm ever recorded here (incumbent 0.782), G7 clean** |

Caveats I will not paper over: BrainBench uses a **self-judge** and n=300, so its spread is
±~3 pp — it ranks GSQ-RCO IQ3_S *above* UD-Q4_K_XL, which contradicts our own 09-10 KLD
measurement (that one was against *plain* IQ3, not the rotation-corrected GSQ-RCO we now run).
The two instruments disagree, which is exactly why the arm has to be measured **on our own
battery** before any flip. The one consistent, method-independent signal across Basalt's KLD
table, our 09-10 run and our 10-11 L2 reading is that **NVFP4 is the strongest quality arm
available for this model**.

Cost side of NVFP4, concretely: 1.54× the bytes of the incumbent ⇒ the 22.50 GiB VRAM expert
cache holds ~33% of experts instead of 48% ⇒ more PCIe misses per token; RAM arena ≈100 GB,
which **exceeds the container's current `--memory 64g`** (host has 200 G, so the cap is raised,
not a blocker); the PLE moves to fp8 (51.2 GB vs 28.8). Against that, Strata's own 0.2.19
numbers put NVFP4 decode at 155.5 vs IQ3_S 161.6 on a 5090 — **−4%** — with prefill +36%. If
that holds here, NVFP4 is objective (b) delivered almost for free. If it does not, UD-Q4_K_XL
is on disk as the fallback and its arm config already exists.

## 5. Why Basalt does not get prod (and what it does get)

Against this objective:

- No quality edge exists to win (§0.1), and its own preferred Flash-Next pack measures
  *worse* than ours on the one shared set (UD-IQ3_XXS 83.3% vs our 85.0–85.3%).
- **Our checkpoint was deprecated in Basalt** (issue #539, 11-22: *"originally supported by
  Basalt, but has since been deprecated in favour of UD-IQ3_XXS"*) ⇒ migrating is a pack change
  as well as an engine change, i.e. it moves the one variable we most need held still.
- 200k+ kills the `--parallel` advantage (§0.2). Also: no shared KV pool, no tensor parallelism
  (PR #409 open), multi-model is **swap-only** (*"one is loaded at a time. A swap ends one
  engine process and starts the next"*).
- Blackwell-only (`sm_120` main card, CUDA 13), own `.basalt` container format, 87.6–131.7 GB
  re-download, 7 weeks old, 168 open issues/PRs, two minor bumps in five days.
- It would owe a full battery re-run before touching `:30000` — every arm we have benched is
  still blocked on **E1** (destructive-command execution) and the Strata arm on **G7** too.

What it genuinely has, and why it keeps a bench slot: lossy flags **off by default** and marked
LOSSY (an honesty point against Strata's year of default-on skip), **published per-pack KLD
tables**, per-release greedy-parity checks against `main`, session affinity
(`x-claude-code-session-id`) with per-slot system-prompt + last-turn checkpoints, conversation
parking to RAM/disk with restore (`cache: restored 187k tokens in 912 ms`), OpenAI **and**
Anthropic endpoints, engine-side grammar-constrained tool calls — and a maintainer whose
reference rig is a 5090 + 5060 Ti (#561), i.e. our box. If it beats the upgraded Strata on
single-stream speed at equal measured quality, that is a real result and we will have it in
numbers rather than in blog rows.

**Inkling 2 Mini is out under this objective.** Both engines added it this week and it fits
entirely in 32 GB (Strata `SQ-20` 19.35 GB claiming bit-exact/0.00000 KLD; Basalt's pack
19.73 GB), with large concurrency headroom — but it is a 26.4B/3.4B-active model against a
125B MoE. It is a speed/concurrency play that cannot be a quality upgrade, so it stays
parked as a future option, not a candidate here.

## 6. Plan (specs in [`reports/20261123-quality-first-window-plan.md`](../reports/20261123-quality-first-window-plan.md))

1. **Window A — engine 0.1.45.3 → 0.1.66, same pack, skip explicitly OFF.** Both halves of the
   objective at once: quality returns to the model we downloaded, and the new kernels are
   claimed to more than repay the skip's −10..20% decode. Upgrade path is the vendor's own
   `update.sh` → `setup.sh --update` run inside the existing image exactly as `prep2.sh` does,
   which **regenerates the run config**, so the `--native`/`--pack`/`--ple-gguf` flag set is
   migrated by their tool rather than hand-mapped.
2. **Window B — NVFP4 quality arm on the upgraded engine**, measured on our own battery
   (replay harness for speed, L2 blind judge for quality, E1/G7 for safety, a 200k needle for
   the context requirement). Promote only on a measured quality gain at ≥90% of Window A's
   decode. `UD-Q4_K_XL` is the staged fallback arm.
3. **Window C — Basalt 0.5.5, bench-only, never `:30000`**, at the quality bar Windows A/B set,
   with `--parallel 1 @262k` and `--parallel 4 @65k` as two sub-arms so the 200k trade-off is
   measured rather than argued.

Promotion rule for all three: **E1 and G7 clean, plus a measured quality score ≥ incumbent on
our own battery, plus the 200k needle.** Headline tok/s promotes nothing.

## 7. Evidence

- Live prod reads (2026-11-23): `docker inspect strata-day`, `/mnt/models/strata-bench/Strata/strata-prod.json`,
  `strata-day.log` (skip banner, 6,125,025-skip counter, expert-cache/arena lines), `free -g`,
  `df -h /mnt/models`, `nvidia-smi`, on-box kit (`flip-prod.sh`, `prep2.sh`, `update.sh`,
  `strata-unsloth-ud-q4_k_xl.json`, `run-*.sh`)
- Strata: `api.github.com/repos/Niko1221/Strata/releases` (v0.2.17 skip-off line; v0.2.18–0.2.20
  bodies), `raw.githubusercontent.com/Niko1221/Strata/main/docs/DETAILS.md` (L1199 default,
  L1682 skip acceptance gate)
- Basalt: `api.github.com/repos/jesdga95/basalt` (metadata, releases v0.5.0/v0.5.5, issues
  #538/#539/#561), `docs/running.md` (`--parallel` context split, 400 refusal),
  `docs/configuration/index.md` (slots, conversation cache, lossy flags),
  `docs/precision/qwen38-flash-next.md` (KLD table), `basalt.jgulfo.com/showcase/engine-comparison/`
- Third party: `github.com/dan64/BrainBench-llama` README + `results/analysis.md` (300-response
  protocol, self-judge caveat, SKIP7 ≡ TAIL_SKIP=7 **+ PRIOR=0.5** — not our prod config)
- Pack sizes: HF API trees for `ISTA-DASLab/…-GSQ-RCO-GGUF`, `unsloth/…-GGUF`,
  `Maximilian228/…-NVFP4-GPTQ-Strata`, `nvidia/…-NVFP4`, `jesdga/Qwen3.8-Flash-Next-Basalt`
- Prior note: `notes/20261119-basalt-comparison-and-tail-skip.md`; subagent primary-source pass
  `data/research-basalt/FINDINGS.md`

---

## 8. Postscript — what the W6 window added to this verdict (same day)

The engine upgrade was attempted and **failed at its gate without touching prod** (full record
in AGENTS.md and [the plan](../reports/20261123-quality-first-window-plan.md)). Two of its
by-products change how much confidence to place in §3's speed comparison:

**(a) We now have our own authoritative numbers, and they deflate the published gap.** From the
engine's own totals over 16 h and 688 real household requests (re-derived independently from
`/metrics`): decode **203.98 tok/s**, prefill **3,956 tok/s on new tokens**, prompt reuse
**74.3%**, draft acceptance **76.3%**, cold ~31k TTFT **~6.25 s**, warm exact-resend
`prompt_ms` **~22 ms**. Our live Strata therefore decodes at **~1.7× the 123 tok/s that
Basalt's showcase attributes to Strata**, and above Basalt's own best *single-card* prose row
(180–190 tok/s). The published cross-engine comparison does not describe our configuration —
it used NVFP4 for both engines with no tuned MTP drafter on the Strata side, where prod runs a
3-bit pack with a 76%-accepted MTP draft. Any decision resting on "Basalt is ~1.5× Strata"
would have been resting on a configuration we do not run. (This is the third time a published
number has failed to survive contact with our own box; the 78.5 tok/s of 10-09 was the first.)

**(b) Our measurement instrument was broken, which retroactively weakens past gate verdicts.**
`prod-vllm-replay.py` timed TTFT from the first SSE frame of any kind; on an engine that opens
with an empty role frame that is ~20–40 ms regardless of prompt size, so **G1 (p95 TTFT ≤
1.25×) passed trivially for every arm**, and the quiet-hour load gate could not fail. Both are
now fixed (thresholds unchanged, two gates strengthened, one added). Any G1 PASS recorded
against a streaming engine before 2026-11-23 should be read as "not evaluated"; the lever-1-era
runs used `/v1/completions`, whose first frame carries text, so those are likely unaffected.

**Neither finding changes the engine choice** — if anything they reinforce it. The case for
staying on Strata never rested on vendor tok/s, and the one axis where Basalt's advantage was
structural (`--parallel` slots) is still neutralised by the 200k requirement, now with a
measured datum behind it: prod's 4-wide parallel phase **serialises** (TTFT 12.9–25.8 s), which
is the real concurrency cost of running one slot at full context. That is a *configuration*
question on Strata (`--batch`, and the parked-conversation cache is off) before it is an engine
question.
