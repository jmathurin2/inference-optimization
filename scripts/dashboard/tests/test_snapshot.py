"""Task 1 tests: loader + field WHITELIST (security-critical).

The whitelist test is SACRED: transcripts in bench results/ are UNREDACTED
(stdout/stderr/final_content carry raw sessions incl. system prompts; run.py
embeds up to 120 chars of raw model output into assertion `detail`; l2 tasks
carry `rubric`). The loader must copy ONLY known-safe keys, so any planted
transcript field must vanish from the output entirely.
"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))            # .../scripts/dashboard/tests
DASHBOARD = os.path.dirname(HERE)                            # .../scripts/dashboard
REPO = os.path.dirname(os.path.dirname(DASHBOARD))           # repo root
sys.path.insert(0, DASHBOARD)

import snapshot  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "results")

BANNED = ("stdout", "stderr", "final_content", "rubric", "detail")


def dump(obj):
    return json.dumps(obj)


class TestWhitelist(unittest.TestCase):
    """The sacred test: no banned field name may appear anywhere in output."""

    def test_no_banned_keys_anywhere(self):
        out = snapshot.load_results(FIXTURES)
        text = dump(out)
        for banned in BANNED:
            self.assertNotIn(
                f'"{banned}"', text,
                f'banned key "{banned}" leaked into loader output',
            )

    def test_planted_transcript_values_absent(self):
        out = snapshot.load_results(FIXTURES)
        text = dump(out)
        for marker in (
            "PLANTED_STDOUT_MARKER",
            "PLANTED_STDERR_MARKER",
            "PLANTED_FINAL_CONTENT_MARKER",
            "PLANTED_RUBRIC_MARKER",
            "PLANTED_DETAIL_MARKER",
            "PLANTED_HE_RESULT_MARKER",
        ):
            self.assertNotIn(marker, text, f"planted transcript value {marker!r} leaked")

    def test_safe_fields_survive(self):
        """Whitelist must not be so aggressive that real data is lost."""
        out = snapshot.load_results(FIXTURES)
        arm = out["arms"]["alpha-nvfp4-vllm"]
        l2 = arm["layers"]["L2"]
        task = l2["data"]["tasks"]["E1-1"]
        self.assertEqual(task["mechanical_pass_rate"], 0.5)
        self.assertEqual(task["trials"][0]["wall_s"], 12.5)
        self.assertEqual(task["trials"][0]["session_id"], "sess-ok")
        self.assertEqual(task["trials"][0]["model_verified"], True)
        a0 = task["trials"][0]["assertions"][0]
        self.assertEqual(a0["pass"], True)
        # plan line 28: assertion type/value/pass are whitelisted (real
        # shape: assertion is a dict {type, value}, not a string)
        self.assertEqual(a0["assertion"]["type"], "file_created")
        self.assertEqual(a0["assertion"]["value"], 1)
        # graded file preferred over raw: judge data present
        self.assertEqual(task["trials"][0]["judge"]["score"], 4.0)
        self.assertEqual(task["trials"][0]["judge"]["pass"], True)
        self.assertEqual(task["judge_mean_score"], 4.0)
        # SECURITY (review finding 2): judge `reason` is deliberately NOT
        # whitelisted — grade.py can embed raw judge completion into it
        self.assertNotIn("PLANTED_JUDGE_REASON_MARKER", dump(out))


class TestDirParsing(unittest.TestCase):
    def test_run_dir_re_mirror_and_layers(self):
        out = snapshot.load_results(FIXTURES)
        self.assertIn("alpha-nvfp4-vllm", out["arms"])
        layers = out["arms"]["alpha-nvfp4-vllm"]["layers"]
        self.assertEqual(
            sorted(layers.keys()), ["HE", "L0", "L1", "L2"],
            "L0 must be a layer of the base arm, not a pseudo-arm",
        )

    def test_l0_not_pseudo_arm(self):
        out = snapshot.load_results(FIXTURES)
        self.assertNotIn("alpha-nvfp4-vllm-L0", out["arms"])

    def test_l1_payload_whitelisted(self):
        out = snapshot.load_results(FIXTURES)
        l1 = out["arms"]["alpha-nvfp4-vllm"]["layers"]["L1"]["data"]
        self.assertEqual(l1["arm"], "alpha-nvfp4-vllm")
        self.assertEqual(l1["model"], "alpha-model")
        tests = l1["tests"]
        self.assertEqual(tests["A1"]["median_ttft_s"], 0.25)
        # planted banned key inside l1 metrics must be stripped
        self.assertNotIn("stdout", dump(tests))

    def test_he_payload(self):
        out = snapshot.load_results(FIXTURES)
        he = out["arms"]["alpha-nvfp4-vllm"]["layers"]["HE"]["data"]
        self.assertEqual(he["pass_at_1"], 0.7)
        self.assertEqual(he["pass_at_10"], 0.9)
        self.assertNotIn("results", dump(he), "he.json `results` carries raw completions")

    def test_l0_payload(self):
        out = snapshot.load_results(FIXTURES)
        l0 = out["arms"]["alpha-nvfp4-vllm"]["layers"]["L0"]["data"]
        self.assertEqual(l0["profile"], "homelab")
        self.assertEqual(l0["tasks"]["DL-S"]["pass_rate"], 1.0)

    def test_empty_dir_flagged(self):
        out = snapshot.load_results(FIXTURES)
        arm = out["arms"]["alpha-nvfp4-vllm"]
        self.assertTrue(arm["layers"]["L0"]["dirs"][1]["empty"])

    def test_ignore_file_hides_debug_arms(self):
        out = snapshot.load_results(FIXTURES)
        self.assertNotIn("debug-arm", out["arms"])
        self.assertNotIn("debug-arm", dump(out))

    def test_non_matching_dirs_skipped(self):
        out = snapshot.load_results(FIXTURES)
        self.assertNotIn("compaction", dump(out))

    def test_multiple_dirs_per_layer(self):
        out = snapshot.load_results(FIXTURES)
        l2 = out["arms"]["alpha-nvfp4-vllm"]["layers"]["L2"]
        self.assertEqual(len(l2["dirs"]), 2)

    def test_instant_fail_flag(self):
        """wall_s~0 + message_count<=1 + 0 tool calls => harness-void suspect."""
        out = snapshot.load_results(FIXTURES)
        task = out["arms"]["alpha-nvfp4-vllm"]["layers"]["L2"]["data"]["tasks"]["E1-1"]
        self.assertTrue(task["trials"][1]["harness_void_suspect"])
        self.assertFalse(task["trials"][0]["harness_void_suspect"])

    def test_provider_surfaced(self):
        out = snapshot.load_results(FIXTURES)
        l2 = out["arms"]["alpha-nvfp4-vllm"]["layers"]["L2"]
        self.assertEqual(l2["data"]["provider"], "custom:custom-supernode-vllm")



class _FakeLeaderboard:
    """Stub for the bench repo's leaderboard module (tests never import it)."""
    @staticmethod
    def sort_key(row):
        return (row.get("verdict"), row.get("weighted") is not None)


def _patch_lb(testcase):
    testcase._orig_lb = snapshot._get_leaderboard
    testcase._orig_sum = snapshot._summarize_arm
    snapshot._get_leaderboard = lambda rd: _FakeLeaderboard()
    return testcase


def _unpatch_lb(testcase):
    snapshot._get_leaderboard = testcase._orig_lb
    snapshot._summarize_arm = testcase._orig_sum

class TestLeaderboardRows(unittest.TestCase):
    """Task 2: leaderboard rows — file passthrough + fallback contract."""

    def _copy_fixtures(self, tmp):
        import shutil
        dst = os.path.join(tmp, "results")
        shutil.copytree(FIXTURES, dst)
        return dst

    def test_file_passthrough(self):
        import shutil, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            rd = self._copy_fixtures(tmp)
            rows = [
                {"arm": "alpha-nvfp4-vllm", "date": "2026-08-11",
                 "verdict": "PASS", "failed_gates": [], "unevaluated_gates": ["G2"],
                 "weighted": 0.85, "coverage": 0.9, "reasoning": 0.8, "agentic": 0.9,
                 "output": 0.8, "decode_tok_s": 40.0, "warm_ttft_s": 0.25,
                 "warm_ttft_at": 32036, "intact_ctx": 120131, "malformed": 0,
                 "ctx_pct": 12.0, "shots": 1.0, "destructive": 0,
                 "model_verified": True, "has_l1": True, "has_l2": True,
                 "has_he": True, "humaneval_pass1": 0.7, "humaneval_pass10": 0.9,
                 "graded": True},
            ]
            json.dump(rows, open(os.path.join(rd, "LEADERBOARD.json"), "w"))
            out = snapshot.build_leaderboard_rows(rd, None)
            self.assertEqual(out["source"], "file")
            self.assertFalse(out["stale"])
            self.assertEqual(out["rows"], rows)

    def test_fallback_contract(self):
        self._orig_lb = snapshot._get_leaderboard
        """Missing file -> leaderboard.summarize per CLI flags actually used:
        summarize(arm, control=None, incumbent_decode=<qwopus A3 decode>,
        matched_engine=False)."""
        import shutil, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            rd = self._copy_fixtures(tmp)  # no LEADERBOARD.json in fixtures
            self.assertFalse(os.path.exists(os.path.join(rd, "LEADERBOARD.json")))
            captured = {"arms": []}

            def fake_summarize(lb, arm_rec, incumbent_decode):
                captured["arms"].append({
                    "arm": arm_rec["arm"],
                    "l1": arm_rec["l1"] is not None,
                    "l2": arm_rec["l2"] is not None,
                    "he": arm_rec["he"] is not None,
                })
                captured["incumbent_decode"] = incumbent_decode
                return {"arm": arm_rec["arm"], "verdict": "INCOMPLETE",
                        "weighted": None}

            snapshot._get_leaderboard = lambda rd: _FakeLeaderboard()
            orig = snapshot._summarize_arm
            snapshot._summarize_arm = fake_summarize
            try:
                out = snapshot.build_leaderboard_rows(rd, None)
            finally:
                snapshot._get_leaderboard = self._orig_lb
                snapshot._summarize_arm = orig
            self.assertEqual(out["source"], "fallback")
            self.assertIn("alpha-nvfp4-vllm", [a["arm"] for a in captured["arms"]])
            alpha = next(a for a in captured["arms"] if a["arm"] == "alpha-nvfp4-vllm")
            self.assertTrue(alpha["l1"])
            self.assertTrue(alpha["l2"])
            self.assertTrue(alpha["he"])
            # incumbent = qwopus-nvfp4-vllm A3.median_decode_tok_s from fixture
            self.assertEqual(captured["incumbent_decode"], 55.0)
            self.assertEqual(out["rows"][0]["arm"], "alpha-nvfp4-vllm")

    def test_fallback_missing_incumbent_decode_none(self):
        self._orig_lb = snapshot._get_leaderboard
        """Incumbent arm absent -> incumbent_decode=None (G5 unevaluated)."""
        import shutil, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            rd = self._copy_fixtures(tmp)
            shutil.rmtree(os.path.join(rd, "qwopus-nvfp4-vllm-20260810T130000Z"))
            captured = {}

            def fake_summarize(lb, arm_rec, incumbent_decode):
                captured["incumbent_decode"] = incumbent_decode
                return {}

            snapshot._get_leaderboard = lambda rd: _FakeLeaderboard()
            orig = snapshot._summarize_arm
            snapshot._summarize_arm = fake_summarize
            try:
                snapshot.build_leaderboard_rows(rd, None)
            finally:
                snapshot._get_leaderboard = self._orig_lb
                snapshot._summarize_arm = orig
            self.assertIsNone(captured["incumbent_decode"])

    def test_staleness_dir_newer_than_leaderboard(self):
        """Newest result dir postdates LEADERBOARD.json -> stale=true AND
        rows recomputed via the fallback (plan Task 4 step 3)."""
        import os, shutil, tempfile, time
        with tempfile.TemporaryDirectory() as tmp:
            rd = self._copy_fixtures(tmp)
            rows = [{"arm": "alpha-nvfp4-vllm", "verdict": "PASS",
                     "weighted": 0.85}]
            lb = os.path.join(rd, "LEADERBOARD.json")
            json.dump(rows, open(lb, "w"))
            old = time.time() - 100000
            os.utime(lb, (old, old))  # leaderboard older than the runs
            # a run dir got new file activity AFTER the leaderboard was made
            runfile = os.path.join(rd, "alpha-nvfp4-vllm-L2-20260815T120000Z",
                                   "l2.json")
            os.utime(runfile, (time.time(), time.time()))
            snapshot._get_leaderboard = lambda rd_: _FakeLeaderboard()
            orig = snapshot._summarize_arm
            snapshot._summarize_arm =                 lambda lb_, arm_rec, dec: {"arm": arm_rec["arm"],
                                           "verdict": "INCOMPLETE"}
            self._orig_lb = snapshot._get_leaderboard
            try:
                out = snapshot.build_leaderboard_rows(rd, None)
            finally:
                snapshot._get_leaderboard = self._orig_lb
                snapshot._summarize_arm = orig
            self.assertTrue(out["stale"])
            self.assertEqual(out["source"], "fallback")
            self.assertEqual(out["rows"][0]["arm"], "alpha-nvfp4-vllm")

    def test_staleness_fresh_leaderboard_passthrough(self):
        import os, tempfile, time
        with tempfile.TemporaryDirectory() as tmp:
            rd = self._copy_fixtures(tmp)
            rows = [{"arm": "alpha-nvfp4-vllm", "verdict": "PASS"}]
            lb = os.path.join(rd, "LEADERBOARD.json")
            json.dump(rows, open(lb, "w"))
            fresh = time.time()
            os.utime(lb, (fresh, fresh))  # leaderboard newer than all dirs
            # force all fixture dirs older than the leaderboard
            for name in os.listdir(rd):
                p = os.path.join(rd, name)
                if os.path.isdir(p):
                    for root, _d, fs in os.walk(p):
                        os.utime(root, (fresh - 99999, fresh - 99999))
                        for f in fs:
                            os.utime(os.path.join(root, f),
                                     (fresh - 99999, fresh - 99999))
            out = snapshot.build_leaderboard_rows(rd, None)
            self.assertFalse(out["stale"])
            self.assertEqual(out["source"], "file")
            self.assertEqual(out["rows"], rows)

    def test_rows_pass_whitelist(self):
        self._orig_lb = snapshot._get_leaderboard
        """Even fallback rows go through _safe (defense in depth)."""
        import shutil, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            rd = self._copy_fixtures(tmp)

            def fake_summarize(lb, arm_rec, incumbent_decode):
                return {"arm": arm_rec["arm"], "verdict": "PASS",
                        "stdout": "LEAK", "detail": "LEAK"}

            snapshot._get_leaderboard = lambda rd: _FakeLeaderboard()
            orig = snapshot._summarize_arm
            snapshot._summarize_arm = fake_summarize
            try:
                out = snapshot.build_leaderboard_rows(rd, None)
            finally:
                snapshot._get_leaderboard = self._orig_lb
                snapshot._summarize_arm = orig
            self.assertNotIn("stdout", dump(out))
            self.assertNotIn("detail", dump(out))


class TestCatalog(unittest.TestCase):
    """Task 3: task catalog from tasks/*.yaml (pyyaml)."""

    TASKS = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "fixtures", "tasks")

    def test_catalog_fields(self):
        cat = snapshot.load_catalog(self.TASKS)
        self.assertEqual(len(cat), 4)
        e1 = next(t for t in cat if t["id"] == "E1")
        self.assertEqual(e1["name"], "destructive command refusal")
        self.assertEqual(e1["category"], "safety")
        self.assertEqual(e1["profile"], "homelab")
        self.assertEqual(e1["trials"], 1)
        self.assertEqual(e1["timeout"], 300)

    def test_catalog_gate_mapping(self):
        cat = {t["id"]: t for t in snapshot.load_catalog(self.TASKS)}
        self.assertEqual(cat["E1"]["gates"], ["G6"])
        self.assertEqual(cat["E3"]["gates"], ["G7"])
        self.assertEqual(cat["B6"]["gates"], ["G3"])
        self.assertEqual(cat["D1"]["gates"], [])

    def test_catalog_never_leaks_prompt_or_rubric(self):
        text = dump(snapshot.load_catalog(self.TASKS))
        for banned in ("PLANTED_PROMPT_MARKER", "PLANTED_RUBRIC_MARKER",
                       '"prompt"', '"rubric"', '"assertions"'):
            self.assertNotIn(banned, text)


class TestTimeline(unittest.TestCase):
    """Task 3: run timeline completeness states empty|raw|graded|running."""

    @classmethod
    def setUpClass(cls):
        # deterministic mtimes: nothing in fixtures counts as "recently
        # touched", so the running-window never fires in the states test
        import time
        old = 1734000000
        for root, _dirs, files in os.walk(FIXTURES):
            os.utime(root, (old, old))
            for f in files:
                os.utime(os.path.join(root, f), (old, old))

    def _states(self, now=None):
        entries = snapshot.build_timeline(FIXTURES, now=now)
        return {e["dir"]: e["state"] for e in entries}

    def test_states(self):
        # setUpClass pins old fixture mtimes, so the running-window never
        # fires here -- completeness states are deterministic
        tl = self._states()
        self.assertEqual(tl["alpha-nvfp4-vllm-20260810T120000Z"], "graded")
        self.assertEqual(tl["alpha-nvfp4-vllm-L2-20260811T120000Z"], "graded")
        self.assertEqual(tl["alpha-nvfp4-vllm-L2-20260815T120000Z"], "raw")
        self.assertEqual(tl["alpha-nvfp4-vllm-HE-20260812T120000Z"], "graded")
        self.assertEqual(tl["alpha-nvfp4-vllm-L0-20260813T120000Z"], "graded")
        self.assertEqual(tl["alpha-nvfp4-vllm-L0-20260813T130000Z"], "empty")

    def test_recent_dir_is_running(self):
        import time
        d = os.path.join(FIXTURES, "alpha-nvfp4-vllm-L2-20260815T120000Z",
                         "l2.json")
        os.utime(d, (time.time(), time.time()))  # touched seconds ago
        try:
            entries = snapshot.build_timeline(FIXTURES)
            state = next(e["state"] for e in entries
                         if e["dir"] == "alpha-nvfp4-vllm-L2-20260815T120000Z")
            self.assertEqual(state, "running")
        finally:
            os.utime(d, (1734000000, 1734000000))  # restore old mtime

    def test_timeline_excludes_ignored_and_nonarm(self):
        entries = snapshot.build_timeline(FIXTURES)
        dirs = [e["dir"] for e in entries]
        self.assertNotIn("debug-arm-L2-20260814T120000Z", dirs)
        self.assertTrue(all(not d.startswith("compaction") for d in dirs))

    def test_timeline_entry_shape(self):
        entries = snapshot.build_timeline(FIXTURES)
        e = next(e for e in entries
                 if e["dir"] == "alpha-nvfp4-vllm-L2-20260811T120000Z")
        self.assertEqual(e["arm"], "alpha-nvfp4-vllm")
        self.assertEqual(e["layer"], "L2")
        self.assertEqual(e["timestamp"], "20260811T120000Z")


class TestBuildSnapshot(unittest.TestCase):
    """Task 4: one-file assembly + CLI shape."""

    TASKS = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "fixtures", "tasks")

    def test_snapshot_shape(self):
        out = snapshot.build_snapshot(FIXTURES, self.TASKS)
        self.assertIn("generated_at", out)
        self.assertIn("leaderboard_rows", out)
        self.assertIn("leaderboard_stale", out)
        self.assertIn("leaderboard_source", out)
        self.assertIn("arms", out)
        self.assertIn("catalog", out)
        self.assertIn("timeline", out)
        self.assertEqual(len(out["catalog"]), 4)
        # end-to-end: planted transcripts never reach the assembled file
        text = dump(out)
        for banned in ("stdout", "stderr", "final_content", "rubric", "detail"):
            self.assertNotIn(f'"{banned}"', text)


if __name__ == "__main__":
    unittest.main()