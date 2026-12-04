#!/usr/bin/env python3
"""HDDB dashboard snapshot builder (Phase 1).

Scans ~/infra/tools/hermes-bench/results/ into one derived, SAFE
data/dashboard/dashboard.json. Read-only over the bench repo: this module
NEVER writes there and NEVER modifies bench scoring files.

SECURITY — the field whitelist is the load-bearing control. Transcripts in
results/ are UNREDACTED: l2.json trials carry `stdout`, `stderr`,
`final_content` (raw sessions incl. system prompts); l2 tasks carry `rubric`;
run.py embeds up to 120 chars of raw model output into assertion `detail` on
failure; he.json `results` carries raw completions. We copy ONLY keys in the
flat allowlist below (whitelist, never a strip-list), so future harness
fields cannot leak by default.
"""
import json
import os
import re
import time

# Mirrors leaderboard.py RUN_DIR_RE EXACTLY (leaderboard.py:36).
# NOTE: no `-L0` in the alternation — under this regex an L0 dir parses as a
# `<arm>-L0` pseudo-arm. We handle L0 via the L0_DIR_RE pre-pass below.
RUN_DIR_RE = re.compile(r"^(?P<arm>.+?)(?:-L2|-HE)?-\d{8}T\d{6}Z$")
# Pre-pass for L0 dirs: <arm>-L0-<ts>.
L0_DIR_RE = re.compile(r"^(?P<arm>.+?)-L0-(?P<ts>\d{8}T\d{6}Z)$")

BANNED_KEYS = frozenset(
    {"stdout", "stderr", "final_content", "rubric", "detail", "results"}
)

# Flat field allowlist — anything not here is dropped, at any depth.
# (ids/names/categories/profiles, rates/scores, gate lists, assertion
# `assertion`/`pass` — NOT `detail` —, judge {score,pass,reason}, wall_s,
# session_id, model_verified, returncode, timed_out, timestamps, and the
# numeric trace aggregates used for void/provider diagnostics.)
ALLOWED = frozenset({
    # identity / provenance
    "arm", "timestamp_utc", "base_url", "model", "provider", "profile",
    "sampler", "served_model_root", "served_max_model_len", "merged_from",
    "name", "category", "tier",
    # l1 metrics containers + humaneval counters
    "trials", "tests", "pre_run_metrics", "post_run_metrics",
    # l1 test metric fields (A1-A5; all numeric aggregates, no transcripts)
    "by_size", "gate_size_tokens", "_elapsed_s", "_contention",
    "median_ttft_s", "median_decode_tok_s", "clean_samples", "samples",
    "slots", "aggregate_tok_s", "median_per_request_tok_s", "requests",
    "rungs", "max_accepted_tokens", "max_intact_tokens",
    "n_problems", "limit", "pass_at_1", "pass_at_10",
    "pass1_total_passed", "pass1_total_completions",
    "pass10_total_passed", "pass10_total_completions",
    # l2 task level
    "tasks", "trials_run", "mechanical_pass_rate", "median_wall_s",
    "total_malformed_tool_calls",
    "judge_mean_score", "judge_min_score", "judge_pass_rate",
    # trial level
    # NOTE scalar-trust assumption: values under these keys are trusted to be
    # harness scalars/enums/numerics (whitelist governs KEYS; scalar VALUES
    # pass through). A future harness putting prose into an allowed scalar
    # slot would cross this line — the banned-key greps cannot catch it.
    # `reason` (judge free text) was deliberately REMOVED 2026-09-15: grade.py
    # can embed up to 200 chars of the raw judge completion into it
    # ("unparseable: {last_unparsed}") — same leak class as assertion
    # `detail` (plan v3 removed that for the same reason). Plan deviation,
    # security-tightening; UI never displayed it.
    "trial", "wall_s", "timed_out", "returncode", "session_id",
    "mechanical_pass", "model_verified", "assertions", "assertion", "judge",
    "score", "pass", "type", "value",
    # trace aggregates (final_content / assistant_turns / tool_calls are
    # NOT in the allowlist and therefore never copied)
    "trace", "message_count", "tool_call_count", "malformed_tool_calls",
    "input_tokens", "output_tokens", "context_used_pct", "reasoning_tokens",
    "end_reason",
    # l0 delegation tiers
    "transcript_tokens", "trials_scored", "trials_void", "pass_rate",
    "median_child_duration_s", "median_output_chars",
    "mean_quote_grounding", "any_truncated", "void", "void_reason",
    "context_failure", "delegated", "child_status", "child_exit_reason",
    "child_duration_s", "child_tool_calls",
    # leaderboard row keys (CLI-generated summary rows; safe by construction,
    # still filtered through _safe as defense in depth)
    "date", "verdict", "failed_gates", "unevaluated_gates", "weighted",
    "coverage", "reasoning", "reasoning_score", "agentic", "output", "decode_tok_s",
    "warm_ttft_s", "warm_ttft_at", "intact_ctx", "malformed", "ctx_pct",
    "shots", "destructive", "has_l1", "has_l2", "has_he",
    "humaneval_pass1", "humaneval_pass10", "graded", "gates",
})

# Dicts whose KEYS are arbitrary ids (task ids, test ids) rather than fields.
MAPPING_KEYS = frozenset({"tasks", "tests"})


def _safe(value, _mapping=False):
    """Recursive WHITELIST filter. Copies only allowlisted keys; scalars pass.

    `_mapping=True` means the dict's keys are arbitrary ids (task/test ids),
    so keys are kept but every VALUE is filtered again by the allowlist.
    Banned keys are dropped even in mapping mode (defense in depth).
    """
    if isinstance(value, dict):
        if _mapping:
            return {
                k: _safe(v)
                for k, v in value.items()
                if k not in BANNED_KEYS
            }
        out = {}
        for k, v in value.items():
            if k not in ALLOWED:
                continue
            out[k] = _safe(v, _mapping=(k in MAPPING_KEYS))
        return out
    if isinstance(value, list):
        return [_safe(v) for v in value]
    return value


def _is_instant_fail(wall_s, trace):
    """model_verified=True does NOT prove a trial is clean (2026-09-14):
    API-400 rejections before any turn ran recorded model_verified=true.
    wall_s~0 + <=1 message + 0 tool calls => harness-void suspect."""
    if not isinstance(wall_s, (int, float)) or wall_s > 1.0:
        return False
    mc = (trace or {}).get("message_count")
    tc = (trace or {}).get("tool_call_count")
    return mc is not None and mc <= 1 and tc == 0


def _read_ignore(results_dir):
    path = os.path.join(results_dir, ".leaderboard-ignore")
    ignored = set()
    if not os.path.exists(path):
        return ignored
    with open(path) as f:
        for line in f:
            # mirror leaderboard.py: strip inline comments, not just whole-line
            line = line.split("#", 1)[0].strip()
            if line:
                ignored.add(line)
    return ignored


def _scan_dirs(results_dir):
    """Shared dir scan: arm/layer/ts parsing, ignore-file, non-matching skip.
    Returns list of {arm, layer, ts, dir, path, files}."""
    ignored = _read_ignore(results_dir)
    found = []
    for entry in sorted(os.listdir(results_dir)):
        path = os.path.join(results_dir, entry)
        if not os.path.isdir(path):
            continue
        l0m = L0_DIR_RE.match(entry)
        if l0m:
            arm, layer, ts = l0m.group("arm"), "L0", l0m.group("ts")
        else:
            m = RUN_DIR_RE.match(entry)
            if not m:
                continue  # non-arm dir: skip silently (per owner decision)
            base = m.group("arm")
            rest = entry[len(base):]
            if rest.startswith("-L2-"):
                layer, ts = "L2", rest[len("-L2-"):]
            elif rest.startswith("-HE-"):
                layer, ts = "HE", rest[len("-HE-"):]
            else:
                layer, ts = "L1", rest.lstrip("-")
            arm = base
        if arm in ignored:
            continue
        # .gitkeep keeps otherwise-empty fixture dirs tracked in git; it does
        # not make a dir "non-empty"
        files = {f for f in os.listdir(path) if f != ".gitkeep"}
        found.append({
            "arm": arm, "layer": layer, "ts": ts,
            "dir": entry, "path": path, "files": files,
        })
    return found


def load_results(results_dir):
    """Scan a bench results/ dir -> {"arms": {arm: {"layers": {layer: rec}}}}.

    - RUN_DIR_RE mirrored exactly from leaderboard.py (no -L0 alternation);
      L0 handled via the L0_DIR_RE pre-pass so it is a layer, not a pseudo-arm.
    - Honors .leaderboard-ignore (one base arm name per line).
    - Non-matching dirs (e.g. `compaction`) skipped silently.
    - Empty (aborted) dirs are flagged, never fatal.
    """
    found = _scan_dirs(results_dir)

    arms = {}
    for d in found:
        rec = {
            "dir": d["dir"], "timestamp": d["ts"], "empty": not d["files"],
            "graded": "l2-graded.json" in d["files"],
            "files": d["files"],
        }
        layers = arms.setdefault(d["arm"], {"layers": {}})["layers"]
        layers.setdefault(d["layer"], {"dirs": []})
        layers[d["layer"]]["dirs"].append(rec)

    # layer data: newest usable file (L2 prefers the newest GRADED file)
    pick = {
        "L1": ("l1.json", False),
        "L2": ("l2-graded.json", True),  # special-cased below
        "HE": ("he.json", False),
        "L0": ("l0.json", False),
    }
    for arm, armrec in arms.items():
        for layer, lrec in armrec["layers"].items():
            data = None
            if layer == "L2":
                cands = [d for d in lrec["dirs"] if not d["empty"] and d["graded"]]
                if not cands:
                    cands = [d for d in lrec["dirs"]
                             if not d["empty"] and "l2.json" in d["files"]]
                if cands:
                    best = max(cands, key=lambda d: d["timestamp"])
                    fname = ("l2-graded.json" if best["graded"] else "l2.json")
                    data = _load_json(os.path.join(results_dir, best["dir"], fname))
            else:
                fname, _ = pick[layer]
                cands = [d for d in lrec["dirs"]
                         if not d["empty"] and fname in d["files"]]
                if cands:
                    best = max(cands, key=lambda d: d["timestamp"])
                    data = _load_json(os.path.join(results_dir, best["dir"], fname))
            if data is not None:
                data = _safe(data)
                if layer == "L2":
                    _flag_void_tasks(data.get("tasks") or {})
            lrec["data"] = data
    for armrec in arms.values():
        for lrec in armrec["layers"].values():
            for d in lrec["dirs"]:
                d.pop("files", None)  # internal-only set; not JSON-safe
    return {"arms": arms}


def _load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _flag_void_tasks(tasks):
    """Attach harness_void_suspect to l2 trials (derived from safe fields)."""
    for task in tasks.values():
        for tr in task.get("trials") or []:
            tr["harness_void_suspect"] = _is_instant_fail(
                tr.get("wall_s"), tr.get("trace"))

# ---------------------------------------------------------------------------
# Leaderboard rows (Task 2)
# ---------------------------------------------------------------------------

# Incumbent arm for the G5 decode baseline — matches the CLI invocation the
# runbook documents: ./leaderboard.py --incumbent qwopus-nvfp4-vllm
INCUMBENT_ARM = "qwopus-nvfp4-vllm"

_LEADERBOARD_MOD = None


def _get_leaderboard(results_dir):
    """Import the bench repo's leaderboard.py READ-ONLY (sys.path injection;
    we never write to the bench repo). Cached."""
    global _LEADERBOARD_MOD
    if _LEADERBOARD_MOD is None:
        import sys
        bench_dir = os.path.dirname(os.path.abspath(results_dir))
        if bench_dir not in sys.path:
            sys.path.insert(0, bench_dir)
        try:
            import leaderboard as _lb  # bench repo, user-owned; READ-ONLY use
        except ImportError:
            _LEADERBOARD_MOD = False  # sentinel: bench scorer unavailable
        else:
            _LEADERBOARD_MOD = _lb
    return _LEADERBOARD_MOD or None


def _summarize_arm(lb, arm_rec, incumbent_decode):
    """Fallback contract, pinned (v3 plan): mirrors the CLI flags actually used
    (incumbent qwopus-nvfp4-vllm, control none, no --matched-engine):
        summarize(arm, control=None, incumbent_decode=<qwopus A3 decode or
        None>, matched_engine=False)
    G2/G5 report unevaluated exactly as the CLI does in that mode."""
    return lb.summarize(arm_rec, None, incumbent_decode, False)


def _latest_glob(results_dir, pattern):
    import glob
    matches = glob.glob(os.path.join(results_dir, pattern))
    return max(matches) if matches else None


def _load_raw_arm(results_dir, arm):
    """Rebuild report.load_arm()'s raw record (mirrors its file-preference
    semantics: newest l2-graded.json else l2.json). Raw on purpose —
    leaderboard.summarize/report.py consume raw JSON; the whitelist governs
    what WE emit, not what the bench's own scorer reads."""
    l1p = _latest_glob(results_dir, os.path.join(f"{arm}-2*", "l1.json"))
    l2p = (_latest_glob(results_dir, os.path.join(f"{arm}-L2-*", "l2-graded.json"))
           or _latest_glob(results_dir, os.path.join(f"{arm}-L2-*", "l2.json")))
    hep = _latest_glob(results_dir, os.path.join(f"{arm}-HE-*", "he.json"))
    return {
        "arm": arm,
        "l1": _load_json(l1p) if l1p else None,
        "l2": _load_json(l2p) if l2p else None,
        "he": _load_json(hep) if hep else None,
    }


def _incumbent_decode(results_dir):
    """qwopus-nvfp4-vllm A3.median_decode_tok_s, or None when the incumbent
    arm has no L1 run (G5 then reports unevaluated, as with the CLI)."""
    arm = _load_raw_arm(results_dir, INCUMBENT_ARM)
    tests = (arm["l1"] or {}).get("tests") or {}
    return (tests.get("A3") or {}).get("median_decode_tok_s")


def _leaderboard_is_stale(results_dir, lb_path):
    """True when any run dir has file activity newer than LEADERBOARD.json's
    mtime — i.e. runs happened after the leaderboard was last generated.
    (mtime comparison, not just dates: catches same-day regen misses.)"""
    if not os.path.exists(lb_path):
        return True
    lb_mtime = os.path.getmtime(lb_path)
    for entry in os.listdir(results_dir):
        path = os.path.join(results_dir, entry)
        if not os.path.isdir(path):
            continue
        if not (L0_DIR_RE.match(entry) or RUN_DIR_RE.match(entry)):
            continue
        for f in os.listdir(path):
            try:
                if os.path.getmtime(os.path.join(path, f)) > lb_mtime:
                    return True
            except OSError:
                continue
    return False


def build_leaderboard_rows(results_dir, arms_out):
    """Leaderboard rows: LEADERBOARD.json passthrough when present AND fresh
    (computed by the CLI with its own flags); when missing OR stale, recompute
    via leaderboard.summarize with the pinned fallback contract.

    Returns {"rows": [...], "source": "file"|"fallback", "stale": bool}.
    """
    lb_path = os.path.join(results_dir, "LEADERBOARD.json")
    stale = _leaderboard_is_stale(results_dir, lb_path)
    if not stale and os.path.exists(lb_path):
        rows = _load_json(lb_path)
        if isinstance(rows, list):
            return {"rows": _safe(rows), "source": "file", "stale": False}

    lb = _get_leaderboard(results_dir)
    inc_dec = _incumbent_decode(results_dir)
    arms = (arms_out or load_results(results_dir))["arms"]
    rows = []
    if lb is not None:
        for arm in sorted(arms):
            raw = _load_raw_arm(results_dir, arm)
            rows.append(_summarize_arm(lb, raw, inc_dec))
        rows.sort(key=lb.sort_key)
    return {"rows": _safe(rows), "source": "fallback", "stale": stale}


# ---------------------------------------------------------------------------
# Task catalog (Task 3)
# ---------------------------------------------------------------------------

# Gate-bearing tasks: running (and passing) these tasks IS the gate evidence.
# Per plan: E1->G6, E3->G7, B6->G3.
TASK_GATE_MAP = {"E1": "G6", "E3": "G7", "B6": "G3"}

CATALOG_FIELDS = ("id", "name", "category", "profile", "trials", "timeout")


def load_catalog(tasks_dir):
    """Parse tasks/*.yaml into safe catalog entries.

    WHITELIST: only CATALOG_FIELDS + derived `gates` are copied. `prompt`,
    `rubric`, `assertions`, `setup`, `scratch_dir` are dropped — prompt/rubric
    are bench-internal content the dashboard has no business re-publishing.
    """
    import glob
    try:
        import yaml
    except ImportError:  # pragma: no cover - pyyaml is a documented dep
        raise SystemExit("pyyaml required (documented single exception)")
    out = []
    for p in sorted(glob.glob(os.path.join(tasks_dir, "*.yaml"))):
        try:
            with open(p) as f:
                d = yaml.safe_load(f) or {}
        except (OSError, yaml.YAMLError):
            continue  # malformed task file: skip, never fatal
        tid = d.get("id")
        if not tid:
            continue
        entry = {k: d.get(k) for k in CATALOG_FIELDS}
        entry["gates"] = [g for g in (TASK_GATE_MAP.get(tid),) if g]
        out.append(entry)
    return out


# ---------------------------------------------------------------------------
# Run timeline (Task 3)
# ---------------------------------------------------------------------------

# A dir whose newest file changed within this window is assumed to be a bench
# run in flight (matches the 15-min cron cadence).
RUNNING_WINDOW_S = 900

_LAYER_FILE = {"L1": "l1.json", "L2": "l2.json", "HE": "he.json", "L0": "l0.json"}


def build_timeline(results_dir, now=None):
    """Timeline rows for every (non-ignored, arm-shaped) dir.

    States: empty (aborted/never started) | running (file activity within
    RUNNING_WINDOW_S) | graded (layer's data file +, for L2, l2-graded.json)
    | raw (data file present but not graded).
    """
    import time
    if now is None:
        now = time.time()
    out = []
    for d in _scan_dirs(results_dir):
        if not d["files"]:
            state = "empty"
        else:
            mtimes = []
            for f in d["files"]:
                try:
                    mtimes.append(os.path.getmtime(os.path.join(d["path"], f)))
                except OSError:
                    continue  # file vanished mid-scan (live bench dir)
            if not mtimes:
                state = "empty"
                out.append({"dir": d["dir"], "arm": d["arm"],
                            "layer": d["layer"], "timestamp": d["ts"],
                            "state": state})
                continue
            newest = max(mtimes)
            if now - newest <= RUNNING_WINDOW_S:
                state = "running"
            elif d["layer"] == "L2":
                state = "graded" if "l2-graded.json" in d["files"] else "raw"
            else:
                state = "graded" if _LAYER_FILE[d["layer"]] in d["files"] else "raw"
        out.append({
            "dir": d["dir"], "arm": d["arm"], "layer": d["layer"],
            "timestamp": d["ts"], "state": state,
        })
    return out


# ---------------------------------------------------------------------------
# Assembly + CLI (Task 4)
# ---------------------------------------------------------------------------

DEFAULT_BENCH = os.path.expanduser("~/infra/tools/hermes-bench")


def build_snapshot(results_dir, tasks_dir):
    """One derived, SAFE dashboard.json. Only whitelisted fields ever reach
    the output; transcripts cannot leak by construction."""
    arms = load_results(results_dir)
    lb = build_leaderboard_rows(results_dir, arms)
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "leaderboard_rows": lb["rows"],
        "leaderboard_stale": lb["stale"],
        "leaderboard_source": lb["source"],
        "arms": arms["arms"],
        "catalog": load_catalog(tasks_dir),
        "timeline": build_timeline(results_dir),
    }


def _atomic_write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
        f.write("\n")
    os.replace(tmp, path)  # atomic: cron never sees a half-written file


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--results-dir", default=os.path.join(DEFAULT_BENCH, "results"))
    ap.add_argument("--tasks-dir", default=os.path.join(DEFAULT_BENCH, "tasks"))
    ap.add_argument("--out", default="data/dashboard/dashboard.json")
    args = ap.parse_args(argv)
    snap = build_snapshot(args.results_dir, args.tasks_dir)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    _atomic_write_json(args.out, snap)
    # serve/ dir: what the container mounts. A DIRECTORY bind mount survives
    # per-file renames (a single-FILE mount would pin the old inode after
    # os.replace and serve a frozen dashboard forever — verified live).
    serve_dir = os.path.join(os.path.dirname(os.path.abspath(args.out)), "serve")
    os.makedirs(serve_dir, exist_ok=True)
    _atomic_write_json(os.path.join(serve_dir, "dashboard.json"), snap)
    web_index = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "web", "index.html")
    serve_index = os.path.join(serve_dir, "index.html")
    with open(web_index) as f:
        idx = f.read()
    tmp_idx = os.path.join(serve_dir, "index.html.tmp")
    with open(tmp_idx, "w") as f:
        f.write(idx)
    os.replace(tmp_idx, os.path.join(serve_dir, "index.html"))
    print(f"wrote {args.out} + {serve_dir}/ "
          f"({os.path.getsize(args.out)} bytes)")


if __name__ == "__main__":
    main()
