#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC

# SPDX-License-Identifier: Apache-2.0

"""Dependabot's cargo version updates work around dependabot-core#17352.

Since 2026-12-13 every grouped cargo update in this repository failed with
"No Cargo.toml!" (runs of Dec 13, 17, 20 and 27). The root manifest is both
a package and the workspace root, and its own dependencies use
`workspace = true`, so Dependabot looks for the workspace root of the root
itself, fetches the same file a second time as `../Cargo.toml`, and that
alias replaces the real `Cargo.toml` in the grouped update. Excluding
`../Cargo.toml` for the root directory avoids it, as other projects hit by
the same regression found.

`exclude-paths` patterns are relative to each listed directory, so the
workaround sits on an entry of its own for `/`: the other directories are
not workspace members, and for them `../Cargo.toml` is the real workspace
root that their path dependencies inherit from.

Run with PyYAML: `uv run --with pyyaml python3 scripts/test_dependabot_config.py`.
"""

from __future__ import annotations

import tomllib
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / ".github/dependabot.yml"
ALIAS = "../Cargo.toml"

# Every Cargo project with its own lockfile that Dependabot keeps current.
CARGO_DIRECTORIES = {"/", "/jubarte-python", "/jubarte-wasm", "/jubarte-rust-inproc", "/fuzz"}


def cargo_entries() -> list[dict]:
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    return [u for u in config["updates"] if u["package-ecosystem"] == "cargo"]


def directories(entry: dict) -> list[str]:
    if "directories" in entry:
        return list(entry["directories"])
    return [entry["directory"]]


class DependabotCargoConfig(unittest.TestCase):
    def test_every_cargo_directory_is_listed_once(self) -> None:
        listed = [d for e in cargo_entries() for d in directories(e)]
        self.assertEqual(sorted(listed), sorted(CARGO_DIRECTORIES))
        for d in listed:
            self.assertTrue((ROOT / d.lstrip("/") / "Cargo.toml").is_file(), d)

    def test_the_root_is_the_case_dependabot_core_17352_breaks(self) -> None:
        # If the root stops being a package that inherits from its own
        # workspace, the workaround is no longer needed and can go.
        manifest = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))
        self.assertIn("workspace", manifest)
        self.assertIn("package", manifest)
        inherited = [
            n for n, v in manifest.get("dependencies", {}).items() if isinstance(v, dict) and v.get("workspace")
        ]
        self.assertTrue(inherited)

    def test_the_root_entry_excludes_its_own_alias(self) -> None:
        roots = [e for e in cargo_entries() if "/" in directories(e)]
        self.assertEqual(len(roots), 1)
        self.assertEqual(directories(roots[0]), ["/"])
        self.assertIn(ALIAS, roots[0].get("exclude-paths", []))

    def test_no_other_entry_drops_the_workspace_root(self) -> None:
        for e in cargo_entries():
            if "/" in directories(e):
                continue
            self.assertNotIn(ALIAS, e.get("exclude-paths", []), directories(e))

    def test_each_entry_keeps_the_minor_and_patch_group(self) -> None:
        for e in cargo_entries():
            group = e["groups"]["cargo-minor-patch"]
            self.assertEqual(sorted(group["update-types"]), ["minor", "patch"])
            self.assertEqual(e["schedule"]["interval"], "weekly")


if __name__ == "__main__":
    unittest.main()
