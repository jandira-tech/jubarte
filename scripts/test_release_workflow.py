#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
#
# SPDX-License-Identifier: Apache-2.0

"""Registry publishing contract of .github/workflows/release.yml (#1642).

crates.io, PyPI and npm take the release through OIDC trusted publishing:
each publish job asks GitHub for an ID token and the registry trades it for
a short-lived upload token, so no registry secret exists. The registries
trust the pair (workflow file `release.yml`, environment `release`), so
both names are part of the contract.

Run with PyYAML: `uv run --with pyyaml python3 scripts/test_release_workflow.py`.
"""

from __future__ import annotations

import re
import shlex
import sys
import unittest
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
WORKFLOW = HERE.parent / ".github" / "workflows" / "release.yml"
sys.path.insert(0, str(HERE))

from check_release_artifacts import REQUIRED_WHEEL_TAGS

PUBLISH_JOBS = ("publish-crates", "publish-pypi", "publish-npm")
ATTEST_PERMISSIONS = {
    "contents": "write",
    "id-token": "write",
    "attestations": "write",
    "artifact-metadata": "write",
}
SHA_PIN = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def load() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def load_ci() -> dict:
    return yaml.safe_load((WORKFLOW.parent / "ci.yml").read_text(encoding="utf-8"))


def runs(job: dict) -> str:
    """Every `run:` script of a job, in order, joined."""
    return "\n".join(s.get("run", "") for s in job["steps"])


def matrix_artifacts(job: dict) -> list[str]:
    return [row["artifact"] for row in job["strategy"]["matrix"]["include"]]


def wheel_artifact(tag: str) -> str:
    """The wheels job's artifact name for a platform tag of REQUIRED_WHEEL_TAGS."""
    for prefix, family in (("manylinux_2_28_", "manylinux"), ("musllinux_1_2_", "musllinux")):
        if tag.startswith(prefix):
            return f"{family}-{tag.removeprefix(prefix)}"
    if tag.startswith("macosx_"):
        return "macos-aarch64" if tag.endswith("_arm64") else "macos-x86_64"
    if tag == "win_amd64":
        return "windows-x86_64"
    raise AssertionError(f"no wheels-job artifact for {tag}")


# What each GitHub-hosted runner label runs on: (OS family, architecture).
# Every release build is native, so a job could run what it ships.
RUNNERS = {
    "ubuntu-latest": ("linux", "x86_64"),
    "ubuntu-24.04-arm": ("linux", "aarch64"),
    "macos-15-intel": ("macos", "x86_64"),
    "macos-latest": ("macos", "aarch64"),
    "windows-latest": ("windows", "x86_64"),
}
TRIPLE_OS = {"linux": "unknown-linux-gnu", "macos": "apple-darwin", "windows": "pc-windows-msvc"}
ARCHS = {"x86_64": "x86_64", "x64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
WHEEL_OS = {"manylinux": "linux", "musllinux": "linux", "macos": "macos", "windows": "windows"}
# the wheels job's `manylinux` value per family (none on macOS and Windows)
MANYLINUX = {"manylinux": "2_28", "musllinux": "musllinux_1_2"}


def label_platform(artifact: str) -> tuple[str, str]:
    """`linux-aarch64` -> ("linux", "aarch64"): what an artifact's name promises.

    A static musl archive is `linux-musl-x86_64`: the `musl-` part is the
    libc, not part of the architecture.
    """
    family, arch = artifact.split("-", 1)
    return family, ARCHS[arch.removeprefix("musl-")]


def wheel_platform(artifact: str) -> tuple[str, str]:
    """A wheels-job artifact as the README names it: ("manylinux_2_28", "aarch64")."""
    family, arch = label_platform(artifact)
    tag = MANYLINUX.get(family)
    if tag is None:
        return family, arch
    return (tag if tag.startswith(family) else f"{family}_{tag}"), arch


def readme_platforms(cell: str) -> set[tuple[str, str]]:
    """`macOS x86_64/arm64, manylinux_2_28 x86_64/arm64` -> {("macos", "x86_64"), …}."""
    out = set()
    for group in cell.split(", "):
        name, archs = group.split(" ", 1)
        out |= {(name.lower(), ARCHS[a]) for a in archs.split("/")}
    return out


# A release job may name its runner through the RELEASE_RUNNER repository
# variable, which a maintainer sets only while GitHub-hosted minutes are
# unavailable; unset, the job runs on the GitHub-hosted fallback the
# expression names. Exactly this form resolves to its fallback: any other
# expression stays as written and so is an unknown runner (#2576).
RELEASE_RUNNER = re.compile(r"^\$\{\{ vars\.RELEASE_RUNNER \|\| '([\w.-]+)' \}\}$")


def resolve_runner(label: str | None) -> str | None:
    """`${{ vars.RELEASE_RUNNER || 'ubuntu-latest' }}` -> `ubuntu-latest`."""
    match = RELEASE_RUNNER.match(label or "")
    return match.group(1) if match else label


def runner_problems(row: dict, family: str, arch: str) -> list[str]:
    runner = RUNNERS.get(resolve_runner(row["os"]))
    if runner is None:
        return [f"unknown runner {row['os']}"]
    return [] if runner == (family, arch) else [f"{row['os']} runs {runner}, not {(family, arch)}"]


def binary_row_problems(row: dict) -> list[str]:
    family, arch = label_platform(row["artifact"])
    suffix = "unknown-linux-musl" if row["artifact"].startswith("linux-musl-") else TRIPLE_OS[family]
    want = f"{arch}-{suffix}"
    problems = [] if row["target"] == want else [f"target {row['target']}, not {want}"]
    return problems + runner_problems(row, family, arch)


def wheel_row_problems(row: dict) -> list[str]:
    family, arch = label_platform(row["artifact"])
    problems = [] if ARCHS.get(row["target"]) == arch else [f"target {row['target']}, not {arch}"]
    # a string: unquoted, `2_28` is YAML 1.1's integer 228
    if row.get("manylinux") != MANYLINUX.get(family):
        problems.append(f"manylinux {row.get('manylinux')}, not {MANYLINUX.get(family)}")
    return problems + runner_problems(row, WHEEL_OS[family], arch)


# label, Rust target triple, GitHub runner, PyPI wheel platforms built on that runner.
# The wheel tags are REQUIRED_WHEEL_TAGS, in that order, for the same OS and CPU.
BINARY_MATRIX: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("linux-x86_64", "x86_64-unknown-linux-gnu", "ubuntu-latest",
     ("manylinux_2_28_x86_64", "musllinux_1_2_x86_64")),
    ("linux-aarch64", "aarch64-unknown-linux-gnu", "ubuntu-24.04-arm",
     ("manylinux_2_28_aarch64", "musllinux_1_2_aarch64")),
    ("linux-musl-x86_64", "x86_64-unknown-linux-musl", "ubuntu-latest",
     ("manylinux_2_28_x86_64", "musllinux_1_2_x86_64")),
    ("linux-musl-aarch64", "aarch64-unknown-linux-musl", "ubuntu-24.04-arm",
     ("manylinux_2_28_aarch64", "musllinux_1_2_aarch64")),
    ("macos-x86_64", "x86_64-apple-darwin", "macos-15-intel",
     ("macosx_10_12_x86_64",)),
    ("macos-aarch64", "aarch64-apple-darwin", "macos-latest",
     ("macosx_11_0_arm64",)),
    ("windows-x86_64", "x86_64-pc-windows-msvc", "windows-latest",
     ("win_amd64",)),
)


def _wheel_tags_for_binary_row(row: dict, wheels_by_artifact: dict[str, dict]) -> tuple[str, ...]:
    """PyPI tags whose wheels row is this binary row's runner and CPU."""
    family, arch = label_platform(row["artifact"])
    tags = []
    for tag in REQUIRED_WHEEL_TAGS:
        artifact = wheel_artifact(tag)
        wheel = wheels_by_artifact.get(artifact)
        # Compare where each row runs, not how its label is spelled.
        if wheel is None or resolve_runner(wheel.get("os")) != resolve_runner(row.get("os")):
            continue
        wheel_family, wheel_arch = label_platform(artifact)
        if WHEEL_OS[wheel_family] == family and wheel_arch == arch:
            tags.append(tag)
    return tuple(tags)


def observed_binary_mapping(text: str) -> list[tuple[str, str, str, tuple[str, ...]]]:
    """Each binaries row of a release.yml text: label, triple, runner, wheel platforms."""
    workflow = yaml.safe_load(text)
    binaries = workflow["jobs"]["binaries"]["strategy"]["matrix"]["include"]
    wheels = workflow["jobs"]["wheels"]["strategy"]["matrix"]["include"]
    wheels_by_artifact = {row["artifact"]: row for row in wheels}
    return [
        (row["artifact"], row.get("target"), resolve_runner(row.get("os")),
         _wheel_tags_for_binary_row(row, wheels_by_artifact))
        for row in binaries
    ]


def binary_matrix_problems(text: str) -> list[str]:
    """Where `text` breaks BINARY_MATRIX. Empty when the workflow matches it."""
    observed = observed_binary_mapping(text)
    problems: list[str] = []
    labels = [row[0] for row in observed]
    if len(labels) != len(set(labels)):
        problems.append("duplicate binary artifact label")
    by_label = {row[0]: row for row in observed}
    expected_labels = [row[0] for row in BINARY_MATRIX]
    missing = [label for label in expected_labels if label not in by_label]
    extra = [label for label in labels if label not in set(expected_labels)]
    if missing:
        problems.append("missing binary row " + ", ".join(missing))
    if extra:
        problems.append("unexpected binary row " + ", ".join(extra))
    if not missing and not extra and labels != expected_labels:
        problems.append(f"binary row order {labels}, not {expected_labels}")
    for label, target, runner, wheels in BINARY_MATRIX:
        row = by_label.get(label)
        if row is None:
            continue
        _label, got_target, got_runner, got_wheels = row
        if got_target != target:
            problems.append(f"{label} target {got_target}, not {target}")
        if got_runner != runner:
            problems.append(f"{label} runner {got_runner}, not {runner}")
        if got_wheels != wheels:
            problems.append(f"{label} wheel platforms {got_wheels}, not {wheels}")
    return problems


def step_index(job: dict, predicate) -> int:
    for i, s in enumerate(job["steps"]):
        if predicate(s):
            return i
    raise AssertionError("no step matches")


class TrustedPublishing(unittest.TestCase):
    def setUp(self) -> None:
        self.wf = load()
        self.jobs = self.wf["jobs"]

    def test_the_workflow_file_is_the_one_the_registries_trust(self) -> None:
        self.assertEqual(WORKFLOW.name, "release.yml")

    def test_every_registry_has_a_publish_job(self) -> None:
        for name in PUBLISH_JOBS:
            self.assertIn(name, self.jobs)

    def test_publish_jobs_run_in_the_release_environment(self) -> None:
        for name in PUBLISH_JOBS:
            env = self.jobs[name].get("environment")
            env = env.get("name") if isinstance(env, dict) else env
            self.assertEqual(env, "release", name)

    def test_only_the_publish_jobs_and_the_attestation_may_mint_an_id_token(self) -> None:
        self.assertNotIn("id-token", self.wf.get("permissions", {}))
        for name, job in self.jobs.items():
            perms = job.get("permissions", {})
            if name in (*PUBLISH_JOBS, "publish-mcp-registry"):
                self.assertEqual(perms, {"contents": "read", "id-token": "write"}, name)
            elif name == "skill-attest":
                self.assertEqual(perms, {"contents": "read", "id-token": "write", "attestations": "write"}, name)
            elif name == "release":
                self.assertEqual(perms, ATTEST_PERMISSIONS, name)
            else:
                self.assertNotIn("id-token", perms, name)

    def test_the_attesting_job_cannot_pass_for_a_publisher(self) -> None:
        # The registries trust tokens from the release environment only; a
        # token minted outside it carries no environment claim they accept.
        self.assertNotIn("environment", self.jobs["release"])

    def test_no_registry_secret_is_read_anywhere(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        for secret in ("NPM_TOKEN", "NODE_AUTH_TOKEN", "PYPI", "UV_PUBLISH_TOKEN",
                       "CARGO_REGISTRY_TOKEN }}", "CRATES"):
            self.assertNotRegex(text, r"secrets\.\w*" + re.escape(secret), secret)
        for name in PUBLISH_JOBS:
            self.assertNotIn("secrets.", yaml.safe_dump(self.jobs[name]), name)

    def test_every_publish_skips_a_version_the_registry_holds(self) -> None:
        # A rerun of the workflow (or a release.sh --local-publish that got
        # there first) must not fail on "version already exists".
        for name in PUBLISH_JOBS:
            steps = self.jobs[name]["steps"]
            if name == "publish-crates":
                # Nine crates: publish_crates.sh asks crates.io for each
                # <crate>/<version> and skips it (scripts/test_publish_crates.py).
                self.assertTrue(any("scripts/publish_crates.sh" in s.get("run", "") for s in steps))
                continue
            ids = [s.get("id") for s in steps]
            self.assertIn("live", ids, name)

    def test_no_build_cache_feeds_a_shipped_artifact(self) -> None:
        # A restored cache is a path for a poisoned entry into a release
        # binary or wheel (zizmor cache-poisoning): release builds start clean.
        for name, job in self.jobs.items():
            for step in job.get("steps", []):
                uses = step.get("uses", "")
                with self.subTest(job=name, uses=uses):
                    self.assertNotIn("rust-cache", uses)
                    self.assertNotIn("actions/cache", uses)
                    if "maturin-action" in uses:
                        self.assertEqual(str(step["with"].get("sccache")), "false")
                    if "actions/setup-node" in uses:
                        # setup-node caches the package manager's store by default.
                        self.assertIs((step.get("with") or {}).get("package-manager-cache"), False)

    def test_every_action_is_pinned_to_a_commit(self) -> None:
        for name, job in self.jobs.items():
            for s in job.get("steps", []):
                uses = s.get("uses")
                if uses and not uses.startswith("./"):
                    self.assertRegex(uses, SHA_PIN, f"{name}: {uses}")


def upstream(jobs: dict, name: str) -> set[str]:
    """Every job `name` waits for, directly or through another job."""
    needs = jobs[name].get("needs", [])
    needs = [needs] if isinstance(needs, str) else needs
    found = set(needs)
    for need in needs:
        found |= upstream(jobs, need)
    return found


class TagGate(unittest.TestCase):
    """#332: a `v*` tag alone runs nothing privileged. The `version` job
    refuses a lightweight tag and a tag whose commit is not on main, and
    every other job waits for it."""

    def setUp(self) -> None:
        self.jobs = load()["jobs"]
        self.check = runs(self.jobs["version"])

    def test_every_job_waits_for_the_tag_checks(self) -> None:
        for name in self.jobs:
            if name != "version":
                with self.subTest(job=name):
                    self.assertIn("version", upstream(self.jobs, name))

    def test_the_tagged_commit_must_be_on_main(self) -> None:
        self.assertIn("refs/heads/main:refs/remotes/origin/main", self.check)
        self.assertIn('git merge-base --is-ancestor "$GITHUB_SHA" origin/main', self.check)

    def test_the_tag_must_be_annotated(self) -> None:
        # release.sh writes an annotated tag (`git tag -a`); a lightweight
        # one was pushed by hand.
        self.assertIn('git cat-file -t "$GITHUB_REF"', self.check)

    def test_the_checkout_holds_the_history_the_ancestry_check_reads(self) -> None:
        checkout = self.jobs["version"]["steps"][0]
        self.assertIn("actions/checkout@", checkout["uses"])
        self.assertEqual(checkout["with"].get("fetch-depth"), 0)


DOCKER_RUN = re.compile(r"docker run\b[^\n]*(?:\\\n[^\n]*)*")
WORKSPACE_MOUNT = re.compile(r'-v "\$PWD":/work(:ro)?\b')
RESTORE_OWNER = 'sudo chown -R "$(id -u):$(id -g)" .'


def root_owned_writes(text: str) -> list[str]:
    """Steps that mount the workspace writable into a container (root there)
    without giving the files back to the runner user: a later step of the job
    then cannot create in .scratch/ or target/ (0.21.0's skill job, EACCES)."""
    problems = []
    for job_name, job in yaml.safe_load(text)["jobs"].items():
        for step in job.get("steps", []):
            run = step.get("run", "")
            writable = [
                m.group(0)
                for m in DOCKER_RUN.finditer(run)
                if (mount := WORKSPACE_MOUNT.search(m.group(0))) and not mount.group(1)
            ]
            if not writable:
                continue
            last = max(run.rfind(cmd) for cmd in writable)
            if run.find(RESTORE_OWNER, last) < 0:
                problems.append(f"{job_name}: {step.get('name', run.splitlines()[0])}")
    return problems


class ContainerOwnership(unittest.TestCase):
    def test_no_container_leaves_the_workspace_root_owned(self) -> None:
        self.assertEqual(root_owned_writes(WORKFLOW.read_text()), [])

    def test_a_writable_mount_without_the_chown_is_caught(self) -> None:
        text = (
            "jobs:\n  j:\n    steps:\n      - name: build\n        run: |\n"
            '          docker run --rm -v "$PWD":/work -w /work img sh build.sh\n'
        )
        self.assertEqual(root_owned_writes(text), ["j: build"])

    def test_a_read_only_mount_needs_no_chown(self) -> None:
        text = (
            "jobs:\n  j:\n    steps:\n      - name: smoke\n        run: |\n"
            '          docker run --rm -v "$PWD":/work:ro -w /work img /work/bin --help\n'
        )
        self.assertEqual(root_owned_writes(text), [])


class Matrices(unittest.TestCase):
    """Each platform list is written in more than one place; they agree."""

    def setUp(self) -> None:
        self.jobs = load()["jobs"]

    def test_the_binary_matrix_is_the_list_release_sh_names(self) -> None:
        text = (HERE / "release.sh").read_text(encoding="utf-8")
        m = re.search(r"^\s*for a in (linux-\S+(?: \S+)*); do$", text, re.M)
        self.assertIsNotNone(m, "release.sh lost its list of release archives")
        self.assertEqual(matrix_artifacts(self.jobs["binaries"]), m.group(1).split())

    def test_the_wheel_matrix_is_the_set_check_release_artifacts_requires(self) -> None:
        artifacts = matrix_artifacts(self.jobs["wheels"])
        self.assertEqual(len(artifacts), len(set(artifacts)))
        self.assertEqual(sorted(artifacts), sorted(wheel_artifact(t) for t in REQUIRED_WHEEL_TAGS))

    def test_the_wheel_matrix_is_the_readme_row(self) -> None:
        readme = (HERE.parent / "README.md").read_text(encoding="utf-8")
        row = re.search(r"^\| Python release wheels \| (.+?) \(abi3", readme, re.M)
        self.assertIsNotNone(row, "README lost its Python release wheels row")
        self.assertEqual(readme_platforms(row.group(1)),
                         {wheel_platform(a) for a in matrix_artifacts(self.jobs["wheels"])})

    def test_both_build_jobs_run_on_their_rows_runner(self) -> None:
        # #1767: the row checks read row["os"]; a job that hard-codes its
        # runner builds every row on it while they stay green
        for job in ("binaries", "wheels"):
            self.assertEqual(self.jobs[job]["runs-on"], "${{ matrix.os }}", job)

    def test_every_binary_row_builds_what_its_label_names(self) -> None:
        for row in self.jobs["binaries"]["strategy"]["matrix"]["include"]:
            with self.subTest(artifact=row["artifact"]):
                self.assertEqual(binary_row_problems(row), [])

    def test_every_wheel_row_builds_what_its_label_names(self) -> None:
        for row in self.jobs["wheels"]["strategy"]["matrix"]["include"]:
            with self.subTest(artifact=row["artifact"]):
                self.assertEqual(wheel_row_problems(row), [])


class RowMutations(unittest.TestCase):
    """Codex review of #1743 (#1748): an x86-64 build in an ARM64-named
    archive passed every test. Each check catches its wrong row."""

    def test_a_wrong_architecture_target_is_caught(self) -> None:
        row = {"os": "ubuntu-24.04-arm", "target": "x86_64-unknown-linux-gnu", "artifact": "linux-aarch64"}
        self.assertTrue(binary_row_problems(row))

    def test_a_wrong_os_target_is_caught(self) -> None:
        row = {"os": "macos-latest", "target": "aarch64-unknown-linux-gnu", "artifact": "macos-aarch64"}
        self.assertTrue(binary_row_problems(row))

    def test_a_runner_of_another_architecture_is_caught(self) -> None:
        row = {"os": "ubuntu-latest", "target": "aarch64-unknown-linux-gnu", "artifact": "linux-aarch64"}
        self.assertTrue(binary_row_problems(row))

    def test_an_unknown_runner_is_caught(self) -> None:
        row = {"os": "ubuntu-26.04-riscv", "target": "x86_64-unknown-linux-gnu", "artifact": "linux-x86_64"}
        self.assertTrue(binary_row_problems(row))

    def test_the_release_runner_switch_is_checked_through_its_fallback(self) -> None:
        # #2576: the switch resolves to the runner it falls back to, and
        # that runner is checked like a literal one.
        switch = "${{ vars.RELEASE_RUNNER || 'ubuntu-latest' }}"
        self.assertEqual(resolve_runner(switch), "ubuntu-latest")
        row = {"os": switch, "target": "x86_64-unknown-linux-gnu", "artifact": "linux-x86_64"}
        self.assertEqual(binary_row_problems(row), [])
        row = {"os": switch, "target": "aarch64-unknown-linux-gnu", "artifact": "linux-aarch64"}
        self.assertTrue(binary_row_problems(row))

    def test_only_the_release_runner_switch_resolves(self) -> None:
        for runs_on in (
            "${{ vars.LINUX_RUNNER || 'ubuntu-latest' }}",
            "${{ vars.RELEASE_RUNNER || 'ubuntu-26.04-riscv' }}",
            "${{ vars.RELEASE_RUNNER }}",
            "${{ vars.RELEASE_RUNNER || 'ubuntu-latest' }} ",
        ):
            with self.subTest(runs_on=runs_on):
                row = {"os": runs_on, "target": "x86_64-unknown-linux-gnu", "artifact": "linux-x86_64"}
                self.assertTrue(binary_row_problems(row))

    def test_a_wheel_of_another_architecture_is_caught(self) -> None:
        row = {"os": "ubuntu-24.04-arm", "target": "x86_64", "manylinux": "2_28", "artifact": "manylinux-aarch64"}
        self.assertTrue(wheel_row_problems(row))

    def test_a_wheel_of_another_libc_is_caught(self) -> None:
        row = {"os": "ubuntu-latest", "target": "x86_64", "manylinux": "2_28", "artifact": "musllinux-x86_64"}
        self.assertTrue(wheel_row_problems(row))

    def test_a_readme_with_another_architecture_differs(self) -> None:
        self.assertNotEqual(readme_platforms("macOS x86_64/arm64, Windows x86_64"),
                            readme_platforms("macOS x86_64/arm64, Windows arm64"))


class Provenance(unittest.TestCase):
    """Every release asset carries a GitHub build-provenance attestation
    (SLSA, Sigstore-signed), so `gh attestation verify` ties a download to
    the release.yml run that built it."""

    def setUp(self) -> None:
        self.job = load()["jobs"]["release"]
        self.steps = self.job["steps"]

    def named(self, name: str) -> int:
        return step_index(self.job, lambda s: s.get("name") == name)

    def test_the_release_attests_every_checksummed_asset(self) -> None:
        i = step_index(self.job, lambda s: s.get("uses", "").startswith("actions/attest@"))
        self.assertEqual(self.steps[i]["with"], {"subject-checksums": "dist/SHA256SUMS.txt"})

    def test_attests_the_signed_bytes_before_anything_is_published(self) -> None:
        # Signing rewrites the archives, so the checksums and the attestation
        # are taken over the sign job's output, never the unsigned builds.
        self.assertIn("sign", self.job["needs"])
        i = step_index(self.job, lambda s: s.get("uses", "").startswith("actions/attest@"))
        signed = step_index(
            self.job,
            lambda s: s.get("uses", "").startswith("actions/download-artifact@")
            and (s.get("with") or {}).get("name") == SIGNED_ARTIFACT
            and str((s.get("with") or {}).get("path", "")).rstrip("/") == "dist",
        )
        self.assertLess(signed, self.named("Checksums"))
        self.assertLess(self.named("Checksums"), i)
        self.assertLess(i, self.named("Publish release"))


SIGNED_ARTIFACT = "signed-archives"
SIGNING_KEY = "secrets.ZIPSIGN_PRIVATE_KEY"
# Commands that run code from a package registry: a build script, an install
# hook or a proc macro. Any of them can leave a process behind that reads a
# later step's environment (`/proc/<pid>/environ`): the runner reaps
# processes when the job ends, not between steps.
BUILDS = re.compile(
    r"\b(cargo\s+(\+\S+\s+)?(install|build|run|test|nextest|publish|bench|check|clippy|doc)"
    r"|pip3?\s+install|python3?\s+-m\s+pip\s+install|pipx\s+(run|install)|uvx|uv\s+(pip|sync|run|tool|build)"
    r"|pnpm\s+(install|i|add|dlx|exec)|npx|npm\s+(install|ci|i|exec)|maturin"
    r"|docker\s+(run|build)|go\s+(install|build|run))\b"
)
GITHUB_OWN_ACTIONS = ("actions/checkout@", "actions/download-artifact@", "actions/upload-artifact@")


# What the release job may download into dist/, the folder it checksums,
# attests and publishes whole: the sign job's archives, the wheels and the
# sdist, each selected by exactly this name or pattern.
RELEASE_DIST_DOWNLOADS = {("name", SIGNED_ARTIFACT), ("pattern", "wheel-*"), ("pattern", "sdist-*")}


def release_download_problems(job: dict) -> list[str]:
    """Each actions/download-artifact step that could put anything but
    RELEASE_DIST_DOWNLOADS into dist/, and each of those it lacks."""
    problems, seen = [], set()
    for s in job["steps"]:
        if not s.get("uses", "").startswith("actions/download-artifact@"):
            continue
        w = s.get("with") or {}
        sel = ("name", w["name"]) if "name" in w else ("pattern", w["pattern"]) if "pattern" in w else None
        if sel is None:
            problems.append(f"downloads every artifact into {w.get('path', '.')}")
        elif str(w.get("path", "")).rstrip("/") == "dist":
            if sel in RELEASE_DIST_DOWNLOADS:
                seen.add(sel)
            else:
                problems.append(f"downloads {sel[0]} {sel[1]} into dist")
    problems += [f"never downloads {k} {v} into dist" for k, v in sorted(RELEASE_DIST_DOWNLOADS - seen)]
    return problems


def reads_a_secret(job: dict) -> bool:
    """A job that can see any secret but the per-run GITHUB_TOKEN."""
    # `secrets` in any other form counts: `toJSON(secrets)`, `secrets[...]`,
    # and a reusable workflow's `secrets: inherit` all hand over every secret.
    text = yaml.safe_dump(job)
    return re.search(r"\bsecrets\b(?!\.GITHUB_TOKEN\b)", text) is not None


def referenced_scripts(job: dict) -> list[str]:
    """The repository's scripts/*.sh files that a job's `run:` steps name."""
    return sorted(set(re.findall(r"\bscripts/[\w./-]+\.sh\b", runs(job))))


def runs_and_scripts(job: dict) -> str:
    """A job's `run:` text followed by the text of every script it names."""
    return "\n".join([runs(job)] + [(HERE.parent / n).read_text(encoding="utf-8") for n in referenced_scripts(job)])


def all_workflows() -> dict[str, dict]:
    return {
        f.name: yaml.safe_load(f.read_text(encoding="utf-8"))
        for f in sorted(WORKFLOW.parent.glob("*.y*ml"))
    }


def env_name(job: dict):
    env = job.get("environment")
    return env.get("name") if isinstance(env, dict) else env


class Signing(unittest.TestCase):
    """The release signing key (docs/SELF_UPDATE.md, "Signed releases").

    It lives in the `signing` environment, which a maintainer approves and
    which no registry trusts, and reaches one job: `sign`, on a fresh
    GitHub-hosted runner that builds nothing. zipsign is built by the
    `zipsign` job on another machine and handed over as an artifact.
    """

    def setUp(self) -> None:
        self.jobs = load()["jobs"]

    def test_the_key_reaches_the_sign_job_alone(self) -> None:
        holders = [n for n, j in self.jobs.items() if SIGNING_KEY in yaml.safe_dump(j)]
        self.assertEqual(holders, ["sign"])

    def test_the_sign_job_runs_in_the_signing_environment(self) -> None:
        env = self.jobs["sign"].get("environment")
        env = env.get("name") if isinstance(env, dict) else env
        # Not `release`: a token minted there is one the registries accept.
        self.assertEqual(env, "signing")

    def test_the_sign_job_runs_on_a_fresh_github_hosted_runner(self) -> None:
        # Never the LINUX_RUNNER fallback: a persistent runner outlives the
        # job that held the key.
        self.assertEqual(self.jobs["sign"]["runs-on"], "ubuntu-latest")

    def test_the_sign_job_reads_the_repository_and_nothing_more(self) -> None:
        self.assertEqual(self.jobs["sign"].get("permissions"), {"contents": "read"})

    def test_the_sign_job_runs_only_github_own_actions(self) -> None:
        for s in self.jobs["sign"]["steps"]:
            uses = s.get("uses")
            if uses:
                self.assertTrue(uses.startswith(GITHUB_OWN_ACTIONS), uses)

    def test_no_job_that_can_see_a_secret_builds_anything(self) -> None:
        # Job, not step: steps share the machine and its processes. The
        # scripts a job runs count as its own text (review of #328).
        for name, job in self.jobs.items():
            if reads_a_secret(job):
                with self.subTest(job=name):
                    self.assertIsNone(BUILDS.search(runs_and_scripts(job)), name)
                    for s in job["steps"]:
                        self.assertNotIn("maturin-action", s.get("uses", ""), name)

    def test_the_download_guard_catches_unsigned_inputs(self) -> None:
        # Review of #328: a download-all step, or one more pattern, into
        # dist/ would bring the unsigned archives (or zipsign) back.
        def job(*withs: dict) -> dict:
            return {"steps": [{"uses": "actions/download-artifact@x", "with": w} for w in withs]}

        good = ({"name": SIGNED_ARTIFACT, "path": "dist"}, {"pattern": "wheel-*", "path": "dist"},
                {"pattern": "sdist-*", "path": "dist"})
        self.assertEqual(release_download_problems(job(*good)), [])
        self.assertTrue(release_download_problems(job(*good, {"path": "dist"})))
        self.assertTrue(release_download_problems(job(*good, {"pattern": "jubarte-9*", "path": "dist/"})))
        self.assertTrue(release_download_problems(job(*good, {"name": "zipsign-tool", "path": "dist"})))
        self.assertTrue(release_download_problems(job(*good[1:])))

    def test_the_build_guard_reads_the_scripts_a_job_runs(self) -> None:
        # The sign job's `run:` only names scripts/sign_archives.sh; a
        # `cargo install` added inside it must count as the job's.
        text = runs_and_scripts(self.jobs["sign"])
        self.assertIn("zipsign sign", text)
        self.assertEqual(referenced_scripts({"steps": [{"run": "scripts/sign_archives.sh dist keys"}]}),
                         ["scripts/sign_archives.sh"])

    def test_the_build_guard_sees_the_old_in_step_install(self) -> None:
        # The layout this replaced: the key in the env of the step that ran
        # `cargo install zipsign`. The guard must catch it.
        old = {"steps": [{"env": {"K": "${{ " + SIGNING_KEY + " }}"},
                          "run": 'cargo install zipsign --locked --version "$V"'}]}
        self.assertTrue(reads_a_secret(old))
        self.assertIsNotNone(BUILDS.search(runs(old)))

    def test_zipsign_is_built_by_a_job_that_holds_no_secret(self) -> None:
        job = self.jobs["zipsign"]
        self.assertFalse(reads_a_secret(job))
        self.assertIn("cargo install zipsign --locked --version", runs(job))
        self.assertNotIn("environment", job)
        self.assertIn("zipsign", self.jobs["sign"]["needs"])

    def test_zipsign_is_built_on_a_fresh_github_hosted_runner(self) -> None:
        # `sign` runs this binary beside the key: a persistent RELEASE_RUNNER
        # that also ran pull-request jobs could hand it a changed toolchain or
        # install root (CodeRabbit on arthrod/jubarte#444).
        self.assertEqual(self.jobs["zipsign"]["runs-on"], "ubuntu-latest")

    def test_no_other_job_can_see_a_secret(self) -> None:
        # Stronger than the BUILDS list: whatever a later edit runs, only
        # `sign` can read a secret, and `sign` runs GitHub's actions only.
        self.assertEqual([n for n, j in self.jobs.items() if reads_a_secret(j)], ["sign"])

    def test_reads_a_secret_sees_every_spelling(self) -> None:
        for text in ("${{ toJSON(secrets) }}", "${{ secrets['ZIPSIGN_PRIVATE_KEY'] }}", "${{ secrets.X }}"):
            self.assertTrue(reads_a_secret({"steps": [{"run": text}]}), text)
        self.assertTrue(reads_a_secret({"uses": "./.github/workflows/x.yml", "secrets": "inherit"}))
        self.assertFalse(reads_a_secret({"steps": [{"env": {"T": "${{ secrets.GITHUB_TOKEN }}"}}]}))

    def test_builds_sees_the_usual_spellings(self) -> None:
        for cmd in ("cargo +nightly build", "pip3 install x", "python -m pip install x", "uvx ruff",
                    "npx foo", "pnpm dlx foo", "docker run img", "go install x@latest",
                    # release.yml's sdist job runs both (review of #204).
                    "pipx run uv build jubarte-python/compat", "uv build x", "pipx install x"):
            self.assertIsNotNone(BUILDS.search(cmd), cmd)

    def test_no_secret_at_workflow_level_and_no_reusable_jobs(self) -> None:
        # A workflow-level `env:` reaches every job, and a job-level `uses:`
        # runs a workflow this test does not read.
        wf = load()
        self.assertNotRegex(yaml.safe_dump(wf.get("env") or {}), r"\bsecrets\b")
        self.assertEqual([n for n, j in self.jobs.items() if "uses" in j], [])

    def test_sign_is_the_only_job_in_any_workflow_in_the_signing_environment(self) -> None:
        holders = [
            f"{name}:{job_name}"
            for name, wf in all_workflows().items()
            for job_name, job in (wf.get("jobs") or {}).items()
            if env_name(job) == "signing"
        ]
        self.assertEqual(holders, ["release.yml:sign"])

    def test_each_hand_over_artifact_has_one_producer(self) -> None:
        # The signed archives and the zipsign binary are each uploaded by
        # the one job that made them, so no build job can supply either.
        producers: dict[str, list[str]] = {}
        for n, j in self.jobs.items():
            for s in j.get("steps", []):
                if s.get("uses", "").startswith("actions/upload-artifact@"):
                    producers.setdefault(str(s["with"]["name"]), []).append(n)
        self.assertEqual(producers.get(SIGNED_ARTIFACT), ["sign"])
        self.assertEqual(producers.get("zipsign-tool"), ["zipsign"])

    def test_the_release_ships_the_sign_job_output_only(self) -> None:
        # The unsigned `jubarte-*` build artifacts must not reach dist/ of
        # the GitHub release, where they would overwrite or sit beside the
        # signed ones.
        release = self.jobs["release"]
        self.assertEqual(release_download_problems(release), [])
        sign = self.jobs["sign"]
        uploads = [s for s in sign["steps"] if s.get("uses", "").startswith("actions/upload-artifact@")]
        self.assertEqual([s["with"]["name"] for s in uploads], [SIGNED_ARTIFACT])
        self.assertIn("scripts/sign_archives.sh", runs(sign))


# Build containers are named by digest (#2559): a tag can be moved to another
# image, a digest cannot. The tag stays in the reference for the reader
# (docker ignores a tag next to a digest); docs/maintainers/build-images.md
# says how to bump one.
DIGEST_PIN = re.compile(r"\A[a-z0-9][a-z0-9./_-]*(:[\w.-]+)?@sha256:[0-9a-f]{64}\Z")
# A shell `image=` assignment, bare or in a `case` arm (`x86_64) image=… ;;`).
IMAGE_ASSIGNMENT = re.compile(r"^\s*(?:(\S+)\)\s*)?(?:export\s+)?image=([^\s;]*)", re.M)
# `docker run` options that take a value as the next word.
DOCKER_RUN_VALUE_OPTIONS = {
    "-v", "--volume", "-w", "--workdir", "-e", "--env", "--env-file", "-u", "--user",
    "--name", "--platform", "--entrypoint", "--network", "--mount", "-p", "--publish",
}
# The image maturin-action e83996d (v1.51.0) picks for each Linux row when
# `container:` is empty (src/index.ts DEFAULT_CONTAINERS, on a runner of the
# row's own architecture). A pin keeps the action's choice, so a wheel is
# built in the image it was built in before the pin.
MATURIN_DEFAULT_IMAGE = {
    ("x86_64", "2_28"): "quay.io/pypa/manylinux_2_28_x86_64",
    ("aarch64", "2_28"): "quay.io/pypa/manylinux_2_28_aarch64",
    ("x86_64", "musllinux_1_2"): "ghcr.io/rust-cross/rust-musl-cross:x86_64-musl",
    ("aarch64", "musllinux_1_2"): "ghcr.io/rust-cross/rust-musl-cross:aarch64-musl",
}
MATURIN_COMMAND = re.compile(r"\bmaturin\s+(?:sdist|build|publish|develop|upload)\b")
PINNED_MATURIN_COMMAND = re.compile(r"\bpipx run --spec maturin==(\d+\.\d+\.\d+) maturin\s+(?:sdist|build|publish|develop|upload)\b")


def joined(run: str) -> str:
    """A run script with its backslash line continuations joined."""
    return re.sub(r"\\\n\s*", " ", run)


def docker_run_images(line: str) -> list[str | None]:
    """The image word of each `docker run` on `line`; None where none is found."""
    images: list[str | None] = []
    for segment in re.split(r"\bdocker\s+run\b", line)[1:]:
        try:
            words = shlex.split(segment)
        except ValueError:
            images.append(None)
            continue
        image, i = None, 0
        while i < len(words):
            if words[i] in DOCKER_RUN_VALUE_OPTIONS:
                i += 2
            elif words[i].startswith("-"):
                i += 1
            else:
                image = words[i]
                break
        images.append(image)
    return images


def build_invocations(job: dict) -> list[tuple[str | None, str]]:
    """(image, line) for each line of `job` that runs scripts/build_*.

    The image is the `docker run` image on that line, `$image` when it is
    the variable, and None when the build runs outside a container."""
    found = []
    for step in job["steps"]:
        for line in joined(step.get("run", "")).splitlines():
            if "scripts/build_" in line:
                images = docker_run_images(line)
                found.append((images[0] if len(images) == 1 else None, line.strip()))
    return found


def image_assignments(job: dict) -> list[tuple[str, str]]:
    """(case arm or "", value) for every `image=` in a step that runs scripts/build_*."""
    found = []
    for step in job["steps"]:
        text = joined(step.get("run", ""))
        if "scripts/build_" in text:
            found += IMAGE_ASSIGNMENT.findall(text)
    return found


def image_name(ref: str) -> str:
    """`repo` for a manylinux ref, `repo:tag` for rust-musl-cross (its tag names the target)."""
    name = ref.split("@", 1)[0]
    repo = name.rpartition(":")[0] if ":" in name.split("/")[-1] else name
    return name if repo.startswith("ghcr.io/rust-cross/") else repo


def build_image_problems(job: dict) -> list[str]:
    """Why the builds of `job` do not run in digest-pinned images; empty when they do."""
    problems = []
    assignments = image_assignments(job)
    for arm, value in assignments:
        if not DIGEST_PIN.search(value):
            problems.append(f"image={value!r} is not pinned by digest")
        if arm in ("x86_64", "aarch64") and arm not in image_name(value):
            problems.append(f"the {arm} arm builds in {value!r}")
    for image, line in build_invocations(job):
        if image is None:
            problems.append(f"no single container image for: {line}")
        elif image == "$image":
            if not assignments:
                problems.append(f"$image is never assigned for: {line}")
        elif not DIGEST_PIN.search(image):
            problems.append(f"{image!r} is not pinned by digest: {line}")
    return problems


class BuildPins(unittest.TestCase):
    def setUp(self) -> None:
        self.jobs = load()["jobs"]

    def test_the_binaries_build_in_digest_pinned_images(self) -> None:
        binaries = self.jobs["binaries"]
        self.assertEqual(build_image_problems(binaries), [])
        # The glibc build (two arms) and the musl build.
        self.assertEqual(len(build_invocations(binaries)), 2)
        self.assertEqual(sorted(arm for arm, _ in image_assignments(binaries)), ["aarch64", "x86_64"])

    def test_the_guard_catches_an_unpinned_build(self) -> None:
        pin = "quay.io/pypa/manylinux_2_28_x86_64:t@sha256:" + "a" * 64
        aarch = "quay.io/pypa/manylinux_2_28_aarch64:t@sha256:" + "b" * 64
        case = f'case "$a" in\n x86_64) image={pin} ;;\n aarch64) image={aarch} ;;\nesac\n'
        build = 'docker run --rm -v "$PWD":/work -w /work "$image" \\\n  bash scripts/build_manylinux_binary.sh "$t"\n'
        bad = {
            "tag-only case arm": case.replace(pin, "quay.io/pypa/manylinux_2_28_x86_64") + build,
            "tag-only override after the case": case + "image=quay.io/pypa/manylinux_2_28_x86_64:latest\n" + build,
            "arms swapped": case.replace(pin, "@X").replace(aarch, pin).replace("@X", aarch) + build,
            "tag-only literal": "docker run --rm -v x:/w rust:1-alpine \\\n  sh scripts/build_musl_binary.sh t",
            "through sh -ec": "docker run --rm rust:1-alpine sh -ec 'scripts/build_musl_binary.sh t'",
            "on the host": "sh -ec 'scripts/build_musl_binary.sh t'",
            "another variable": case + build.replace('"$image"', '"$IMAGE"'),
        }
        for label, run in bad.items():
            with self.subTest(label):
                self.assertNotEqual(build_image_problems({"steps": [{"run": run}]}), [])
        self.assertEqual(build_image_problems({"steps": [{"run": case + build}]}), [])

    def test_a_digest_pin_is_the_whole_reference(self) -> None:
        pin = "quay.io/pypa/manylinux_2_28_x86_64:t@sha256:" + "a" * 64
        self.assertRegex(pin, DIGEST_PIN)
        for bad in (pin + "\n", pin + " ", " " + pin, pin[:-1], "quay.io/pypa/manylinux_2_28_x86_64:t"):
            self.assertIsNone(DIGEST_PIN.search(bad), repr(bad))

    def test_every_linux_wheel_names_its_container_by_digest(self) -> None:
        wheels = self.jobs["wheels"]
        (step,) = [s for s in wheels["steps"] if s.get("uses", "").startswith("PyO3/maturin-action@")]
        self.assertEqual(step["with"].get("container"), "${{ matrix.container }}")
        linux = 0
        for row in wheels["strategy"]["matrix"]["include"]:
            if "manylinux" not in row:
                self.assertNotIn("container", row, row["artifact"])
                continue
            linux += 1
            ref = row.get("container", "")
            self.assertRegex(ref, DIGEST_PIN, row["artifact"])
            self.assertEqual(image_name(ref), MATURIN_DEFAULT_IMAGE[row["target"], row["manylinux"]], row["artifact"])
        self.assertEqual(linux, 4)

    def test_maturin_is_one_exact_version(self) -> None:
        # Without it the action installs the newest maturin that fits
        # jubarte-python/pyproject.toml's range, so a new maturin release
        # changes the build of an unchanged tag. The sdist job runs maturin
        # through pipx, which must name the same version.
        (step,) = [s for s in self.jobs["wheels"]["steps"] if s.get("uses", "").startswith("PyO3/maturin-action@")]
        version = str(step["with"].get("maturin-version", ""))
        self.assertRegex(version, r"^v\d+\.\d+\.\d+$")
        for name, job in self.jobs.items():
            for s in job.get("steps", []):
                run = joined(s.get("run", ""))
                commands = MATURIN_COMMAND.findall(run)
                pinned = PINNED_MATURIN_COMMAND.findall(run)
                self.assertEqual(len(pinned), len(commands), f"{name}: {run}")
                self.assertEqual(set(pinned) - {version[1:]}, set(), name)

    def test_the_local_publish_fallback_builds_with_the_same_maturin(self) -> None:
        # release.sh --local-publish --no-wait builds the wheel and sdist
        # PyPI gets on the maintainer's machine: a bare `uvx maturin` there
        # takes the newest release, not the workflow's (review of #205).
        (step,) = [s for s in self.jobs["wheels"]["steps"] if s.get("uses", "").startswith("PyO3/maturin-action@")]
        version = str(step["with"]["maturin-version"])[1:]
        text = (HERE / "release.sh").read_text(encoding="utf-8")
        # Commands, not the comments and the step table that name them.
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#") and "|" not in line[:3])
        commands = MATURIN_COMMAND.findall(code)
        pinned = re.findall(r"\buv(?:x --no-build --from| run --no-build --with) maturin==(\d+\.\d+\.\d+) maturin\s+(?:sdist|build|publish|develop|upload)\b", code)
        self.assertEqual(len(commands), 4, commands)
        self.assertEqual(len(pinned), len(commands), "a release.sh maturin command names no version")
        self.assertEqual(set(pinned), {version})

    def test_the_sdist_is_built_by_the_pinned_maturin(self) -> None:
        runs_ = [joined(s.get("run", "")) for s in self.jobs["sdist"]["steps"]]
        self.assertTrue(any(PINNED_MATURIN_COMMAND.search(r) for r in runs_), runs_)


class Crates(unittest.TestCase):
    def setUp(self) -> None:
        self.job = load()["jobs"]["publish-crates"]

    def test_runs_on_a_fresh_github_hosted_runner(self) -> None:
        # Never a self-hosted runner: those also run pull requests (#333).
        self.assertEqual(self.job["runs-on"], "ubuntu-latest")

    def test_the_token_comes_from_the_auth_action(self) -> None:
        i = step_index(self.job, lambda s: "rust-lang/crates-io-auth-action@" in s.get("uses", ""))
        auth = self.job["steps"][i]
        pub = self.job["steps"][
            step_index(self.job, lambda s: 'scripts/publish_crates.sh "$VER"' in s.get("run", "")
                       and "--pending" not in s.get("run", ""))
        ]
        self.assertEqual(
            pub["env"]["CARGO_REGISTRY_TOKEN"], f"${{{{ steps.{auth['id']}.outputs.token }}}}"
        )
        self.assertLess(i, self.job["steps"].index(pub))

    def test_all_nine_crates_publish_through_the_resuming_script(self) -> None:
        # Plan T6.2: one crate at a time, in dependency order, skipping what
        # crates.io already holds; the script owns the release-note gate.
        script = runs(self.job)
        self.assertIn('scripts/publish_crates.sh "$VER"', script)
        self.assertNotIn("cargo publish --locked", script)
        self.assertNotIn("jubarte-redlines-$VER.crate", script)

    def test_a_first_release_is_left_to_the_token_holder_with_a_warning(self) -> None:
        # crates.io takes a trusted publisher only for a crate that exists.
        steps = self.job["steps"]
        warn = [s for s in steps if "outputs.new != '0'" in s.get("if", "")]
        self.assertTrue(warn, "no step reports a crate crates.io has never seen")
        self.assertIn("::warning", warn[0]["run"])
        self.assertIn("--local-publish", warn[0]["run"])

    def test_ci_dry_runs_every_crate(self) -> None:
        job = load_ci()["jobs"]["package"]
        self.assertIn("scripts/publish_crates.sh", runs(job))
        self.assertIn("--dry-run", runs(job))
        self.assertNotIn("--as-prerelease", runs(job))

    def test_a_rerun_with_every_crate_live_asks_for_no_token(self) -> None:
        # The token exchange fails once a crate's trusted publisher is gone;
        # a release already on crates.io must not need one.
        steps = self.job["steps"]
        probe = step_index(self.job, lambda s: "--pending" in s.get("run", ""))
        pid = steps[probe]["id"]
        gate = f"steps.{pid}.outputs.pending != '0' && steps.{pid}.outputs.new == '0'"
        auth = step_index(self.job, lambda s: "crates-io-auth-action@" in s.get("uses", ""))
        pub = step_index(self.job, lambda s: 'scripts/publish_crates.sh "$VER"' in s.get("run", "")
                         and "--pending" not in s.get("run", ""))
        self.assertLess(probe, auth)
        for i in (auth, pub):
            self.assertIn(gate, steps[i].get("if", ""), steps[i])


class PyPI(unittest.TestCase):
    def setUp(self) -> None:
        self.job = load()["jobs"]["publish-pypi"]

    def test_runs_on_a_fresh_github_hosted_runner(self) -> None:
        # Never a self-hosted runner: those also run pull requests (#333).
        self.assertEqual(self.job["runs-on"], "ubuntu-latest")

    def test_waits_for_every_wheel(self) -> None:
        self.assertIn("wheels", self.job["needs"])

    def test_uploads_through_trusted_publishing(self) -> None:
        self.assertIn("uv publish --trusted-publishing always", runs(self.job))

    def test_the_wheel_set_is_checked_first(self) -> None:
        script = runs(self.job)
        self.assertLess(script.index("scripts/check_release_artifacts.py"),
                        script.index("uv publish"))


class WheelSmoke(unittest.TestCase):
    """The wheels job imports the wheel it just built before uploading it."""

    def test_the_host_install_replaces_a_same_version_install(self) -> None:
        # On a persistent RELEASE_RUNNER the interpreter may already hold this
        # version from an earlier run; without --force-reinstall pip keeps it
        # and the import checks the old build (CodeRabbit on arthrod/jubarte#444).
        # The musl check installs inside a fresh `docker run` container.
        installs = [line for line in runs(load()["jobs"]["wheels"]).splitlines()
                    if "pip install" in line and "docker run" not in line and "sh -ec" not in line]
        self.assertTrue(installs)
        for line in installs:
            with self.subTest(line=line):
                self.assertIn("--force-reinstall", line)


class PythonCi(unittest.TestCase):
    """CI builds what a source install builds (#2448 review)."""

    def setUp(self) -> None:
        self.script = runs(load_ci()["jobs"]["python"])

    def test_the_sdist_is_unpacked_and_compiled(self) -> None:
        # cargo metadata passes on an sdist missing a declared target file;
        # cargo check fails on it, as pip install does.
        self.assertIn("maturin sdist", self.script)
        self.assertRegex(self.script, r"tar -xzf[^\n]*\.tar\.gz")
        self.assertRegex(self.script, r"cargo check --locked[^\n]*jubarte-python/Cargo\.toml")

    def test_every_feature_layer_is_checked_alone(self) -> None:
        manifest = (WORKFLOW.parents[2] / "jubarte-python/Cargo.toml").read_text(encoding="utf-8")
        import tomllib
        features = set(tomllib.loads(manifest)["features"]) - {"default"}
        for feature in sorted(features):
            self.assertRegex(self.script, rf"for f in [^;\n]*\b{feature}\b",
                             f"feature {feature} is not checked alone")
        self.assertIn('cargo check --locked --no-default-features --features "$f"', self.script)


class WasmNarrowBuildsLint(unittest.TestCase):
    """CI lints the narrow npm builds as build-npm.sh compiles them (#2447)."""

    def test_the_redlines_and_pdf_builds_are_linted(self) -> None:
        script = "\n".join(runs(job) for job in load_ci()["jobs"].values())
        for features in ("redlines,console-panic", "pdf,console-panic"):
            self.assertIn(f"--no-default-features --features {features} --target wasm32-unknown-unknown -- -D warnings", script)


class Npm(unittest.TestCase):
    def setUp(self) -> None:
        self.job = load()["jobs"]["publish-npm"]

    def test_runs_on_a_github_hosted_runner(self) -> None:
        # npm trusted publishing refuses self-hosted runners (npm docs,
        # "Supported CI/CD providers"); ENEEDAUTH is all it says.
        self.assertRegex(self.job["runs-on"], r"^ubuntu-")

    def test_needs_an_npm_that_speaks_oidc(self) -> None:
        self.assertIn("11.5.1", runs(self.job))

    def test_the_wasm_package_goes_before_the_cli_that_depends_on_it(self) -> None:
        script = runs(self.job)
        self.assertLess(script.index("jubarte-wasm/npm"), script.index("jubarte-wasm/cli"))

    def test_a_prerelease_does_not_take_the_latest_tag(self) -> None:
        self.assertIn("--tag next", runs(self.job))

    def test_a_refused_publish_names_the_trusted_publisher_causes(self) -> None:
        # 0.13.0: npm answered E404 on PUT and never reached npm. A trusted
        # publisher made after 2026-09-03 allows only `npm stage publish`
        # unless it allows npm publish, and a new one expires unless its
        # first publish lands within two days. The log says so.
        publishes = [s for s in self.job["steps"] if "npm publish" in s.get("run", "")]
        self.assertEqual(len(publishes), 2)
        for step in publishes:
            pkg = "jubarte-wasm" if step["working-directory"].endswith("/npm") else "jubarte-redlines"
            script = step["run"]
            with self.subTest(pkg=pkg):
                self.assertRegex(script, r'npm publish "\$\{tag\[@\]\}" \|\| \{')
                self.assertIn("::error::", script)
                self.assertIn(f"npm trust github {pkg} --file release.yml", script)
                self.assertIn("--allow-publish", script)
                self.assertIn("two days", script)


class BinaryReleaseMatrix(unittest.TestCase):
    """#1748: each binaries-matrix label names its triple, runner and wheels.

    BINARY_MATRIX is that map. A copy of the workflow text whose linux-aarch64
    target is the x86-64 triple fails it.
    """

    def test_every_binaries_row_maps_label_target_runner_and_wheel_platform(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        observed = {
            label: (target, runner, wheels)
            for label, target, runner, wheels in observed_binary_mapping(text)
        }
        self.assertEqual([row[0] for row in observed_binary_mapping(text)],
                         [label for label, *_rest in BINARY_MATRIX])
        for label, target, runner, wheels in BINARY_MATRIX:
            with self.subTest(artifact=label):
                self.assertEqual(observed[label], (target, runner, wheels))
        self.assertEqual(binary_matrix_problems(text), [])

    def test_a_yaml_copy_with_the_arm64_row_targeted_at_x86_64_fails(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        needle = (
            "          - os: ubuntu-24.04-arm\n"
            "            target: aarch64-unknown-linux-gnu\n"
            "            artifact: linux-aarch64\n"
        )
        mutated = text.replace(
            needle,
            needle.replace("target: aarch64-unknown-linux-gnu", "target: x86_64-unknown-linux-gnu"),
            1,
        )
        self.assertEqual(text.count(needle), 1)
        self.assertNotEqual(mutated, text)
        problems = binary_matrix_problems(mutated)
        self.assertTrue(problems)
        joined = " ".join(problems)
        self.assertIn("linux-aarch64", joined)
        self.assertIn("x86_64-unknown-linux-gnu", joined)
        self.assertEqual(binary_matrix_problems(text), [])

    def test_a_literal_runner_matches_the_wheel_rows_release_runner_expression(self) -> None:
        """A binaries row naming `ubuntu-latest` outright runs where the wheels
        row's `${{ vars.RELEASE_RUNNER || 'ubuntu-latest' }}` resolves: the
        two still pair (CodeAnt on arthrod/jubarte#444)."""
        text = WORKFLOW.read_text(encoding="utf-8")
        needle = (
            "          - os: \"${{ vars.RELEASE_RUNNER || 'ubuntu-latest' }}\"\n"
            "            target: x86_64-unknown-linux-gnu\n"
        )
        self.assertEqual(text.count(needle), 1)
        mutated = text.replace(needle, needle.replace(
            "\"${{ vars.RELEASE_RUNNER || 'ubuntu-latest' }}\"", "ubuntu-latest"), 1)
        self.assertNotEqual(mutated, text)
        self.assertEqual(binary_matrix_problems(mutated), [])


class LinuxLibcFloor(unittest.TestCase):
    """#2030: the linux CLI archives link glibc 2.28, and static musl
    archives ship beside them. ubuntu-latest's glibc is too new."""

    def test_gnu_linux_binaries_build_in_the_glibc_2_28_image(self) -> None:
        binaries = runs(load()["jobs"]["binaries"])
        self.assertIn("quay.io/pypa/manylinux_2_28_x86_64", binaries)
        self.assertIn("quay.io/pypa/manylinux_2_28_aarch64", binaries)
        self.assertIn("scripts/check_glibc_floor.py", binaries)
        self.assertIn("--max 2.28", binaries)
        self.assertIn("--musl", binaries)
        for image in ("ubuntu:20.04", "debian:10", "ubuntu:24.04", "alpine"):
            self.assertIn(image, binaries, image)
        self.assertIn("--version", binaries)
        self.assertIn("compare", binaries)
        self.assertIn("kept_title_a.docx", binaries)
        self.assertIn("kept_title_b.docx", binaries)
        artifacts = matrix_artifacts(load()["jobs"]["binaries"])
        self.assertIn("linux-musl-x86_64", artifacts)
        self.assertIn("linux-musl-aarch64", artifacts)
        self.assertIn("linux-x86_64", artifacts)
        self.assertIn("linux-aarch64", artifacts)
        # Musl is published and not recommended: it has not been timed.
        docs = (HERE.parent / "docs" / "adoption" / "install-matrix.md").read_text(encoding="utf-8")
        self.assertIn("linux-musl-x86_64", docs)
        self.assertIn("not the recommended install", docs)

    def test_musl_rows_build_in_an_alpine_image(self) -> None:
        # The runners ship no musl C compiler; ring and mimalloc build C.
        binaries = runs(load()["jobs"]["binaries"])
        self.assertIn("rust:1-alpine", binaries)
        self.assertIn("scripts/build_musl_binary.sh", binaries)

    def test_no_archive_name_holds_another(self) -> None:
        self.assertEqual(overlapping_archive_names(WORKFLOW.read_text(encoding="utf-8")), [])

    def test_a_suffixed_musl_name_is_caught(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8").replace(
            "artifact: linux-musl-x86_64", "artifact: linux-x86_64-musl"
        )
        self.assertEqual(overlapping_archive_names(text), [("linux-x86_64", "linux-x86_64-musl")])


def overlapping_archive_names(text: str) -> list[tuple[str, str]]:
    """Pairs of binary archive names where one holds the other.

    `jubarte self-update` (self_update 1.3) takes the first release asset whose
    name *contains* its target, so `linux-x86_64` would also match a
    `linux-x86_64-musl` archive, and so would every installed binary.
    """
    names = [row["artifact"] for row in yaml.safe_load(text)["jobs"]["binaries"]["strategy"]["matrix"]["include"]]
    return [(a, b) for a in names for b in names if a != b and a in b]


if __name__ == "__main__":
    unittest.main()
