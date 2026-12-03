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

    def test_all_operation_rows_are_required(self):
        self.case["rows"].pop()
        with self.assertRaisesRegex(ValueError, "operations"):
            ledger.validate(self.case)

    def test_wrong_clause_is_rejected(self):
        self.case["clause"]["number"] = "17.9.999"
        with self.assertRaisesRegex(ValueError, "clause"):
            ledger.validate(self.case)

    def test_verified_and_partial_rows_need_evidence(self):
        for key in ("source", "claim"):
            with self.subTest(key=key):
                case = copy.deepcopy(self.case)
                case["rows"][0][key] = ""
                with self.assertRaises(ValueError):
                    ledger.validate(case)
        self.case["rows"][-1]["limitation"] = ""
        with self.assertRaises(ValueError):
            ledger.validate(self.case)

    def test_missing_and_modified_inputs_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            entry = {"path": "a", "sha256": hashlib.sha256(b"old").hexdigest()}
            with self.assertRaises(FileNotFoundError):
                ledger.verified(base, entry)
            (base / "a").write_bytes(b"new")
            with self.assertRaisesRegex(ValueError, "digest"):
                ledger.verified(base, entry)

    def test_missing_changed_or_duplicate_label_fails(self):
        for text in ("", "2. ONE", "1. ONE\n1. ONE", "1. ONE TWO"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "1. ONE"):
                ledger.require_lines(text, ["1. ONE"])
        ledger.require_lines("   1. ONE  \n a.  a\n", ["1. ONE", "a. a"])

    def test_swapped_labels_fail(self):
        with self.assertRaisesRegex(ValueError, "order"):
            ledger.require_lines("a. a\n1. ONE", ["1. ONE", "a. a"])
