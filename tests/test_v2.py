#!/usr/bin/env python3
"""v2 tests: timeline, classification, processes, platform, rules, dumpsys.

Run: python3 -m unittest discover tests
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import adb_camera_doctor as doctor  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(__file__), "..", "fixtures")
ROOT = os.path.join(os.path.dirname(__file__), "..")


def read(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return fh.read()


class TestTimeline(unittest.TestCase):
    def test_stage_sequence(self):
        events = doctor.extract_timeline(read("sample_logcat.txt"))
        self.assertEqual(
            [e["stage"] for e in events],
            ["open", "configure", "capture-request", "capture-result",
             "capture-request", "flush", "fence", "close"])
        self.assertEqual(events[0]["tag"], "CameraService")
        self.assertTrue(events[0]["time"].startswith("01-01"))

    def test_unrelated_lines_ignored(self):
        events = doctor.extract_timeline(
            "01-01 00:00:01.000  1  1 I Other: flush the toilet\n")
        self.assertEqual(events, [])


class TestClassification(unittest.TestCase):
    def setUp(self):
        log = read("sample_logcat.txt")
        self.failures = {f["category"]: f for f in doctor.classify_failures(
            doctor.extract_timeline(log), log)}

    def test_observed_categories(self):
        self.assertTrue(self.failures["request-no-result"]["observed"])
        self.assertTrue(self.failures["flush-timeout"]["observed"])
        self.assertTrue(self.failures["fence-stall"]["observed"])

    def test_not_observed_categories(self):
        # Clean disconnect and successful configure must not be failures.
        self.assertFalse(self.failures["configure-rejected"]["observed"])
        self.assertFalse(self.failures["open-failed"]["observed"])
        self.assertFalse(self.failures["hal-death-disconnect"]["observed"])
        self.assertEqual(self.failures["open-failed"]["evidence"], [])

    def test_configure_rejected_and_death(self):
        log = (
            "01-01 00:00:01.000  1  1 E Camera3Device: configureStreams "
            "failed: stream combination rejected\n"
            "01-01 00:00:02.000  1  1 E CameraService: camera provider died\n")
        failures = {f["category"]: f for f in doctor.classify_failures(
            doctor.extract_timeline(log), log)}
        self.assertTrue(failures["configure-rejected"]["observed"])
        self.assertTrue(failures["hal-death-disconnect"]["observed"])


class TestProcesses(unittest.TestCase):
    def test_fixture_inventory(self):
        summary = doctor.summarize_processes(read("sample_ps.txt"))
        self.assertTrue(summary["available"])
        self.assertTrue(summary["hal_present"])
        self.assertTrue(summary["cameraserver_present"])
        self.assertEqual(summary["multiple_pids"], {})

    def test_absent_and_unavailable(self):
        summary = doctor.summarize_processes(
            "USER PID PPID VSZ RSS WCHAN ADDR S NAME\n"
            "root 1 0 100 100 0 0 S init\n")
        self.assertFalse(summary["hal_present"])
        self.assertIsNone(doctor.summarize_processes(None)["hal_present"])

    def test_multiple_pids_reported_not_proven_restart(self):
        ps = ("USER PID PPID VSZ RSS WCHAN ADDR S NAME\n"
              "camerahal 100 1 100 100 0 0 S camerahalserver\n"
              "camerahal 200 1 100 100 0 0 S camerahalserver\n")
        summary = doctor.summarize_processes(ps)
        self.assertEqual(summary["multiple_pids"]["camera-hal-server"],
                         ["100", "200"])


class TestPlatformClues(unittest.TestCase):
    def test_fixture_clues(self):
        props = doctor.parse_getprop(read("sample_getprop.txt"))
        platform = doctor.infer_platform(props, read("sample_modules.txt"))
        self.assertEqual(platform["family"], "MediaTek-like")
        self.assertIn("ISP7", platform["isp_generation"])
        self.assertTrue(any("camsys" in c for c in platform["clues"]))

    def test_no_clues(self):
        platform = doctor.infer_platform({"ro.hardware": "synthetic"}, None)
        self.assertIsNone(platform["family"])
        self.assertEqual(platform["clues"], [])


class TestRules(unittest.TestCase):
    def test_example_rules_match_nothing_real(self):
        rules = doctor.load_rules(os.path.join(ROOT, "rules.example.json"))
        events = doctor.extract_timeline(read("sample_logcat.txt"),
                                         rules=rules)
        self.assertTrue(all(not e["rules"] for e in events))

    def test_custom_rule_matching(self):
        payload = {"rules": [{
            "name": "synthetic-rule", "stage": "capture",
            "match": {"tag": "SyntheticVendorTag",
                      "contains": ["synthetic stall"]},
            "severity": "error", "hint": "synthetic"}]}
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as fh:
            json.dump(payload, fh)
            path = fh.name
        try:
            rules = doctor.load_rules(path)
        finally:
            os.unlink(path)
        log = ("01-01 00:00:01.000  1  1 E SyntheticVendorTag: "
               "synthetic stall in camera pipeline\n")
        events = doctor.extract_timeline(log, rules=rules)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["rules"], ["synthetic-rule"])

    def test_invalid_rules_rejected(self):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as fh:
            fh.write("{}")
            path = fh.name
        try:
            with self.assertRaises(doctor.CollectionError):
                doctor.load_rules(path)
        finally:
            os.unlink(path)


class TestDeeperDumpsys(unittest.TestCase):
    def setUp(self):
        self.summary = doctor.parse_dumpsys_camera(read("sample_dumpsys.txt"))

    def test_characteristics(self):
        by_id = {c["id"]: c for c in self.summary["cameras"]}
        self.assertEqual(by_id["0"]["orientation"], "90")
        self.assertTrue(by_id["0"]["flash_available"])
        self.assertFalse(by_id["1"]["flash_available"])
        self.assertIn("MANUAL_SENSOR", by_id["0"]["capabilities"])
        self.assertEqual(by_id["0"]["focal_lengths"], "4.5")
        self.assertIsNone(by_id["2"]["flash_available"])

    def test_active_clients_and_streams(self):
        self.assertEqual(len(self.summary["active_clients"]), 1)
        client = self.summary["active_clients"][0]
        self.assertEqual(client["package"], "com.example.synthetic.camera")
        self.assertEqual(client["pid"], "4321")
        self.assertEqual(client["api_level"], "2")
        self.assertEqual(len(self.summary["streams"]), 2)
        self.assertEqual(self.summary["streams"][0]["width"], 1920)
        self.assertEqual(self.summary["streams"][1]["format"], "JPEG")


class TestMockReportV2(unittest.TestCase):
    def test_report_sections(self):
        with tempfile.TemporaryDirectory() as tmp:
            code = doctor.main(["--mock", "--output-dir", tmp])
            self.assertEqual(code, 0)
            folder = os.path.join(tmp, os.listdir(tmp)[0])
            with open(os.path.join(folder, "report.md"),
                      encoding="utf-8") as fh:
                text = fh.read()
            for needle in ("Platform clues (clues, not confirmation)",
                           "Lifecycle stage timeline",
                           "Failure classification",
                           "HAL process present, but requests "
                           "appear stalled",
                           "not observed in captured log",
                           "adb-camera-doctor 0.2.0"):
                self.assertIn(needle, text)
            for name in ("ps.txt", "vendor_modules.txt"):
                self.assertTrue(os.path.exists(os.path.join(folder, name)))


if __name__ == "__main__":
    unittest.main()
