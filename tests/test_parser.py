#!/usr/bin/env python3
"""Parser tests using the synthetic fixtures. Run: python3 -m unittest discover tests"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import adb_camera_doctor as doctor  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(__file__), "..", "fixtures")


def read(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return fh.read()


class TestParseDumpsys(unittest.TestCase):
    def test_cameras_extracted(self):
        summary = doctor.parse_dumpsys_camera(read("sample_dumpsys.txt"))
        self.assertEqual(summary["camera_count"], 3)
        by_id = {c["id"]: c for c in summary["cameras"]}
        self.assertEqual(by_id["0"]["facing"], "back")
        self.assertEqual(by_id["0"]["hal_version"], "3.6")
        self.assertEqual(by_id["1"]["facing"], "front")
        self.assertEqual(by_id["2"]["hal_version"], "3.5")

    def test_empty_dump(self):
        summary = doctor.parse_dumpsys_camera("nothing camera-like here")
        self.assertEqual(summary["camera_count"], 0)

    def test_missing_fields_not_guessed(self):
        summary = doctor.parse_dumpsys_camera("Camera ID: 7\n")
        self.assertIsNone(summary["cameras"][0]["facing"])
        self.assertIsNone(summary["cameras"][0]["hal_version"])


class TestParseGetpropAndLogcat(unittest.TestCase):
    def test_getprop(self):
        props = doctor.parse_getprop(read("sample_getprop.txt"))
        self.assertEqual(props["ro.product.model"], "Synthetic Test Phone")
        self.assertEqual(props["ro.build.version.sdk"], "35")

    def test_logcat_filter(self):
        kept = doctor.filter_logcat(read("sample_logcat.txt"))
        self.assertEqual(len(kept), 8)
        self.assertTrue(all("unrelated" not in line for line in kept))


class TestMockReport(unittest.TestCase):
    def test_mock_mode_writes_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            code = doctor.main(["--mock", "--output-dir", tmp])
            self.assertEqual(code, 0)
            folders = os.listdir(tmp)
            self.assertEqual(len(folders), 1)
            report = os.path.join(tmp, folders[0], "report.md")
            with open(report, encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("Camera count found in dump: 3", text)
            self.assertIn("Synthetic Test Phone", text)
            for name in ("getprop.txt", "dumpsys_media_camera.txt",
                         "logcat_camera.txt"):
                self.assertTrue(os.path.exists(os.path.join(tmp, folders[0], name)))


if __name__ == "__main__":
    unittest.main()
