# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""Exercise the operation profiler through its CLI with independently observed workers."""

import hashlib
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
import resource, shutil, sys, time
from pathlib import Path
op = sys.argv[1]
mode = Path(__file__).with_name("mode").read_text()
if mode == "fail" and op == "compare":
    sys.exit(23)
if mode == "hang" and op == "accept":
    time.sleep(60)
if mode == "empty" and op == "reject":
    sys.exit(0)
buf = bytearray(10 * 1024 * 1024)
rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
out = Path(sys.argv[sys.argv.index("-o") + 1])
if mode == "junk" and op in ("accept", "convert"):
    out.write_text("truncated output")
else:
    shutil.copyfile(Path(__file__).with_name("valid" + out.suffix), out)
out.with_suffix(".rss").write_text(str(rss))
"""


class ProfileDocument(unittest.TestCase):
    def profile(self, mode, timeout=5):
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
        if mode in ("empty_types", "wrong_type", "truncated_xml", "deflate_error"):
            with zipfile.ZipFile(original) as source, zipfile.ZipFile(docx, "w", zipfile.ZIP_DEFLATED) as dest:
                for name in source.namelist():
                    data = source.read(name)
                    if name == "[Content_Types].xml" and mode == "empty_types":
                        data = b""
                    if name == "[Content_Types].xml" and mode == "wrong_type":
                        data = data.replace(b"wordprocessingml.document.main+xml", b"unrelated.main+xml")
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
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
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
        self.assertTrue(run.is_dir())

    def test_failure_retains_blocked_operations(self):
        code, report, _ = self.profile("fail")
        self.assertEqual(code, 1)
        rows = report["operations"]
        self.assertEqual([r["status"] for r in rows], ["failed"] + ["blocked"] * 3)
        self.assertEqual(rows[0]["exit_code"], 23)

    def test_timeout_preserves_siblings(self):
        code, report, _ = self.profile("hang", 0.5)
        self.assertEqual(code, 1)
        self.assertEqual([r["status"] for r in report["operations"]], ["ok", "timeout", "ok", "ok"])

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
