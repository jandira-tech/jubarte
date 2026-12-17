# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""Exercise the operation profiler through its CLI with independently observed workers."""

import errno
import hashlib
import os
import runpy
import signal
import time
from unittest.mock import patch
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import struct
import zipfile

SCRIPT = Path(__file__).with_name("profile_document.py")
WORKER = """#!/usr/bin/env python3
import os, resource, shutil, sys, time
from pathlib import Path
op = sys.argv[1]
home = Path(os.environ["FAKE_ROOT"])
mode = (home / "mode").read_text()
if mode == "engine_deadline" and os.environ.get("JUBARTE_TIMEOUT"):
    sys.exit(124)
if mode == "mutate" and op == "compare":
    Path(sys.argv[2]).write_text("changed while profiling")
if mode == "fail" and op == "compare":
    sys.exit(23)
if mode in ("hang", "interrupt") and op == "accept":
    time.sleep(60)
if mode == "empty" and op == "reject":
    sys.exit(0)
buf = bytearray(10 * 1024 * 1024)
rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
out = Path(sys.argv[sys.argv.index("-o") + 1])
if mode == "junk" and op in ("accept", "convert"):
    out.write_text("truncated output")
else:
    shutil.copyfile(home / ("valid" + out.suffix), out)
out.with_suffix(".rss").write_text(str(rss))
"""


class ProfileDocument(unittest.TestCase):
    def profile(self, mode, timeout=5, env=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        binary = root / "fake cli"
        binary.write_text(WORKER)
        binary.chmod(0o755)
        (root / "mode").write_text(mode)
        for name in ("before.docx", "after.docx"):
            (root / name).write_text(name)
        repo = SCRIPT.resolve().parents[1]
        original = repo / "examples/adoption/08-accept-reject/original.docx"
        docx = root / "valid.docx"
        shutil.copyfile(original, docx)
        if mode in ("empty_types", "wrong_type", "truncated_xml", "deflate_error", "strict_rel"):
            with zipfile.ZipFile(original) as source, zipfile.ZipFile(docx, "w", zipfile.ZIP_DEFLATED) as dest:
                for name in source.namelist():
                    data = source.read(name)
                    if name == "[Content_Types].xml" and mode == "empty_types":
                        data = b""
                    if name == "[Content_Types].xml" and mode == "wrong_type":
                        data = data.replace(b"wordprocessingml.document.main+xml", b"unrelated.main+xml")
                    if name == "_rels/.rels" and mode == "strict_rel":
                        data = data.replace(
                            b"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
                            b"http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument",
                        )
                    if name == "word/document.xml" and mode == "truncated_xml":
                        data = data[: data.rindex(b"</w:document>")] + b" " * 20000
                    dest.writestr(name, data)
            if mode == "deflate_error":
                with zipfile.ZipFile(docx) as archive:
                    offset = archive.getinfo("word/document.xml").header_offset
                with docx.open("r+b") as stream:
                    stream.seek(offset + 26)
                    name_length, extra_length = struct.unpack("<HH", stream.read(4))
                    stream.seek(name_length + extra_length, 1)
                    stream.write(b"\x07")  # Deflate block type 3 is reserved.
        shutil.copyfile(repo / "examples/cli/visualize/out/edited/clean.pdf", root / "valid.pdf")
        run = root / "run"
        cmd = [
            sys.executable,
            str(SCRIPT),
            "--binary",
            str(binary),
            "--run-dir",
            str(run),
            "--timeout",
            str(timeout),
            str(root / "before.docx"),
            str(root / "after.docx"),
        ]
        environment = {**os.environ, "FAKE_ROOT": str(root), **(env or {})}
        if mode == "interrupt":
            return cmd, environment, run
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=25, env=environment)
        self.assertTrue((run / "report.json").exists(), p.stderr)
        return p.returncode, json.loads((run / "report.json").read_text()), run

    def test_records_fresh_child_peak_and_identities(self):
        code, report, run = self.profile("ok")
        self.assertEqual(code, 0)
        self.assertEqual(report["binary"]["sha256"], hashlib.sha256(WORKER.encode()).hexdigest())
        self.assertEqual(report["original"]["sha256"], hashlib.sha256(b"before.docx").hexdigest())
        rows = report["operations"]
        self.assertEqual([r["operation"] for r in rows], ["compare", "accept", "reject", "render"])
        self.assertIn("word", rows[-1]["argv"])
        for row in rows:
            observed = int(Path(row["output"]).with_suffix(".rss").read_text()) * (
                1 if sys.platform == "darwin" else 1024
            )
            self.assertGreaterEqual(row["peak_rss_bytes"], observed)
            self.assertLess(row["peak_rss_bytes"], observed + 8 * 1024 * 1024)
            self.assertGreater(row["elapsed_s"], 0)
            self.assertEqual(row["status"], "ok")
        self.assertEqual(run.stat().st_mode & 0o777, 0o700)
        self.assertIn("JUBARTE_FONT_INDEX", report["font_environment"])
        self.assertIn("JUBARTE_TIMEOUT", report["timeout_environment"])
        self.assertEqual(report["changed_identities"], {})

    def test_operations_run_on_private_snapshots(self):
        code, report, run = self.profile("ok")
        self.assertEqual(code, 0)
        inputs = run.resolve() / "inputs"
        self.assertEqual(inputs.stat().st_mode & 0o777, 0o700)
        for label in ("binary", "original", "modified"):
            entry = report[label]
            snapshot = Path(entry["path"])
            self.assertEqual(snapshot.parent, inputs)
            self.assertNotEqual(entry["source"], entry["path"])
            self.assertEqual(hashlib.sha256(snapshot.read_bytes()).hexdigest(), entry["sha256"])
        compare = report["operations"][0]["argv"]
        self.assertEqual(
            compare[:4], [report["binary"]["path"], "compare", report["original"]["path"], report["modified"]["path"]]
        )
        self.assertTrue(all(row["argv"][0] == report["binary"]["path"] for row in report["operations"]))

    def test_inherited_engine_deadline_does_not_reach_children(self):
        code, report, _ = self.profile("engine_deadline", env={"JUBARTE_TIMEOUT": "0.01"})
        self.assertEqual(code, 0, report)
        self.assertEqual([r["status"] for r in report["operations"]], ["ok"] * 4)
        self.assertEqual(report["timeout_environment"], {"JUBARTE_TIMEOUT": "0.01", "passed_to_children": False})

    def test_interrupt_writes_the_partial_report(self):
        for signum, code in ((signal.SIGINT, 130), (signal.SIGTERM, 143)):
            with self.subTest(signal=signum.name):
                cmd, environment, run = self.profile("interrupt", timeout=30)
                process = subprocess.Popen(cmd, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                deadline = time.monotonic() + 20
                while not (run / "accept.log").exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                time.sleep(0.2)
                process.send_signal(signum)
                _, stderr = process.communicate(timeout=20)
                self.assertEqual(process.returncode, code, stderr)
                report = json.loads((run / "report.json").read_text())
                self.assertEqual([r["status"] for r in report["operations"]], ["ok", "interrupted"])
                self.assertEqual(report["interrupted_by"], signum.name)

    def test_spawn_error_row_keeps_measurement_fields(self):
        measure = runpy.run_path(str(SCRIPT))["measure"]
        with tempfile.TemporaryDirectory() as folder:
            row = measure("compare", [str(Path(folder) / "missing")], Path(folder) / "unused.docx", 1)
        self.assertEqual(row["status"], "spawn_error")
        self.assertGreaterEqual(row["elapsed_s"], 0)
        self.assertIsNone(row["exit_code"])
        self.assertIsNone(row["peak_rss_bytes"])

    def test_blocked_rows_share_the_operation_schema(self):
        _, report, _ = self.profile("fail")
        fields = {"operation", "status", "argv", "output", "log", "elapsed_s", "exit_code", "peak_rss_bytes"}
        self.assertLessEqual(fields, set(report["operations"][0]))
        for row in report["operations"][1:]:
            self.assertLessEqual(fields, set(row))
            self.assertIsNone(row["exit_code"])
            self.assertIsNone(row["peak_rss_bytes"])

    def test_strict_main_document_relationship_is_accepted(self):
        code, report, _ = self.profile("strict_rel")
        self.assertEqual(code, 0)
        self.assertEqual([r["status"] for r in report["operations"]], ["ok"] * 4)

    def test_changed_input_invalidates_successful_operations(self):
        code, report, _ = self.profile("mutate")
        self.assertEqual(code, 1)
        self.assertEqual([r["status"] for r in report["operations"]], ["ok"] * 4)
        self.assertEqual(
            report["changed_identities"]["original"]["sha256"], hashlib.sha256(b"changed while profiling").hexdigest()
        )

    def test_failure_retains_blocked_operations(self):
        code, report, _ = self.profile("fail")
        self.assertEqual(code, 1)
        rows = report["operations"]
        self.assertEqual([r["status"] for r in rows], ["failed"] + ["blocked"] * 3)
        self.assertEqual(rows[0]["exit_code"], 23)

    def test_timeout_preserves_siblings(self):
        code, report, _ = self.profile("hang", 3)
        self.assertEqual(code, 1)
        self.assertEqual([r["status"] for r in report["operations"]], ["ok", "timeout", "ok", "ok"])

    def test_timeout_falls_back_when_group_signal_denied(self):
        measure = runpy.run_path(str(SCRIPT))["measure"]
        denied = PermissionError(errno.EPERM, "group signal denied")
        with tempfile.TemporaryDirectory() as folder, patch("os.killpg", side_effect=denied) as group:
            row = measure(
                "compare", [sys.executable, "-c", "import time; time.sleep(1)"], Path(folder) / "unused.docx", 0.05
            )
        group.assert_called_once()
        self.assertEqual(row["status"], "timeout")
        self.assertEqual(row["exit_code"], -signal.SIGKILL)

    def test_denied_child_signal_distinguishes_exit_from_live_child(self):
        kill_and_reap = runpy.run_path(str(SCRIPT))["kill_and_reap"]
        denied = PermissionError(errno.EPERM, "signal denied")
        with patch("os.killpg", side_effect=denied), patch("os.kill", side_effect=denied), patch("os.wait4") as wait:
            wait.return_value = (42, 0, None)
            self.assertEqual(kill_and_reap(42), wait.return_value)
            wait.return_value = (0, 0, None)
            with self.assertRaises(PermissionError):
                kill_and_reap(42)

    def test_missing_artifact_fails(self):
        code, report, _ = self.profile("empty")
        self.assertEqual(code, 1)
        self.assertEqual(report["operations"][2]["status"], "missing_output")

    def test_junk_docx_and_pdf_fail_after_successful_exit(self):
        code, report, _ = self.profile("junk")
        self.assertEqual(code, 1)
        self.assertEqual([r["status"] for r in report["operations"]], ["ok", "invalid_output", "ok", "invalid_output"])

    def test_unreadable_or_misdeclared_word_parts_fail_compare(self):
        for mode in ("empty_types", "wrong_type", "truncated_xml", "deflate_error"):
            with self.subTest(mode=mode):
                code, report, _ = self.profile(mode)
                self.assertEqual(code, 1)
                self.assertEqual(
                    [r["status"] for r in report["operations"]], ["invalid_output", "blocked", "blocked", "blocked"]
                )


if __name__ == "__main__":
    unittest.main()
