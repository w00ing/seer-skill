"""Deterministic Live checks with no desktop access or real baseline writes."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "seer" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import live_watch
from ui_inspect import InspectionError

CLI = runpy.run_path(str(SCRIPTS / "seer"))
PAIR = ("--transition", "0,0,10,5", "0,5,10,5")
START = [0, 0, 0, 0, 0]
STALE = [100000, 20, 20, 0, 0]
FRESH = [200000, 20, 0, 50, 50]
IDLE = [300000]


def options(*args):
    return CLI["parser"]().parse_args(["live", "--window-id", "22", "--duration", "0.3", *args])


def document(rows, **extra):
    return {"schema_version": 1, "status": "pass", "source": "ScreenCaptureKit", "window_id": 22,
            "width": 20, "height": 20, "scale": 2, "regions": [[0, 0, 20, 10], [0, 10, 20, 10]],
            "samples": rows, **extra}


class LiveVerdictTests(unittest.TestCase):
    def evaluate(self, rows, *args, **extra):
        return live_watch.evaluate(document(rows, **extra), 22, live_watch._condition(options(*PAIR, *args)))

    def test_transient_failure_survives_recovery_and_later_missing_evidence(self):
        result = self.evaluate([START, STALE, FRESH, IDLE], focus_index=1)
        self.assertEqual((result["status"], result["reason"]), ("fail", "stale_content"))
        self.assertEqual(result["first_violation"]["at_ms"], 100)
        self.assertEqual(result["final_changed"], [True, True])
        self.assertEqual(result["key_samples"], {"first": 0, "event": 1, "last": 2})
        self.assertTrue(result["coverage"]["complete"])
        interrupted = self.evaluate([START, STALE], focus_index=1, issue="stream_stopped")
        self.assertEqual(interrupted["status"], "fail")
        self.assertFalse(interrupted["coverage"]["complete"])

    def test_clean_transition_allows_loading_and_requires_both_regions_at_end(self):
        clean = self.evaluate([START, [100000, 15, 15, 75, 75], [200000, 15, 0, 50, 70], IDLE])
        self.assertEqual((clean["status"], clean["reason"]), ("pass", "transition_observed"))
        self.assertEqual(clean["coverage"]["idle_signals"], 1)
        self.assertEqual(clean["event_count"], 2)
        missing = self.evaluate([START, [100000], [200000], IDLE])
        self.assertEqual((missing["status"], missing["reason"]), ("fail", "transition_incomplete"))

    def test_threshold_is_per_region_and_equality_is_allowed(self):
        rows = [START, [100000, 20, 20, 20, 20], [200000, 21, 1, 20, 0], IDLE]
        result = self.evaluate(rows, "--max-diff-percent", "10", focus_index=2)
        self.assertEqual(result["event_count"], 1)
        self.assertEqual(result["first_violation"]["sample"], 2)

    def test_gap_short_observation_and_closed_window_cannot_pass(self):
        for samples, issue in (([START, [200000, 5, 5, 5, 5], IDLE], None),
                               ([START], None), ([START, [100000]], "window_unavailable")):
            with self.subTest(issue=issue, signals=len(samples)):
                result = self.evaluate(samples, issue=issue)
                self.assertEqual(result["status"], "error")
                self.assertFalse(result["coverage"]["complete"])
                self.assertEqual(result["error"]["code"], issue or "insufficient_evidence")
                self.assertIn("recovery", result)

    def test_observation_only_and_unchanged_contracts_are_distinct(self):
        doc = document([[0, 0, 0], [100000, 16, 16], [200000, 0, 16], IDLE],
                       regions=[[0, 0, 20, 20]], focus_index=1)
        for flags, expected in (((), "pass"), (("--fail-on-change",), "fail")):
            result = live_watch.evaluate(doc, 22, live_watch._condition(options(*flags)))
            self.assertEqual(result["status"], expected)
            self.assertEqual(result["event_count"], 2)
            self.assertEqual(result["final_changed"], [False])
            self.assertEqual(result["first_violation"] is None, expected == "pass")

    def test_first_violation_is_kept_even_when_event_summary_is_full(self):
        rows = [START]
        for i in range(1, 150):
            rows.append([i * 2000, 0, 0, i % 2, 1])
        rows.append([300000, 50, 50, 0, 1])
        result = self.evaluate(rows, focus_index=150)
        self.assertEqual(len(result["events"]), live_watch.MAX_EVENTS)
        self.assertTrue(result["events_truncated"])
        self.assertEqual(result["first_violation"]["sample"], 150)
        self.assertEqual(result["status"], "fail")

    def test_malformed_streams_never_produce_verdicts(self):
        valid = document([START, STALE, FRESH, IDLE], focus_index=1)
        for change in ({"window_id": 33}, {"source": "fake"}, {"width": True},
                       {"scale": 1}, {"regions": [[0, 0, 20, 20]]},
                       {"focus_index": True}, {"focus_index": 2}, {"samples": []},
                       {"samples": [[0]]}, {"samples": [[0, 20, 0, 0, 0]]},
                       {"samples": [START, [5, 1, 1]]}, {"samples": [START, [9], [8]]},
                       {"samples": [START, [100, 1, 0, 0, 0]]},
                       {"samples": [START, [100, 201, 201, 0, 0]]},
                       {"samples": [START, [False]]}, {"samples": [START, IDLE, [400000]]},
                       {"samples": [START] * 4097}):
            with self.subTest(field=list(change)), self.assertRaises(InspectionError) as caught:
                live_watch.evaluate({**valid, **change}, 22, live_watch._condition(options(*PAIR)))
            self.assertEqual(caught.exception.code, "invalid_subprocess_output")


class LiveCommandTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name).resolve()
        for context in (patch.dict(os.environ, {"SEER_OUT_DIR": str(self.work)}),
                        patch.object(sys, "platform", "darwin"),
                        patch.object(live_watch.native, "_get_native_binary", return_value=self.work / "worker")):
            context.start()
            self.addCleanup(context.stop)

    def invoke(self, *args):
        output, diagnostics = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["seer", "live", *args, "--json"]), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(diagnostics):
            code = CLI["main"]()
        return code, json.loads(output.getvalue()), diagnostics.getvalue()

    def test_invalid_arguments_never_start_capture(self):
        invalid = [("--window-id", "0"), ("--duration", "nan"), ("--duration", "31"),
                   ("--timeout", "0.25"), ("--max-gap-ms", "-1"), ("--max-diff-percent", "inf"),
                   ("--max-diff-percent", "100"), ("--ocr",), ("--region", "0,0,-1,1"),
                   ("--transition", "0,0,4,4", "2,2,1,1"), (*PAIR, "--region", "0,0,4,4"),
                   (*PAIR, "--fail-on-change"), ("--process", "OtherApp")]
        for args in invalid:
            with self.subTest(args=args):
                code, body, _ = self.invoke("--window-id", "22", *args)
                self.assertEqual((code, body["operation"], body["error"]["code"]), (2, "live", "invalid_arguments"))
        live_watch.native._get_native_binary.assert_not_called()

    def test_cli_writes_a_metadata_only_trace_and_consistent_report(self):
        raw = document([START, STALE, FRESH, IDLE], focus_index=1)
        with patch.object(live_watch.native, "_run_process", return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(raw), "")) as worker:
            code, body, _ = self.invoke("--window-id", "22", "--duration", ".3", *PAIR)
        self.assertEqual((code, body["status"]), (1, "fail"))
        config = json.loads(worker.call_args.args[0][-1])
        self.assertFalse(config["saveFrames"] or config["axEvents"])
        self.assertFalse(list(self.work.rglob("*.png")))
        self.assertFalse((self.work / "loop").exists())
        trace = json.loads(Path(body["artifacts"]["trace"]).read_text())
        self.assertEqual(trace["verdict"], "fail")
        self.assertNotIn("status", trace)
        report = Path(body["artifacts"]["report"])
        self.assertEqual(json.loads(report.read_text()), body)
        summary = live_watch.evaluate(trace, 22, trace["condition"])
        self.assertEqual(summary["first_violation"], body["first_violation"])
        markdown = self.work / "summary.md"
        cli = subprocess.run([sys.executable, str(SCRIPTS / "seer"), "report", str(report),
                              "--out", str(markdown)], capture_output=True, text=True)
        self.assertEqual(json.loads(cli.stdout)["source_status"], "fail")
        self.assertIn("First violation: 100 ms", markdown.read_text())

    def test_optional_images_are_hash_bound_and_ocr_is_advisory(self):
        def worker(command, deadline, *, cwd, forward_stderr):
            for role in ("first", "event", "last"):
                for i in (0, 1):
                    Image.new("RGB", (20, 10), "red").save(cwd / f"{role}-{i}.png")
            raw = document([START, STALE, FRESH, IDLE], focus_index=1,
                           accessibility={"registered": [], "events": [], "truncated": False})
            return subprocess.CompletedProcess(command, 0, json.dumps(raw), "")

        with patch.object(live_watch.native, "_run_process", side_effect=worker), \
                patch.object(live_watch.native, "_run_native", side_effect=InspectionError("ocr_failed", "no text")):
            result = live_watch.observe(options(*PAIR, "--save-frames", "--ocr", "--ax-events"))
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["ocr_error"]["code"], "ocr_failed")
        self.assertEqual(len(result["images"]), 6)
        for image in result["images"]:
            self.assertEqual(hashlib.sha256(Path(image["path"]).read_bytes()).hexdigest(), image["sha256"])

    def test_invalid_frames_and_worker_errors_do_not_publish(self):
        raw = document([START, STALE, FRESH, IDLE], focus_index=1)
        for failure in (subprocess.CompletedProcess([], 0, json.dumps(raw), ""),
                        InspectionError("query_timeout", "fixture"),
                        subprocess.CompletedProcess([], 2, "invalid", "")):
            with self.subTest(value=str(failure)[:20]), patch.object(live_watch.native, "_run_process",
                                                                    side_effect=[failure]):
                code, body, _ = self.invoke("--window-id", "22", "--duration", ".3", *PAIR, "--save-frames")
                self.assertEqual((code, body["status"]), (2, "error"))
                self.assertEqual(list((self.work / "live").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
