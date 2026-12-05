#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""Measure four native CLI operations on one real document pair (Linux or macOS)."""

import argparse
import hashlib
import json
import lzma
import math
import os
from pathlib import Path
import platform
import posixpath
import re
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
import zlib


def identity(path):
    """Record unreadable inputs as well so the failed attempt stays in the report."""
    result = {"path": str(path)}
    try:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        result["sha256"] = digest.hexdigest()
    except OSError as error:
        result["error"] = str(error)
    return result


def check_docx(path):
    types_ns = "{http://schemas.openxmlformats.org/package/2006/content-types}"
    rels_ns = "{http://schemas.openxmlformats.org/package/2006/relationships}"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
    strict_office = "http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument"
    main_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
    with zipfile.ZipFile(path) as package:
        types = ET.fromstring(package.read("[Content_Types].xml"))
        if types.tag != types_ns + "Types":
            raise ValueError("missing OPC content-types root")
        overrides = {
            entry.attrib["PartName"]: entry.attrib["ContentType"] for entry in types.iterfind(types_ns + "Override")
        }
        defaults = {
            entry.attrib["Extension"].lower(): entry.attrib["ContentType"]
            for entry in types.iterfind(types_ns + "Default")
        }
        relationships = ET.fromstring(package.read("_rels/.rels"))
        if relationships.tag != rels_ns + "Relationships":
            raise ValueError("missing OPC relationships root")
        for rel in relationships.iterfind(rels_ns + "Relationship"):
            if rel.get("Type") in (office, strict_office) and rel.get("TargetMode", "Internal") == "Internal":
                name = posixpath.normpath(rel.attrib["Target"]).lstrip("/")
                extension = Path(name).suffix[1:].lower()
                if overrides.get("/" + name, defaults.get(extension)) != main_type:
                    raise ValueError("incorrect main document content type")
                with package.open(name) as part:
                    events = ET.iterparse(part, events=("start", "end"))
                    _, root = next(events)
                    if root.tag not in (
                        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document",
                        "{http://purl.oclc.org/ooxml/wordprocessingml/main}document",
                    ):
                        raise ValueError("incorrect Word main document root")
                    for event, element in events:
                        if event == "end":
                            element.clear()
                return
        raise ValueError("missing Word main document")


def check_pdf(path):
    with path.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            raise ValueError("missing PDF header")
        length = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, length - 1024))
        trailer = re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", stream.read())
        if not trailer or int(trailer[1]) >= length:
            raise ValueError("invalid PDF trailer")
        stream.seek(int(trailer[1]))
        if not re.match(rb"(?:xref\b|\d+\s+\d+\s+obj\b)", stream.read(64)):
            raise ValueError("invalid PDF cross-reference offset")


def kill_and_reap(pid):
    """Reap the measured child even if the host refuses a process-group signal."""
    try:
        os.killpg(pid, signal.SIGKILL)
    except (PermissionError, ProcessLookupError):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # The direct child exited before the fallback signal.
        except PermissionError:
            # Some hosts also deny signalling a child that has just exited.
            result = os.wait4(pid, os.WNOHANG)
            if result[0]:
                return result
            raise
    return os.wait4(pid, 0)


def measure(operation, argv, output, timeout):
    log = output.with_suffix(".log")
    row = {"operation": operation, "argv": argv, "output": str(output), "log": str(log)}
    with log.open("wb") as stream:
        start = time.monotonic()
        try:
            process = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True
            )
        except OSError as error:
            return dict(row, status="spawn_error", error=str(error))

        deadline = start + timeout
        timed_out = False
        try:
            while True:
                pid, status, usage = os.wait4(process.pid, os.WNOHANG)
                if pid:
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    timed_out = True
                    break
                time.sleep(min(0.001, left))
        except BaseException:
            _, status, _ = kill_and_reap(process.pid)
            process.returncode = os.waitstatus_to_exitcode(status)
            raise

        if timed_out:
            _, status, usage = kill_and_reap(process.pid)

        process.returncode = os.waitstatus_to_exitcode(status)
        row.update(
            elapsed_s=time.monotonic() - start,
            exit_code=process.returncode,
            peak_rss_bytes=usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024),
        )

    if timed_out:
        row["status"] = "timeout"
    elif process.returncode:
        row["status"] = "failed"
    elif not output.is_file() or output.stat().st_size == 0:
        row["status"] = "missing_output"
    else:
        try:
            if operation == "render":
                check_pdf(output)
            else:
                check_docx(output)
            row.update(status="ok", output_sha256=identity(output)["sha256"])
        except (
            OSError,
            KeyError,
            ValueError,
            EOFError,
            zipfile.BadZipFile,
            ET.ParseError,
            RuntimeError,
            zlib.error,
            lzma.LZMAError,
        ) as error:
            row.update(status="invalid_output", error=str(error))
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("modified", type=Path)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--run-dir", required=True, type=Path, help="new directory for this sample")
    parser.add_argument("--timeout", type=float, default=120, help="seconds per operation")
    args = parser.parse_args()
    if sys.platform not in ("linux", "darwin"):
        parser.error("per-process RSS measurement requires Linux or macOS")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be finite and positive")
    run = args.run_dir.resolve()
    try:
        run.mkdir(mode=0o700, parents=True, exist_ok=False)
    except OSError as error:
        parser.error(str(error))

    binary = args.binary.resolve()
    original = args.original.resolve()
    modified = args.modified.resolve()
    redline = run / "compare.docx"
    report = {
        "platform": platform.platform(),
        "cwd": os.getcwd(),
        "timeout_s": args.timeout,
        "font_environment": {
            key: os.getenv(key) for key in ("JUBARTE_FONT_DIR", "JUBARTE_SYSTEM_FONTS", "JUBARTE_FONT_INDEX")
        },
        "timeout_environment": {"JUBARTE_TIMEOUT": os.getenv("JUBARTE_TIMEOUT")},
        "binary": identity(binary),
        "original": identity(original),
        "modified": identity(modified),
        "operations": [],
    }
    for operation, arguments, output in (
        ("compare", ["compare", str(original), str(modified), "--datetime", "1970-01-01T00:00:00Z"], redline),
        ("accept", ["accept", str(redline)], run / "accept.docx"),
        ("reject", ["reject", str(redline)], run / "reject.docx"),
        ("render", ["convert", str(redline), "--revisions", "word"], run / "render.pdf"),
    ):
        argv = [str(binary), *arguments, "-o", str(output)]
        rows = report["operations"]
        if rows and rows[0]["status"] != "ok":
            rows.append({"operation": operation, "status": "blocked", "dependency": "compare"})
        else:
            rows.append(measure(operation, argv, output, args.timeout))

    changed = {}
    for label, path in (("binary", binary), ("original", original), ("modified", modified)):
        final_identity = identity(path)
        if final_identity != report[label]:
            changed[label] = final_identity
    report["changed_identities"] = changed
    (run / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return int(bool(changed) or any(row["status"] != "ok" for row in report["operations"]))


if __name__ == "__main__":
    sys.exit(main())
