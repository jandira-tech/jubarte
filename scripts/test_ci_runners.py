#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
#
# SPDX-License-Identifier: Apache-2.0

"""Where the workflows run, and how they fall back when the self-hosted
runners are down.

Linux jobs run on the self-hosted runners, through one switch: the
LINUX_RUNNER repository variable, unset (self-hosted) by default, set to
`ubuntu-latest` while the self-hosted runners are offline. A pull request
from a fork never reaches them: the switch sends it to `ubuntu-latest`
whatever the variable says, so code nobody reviewed cannot run beside the
trusted jobs or reach the mbx cache server (#333). mbx's cache server sits
on the self-hosted network, so every mbx step is gated to those runners.
The release workflow's jobs never use the switch: they run on fresh
GitHub-hosted runners only. macOS and Windows legs are GitHub-hosted; no job names a
Blacksmith runner any more.
"""

import contextlib
import io
import json
import re
import textwrap
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
LINUX = "github.event.pull_request.head.repo.fork && 'ubuntu-latest' || vars.LINUX_RUNNER || 'self-hosted'"
SWITCH = "${{ " + LINUX + " }}"
GATES = (f"({LINUX}) == 'self-hosted'", "matrix.os == 'self-hosted'")


def jobs():
    for path in WORKFLOWS:
        workflow = yaml.safe_load(path.read_text()).get("jobs") or {}
        for name, job in workflow.items():
            yield f"{path.name}:{name}", job, workflow


FROM_JSON = re.compile(r"^\$\{\{ fromJSON\(needs\.([\w-]+)\.outputs\.([\w-]+)\) \}\}$")
STEP_OUTPUT = re.compile(r"^\$\{\{ steps\.([\w-]+)\.outputs\.([\w-]+) \}\}$")


def computed_matrix(expression: str, workflow: dict) -> dict:
    """Run the step that prints a `fromJSON(needs.JOB.outputs.NAME)` matrix.

    Only a Python heredoc step that prints `KEY=<json>` is understood;
    anything else fails the test, so no runner escapes the checks.
    """
    need, output = FROM_JSON.match(expression).groups()
    step_id, key = STEP_OUTPUT.match(workflow[need]["outputs"][output]).groups()
    run = next(s["run"] for s in workflow[need]["steps"] if s.get("id") == step_id)
    code = textwrap.dedent(run.split("<<'PYCODE'", 1)[1].split("\n", 1)[1].rsplit("PYCODE", 1)[0])
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        exec(compile(code, f"{need}.{step_id}", "exec"), {"__name__": "__matrix__"})
    line = next(l for l in printed.getvalue().splitlines() if l.startswith(f"{key}="))
    return json.loads(line.split("=", 1)[1])


def runners(job, workflow: dict | None = None) -> list[str]:
    runs_on = job.get("runs-on", "")
    if runs_on == "${{ matrix.os }}":
        matrix = job["strategy"]["matrix"]
        if isinstance(matrix, str):
            matrix = computed_matrix(matrix, workflow or {})
        listed = matrix.get("os", [])
        included = [row["os"] for row in matrix.get("include", []) if "os" in row]
        return [str(os) for os in [*listed, *included]]
    return [str(runs_on)]


class Runners(unittest.TestCase):
    def test_no_job_names_a_blacksmith_runner(self) -> None:
        for where, job, workflow in jobs():
            with self.subTest(job=where):
                found = runners(job, workflow)
                self.assertFalse(any("blacksmith" in r for r in found), found)

    def test_self_hosted_jobs_go_through_the_switch(self) -> None:
        for where, job, workflow in jobs():
            with self.subTest(job=where):
                self.assertNotIn("self-hosted", runners(job, workflow), "use the LINUX_RUNNER switch")

    def test_a_switched_job_sends_a_fork_to_github_hosted_runners(self) -> None:
        # #333: every job that may land on a self-hosted runner names the
        # fork-aware switch, never the bare variable.
        for where, job, workflow in jobs():
            for runner in runners(job, workflow):
                if "LINUX_RUNNER" in runner:
                    with self.subTest(job=where):
                        self.assertEqual(runner, SWITCH)
        for path in WORKFLOWS:
            text = path.read_text()
            with self.subTest(workflow=path.name):
                self.assertNotIn("(vars.LINUX_RUNNER || 'self-hosted')", text)

    def test_codspeed_wall_time_runs_only_where_its_macro_runner_serves(self) -> None:
        # CodSpeed's macro runners serve jandira-tech alone: a fork's run
        # would queue forever. Simulation takes the switch above and the
        # same steps (CodeAnt and test_ci_runners on arthrod/jubarte#444).
        jobs_ = yaml.safe_load((ROOT / ".github/workflows/codspeed.yml").read_text())["jobs"]
        walltime, simulation = jobs_["walltime"], jobs_["benchmarks"]
        self.assertEqual(walltime["runs-on"], "codspeed-macro")
        self.assertIn("github.repository == 'jandira-tech/jubarte'", walltime["if"])
        self.assertEqual(simulation["runs-on"], SWITCH)
        self.assertEqual((walltime["env"]["MODE"], simulation["env"]["MODE"]), ("walltime", "simulation"))
        self.assertEqual(walltime["steps"], simulation["steps"])

    def test_the_release_never_runs_on_a_self_hosted_runner(self) -> None:
        # The trusted publishers' ID tokens and the GitHub release's write
        # token are minted only on fresh GitHub-hosted runners (#333).
        workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
        for name, job in workflow.items():
            with self.subTest(job=name):
                found = runners(job, workflow)
                self.assertFalse(any("LINUX_RUNNER" in r or "self-hosted" in r for r in found), found)
                self.assertFalse(any(s.get("uses") == "./.github/actions/mbx" for s in job.get("steps", [])), name)

    def test_the_test_matrix_keeps_a_switched_linux_leg(self) -> None:
        ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        self.assertEqual(
            ci["jobs"]["test"]["strategy"]["matrix"]["os"],
            [SWITCH, "macos-latest", "windows-latest"],
        )

    def test_every_mbx_step_is_gated_to_the_self_hosted_runners(self) -> None:
        for where, job, _ in jobs():
            for step in job.get("steps", []):
                if step.get("uses") != "./.github/actions/mbx":
                    continue
                with self.subTest(job=where):
                    self.assertTrue(any(g in str(step.get("if", "")) for g in GATES), step)

    def test_a_computed_matrix_is_resolved_not_skipped(self) -> None:
        workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
        self.assertIsInstance(workflow["skill"]["strategy"]["matrix"], str)
        self.assertEqual(
            sorted(set(runners(workflow["skill"], workflow))),
            ["macos-15-intel", "macos-latest", "ubuntu-24.04-arm", "ubuntu-latest", "windows-latest"],
        )

    def test_a_matrix_expression_it_cannot_resolve_fails(self) -> None:
        job = {"runs-on": "${{ matrix.os }}", "strategy": {"matrix": "${{ inputs.rows }}"}}
        with self.assertRaises(AttributeError):
            runners(job, {})

    def test_checkouts_use_actions_checkout(self) -> None:
        for path in WORKFLOWS:
            with self.subTest(workflow=path.name):
                self.assertNotIn("useblacksmith/", path.read_text())


if __name__ == "__main__":
    unittest.main()
