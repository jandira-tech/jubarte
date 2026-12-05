# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0

import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import numbering_ledger as ledger


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.case = json.loads(ledger.CASE.read_text())

    def test_missing_witness_cannot_publish_report(self):
        observations = dict.fromkeys(ledger.SOURCES, "observation")
        del observations["reject"]
        with self.assertRaisesRegex(ValueError, "operation evidence"):
            ledger.report(self.case, observations, "sha")

    def test_wrong_clause_is_rejected(self):
        self.case["clause"]["number"] = "17.9.999"
        with self.assertRaisesRegex(ValueError, "clause"):
            ledger.validate(self.case)

    def test_missing_expectations_fail(self):
        self.case["render_lines"].clear()
        with self.assertRaisesRegex(ValueError, "expectations"):
            ledger.validate(self.case)

    def test_missing_and_modified_inputs_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            entry = {"path": "a", "sha256": hashlib.sha256(b"old").hexdigest()}
            with self.assertRaises(FileNotFoundError):
                ledger.verified(base, entry, base / "snapshot")
            (base / "a").write_bytes(b"new")
            with self.assertRaisesRegex(ValueError, "digest"):
                ledger.verified(base, entry, base / "snapshot")

    def test_missing_changed_or_duplicate_label_fails(self):
        for text in ("", "2. ONE", "1. ONE\n1. ONE", "1. ONE TWO"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "1. ONE"):
                ledger.require_lines(text, ["1. ONE"])
        ledger.require_lines("   1. ONE  \n a.  a\n", ["1. ONE", "a. a"])

    def test_swapped_labels_fail(self):
        with self.assertRaisesRegex(ValueError, "order"):
            ledger.require_lines("a. a\n1. ONE", ["1. ONE", "a. a"])

    def test_cannot_publish_claims_supplied_by_manifest(self):
        for field, value in (
            ("claim", "all Word rendering implemented"),
            ("source", "README.md"),
            ("limitation", "none"),
            ("status", "supported"),
        ):
            with self.subTest(field=field):
                case = copy.deepcopy(self.case)
                case["rows"] = [{"operation": "read", field: value}]
                with self.assertRaisesRegex(ValueError, "manifest fields"):
                    ledger.validate(case)

    def test_settlement_rejects_changed_format_and_leftover_paragraph(self):
        source = [("ONE", ("0", "decimal", "%1.", "1", "AB"))]
        for actual in ([("ONE", ("0", "bullet", "-", "1", "AB"))], [*source, ("Num 2", None)]):
            with self.subTest(actual=actual), self.assertRaisesRegex(ValueError, "paragraphs"):
                ledger.check_settlement("reject", source, actual)

    def test_snapshot_survives_replacement_of_original_input(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "input").write_bytes(b"original")
            entry = {"path": "input", "sha256": hashlib.sha256(b"original").hexdigest()}
            snapshot = ledger.verified(base, entry, base / "private-copy")
            (base / "input").write_bytes(b"replacement")
            self.assertEqual(snapshot.read_bytes(), b"original")

    def test_changed_executable_refuses_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / "jubarte"
            binary.write_bytes(b"old")
            digest = ledger.binary_digest(binary)
            binary.write_bytes(b"new")
            with self.assertRaisesRegex(ValueError, "executable changed"):
                ledger.verify_executable(binary, digest)


if __name__ == "__main__":
    unittest.main()
