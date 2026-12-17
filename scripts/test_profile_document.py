# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""Exercise the operation profiler through its CLI with independently observed workers.

Run with `PYTHONPATH=scripts python3 -m pytest -q scripts/test_profile_document.py`.
"""

import errno
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import struct
import subprocess
import sys
import time
import zipfile

import pytest

SCRIPT = Path(__file__).with_name("profile_document.py")
WORKER = """#!/usr/bin/env python3
import os, resource, shutil, sys, time
from pathlib import Path
op = sys.argv[1]
home = Path(os.environ["FAKE_ROOT"])
mode = (home / "mode").read_text()
if mode == "engine_deadline" and os.environ.get("JUBARTE_TIMEOUT"):
    sys.exit(124)
if mode in ("mutate", "mutate_interrupt") and op == "compare":
    Path(sys.argv[2]).write_text("changed while profiling")
if mode == "fail" and op == "compare":
    sys.exit(23)
if mode in ("hang", "interrupt", "mutate_interrupt") and op == "accept":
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
INTERRUPT_MODES = ("interrupt", "mutate_interrupt")
BROKEN_PACKAGE_MODES = ("empty_types", "wrong_type", "truncated_xml", "deflate_error", "strict_rel")


def script_globals():
    """The profiler's module globals, loaded without running its CLI."""
    return runpy.run_path(str(SCRIPT))


def write_valid_docx(original: Path, docx: Path, mode: str) -> None:
    """Copy the sample DOCX to `docx`, broken the way `mode` names."""
    if mode not in BROKEN_PACKAGE_MODES:
        shutil.copyfile(original, docx)
        return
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


@pytest.fixture
def profile(tmp_path):
    """Run the profiler on a fake CLI whose behaviour `mode` selects.

    Returns `(exit code, report, run dir)`, or for an interrupt mode the
    `(command, environment, run dir)` to start it by hand."""

    def run_profile(mode, timeout=5, env=None):
        root = tmp_path
        binary = root / "fake cli"
        binary.write_text(WORKER)
        binary.chmod(0o755)
        (root / "mode").write_text(mode)
        for name in ("before.docx", "after.docx"):
            (root / name).write_text(name)
        repo = SCRIPT.resolve().parents[1]
        write_valid_docx(repo / "examples/adoption/08-accept-reject/original.docx", root / "valid.docx", mode)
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
        if mode in INTERRUPT_MODES:
            return cmd, environment, run
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=25, env=environment)
        assert (run / "report.json").exists(), p.stderr
        return p.returncode, json.loads((run / "report.json").read_text()), run

    return run_profile


def interrupt(cmd, environment, run, signum):
    """Start the profiler, signal it once `accept` is running, and return
    its exit code, stderr and report."""
    process = subprocess.Popen(cmd, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.monotonic() + 20
    while not (run / "accept.log").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.2)
    process.send_signal(signum)
    _, stderr = process.communicate(timeout=20)
    return process.returncode, stderr, json.loads((run / "report.json").read_text())


def test_records_fresh_child_peak_and_identities(profile):
    """Each operation runs in a fresh child whose peak RSS and inputs are recorded."""
    code, report, run = profile("ok")
    assert code == 0
    assert report["binary"]["sha256"] == hashlib.sha256(WORKER.encode()).hexdigest()
    assert report["original"]["sha256"] == hashlib.sha256(b"before.docx").hexdigest()
    rows = report["operations"]
    assert [r["operation"] for r in rows] == ["compare", "accept", "reject", "render"]
    assert "word" in rows[-1]["argv"]
    for row in rows:
        observed = int(Path(row["output"]).with_suffix(".rss").read_text()) * (1 if sys.platform == "darwin" else 1024)
        assert row["peak_rss_bytes"] >= observed
        assert row["peak_rss_bytes"] < observed + 8 * 1024 * 1024
        assert row["elapsed_s"] > 0
        assert row["status"] == "ok"
    assert run.stat().st_mode & 0o777 == 0o700
    assert "JUBARTE_FONT_INDEX" in report["font_environment"]
    assert "JUBARTE_TIMEOUT" in report["timeout_environment"]
    assert report["changed_identities"] == {}


def test_operations_run_on_private_snapshots(profile):
    """Operations read owner-only copies whose digests the report records."""
    code, report, run = profile("ok")
    assert code == 0
    inputs = run.resolve() / "inputs"
    assert inputs.stat().st_mode & 0o777 == 0o700
    for label in ("binary", "original", "modified"):
        entry = report[label]
        snapshot = Path(entry["path"])
        assert snapshot.parent == inputs
        assert entry["source"] != entry["path"]
        assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == entry["sha256"]
    compare = report["operations"][0]["argv"]
    assert compare[:4] == [report["binary"]["path"], "compare", report["original"]["path"], report["modified"]["path"]]
    assert all(row["argv"][0] == report["binary"]["path"] for row in report["operations"])


def test_inherited_engine_deadline_does_not_reach_children(profile):
    """JUBARTE_TIMEOUT is recorded but never passed to the measured children."""
    code, report, _ = profile("engine_deadline", env={"JUBARTE_TIMEOUT": "0.01"})
    assert code == 0, report
    assert [r["status"] for r in report["operations"]] == ["ok"] * 4
    assert report["timeout_environment"] == {"JUBARTE_TIMEOUT": "0.01", "passed_to_children": False}


@pytest.mark.parametrize(("signum", "code"), [(signal.SIGINT, 130), (signal.SIGTERM, 143)])
def test_interrupt_writes_the_partial_report(profile, signum, code):
    """An interrupt leaves a report with the running operation marked and the
    inputs hashed again."""
    returncode, stderr, report = interrupt(*profile("interrupt", timeout=30), signum)
    assert returncode == code, stderr
    assert [r["status"] for r in report["operations"]] == ["ok", "interrupted"]
    assert report["interrupted_by"] == signum.name
    assert report["changed_identities"] == {}


def test_interrupt_records_inputs_changed_before_it(profile):
    """A compare that changed an input is reported even when accept is then
    interrupted (CodeRabbit on arthrod/jubarte#444)."""
    returncode, stderr, report = interrupt(*profile("mutate_interrupt", timeout=30), signal.SIGTERM)
    assert returncode == 143, stderr
    assert report["changed_identities"]["original"]["sha256"] == (
        hashlib.sha256(b"changed while profiling").hexdigest()
    )


def test_an_operation_with_a_row_is_not_recorded_interrupted_again():
    """A signal between appending a row and clearing `current` must not add a
    second, conflicting row (CodeRabbit on arthrod/jubarte#444)."""
    record_interrupted = script_globals()["record_interrupted"]
    rows = [{"operation": "compare", "status": "ok"}, {"operation": "accept", "status": "ok"}]
    record_interrupted(rows, {"operation": "accept", "status": None})
    assert [r["status"] for r in rows] == ["ok", "ok"]
    record_interrupted(rows, {"operation": "reject", "status": None}, error="boom")
    assert rows[-1] == {"operation": "reject", "status": "interrupted", "error": "boom"}
    record_interrupted(rows, None)
    assert len(rows) == 3


def test_spawn_error_row_keeps_measurement_fields(tmp_path):
    """A child that cannot start keeps its elapsed time and nulls the rest."""
    row = script_globals()["measure"]("compare", [str(tmp_path / "missing")], tmp_path / "unused.docx", 1)
    assert row["status"] == "spawn_error"
    assert row["elapsed_s"] >= 0
    assert row["exit_code"] is None
    assert row["peak_rss_bytes"] is None


def test_blocked_rows_share_the_operation_schema(profile):
    """Blocked rows carry every measurement field, set to null."""
    _, report, _ = profile("fail")
    fields = {"operation", "status", "argv", "output", "log", "elapsed_s", "exit_code", "peak_rss_bytes"}
    assert fields <= set(report["operations"][0])
    for row in report["operations"][1:]:
        assert fields <= set(row)
        assert row["exit_code"] is None
        assert row["peak_rss_bytes"] is None


def test_strict_main_document_relationship_is_accepted(profile):
    """A Strict officeDocument relationship still resolves the main part."""
    code, report, _ = profile("strict_rel")
    assert code == 0
    assert [r["status"] for r in report["operations"]] == ["ok"] * 4


def test_changed_input_invalidates_successful_operations(profile):
    """An input changed during the run fails the run and is identified."""
    code, report, _ = profile("mutate")
    assert code == 1
    assert [r["status"] for r in report["operations"]] == ["ok"] * 4
    assert report["changed_identities"]["original"]["sha256"] == (
        hashlib.sha256(b"changed while profiling").hexdigest()
    )


def test_failure_retains_blocked_operations(profile):
    """A failed compare keeps its exit code and blocks the other three."""
    code, report, _ = profile("fail")
    assert code == 1
    rows = report["operations"]
    assert [r["status"] for r in rows] == ["failed"] + ["blocked"] * 3
    assert rows[0]["exit_code"] == 23


def test_timeout_preserves_siblings(profile):
    """A timed-out operation does not stop the ones after it."""
    code, report, _ = profile("hang", 3)
    assert code == 1
    assert [r["status"] for r in report["operations"]] == ["ok", "timeout", "ok", "ok"]


def test_timeout_falls_back_when_group_signal_denied(tmp_path, monkeypatch):
    """A refused group signal falls back to killing the direct child."""
    calls = []

    def denied_killpg(*args):
        calls.append(args)
        raise PermissionError(errno.EPERM, "group signal denied")

    measure = script_globals()["measure"]
    monkeypatch.setattr(os, "killpg", denied_killpg)
    row = measure("compare", [sys.executable, "-c", "import time; time.sleep(1)"], tmp_path / "unused.docx", 0.05)
    assert len(calls) == 1
    assert row["status"] == "timeout"
    assert row["exit_code"] == -signal.SIGKILL


@pytest.mark.parametrize(("waited", "reaped"), [((42, 0, None), True), ((0, 0, None), False)])
def test_denied_child_signal_distinguishes_exit_from_live_child(monkeypatch, waited, reaped):
    """With every signal refused, an exited child is reaped and a live one raises."""

    def denied(*_args):
        raise PermissionError(errno.EPERM, "signal denied")

    kill_and_reap = script_globals()["kill_and_reap"]
    monkeypatch.setattr(os, "killpg", denied)
    monkeypatch.setattr(os, "kill", denied)
    monkeypatch.setattr(os, "wait4", lambda *_args: waited)
    if reaped:
        assert kill_and_reap(42) == waited
    else:
        with pytest.raises(PermissionError):
            kill_and_reap(42)


def test_missing_artifact_fails(profile):
    """An operation that exits 0 without output fails."""
    code, report, _ = profile("empty")
    assert code == 1
    assert report["operations"][2]["status"] == "missing_output"


def test_junk_docx_and_pdf_fail_after_successful_exit(profile):
    """Outputs that are not a DOCX or a PDF fail their operation."""
    code, report, _ = profile("junk")
    assert code == 1
    assert [r["status"] for r in report["operations"]] == ["ok", "invalid_output", "ok", "invalid_output"]


@pytest.mark.parametrize("mode", ["empty_types", "wrong_type", "truncated_xml", "deflate_error"])
def test_unreadable_or_misdeclared_word_parts_fail_compare(profile, mode):
    """A redline whose Word parts are missing, mistyped or unreadable fails compare."""
    code, report, _ = profile(mode)
    assert code == 1
    assert [r["status"] for r in report["operations"]] == ["invalid_output", "blocked", "blocked", "blocked"]
