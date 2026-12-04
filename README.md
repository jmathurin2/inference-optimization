# Local LLM Inference Optimization & Replay Harness

Production-safe benchmarking, KV-cache preemption diagnosis, and regression gating for long-context local LLM serving on consumer GPUs (RTX 5090 32 GB).

---

## Problem & Motivation

Long-context multi-agent loops stress serving engines differently than short chat prompts:
- **Measured workload shape:** p50 prompt **50.1k tokens**, **17.9%** of requests **>100k tokens**, max **262k context**, short median generations (~450 tokens), and bursty 4-slot concurrency.
- At 4 concurrent slots × 52.8k mean tokens (~211k demand vs. 184k GPU KV pool), naive serving hits **structural KV-pool saturation**: chronic evictions (~1.3 preemptions/request), **25s p99 queue latency**, and **70s p99 TTFT** from re-prefilling evicted 100k prompts.

This repository holds the frozen deterministic workload corpus, gated production replay/quality harnesses, engine audit methodology, and a whitelist-filtered evaluation dashboard builder.

---

## Headline Measured Results

| Optimization / Investigation | Measured Outcome | Reference |
|---|---|---|
| **64 GiB CPU-RAM KV-cache offload** (`--kv-offloading-size 64`, `--enable-cumem-allocator`, `shm_size: 70g`) | Eliminated **~1.3 preemptions/request** baseline; improved p95 TTFT **-4.6% / -13.2%**; cut worst-case long-context TTFT by **89.2%** | [20260827-prod-audit.md](reports/20260827-prod-audit.md) |
| **262k-context serving & needle retrieval** | Held **170–196 tok/s** decode across a 262k context window with exact needle retrieval at **259,618 tokens** (1.55 GiB pinned VRAM) | [20261123-engine-decision-strata-vs-basalt.md](notes/20261123-engine-decision-strata-vs-basalt.md) |
| **Cross-engine & bottleneck root-cause** | Matched-config Strata vs. Basalt v0.6.0 benchmarks (`23.0s` vs `28.7s` 200k needle prefill), independent skeptical review rejecting a GPU power-cap hypothesis, and live `nvidia-smi dmon` + `/proc/stat` diagnostics isolating a half-CPU LXC cpuset constraint (`cpuset.cpus.effective: 0-15,32-47`) | [20261130-basalt-bench-report.md](reports/20261130-basalt-bench-report.md) |

---

## Five Benchmark-Harness Failure Modes Caught & Fixed

1. **Empty SSE role-frame TTFT illusion:** Measuring TTFT on the first SSE line of *any* kind timed empty role frames at `0.01–0.04s` on a 31k cold prefill whose actual first-token latency was `6.25s`, making regression gates pass trivially. Fixed in [`scripts/prod-vllm-replay.py`](scripts/prod-vllm-replay.py) by recording `ttfb_ms` separately and starting `ttft_ms` on the first non-empty `content` or `reasoning_content` token.
2. **Truncated 12-entry load gate:** `/metrics` truncated the request ring to the newest 12 entries while keeping 500 internally, making a `>15 req/1h` quiet-hour abort check structurally unable to fail. Fixed in [`scripts/engine-load.py`](scripts/engine-load.py) and wrapper scripts using `/metrics?requests=all` + explicit truncation warnings.
3. **Cold-gap mean-drift false fails:** Comparing means across 3 probes swung +160% when probe 1 hit a cold gap (~500–570ms vs ~95–136ms warm). Fixed in [`scripts/prod-drift.sh`](scripts/prod-drift.sh) by gating on the 5-probe median (`<= +10%`) while still logging all raw samples and the mean.
4. **Silent mixed-mode prompt comparisons:** Comparing `chat` mode (+52 chat-template wrapper tokens) against `text` mode, or `reasoning=none` against default thinking, invalidated before/after pairs. [`scripts/diff-replays.py`](scripts/diff-replays.py) now refuses mismatched `mode` or `reasoning` runs (`exit 2`).
5. **Unredacted transcript leakage into dashboards:** Raw eval artifacts embed `stdout`, `stderr`, `final_content`, `rubric`, `detail`, and judge `reason` strings. [`scripts/dashboard/snapshot.py`](scripts/dashboard/snapshot.py) enforces a recursive flat-key whitelist (`ALLOWED`) backed by 28 unit tests with planted secret/transcript markers.

---

## Architecture

```mermaid
flowchart LR
  C["corpus-generator.py<br/>(Seeded Qwen Corpus T1-T6)"] --> W["prod-replay-bench.sh<br/>(Health + Ring Load Gate + Median Drift Gate)"]
  W --> R["prod-vllm-replay.py<br/>(Chat/Text SSE Replay)"]
  R --> D["diff-replays.py<br/>(G1 p95 TTFT, G2 Cell Bounds, G3 Zero Failures)"]
  L["Raw Eval Results"] --> S["dashboard/snapshot.py<br/>(Recursive Field Whitelist)"]
  S --> UI["dashboard/web<br/>(Static Leaderboard UI)"]
```

---

## Repository Layout

| Path | Purpose |
|---|---|
| [`scripts/corpus-generator.py`](scripts/corpus-generator.py) | Pure deterministic synthetic corpus generator (`T1`–`T6`, `P_A`/`P_B`, spliced edits & 5k insert) |
| [`scripts/prod-vllm-replay.py`](scripts/prod-vllm-replay.py) | Streaming OpenAI-compatible T-cell replay driver separating `ttft_ms` and `ttfb_ms` |
| [`scripts/prod-replay-bench.sh`](scripts/prod-replay-bench.sh) | Safety wrapper enforcing `/health`, model presence, `<15 req/1h` + idle ring gate, and pre/post drift checks |
| [`scripts/prod-quality-bench.sh`](scripts/prod-quality-bench.sh) | Sequential gated runner for the reasoning/coding/safety quality battery |
| [`scripts/diff-replays.py`](scripts/diff-replays.py) | Before/after replay comparator enforcing mode/reasoning parity and G1–G3 pass gates |
| [`scripts/engine-load.py`](scripts/engine-load.py) | Full-ring (`/metrics?requests=all`) request counter and engine telemetry inspector |
| [`scripts/prod-drift.sh`](scripts/prod-drift.sh), [`prod-metrics-snapshot.sh`](scripts/prod-metrics-snapshot.sh), [`prom-snapshot.sh`](scripts/prom-snapshot.sh) | Median drift probe, dual-format `/metrics` snapshotter, and Prometheus aggregate puller |
| [`scripts/dashboard/`](scripts/dashboard/snapshot.py) | Whitelist-filtered evaluation snapshot builder, 28 unit tests, and static web UI |
| [`data/corpus-manifest-qwen.json`](data/corpus-manifest-qwen.json), [`data/quality-battery-20261130.json`](data/quality-battery-20261130.json) | Tokenizer-verified corpus manifest and 10-item reasoning/coding/safety battery |
| [`reports/`](reports/20260827-prod-audit.md), [`notes/`](notes/20261123-engine-decision-strata-vs-basalt.md) | Production KV audit, engine comparison note, and Basalt v0.6.0 diagnostic report |

---

## Quickstart (Runs Without a GPU)

```bash
# 1. Run the 28-test dashboard whitelist & snapshot suite
python3 -m unittest discover -s scripts/dashboard/tests -v

# 2. Deterministically generate the frozen T-cell corpus
python3 scripts/corpus-generator.py --out data/corpora-qwen.json

# 3. Point the gated replay wrapper at any OpenAI-compatible local endpoint
cp .env.example .env
# Edit .env / export PROD_ENDPOINT, PROD_API_KEY, PROM_ENDPOINT
bash scripts/prod-replay-bench.sh baseline base,ins,parallel
python3 scripts/diff-replays.py data/prod-replay-baseline-*.jsonl data/prod-replay-after-*.jsonl
```

## License

[MIT](LICENSE)
