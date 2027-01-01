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
the alias for the root directory avoids it. GitHub rejects an
`exclude-paths` pattern that contains `..`, so the root entry uses
`.?/Cargo.toml`, which matches `../Cargo.toml` and no file in this
repository.

`exclude-paths` patterns are relative to each listed directory, so the
workaround sits on an entry of its own for `/`: the other directories are
not workspace members, and for them `../Cargo.toml` is the real workspace
root that their path dependencies inherit from.

Run with PyYAML: `uv run --with pyyaml python3 scripts/test_dependabot_config.py`.
"""

from __future__ import annotations

import fnmatch
import tomllib
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / ".github/dependabot.yml"
ALIAS = ".?/Cargo.toml"
FETCHED_ALIAS = "../Cargo.toml"

# Every Cargo project with its own lockfile that Dependabot keeps current.
CARGO_DIRECTORIES = {"/", "/jubarte-python", "/jubarte-wasm", "/jubarte-rust-inproc", "/fuzz"}


def ci_runs_dependabot_test(workflow_text: str) -> bool:
    """True when an active CI step runs the Dependabot config regression."""
    workflow = yaml.safe_load(workflow_text)
    for job in workflow.get("jobs", {}).values():
        for step in job.get("steps") or []:
            run = step.get("run")
            if isinstance(run, str) and "python3 scripts/test_dependabot_config.py" in run:
                return True
    return False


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
        excluded = roots[0].get("exclude-paths", [])
        self.assertIn(ALIAS, excluded)
        self.assertTrue(all(".." not in pattern for pattern in excluded))
        self.assertTrue(fnmatch.fnmatch(FETCHED_ALIAS, ALIAS))
        self.assertFalse(fnmatch.fnmatch("Cargo.toml", ALIAS))

    def test_no_other_entry_drops_the_workspace_root(self) -> None:
        for e in cargo_entries():
            if "/" in directories(e):
                continue
            excluded = e.get("exclude-paths", [])
            self.assertNotIn(ALIAS, excluded, directories(e))
            self.assertNotIn(FETCHED_ALIAS, excluded, directories(e))

    def test_each_entry_keeps_the_minor_and_patch_group(self) -> None:
        for e in cargo_entries():
            group = e["groups"]["cargo-minor-patch"]
            self.assertEqual(sorted(group["update-types"]), ["minor", "patch"])
            self.assertEqual(e["schedule"]["interval"], "weekly")

    def test_ci_runs_this_regression(self) -> None:
        text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertTrue(ci_runs_dependabot_test(text))
        commented = text.replace(
            "      - run: python3 scripts/test_dependabot_config.py\n",
            "      # - run: python3 scripts/test_dependabot_config.py\n",
        )
        self.assertNotEqual(commented, text)
        self.assertFalse(ci_runs_dependabot_test(commented))

    def test_held_back_crates_are_ignored_until_their_checks_pass(self) -> None:
        expected = {
            "ureq": [">= 3.6.0"],
            "js-sys": [">= 0.3.108"],
            "wasm-bindgen": [">= 0.2.131"],
        }
        for entry in cargo_entries():
            ignored = {rule["dependency-name"]: rule.get("versions") for rule in entry.get("ignore", [])}
            for name, versions in expected.items():
                self.assertEqual(ignored.get(name), versions, (directories(entry), name))


def locked_versions(lock: Path, name: str) -> set[str]:
    """Every version a Cargo.lock records for `name`."""
    with lock.open("rb") as f:
        doc = tomllib.load(f)
    return {p["version"] for p in doc.get("package", []) if p.get("name") == name}


def stable_version(text: str) -> tuple[int, ...] | None:
    """Numeric release of a stable version; None for a prerelease or build."""
    if "-" in text or "+" in text:
        return None
    parts = []
    for piece in text.split("."):
        if not piece.isdigit():
            return None
        parts.append(int(piece))
    return tuple(parts) if parts else None


class DependencyUpdateHolds(unittest.TestCase):
    """The holds and inventory edits that landed with the lockfile refresh."""

    def test_filetime_probe_is_on_the_deny_inventory(self) -> None:
        deny = tomllib.loads((ROOT / "deny.toml").read_text(encoding="utf-8"))
        allowed = deny["bans"]["build"]["allow-build-scripts"]
        self.assertIn("filetime", allowed)
        self.assertTrue(locked_versions(ROOT / "Cargo.lock", "filetime"))

    def test_mcpb_lock_takes_node_forge_past_the_1_4_4_advisories(self) -> None:
        # GHSA-9qhm-wq3j-j774 and the sibling 1.5.0 fixes; #2604 asked for
        # 1.5.0, and this tree already carries a later 1.x.
        lock = (ROOT / "packaging/mcpb/pnpm-lock.yaml").read_text(encoding="utf-8")
        found = []
        for line in lock.splitlines():
            stripped = line.strip()
            if stripped.startswith("node-forge@"):
                found.append(stripped.split("@", 1)[1].split(":", 1)[0].strip())
            elif stripped.startswith("node-forge:"):
                found.append(stripped.split(":", 1)[1].strip())
        self.assertTrue(found, "packaging/mcpb/pnpm-lock.yaml names no node-forge")
        for version in found:
            parsed = stable_version(version)
            self.assertIsNotNone(parsed, version)
            self.assertGreaterEqual(parsed, (1, 5, 0), version)

    def test_a_node_forge_prerelease_does_not_meet_the_floor(self) -> None:
        self.assertIsNone(stable_version("1.5.0-rc.1"))
        self.assertEqual(stable_version("1.7.0"), (1, 7, 0))

    def test_wasm_lock_still_has_no_tokio(self) -> None:
        # js-sys 0.3.108 declares tokio for emscripten; check_no_network.py
        # then reads a network crate in the default wasm graph.
        self.assertEqual(locked_versions(ROOT / "jubarte-wasm" / "Cargo.lock", "tokio"), set())
        self.assertEqual(locked_versions(ROOT / "jubarte-wasm" / "Cargo.lock", "js-sys"), {"0.3.107"})


if __name__ == "__main__":
    unittest.main()
