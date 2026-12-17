# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""Controls of the numbering ledger's checks, without the CLI or the corpora.

Run with `PYTHONPATH=scripts python3 -m pytest -q scripts/test_numbering_ledger.py`.
"""

import copy
import hashlib
import json
import re

import pytest

import numbering_ledger as ledger


@pytest.fixture
def case():
    """A fresh copy of the pinned manifest."""
    return json.loads(ledger.CASE.read_text())


def test_missing_witness_cannot_publish_report(case):
    """A report needs an observation for every operation."""
    observations = dict.fromkeys(ledger.SOURCES, "observation")
    del observations["reject"]
    with pytest.raises(ValueError, match="operation evidence"):
        ledger.report(case, observations, "sha")


def test_report_rows_name_their_source_and_close_their_cells(case):
    """Each row names the checker's source and its status."""
    observations = {op: f"{op} observed. This check covers selected text lines only." for op in ledger.SOURCES}
    rows = ledger.report(case, observations, "sha").splitlines()
    for op, source in ledger.SOURCES.items():
        status = "partial" if op == "render" else "witnessed"
        assert f"| {op} | {status} · `{source}` | {observations[op]} |" in rows


def test_wrong_clause_is_rejected(case):
    """Only the pinned clause is accepted."""
    case["clause"]["number"] = "17.9.999"
    with pytest.raises(ValueError, match="clause"):
        ledger.validate(case)


def test_missing_expectations_fail(case):
    """An empty list of expected lines fails validation."""
    case["render_lines"].clear()
    with pytest.raises(ValueError, match="expectations"):
        ledger.validate(case)


def test_missing_and_modified_inputs_fail(tmp_path):
    """A missing fixture or one whose digest differs is refused."""
    entry = {"path": "a", "sha256": hashlib.sha256(b"old").hexdigest()}
    with pytest.raises(FileNotFoundError):
        ledger.verified(tmp_path, entry, tmp_path / "snapshot")
    (tmp_path / "a").write_bytes(b"new")
    with pytest.raises(ValueError, match="digest"):
        ledger.verified(tmp_path, entry, tmp_path / "snapshot")


@pytest.mark.parametrize("text", ["", "2. ONE", "1. ONE\n1. ONE", "1. ONE TWO"])
def test_missing_changed_or_duplicate_label_fails(text):
    """A label must appear exactly once, unchanged."""
    with pytest.raises(ValueError, match=re.escape("1. ONE")):
        ledger.require_lines(text, ["1. ONE"])


def test_whitespace_around_labels_is_normalized():
    """Surrounding and repeated whitespace does not change a label."""
    ledger.require_lines("   1. ONE  \n a.  a\n", ["1. ONE", "a. a"])


@pytest.mark.parametrize(("text", "expected"), [("   1. ONE", ["1. ONE"]), ("1. a", ["   1. a"])])
def test_agent_view_labels_keep_their_nesting(text, expected):
    """With `keep_indent`, a label at the wrong nesting does not match."""
    with pytest.raises(ValueError, match="expected one"):
        ledger.require_lines(text, expected, keep_indent=True)


def test_agent_view_labels_at_their_nesting_match():
    """With `keep_indent`, labels at their own nesting match."""
    ledger.require_lines("1. ONE  \n   1. a\n", ["1. ONE", "   1. a"], keep_indent=True)


def test_manifest_pins_the_nesting_of_agent_view_lines(case):
    """The manifest's agent-view lines carry their nesting."""
    assert all(not line.startswith(" ") for line in case["read_lines"])
    assert case["reject_lines"] == ["1. **<u>ONE</u>**", "   1. <u>a</u>"]


def test_swapped_labels_fail():
    """Labels must appear in the expected order."""
    with pytest.raises(ValueError, match="order"):
        ledger.require_lines("a. a\n1. ONE", ["1. ONE", "a. a"])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("claim", "all Word rendering implemented"),
        ("source", "README.md"),
        ("limitation", "none"),
        ("status", "supported"),
    ],
)
def test_cannot_publish_claims_supplied_by_manifest(case, field, value):
    """The manifest cannot supply claims, sources, limitations or statuses."""
    bad = copy.deepcopy(case)
    bad["rows"] = [{"operation": "read", field: value}]
    with pytest.raises(ValueError, match="manifest fields"):
        ledger.validate(bad)


@pytest.mark.parametrize(
    "actual",
    [
        [("ONE", ("0", "bullet", "-", "1", "AB"), "5")],
        [("ONE", ("0", "decimal", "%1.", "1", "AB"), "5"), ("Num 2", None, None)],
    ],
)
def test_settlement_rejects_changed_format_and_leftover_paragraph(actual):
    """A changed numbering format or a leftover paragraph fails settlement."""
    source = [("ONE", ("0", "decimal", "%1.", "1", "AB"), "5")]
    with pytest.raises(ValueError, match="paragraphs"):
        ledger.check_settlement("reject", source, actual)


LEVEL = ("0", "decimal", "%1.", "1", "AB")
SOURCE_ROWS = [("A", LEVEL, "2"), ("B", LEVEL, "2"), ("C", LEVEL, "3")]


def test_settlement_accepts_renumbered_instances():
    """Renumbered instances that map one to one are accepted."""
    ledger.check_settlement("accept", SOURCE_ROWS, [("A", LEVEL, "20"), ("B", LEVEL, "20"), ("C", LEVEL, "21")])


@pytest.mark.parametrize(
    "actual",
    [
        [("A", LEVEL, "20"), ("B", LEVEL, "21"), ("C", LEVEL, "22")],
        [("A", LEVEL, "20"), ("B", LEVEL, "20"), ("C", LEVEL, "20")],
    ],
)
def test_settlement_keeps_numbering_instances_one_to_one(actual):
    """Split or merged numbering instances fail settlement."""
    with pytest.raises(ValueError, match="instances"):
        ledger.check_settlement("accept", SOURCE_ROWS, actual)


def test_snapshot_survives_replacement_of_original_input(tmp_path):
    """The private copy keeps the verified bytes after the source changes."""
    (tmp_path / "input").write_bytes(b"original")
    entry = {"path": "input", "sha256": hashlib.sha256(b"original").hexdigest()}
    snapshot = ledger.verified(tmp_path, entry, tmp_path / "private-copy")
    (tmp_path / "input").write_bytes(b"replacement")
    assert snapshot.read_bytes() == b"original"


def test_changed_executable_refuses_publication(tmp_path):
    """An executable that changed during the replay refuses the report."""
    binary = tmp_path / "jubarte"
    binary.write_bytes(b"old")
    digest = ledger.binary_digest(binary)
    binary.write_bytes(b"new")
    with pytest.raises(ValueError, match="executable changed"):
        ledger.verify_executable(binary, digest)
