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


def snapshot(source, target, mode):
    """Copy `source` to a new private file, hashing the bytes as they are copied.

    The operations read the copy, so the digest names exactly the bytes measured.
    """
    result = {"source": str(source), "path": str(target)}
    try:
        digest = hashlib.sha256()
        with source.open("rb") as reader:
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
            with os.fdopen(descriptor, "wb") as writer:
                for block in iter(lambda: reader.read(1024 * 1024), b""):
                    digest.update(block)
                    writer.write(block)
        result["sha256"] = digest.hexdigest()
    except OSError as error:
        result["error"] = str(error)
    return result


def check_docx(path):
    types_ns = "{http://schemas.openxmlformats.org/package/2006/content-types}"
    rels_ns = "{http://schemas.openxmlformats.org/package/2006/relationships}"
    # Transitional and Strict officeDocument relationship types share this
    # suffix; the main part's content type is checked below.
    office_suffix = "/relationships/officeDocument"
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
            if rel.get("Type", "").endswith(office_suffix) and rel.get("TargetMode", "Internal") == "Internal":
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


class Interrupted(BaseException):
    """A termination signal that should still leave a report behind."""


def on_signal(signum, _frame):
    raise Interrupted(signum)


def base_row(operation, argv, output):
    """Every row carries the same measurement fields; null means not measured."""
    return {
        "operation": operation,
        "argv": argv,
        "output": str(output),
        "log": str(output.with_suffix(".log")),
        "elapsed_s": None,
        "exit_code": None,
        "peak_rss_bytes": None,
    }


def measure(operation, argv, output, timeout, env=None):
    log = output.with_suffix(".log")
    row = base_row(operation, argv, output)
    with log.open("wb") as stream:
        start = time.monotonic()
        try:
            process = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=env,
            )
        except OSError as error:
            return dict(row, status="spawn_error", elapsed_s=time.monotonic() - start, error=str(error))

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


def write_report(run, report):
    """Replace report.json atomically, so a reader never sees half a report."""
    partial = run / "report.json.partial"
    partial.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    os.replace(partial, run / "report.json")


def finalize_identities(report):
    """Hash the measured copies again and record, under `changed_identities`,
    each one whose bytes no longer match its snapshot. Returns that mapping;
    an unreadable copy counts as changed only if its snapshot had a digest."""
    changed = {}
    for label in ("binary", "original", "modified"):
        final_identity = identity(Path(report[label]["path"]))
        if final_identity.get("sha256") != report[label].get("sha256"):
            changed[label] = final_identity
    report["changed_identities"] = changed
    return changed


def record_interrupted(rows, current, **extra):
    """Append `current` as an `interrupted` row, unless its operation already
    has a row: a signal can land after an operation's row is appended and
    before `current` is cleared, and one execution keeps one outcome."""
    if current is not None and not any(row["operation"] == current["operation"] for row in rows):
        rows.append(dict(current, status="interrupted", **extra))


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

    inputs = run / "inputs"
    inputs.mkdir(mode=0o700)
    sources = {
        "binary": (args.binary.resolve(), inputs / args.binary.name, 0o700),
        "original": (args.original.resolve(), inputs / ("original" + args.original.suffix), 0o600),
        "modified": (args.modified.resolve(), inputs / ("modified" + args.modified.suffix), 0o600),
    }
    binary, original, modified = (target for _, target, _ in sources.values())
    redline = run / "compare.docx"
    # The profiler's --timeout is the only deadline: an inherited engine
    # deadline would end samples early as plain failures.
    child_env = {key: value for key, value in os.environ.items() if key != "JUBARTE_TIMEOUT"}
    report = {
        "platform": platform.platform(),
        "cwd": os.getcwd(),
        "timeout_s": args.timeout,
        "font_environment": {
            key: os.getenv(key) for key in ("JUBARTE_FONT_DIR", "JUBARTE_SYSTEM_FONTS", "JUBARTE_FONT_INDEX")
        },
        "timeout_environment": {"JUBARTE_TIMEOUT": os.getenv("JUBARTE_TIMEOUT"), "passed_to_children": False},
        "operations": [],
    }
    for label, (source, target, mode) in sources.items():
        report[label] = snapshot(source, target, mode)
    write_report(run, report)

    rows = report["operations"]
    current = None
    previous = signal.signal(signal.SIGTERM, on_signal)
    try:
        for operation, arguments, output in (
            ("compare", ["compare", str(original), str(modified), "--datetime", "1970-01-01T00:00:00Z"], redline),
            ("accept", ["accept", str(redline)], run / "accept.docx"),
            ("reject", ["reject", str(redline)], run / "reject.docx"),
            ("render", ["convert", str(redline), "--revisions", "word"], run / "render.pdf"),
        ):
            argv = [str(binary), *arguments, "-o", str(output)]
            current = base_row(operation, argv, output)
            if rows and rows[0]["status"] != "ok":
                rows.append(dict(current, status="blocked", dependency="compare"))
            else:
                rows.append(measure(operation, argv, output, args.timeout, child_env))
            current = None
            write_report(run, report)
    except (KeyboardInterrupt, Interrupted) as error:
        signum = error.args[0] if isinstance(error, Interrupted) else signal.SIGINT
        record_interrupted(rows, current)
        report["interrupted_by"] = signal.Signals(signum).name
        finalize_identities(report)
        write_report(run, report)
        return 128 + signum
    except BaseException as error:
        record_interrupted(rows, current, error=repr(error))
        finalize_identities(report)
        write_report(run, report)
        raise
    finally:
        signal.signal(signal.SIGTERM, previous)

    changed = finalize_identities(report)
    write_report(run, report)
    return int(bool(changed) or any(row["status"] != "ok" for row in rows))


if __name__ == "__main__":
    sys.exit(main())
