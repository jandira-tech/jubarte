# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""scripts/publish.sh, the one-command release: its notes file, its readiness
checks, the release.sh call it builds, the upstream sync and the App Store
phase. The network and Apple commands (curl, gh, security, xcrun, altool,
the app's scripts, pnpm, bench, uv) are stubs on PATH; git and jq are the
real ones, on throwaway repositories. Run:
uv run --no-project --python 3.12 python scripts/test_publish_sh.py
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
PUBLISH = HERE / "publish.sh"


# A maintainer's release overrides (publish.sh's Environment list) that
# would point the functions under test at another repository, registry or
# folder. run_fn drops them; a test passes its own through **env.
RELEASE_ENV = ("ASC_CONFIG", "CRATES_IO_API", "NPM_REGISTRY", "PYPI_JSON", "BENCH_ROOT", "NEUROTIC_DOCX_BENCH")


def write_exe(path: Path, body: str) -> None:
    """Writes a bash script to `path` and makes it executable: a stub for
    the command of that name when `path` sits in the test's bin/ on PATH."""
    path.write_text("#!/bin/bash\n" + body)
    path.chmod(0o755)


def git(*args: str, cwd: Path) -> str:
    """Runs the real git in `cwd` with a fixed identity; returns its stdout."""
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="publish_sh_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "calls.log"

    def run_fn(self, body: str, **env: str) -> subprocess.CompletedProcess[str]:
        """Sources publish.sh (main does not run when sourced) and runs body
        with the test's stubs first on PATH. Each stub appends what it was
        asked to $CALLS. The maintainer's release overrides are dropped;
        `env` is applied last."""
        script = f'source "{PUBLISH}"\n{body}\n'
        base = {
            k: v for k, v in os.environ.items()
            if not k.startswith(("JUBARTE_", "PUBLISH_")) and k not in RELEASE_ENV
        }
        full = dict(base, PATH=f"{self.bin}:{os.environ['PATH']}", CALLS=str(self.log), **env)
        return subprocess.run(
            ["bash", "-c", script], env=full, capture_output=True, text=True, timeout=120,
            stdin=subprocess.DEVNULL,
        )

    def calls(self) -> list[str]:
        """The lines the stubs appended to $CALLS, in order."""
        return self.log.read_text().splitlines() if self.log.exists() else []


class Isolation(Base):
    def test_the_fixture_ignores_the_maintainers_release_overrides(self) -> None:
        # Review of #328: an exported JUBARTE_UPSTREAM sent every stub's
        # expectation to another repository.
        over = {"JUBARTE_UPSTREAM": "someone/else", "JUBARTE_UPSTREAM_URL": "/nowhere", "ASC_CONFIG": "/x.json"}
        with unittest.mock.patch.dict(os.environ, over):
            r = self.run_fn('echo "$UPSTREAM $UPSTREAM_URL $ASC_CONFIG"', HOME="/h")
        self.assertEqual(
            r.stdout, "jandira-tech/jubarte https://github.com/jandira-tech/jubarte.git /h/.appstoreconnect/jubarte.json\n"
        )


class Notes(Base):
    def test_a_section_joins_its_lines_and_leaves_out_the_guidance(self) -> None:
        notes = self.tmp / "notes.md"
        notes.write_text(
            "# title\n\n## changelog\n> guidance\nFirst line\n  second line  \n\n## crates\nCrates text\n"
        )
        r = self.run_fn(f'note "{notes}" changelog; note "{notes}" crates; note "{notes}" npm')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "First line second line\nCrates text\n\n")

    def test_init_writes_every_section_empty_and_refuses_to_overwrite(self) -> None:
        notes = self.tmp / "w" / "notes.md"
        r = self.run_fn("init_notes 9.9.9", JUBARTE_NOTES=str(notes))
        self.assertEqual(r.returncode, 0, r.stderr)
        text = notes.read_text()
        for key in ("changelog", "crates", "npm", "pypi", "github", "docs"):
            self.assertIn(f"## {key}\n", text)
        r = self.run_fn(f'for k in $NOTE_KEYS; do printf "[%s]" "$(note "{notes}" $k)"; done')
        self.assertEqual(r.stdout, "[]" * 6)
        r = self.run_fn("init_notes 9.9.9", JUBARTE_NOTES=str(notes))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("exists", r.stderr)


class Packages(Base):
    def test_the_crates_are_publish_crates_sh_s_list_in_order(self) -> None:
        r = self.run_fn("workspace_crates")
        crates = r.stdout.split()
        self.assertEqual(crates[0], "jubarte-dom")
        self.assertEqual(crates[-1], "jubarte")
        self.assertIn("jubarte-mcp", crates)
        self.assertEqual(len(crates), 10)

    def test_the_npm_packages_are_the_two_package_json_names(self) -> None:
        r = self.run_fn("npm_packages")
        self.assertEqual(r.stdout.split(), ["jubarte-wasm", "jubarte-redlines"])


class Changelog(Base):
    LOG = (
        "# Changelog\n\n## [Unreleased]\n\n### Added\n\n- a thing (#1)\n\n"
        "## [0.20.0] - 2026-11-23\n\n- old\n\n"
        "[0.20.0]: https://github.com/jandira-tech/jubarte/releases/tag/v0.20.0\n"
    )

    def promote(self, text: str) -> tuple[subprocess.CompletedProcess[str], str]:
        """Runs promote_changelog 0.21.0 on a CHANGELOG.md holding `text`;
        returns the run and the file it left."""
        d = self.tmp / "repo"
        d.mkdir()
        (d / "CHANGELOG.md").write_text(text)
        r = self.run_fn(f'cd "{d}"; promote_changelog 0.21.0')
        return r, (d / "CHANGELOG.md").read_text()

    def test_unreleased_becomes_the_dated_section_with_its_footer(self) -> None:
        r, out = self.promote(self.LOG)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(
            out, r"## \[Unreleased\]\n\n## \[0\.21\.0\] - \d{4}-\d{2}-\d{2}\n\n### Added\n\n- a thing \(#1\)"
        )
        self.assertIn(
            "[0.21.0]: https://github.com/jandira-tech/jubarte/releases/tag/v0.21.0\n"
            "[0.20.0]: https://github.com/jandira-tech/jubarte/releases/tag/v0.20.0\n",
            out,
        )
        self.assertEqual(out.count("## [Unreleased]"), 1)

    def test_an_empty_unreleased_section_is_refused(self) -> None:
        r, out = self.promote(self.LOG.replace("### Added\n\n- a thing (#1)\n\n", ""))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("nothing to release", r.stderr)
        self.assertNotIn("0.21.0", out)

    def test_a_section_already_there_is_left_alone(self) -> None:
        text = self.LOG.replace("## [Unreleased]\n", "## [Unreleased]\n\n## [0.21.0] - 2026-12-01\n")
        r, out = self.promote(text)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(out, text)


class Tools(Base):
    def test_the_tool_list_is_release_sh_s_preflight_list(self) -> None:
        r = self.run_fn("release_tools")
        tools = r.stdout.split()
        for t in ("cargo", "cargo-deny", "cargo-semver-checks", "gitleaks", "wasm-pack", "uvx"):
            self.assertIn(t, tools)

    def test_a_tool_list_it_cannot_read_fails(self) -> None:
        # Review of #328: a release.sh whose loop is written another way
        # gave an empty list, and `ok tools` for the five base tools.
        d = self.tmp / "repo"
        (d / "scripts").mkdir(parents=True)
        (d / "scripts" / "release.sh").write_text("for t in cargo \\\n  gitleaks; do\n  :\ndone\n")
        write_exe(self.bin / "gh", 'case "$*" in "auth status"*) ;; *) echo ADMIN ;; esac\n')
        r = self.run_fn(f'cd "{d}"; check_tools; echo "fails=$FAILS"')
        self.assertIn("FAIL  tools", r.stdout)
        self.assertIn("release.sh", r.stdout)
        self.assertNotIn("ok    tools", r.stdout)


class Registries(Base):
    def curl(self, missing: str = "") -> None:
        """Stubs curl, the registries' HTTP: 404 for the package `missing`,
        200 for every other. It prints only the status, as
        `curl -sS -o /dev/null -w %{http_code} -A UA --max-time 20 URL` does."""
        write_exe(
            self.bin / "curl",
            f"""url="${{@: -1}}"
case "$url" in */{missing}|*/{missing}/json) printf 404 ;; *) printf 200 ;; esac
""",
        )

    def test_a_crate_crates_io_has_never_seen_needs_a_token(self) -> None:
        self.curl("jubarte-mcp")
        home = self.tmp / "cargo"
        home.mkdir()
        r = self.run_fn(
            'check_crates; echo "new=[$NEW_CRATES] fails=$FAILS"', CARGO_HOME=str(home), CARGO_REGISTRY_TOKEN=""
        )
        self.assertIn("FAIL  crates.io", r.stdout)
        self.assertIn("new=[ jubarte-mcp] fails=1", r.stdout)

    def test_with_a_token_a_new_crate_is_a_warning_and_publishes_from_here(self) -> None:
        self.curl("jubarte-mcp")
        r = self.run_fn('check_crates; echo "new=[$NEW_CRATES] fails=$FAILS warns=$WARNS"', CARGO_REGISTRY_TOKEN="t")
        self.assertIn("--local-publish-crates", r.stdout)
        self.assertIn("new=[ jubarte-mcp] fails=0 warns=1", r.stdout)

    def test_a_legacy_credentials_file_counts_as_release_sh_counts_it(self) -> None:
        # Review of #328: release.sh --local-publish-crates takes
        # credentials (no .toml) too; readiness refused it.
        self.curl("jubarte-mcp")
        home = self.tmp / "cargo"
        home.mkdir()
        (home / "credentials").write_text('[registry]\ntoken = "t"\n')
        r = self.run_fn(
            'check_crates; echo "fails=$FAILS warns=$WARNS"', CARGO_HOME=str(home), CARGO_REGISTRY_TOKEN=""
        )
        self.assertIn("fails=0 warns=1", r.stdout)

    def test_release_sh_reads_the_credentials_where_readiness_does(self) -> None:
        text = (HERE / "release.sh").read_text()
        for f in ("credentials.toml", "credentials"):
            self.assertIn(f'[ -s "${{CARGO_HOME:-$HOME/.cargo}}/{f}" ]', text)
        self.assertNotIn('"$HOME/.cargo/credentials', text)

    def test_every_crate_present_is_ok(self) -> None:
        self.curl("none")
        r = self.run_fn('check_crates; echo "new=[$NEW_CRATES] fails=$FAILS"')
        self.assertIn("ok    crates.io", r.stdout)
        self.assertIn("new=[] fails=0", r.stdout)

    def test_a_registry_that_does_not_answer_fails_rather_than_reading_as_new(self) -> None:
        write_exe(self.bin / "curl", "printf 000\n")
        r = self.run_fn('check_crates; echo "new=[$NEW_CRATES] fails=$FAILS"')
        self.assertIn("HTTP 000", r.stdout)
        self.assertIn("new=[] fails=1", r.stdout)

    def test_a_project_pypi_has_never_seen_is_a_warning(self) -> None:
        # Review of #328: a pending trusted publisher cannot be read without
        # an account, and its project 404s until the first upload.
        self.curl("jubarte-docx")
        r = self.run_fn('check_pypi; echo "fails=$FAILS warns=$WARNS"')
        self.assertIn("jubarte-docx", r.stdout)
        self.assertIn("pending trusted publisher", r.stdout)
        self.assertIn("fails=0 warns=1", r.stdout)

    def test_a_pypi_that_does_not_answer_fails(self) -> None:
        write_exe(self.bin / "curl", "printf 000\n")
        r = self.run_fn('check_pypi; echo "fails=$FAILS"')
        self.assertIn("(000)", r.stdout)
        self.assertIn("fails=1", r.stdout)


class GithubSettings(Base):
    SET = "MCP_REGISTRY_NAMESPACE\\tx\\nMCP_PUBLISHER_VERSION\\tv1.2.3\\nMCP_PUBLISHER_SHA256\\tabc\\n"

    def setUp(self) -> None:
        super().setUp()
        # Key presence is the test's, not the repository's keys/ folder.
        self.keys = self.tmp / "keys"
        self.keys.mkdir()

    def run_fn(self, body: str, **env: str) -> subprocess.CompletedProcess[str]:
        return super().run_fn(f'SIGNING_KEYS="{self.keys}"; {body}', **env)

    def test_a_public_key_without_a_signing_environment_fails(self) -> None:
        (self.keys / "release-signing.pub").write_bytes(bytes(32))
        self.gh(self.SET)
        r = self.run_fn('check_github_settings; echo "fails=$FAILS"')
        self.assertIn("FAIL  signing", r.stdout)
        self.assertIn("fails=1", r.stdout)

    def gh(self, variables: str, rulesets: str = "refs/tags/v*", tag_policy: str = "v*") -> None:
        """Stubs gh for the upstream's settings: the `release` environment,
        one active tag ruleset (id 11) whose includes are `rulesets` (none
        when empty), each environment's tag policy
        `tag_policy`, and the repository variables `variables` (name TAB
        value lines). Each call is recorded in $CALLS."""
        write_exe(
            self.bin / "gh",
            f"""echo "gh $*" >> "$CALLS"
case "$*" in
  "api repos/jandira-tech/jubarte/environments/release/deployment-branch-policies"*) echo '{tag_policy}' ;;
  "api repos/jandira-tech/jubarte/environments/signing/deployment-branch-policies"*) echo '{tag_policy}' ;;
  "api repos/jandira-tech/jubarte/environments"*) echo release ;;
  "api repos/jandira-tech/jubarte/rulesets/11"*) echo '{rulesets}' ;;
  "api repos/jandira-tech/jubarte/rulesets"*) [ -z '{rulesets}' ] || echo 11 ;;
  "variable list"*) printf '{variables}' ;;
  *) echo "unexpected gh $*" >&2; exit 9 ;;
esac
""",
        )

    def test_unset_mcp_variables_fail_and_name_the_setup(self) -> None:
        self.gh("LINUX_RUNNER\\tubuntu-latest\\n")
        r = self.run_fn('check_github_settings; echo "fails=$FAILS"')
        self.assertIn("MCP_REGISTRY_NAMESPACE MCP_PUBLISHER_VERSION MCP_PUBLISHER_SHA256", r.stdout)
        self.assertIn("--setup-mcp", r.stdout)
        self.assertIn("fails=1", r.stdout)

    def test_set_mcp_variables_pass(self) -> None:
        self.gh(self.SET)
        r = self.run_fn('check_github_settings; echo "fails=$FAILS"')
        self.assertIn("ok    mcp", r.stdout)
        self.assertIn("fails=0", r.stdout)

    def test_unprotected_release_tags_fail_and_name_the_setup(self) -> None:
        # #332: without the ruleset anyone who can push may push a v* tag.
        self.gh(self.SET, rulesets="")
        r = self.run_fn('check_github_settings; echo "fails=$FAILS"')
        self.assertIn("FAIL  tags", r.stdout)
        self.assertIn("--setup-github", r.stdout)
        self.assertIn("fails=1", r.stdout)

    def test_an_environment_any_ref_may_deploy_to_fails(self) -> None:
        # #332: the release environment takes only the v* tags.
        self.gh(self.SET, tag_policy="")
        r = self.run_fn('check_github_settings; echo "fails=$FAILS"')
        self.assertIn("FAIL  github", r.stdout)
        self.assertIn("--setup-github", r.stdout)
        self.assertIn("fails=1", r.stdout)

    def test_a_tag_ruleset_by_another_name_counts(self) -> None:
        # The upstream's own ruleset is "Release tags": what counts is an
        # active tag ruleset over refs/tags/v*, not its name.
        self.gh(self.SET, rulesets="refs/tags/v*")
        r = self.run_fn('check_github_settings; echo "fails=$FAILS"')
        self.assertIn("ok    tags", r.stdout)
        self.assertIn("fails=0", r.stdout)

    def test_a_tag_ruleset_over_other_tags_does_not_count(self) -> None:
        self.gh(self.SET, rulesets="refs/tags/nightly-*")
        r = self.run_fn('check_github_settings; echo "fails=$FAILS"')
        self.assertIn("FAIL  tags", r.stdout)

    def test_setup_github_keeps_an_existing_v_tag_ruleset(self) -> None:
        # 2026-12-01: a second ruleset under a name the upstream already
        # uses ("Release tags") is refused with HTTP 422.
        write_exe(
            self.bin / "gh",
            """echo "gh $*" >> "$CALLS"
case "$*" in
  "api repos/jandira-tech/jubarte/rulesets/11"*) echo 'refs/tags/v*' ;;
  "api repos/jandira-tech/jubarte/rulesets"*"--jq"*) echo 11 ;;
  "api -X POST repos/jandira-tech/jubarte/rulesets"*) echo "Validation Failed (HTTP 422)" >&2; exit 1 ;;
  *"--jq"*) echo '[]' ;;
  *) cat >> "$CALLS" 2>/dev/null || true ;;
esac
""",
        )
        r = self.run_fn("setup_github")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("POST repos/jandira-tech/jubarte/rulesets", "\n".join(self.calls()))

    def test_setup_github_creates_a_missing_signing_environment(self) -> None:
        # 2026-12-01: gh prints the 404 body on stdout, which went into the
        # PUT as the reviewer list (HTTP 400).
        write_exe(
            self.bin / "gh",
            """echo "gh $*" >> "$CALLS"
case "$*" in
  "api repos/jandira-tech/jubarte/rulesets"*"--jq"*) echo "" ;;
  "api repos/jandira-tech/jubarte/environments/signing --jq"*) echo '{"message":"Not Found","status":"404"}'; exit 1 ;;
  *"--jq"*) echo '[]' ;;
  *) cat >> "$CALLS" 2>/dev/null || true ;;
esac
""",
        )
        r = self.run_fn("setup_github")
        self.assertEqual(r.returncode, 0, r.stderr)
        log = "\n".join(self.calls())
        self.assertNotIn("Not Found", log)
        self.assertIn('{"reviewers":[],"deployment_branch_policy"', log)

    def test_setup_github_protects_the_tags_and_both_environments(self) -> None:
        write_exe(
            self.bin / "gh",
            """echo "gh $*" >> "$CALLS"
case "$*" in
  "api repos/jandira-tech/jubarte/rulesets"*"--jq"*) echo "" ;;
  "api repos/jandira-tech/jubarte/environments/signing --jq"*) echo '[{"type":"User","id":7}]' ;;
  "api repos/jandira-tech/jubarte/environments/release --jq"*) echo '[]' ;;
  *) cat >> "$CALLS" 2>/dev/null || true ;;
esac
""",
        )
        r = self.run_fn("setup_github")
        self.assertEqual(r.returncode, 0, r.stderr)
        log = "\n".join(self.calls())
        self.assertIn("gh api -X POST repos/jandira-tech/jubarte/rulesets --input -", log)
        self.assertIn('"include":["refs/tags/v*"]', log)
        for env in ("release", "signing"):
            self.assertIn(f"gh api -X PUT repos/jandira-tech/jubarte/environments/{env} --input -", log)
            self.assertIn(
                f"gh api -X POST repos/jandira-tech/jubarte/environments/{env}/deployment-branch-policies", log
            )
        # The signing environment keeps the reviewer it had.
        self.assertIn('"reviewers":[{"type":"User","id":7}]', log)


class AdoptionRows(Base):
    """release.sh refuses a release while docs/adoption labels a row `main`;
    the release flips them to released, as it promotes the changelog."""

    def test_main_rows_become_released_in_every_spelling(self) -> None:
        docs = self.tmp / "docs" / "adoption"
        docs.mkdir(parents=True)
        (docs / "a.md").write_text(
            "| Feature | Status |\n|---|---|\n| MCP | main |\n| Card | `main` |\n"
            "| Skill | **main** |\n| CLI | released |\n| main branch | released |\n"
        )
        r = self.run_fn(f'cd "{self.tmp}"; release_adoption_rows; echo "rc=$?"')
        self.assertIn("rc=0", r.stdout, r.stderr)
        self.assertEqual(
            (docs / "a.md").read_text(),
            "| Feature | Status |\n|---|---|\n| MCP | released |\n| Card | `released` |\n"
            "| Skill | **released** |\n| CLI | released |\n| main branch | released |\n",
        )

    def test_no_adoption_folder_changes_nothing(self) -> None:
        r = self.run_fn(f'cd "{self.tmp}"; release_adoption_rows; echo "rc=$?"')
        self.assertIn("rc=0", r.stdout, r.stderr)


class Signing(Base):
    """#334: self-update trusts a release key the maintainer holds offline."""

    UPDATE = HERE.parent / "crates" / "jubarte-cli" / "src" / "update.rs"

    def setUp(self) -> None:
        super().setUp()
        self.keys = self.tmp / "keys"
        self.update = self.tmp / "update.rs"
        # The updater as it was before --setup-signing: no key trusted.
        rust = re.sub(r"const RELEASE_KEYS: &\[ReleaseKey\] = &\[.*?\];", "const RELEASE_KEYS: &[ReleaseKey] = &[];",
                      self.UPDATE.read_text(), count=1, flags=re.S)
        rust = re.sub(r"const FIRST_SIGNED_RELEASE: Option<&str> = [^;]*;",
                      "const FIRST_SIGNED_RELEASE: Option<&str> = None;", rust, count=1)
        self.update.write_text(rust)
        self.env = f'SIGNING_KEYS="{self.keys}"; UPDATE_RS="{self.update}"'

    def test_no_trusted_key_fails_and_names_the_setup(self) -> None:
        r = self.run_fn(f'{self.env}; check_signing; echo "fails=$FAILS"')
        self.assertIn("FAIL  signing", r.stdout)
        self.assertIn("--setup-signing", r.stdout)
        self.assertIn("fails=1", r.stdout)

    def test_a_committed_key_the_updater_does_not_trust_fails(self) -> None:
        self.keys.mkdir()
        (self.keys / "release-signing.pub").write_bytes(bytes(range(32)))
        r = self.run_fn(f'{self.env}; check_signing; echo "fails=$FAILS"')
        self.assertIn("RELEASE_KEYS", r.stdout)
        self.assertIn("fails=1", r.stdout)

    def test_setup_signing_keeps_the_private_key_out_of_the_repository(self) -> None:
        r = self.run_fn(f'{self.env}; JUBARTE_SIGNING_KEY="{HERE.parent}/x.key" setup_signing 0.21.0')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("outside the repository", r.stderr)

    def test_setup_signing_generates_stores_and_trusts_the_key(self) -> None:
        key = self.tmp / "secure" / "release.key"
        write_exe(
            self.bin / "zipsign",
            """echo "zipsign $*" >> "$CALLS"
[ "$1" = gen-key ] || exit 9
printf 'PRIVATE' > "$2"
printf '\\001\\002\\003\\004\\005\\006\\007\\010\\011\\012\\013\\014\\015\\016\\017\\020\\021\\022\\023\\024\\025\\026\\027\\030\\031\\032\\033\\034\\035\\036\\037\\040' > "$3"
""",
        )
        write_exe(
            self.bin / "gh",
            """echo "gh $*" >> "$CALLS"
case "$*" in
  "secret set"*) echo "stdin=$(cat)" >> "$CALLS" ;;
  "api user"*) echo 42 ;;
  *"--jq"*) echo '[]' ;;
  *) cat >> "$CALLS" ;;
esac
""",
        )
        write_exe(self.bin / "git", 'echo "git $*" >> "$CALLS"\n')
        r = self.run_fn(f'{self.env}; JUBARTE_SIGNING_KEY="{key}" setup_signing 0.21.0')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(key.read_text(), "PRIVATE")
        self.assertEqual(oct(key.stat().st_mode & 0o777), "0o600")
        self.assertEqual(len((self.keys / "release-signing.pub").read_bytes()), 32)
        log = "\n".join(self.calls())
        self.assertIn("gh secret set ZIPSIGN_PRIVATE_KEY --env signing --repo jandira-tech/jubarte", log)
        self.assertIn("stdin=UFJJVkFURQ==", log)
        # The signing environment gets the maintainer as its reviewer.
        self.assertIn('"reviewers":[{"type":"User","id":42}]', log)
        rust = self.update.read_text()
        self.assertIn("const FIRST_SIGNED_RELEASE: Option<&str> = Some(\"0.21.0\");", rust)
        self.assertIn("0x01, 0x02, 0x03", rust)
        self.assertNotIn("const RELEASE_KEYS: &[ReleaseKey] = &[];", rust)
        self.assertIn(" commit -q -m feat(self-update): trust the release signing key from 0.21.0", log)
        # The updater's test reads the committed key: the two agree.
        r2 = self.run_fn(f'{self.env}; check_signing; echo "fails=$FAILS"')
        self.assertIn("fails=0", r2.stdout, r2.stdout)


class ReleaseCall(Base):
    def setUp(self) -> None:
        super().setUp()
        self.tree = self.tmp / "tree"
        (self.tree / "scripts").mkdir(parents=True)
        write_exe(
            self.tree / "scripts" / "release.sh",
            'for a in "$@"; do printf "%s\\n" "$a" >> "$CALLS"; done\necho "APP=$JUBARTE_APP_DIR" >> "$CALLS"\n'
            'python3 -c "import sys, tomllib; print(sys.version_info[:2] >= (3, 12))" >> "$CALLS.py"\n',
        )
        self.notes = self.tmp / "notes.md"
        self.notes.write_text(
            "".join(f"## {k}\n{k} text\n" for k in ("changelog", "crates", "npm", "pypi", "github", "docs"))
        )

    def test_the_six_summaries_reach_release_sh_with_their_flags(self) -> None:
        r = self.run_fn(f'NEW_CRATES=""; run_release 9.9.9 "{self.tree}" "{self.notes}" --skip-gates')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(
            self.calls(),
            [
                "9.9.9",
                "--changelog-summary",
                "changelog text",
                "--crates-summary",
                "crates text",
                "--npm-summary",
                "npm text",
                "--pypi-summary",
                "pypi text",
                "--github-summary",
                "github text",
                "--how-readme-and-other-docs-were-updated",
                "docs text",
                "--skip-gates",
                f"APP={self.tree}/jubarte-app",
            ],
        )
        # release.sh's Python scripts need tomllib: python3 is 3.12 there.
        self.assertEqual(Path(f"{self.log}.py").read_text(), "True\n")

    def test_a_new_crate_adds_local_publish_crates(self) -> None:
        r = self.run_fn(f'NEW_CRATES=" jubarte-mcp"; run_release 9.9.9 "{self.tree}" "{self.notes}"')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--local-publish-crates", self.calls())


class Main(Base):
    def test_a_version_that_is_not_semver_is_refused(self) -> None:
        r = subprocess.run(["bash", str(PUBLISH), "1.2"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("X.Y.Z", r.stderr)

    def test_help_prints_the_usage(self) -> None:
        r = subprocess.run(["bash", str(PUBLISH), "--help"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertIn("--check", r.stdout)
        self.assertIn("--init-notes", r.stdout)
        self.assertIn("--rehearse", r.stdout)


class Rehearsal(Base):
    def setUp(self) -> None:
        super().setUp()
        self.src = src = self.tmp / "src"
        subprocess.run(["git", "init", "-q", "-b", "work", str(src)], check=True)
        (src / "scripts").mkdir()
        (src / "scripts" / "fetch_fixtures.py").write_text("")
        (src / ".gitignore").write_text("/jubarte-app/\n")
        (src / "CHANGELOG.md").write_text(
            "## [Unreleased]\n\n- a change (#1)\n\n## [0.20.0] - 2026-11-23\n\n"
            "[0.20.0]: https://github.com/jandira-tech/jubarte/releases/tag/v0.20.0\n"
        )
        # Like release.sh: a clean tree first, then a dry run that leaves the
        # version bump uncommitted.
        write_exe(
            src / "scripts" / "release.sh",
            '[ -z "$(git status --porcelain)" ] || { echo "release.sh: dirty tree" >&2; exit 1; }\n'
            'printf "%s\\n" "$@" > "$CALLS"; git rev-parse --abbrev-ref HEAD >> "$CALLS"\n'
            'echo bumped >> CHANGELOG.md\n',
        )
        git("add", "-A", cwd=src)
        git("commit", "-q", "-m", "x", cwd=src)
        self.notes = self.tmp / "notes.md"
        self.notes.write_text("".join(f"## {k}\n{k}\n" for k in ("changelog", "crates", "npm", "pypi", "github", "docs")))
        app_src = self.tmp / "app"
        subprocess.run(["git", "init", "-q", "-b", "main", str(app_src)], check=True)
        (app_src / "jubarte-site").mkdir()
        (app_src / "jubarte-site" / "package.json").write_text("{}")
        git("add", "-A", cwd=app_src)
        git("commit", "-q", "-m", "a", cwd=app_src)
        self.app = self.tmp / "app.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(app_src), str(self.app)], check=True)
        write_exe(self.bin / "pnpm", 'echo "pnpm $* in $PWD" >> "$CALLS.side"\n')
        write_exe(self.bin / "bench", 'echo "bench $*" >> "$CALLS.side"\n')

    def rehearse(self, **env: str) -> subprocess.CompletedProcess[str]:
        """Runs `rehearse 9.9.9` from the source checkout, readiness failing,
        with its work folder, notes and app repository in the test's tmp."""
        return self.run_fn(
            f'cd "{self.src}"; ROOT="{self.src}"; readiness() {{ return 1; }}; NEW_CRATES=""; rehearse 9.9.9',
            JUBARTE_NOTES=str(self.notes),
            JUBARTE_RELEASE_WORK=str(self.tmp / "work"),
            JUBARTE_APP_URL=str(self.app),
            **env,
        )

    def test_a_rehearsal_clones_this_head_and_runs_release_sh_dry(self) -> None:
        r = self.rehearse()
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls()
        self.assertIn("--dry-run", calls)
        self.assertEqual(calls[-1], "main")
        tree_log = (self.tmp / "work" / "jubarte" / "CHANGELOG.md").read_text()
        self.assertIn("## [9.9.9] - ", tree_log)
        self.assertNotIn("9.9.9", (self.src / "CHANGELOG.md").read_text())
        side = Path(f"{self.log}.side").read_text()
        self.assertIn("pnpm install -s --frozen-lockfile in ", side)
        self.assertIn("jubarte-app/jubarte-site", side)
        self.assertIn(f"bench fetch --repo {self.tmp}/work/jubarte/jubarte-app", side)
        self.assertIn("a rehearsal goes on", r.stdout)
        self.assertIn("xcrun altool --upload-app", r.stdout)

    def test_a_second_rehearsal_starts_from_a_clean_tree(self) -> None:
        # Review of #328: the first dry run's uncommitted bump stopped the
        # second at release.sh's clean-tree check.
        self.assertEqual(self.rehearse().returncode, 0)
        r = self.rehearse()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--dry-run", self.calls())

    def test_a_rehearsal_needs_no_git_identity(self) -> None:
        # Review of #328: CI's runner has no user.name; the engine stand-in
        # commit failed there.
        empty = self.tmp / "gitconfig"
        empty.write_text("")
        r = self.rehearse(
            GIT_CONFIG_GLOBAL=str(empty), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0="user.useConfigOnly", GIT_CONFIG_VALUE_0="true",
        )
        self.assertEqual(r.returncode, 0, r.stderr)


class UpstreamSync(Base):
    def git(self, *args: str, cwd: Path) -> str:
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    def setUp(self) -> None:
        super().setUp()
        self.up = self.tmp / "up.git"
        self.git("init", "-q", "--bare", "-b", "main", str(self.up), cwd=self.tmp)
        self.work = self.tmp / "work"
        self.git("init", "-q", "-b", "main", str(self.work), cwd=self.tmp)
        for n in ("1", "2"):
            self.git(
                "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", n, cwd=self.work
            )
            if n == "1":
                self.git("push", "-q", str(self.up), "HEAD:main", cwd=self.work)

    def sync(self) -> subprocess.CompletedProcess[str]:
        """Runs sync_upstream in the work checkout against the bare upstream."""
        return self.run_fn(f'cd "{self.work}"; sync_upstream', JUBARTE_UPSTREAM_URL=str(self.up))

    def test_an_upstream_behind_main_is_fast_forwarded(self) -> None:
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("fast-forwarded", r.stdout)
        self.assertEqual(self.git("rev-parse", "main", cwd=self.up), self.git("rev-parse", "HEAD", cwd=self.work))

    def hook(self, body: str) -> None:
        """A pre-receive hook on the upstream that runs `body` (bash)."""
        write_exe(self.up / "hooks" / "pre-receive", body)

    def test_a_push_refused_for_another_reason_is_shown_not_routed_to_a_pull_request(self) -> None:
        # gitar on #328: an auth or network failure took the ruleset path.
        self.hook('echo "fatal: boom, not a rule" >&2; exit 1\n')
        write_exe(self.bin / "gh", 'echo "gh $*" >> "$CALLS"\n')
        r = self.sync()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("boom, not a rule", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_a_ruleset_refusal_goes_up_as_a_pull_request(self) -> None:
        self.hook(
            'while read -r _ _ ref; do\n'
            '  [ "$ref" != refs/heads/main ] || { echo "error: GH013: Repository rule violations found for refs/heads/main." >&2; exit 1; }\n'
            'done\n'
        )
        write_exe(self.bin / "gh", 'echo "gh $*" >> "$CALLS"\ncase "$*" in "pr view"*) exit 1 ;; esac\n')
        r = self.run_fn(f'cd "{self.work}"; sync_upstream', JUBARTE_UPSTREAM_URL=str(self.up), PUBLISH_RETRY_SECONDS="0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(any(c.startswith("gh pr create") for c in self.calls()), self.calls())
        self.assertTrue(any(c.startswith("gh pr merge") for c in self.calls()), self.calls())

    def fork(self) -> Path:
        """A bare origin for the work checkout (the development fork)."""
        fork = self.tmp / "fork.git"
        self.git("init", "-q", "--bare", "-b", "main", str(fork), cwd=self.tmp)
        self.git("remote", "add", "origin", str(fork), cwd=self.work)
        self.git("push", "-q", "origin", "HEAD:main", cwd=self.work)
        return fork

    def release_commit_upstream(self, tag: str = "") -> str:
        """Upstream main moves one commit past this main, as release.sh's
        version bump does, tagged `tag` when given."""
        self.git("push", "-q", str(self.up), "HEAD:main", cwd=self.work)
        other = self.tmp / "rel"
        self.git("clone", "-q", str(self.up), str(other), cwd=self.tmp)
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "bump", cwd=other)
        if tag:
            self.git("-c", "user.name=t", "-c", "user.email=t@t", "tag", "-a", tag, "-m", tag, cwd=other)
            self.git("push", "-q", "origin", tag, cwd=other)
        self.git("push", "-q", "origin", "HEAD:main", cwd=other)
        return self.git("rev-parse", "HEAD", cwd=other)

    def test_a_resumed_release_follows_upstream_first(self) -> None:
        # Review of #328: the release pushed its commits upstream, then the
        # App Store step failed; the rerun stopped at readiness.
        fork = self.fork()
        bump = self.release_commit_upstream("v9.9.9")
        r = self.run_fn(f'cd "{self.work}"; resume_upstream 9.9.9', JUBARTE_UPSTREAM_URL=str(self.up))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.work), bump)
        self.assertEqual(self.git("rev-parse", "main", cwd=fork), bump)

    def test_without_the_version_tag_upstream_is_left_to_readiness(self) -> None:
        self.fork()
        self.release_commit_upstream()
        head = self.git("rev-parse", "HEAD", cwd=self.work)
        r = self.run_fn(f'cd "{self.work}"; resume_upstream 9.9.9', JUBARTE_UPSTREAM_URL=str(self.up))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.work), head)

    def test_a_fast_forward_that_fails_is_reported(self) -> None:
        # Review of #328: `merge && push` let a failed merge through to
        # the "follow" line.
        self.fork()
        other = self.tmp / "o2"
        self.git("clone", "-q", str(self.up), str(other), cwd=self.tmp)
        self.git("pull", "-q", str(self.work), "main", cwd=other)
        (other / "f.txt").write_text("upstream")
        self.git("add", "f.txt", cwd=other)
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "f", cwd=other)
        self.git("push", "-q", "origin", "HEAD:main", cwd=other)
        (self.work / "f.txt").write_text("untracked here")
        r = self.run_fn(f'cd "{self.work}"; follow_upstream', JUBARTE_UPSTREAM_URL=str(self.up))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("cannot fast-forward", r.stderr)
        self.assertNotIn("follow", r.stdout)

    def test_an_upstream_with_commits_main_lacks_is_refused(self) -> None:
        other = self.tmp / "other"
        self.git("clone", "-q", str(self.up), str(other), cwd=self.tmp)
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x", cwd=other)
        self.git("push", "-q", "origin", "HEAD:main", cwd=other)
        r = self.sync()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not an ancestor", r.stderr)


class Source(Base):
    def setUp(self) -> None:
        super().setUp()
        self.origin = self.tmp / "origin.git"
        git("init", "-q", "--bare", "-b", "main", str(self.origin), cwd=self.tmp)
        self.work = self.tmp / "work"
        git("init", "-q", "-b", "main", str(self.work), cwd=self.tmp)
        git("commit", "-q", "--allow-empty", "-m", "1", cwd=self.work)
        git("remote", "add", "origin", str(self.origin), cwd=self.work)
        git("push", "-q", "origin", "HEAD:main", cwd=self.work)

    def test_the_check_reads_origin_without_writing_to_the_checkout(self) -> None:
        # Review of #328: `git fetch` wrote FETCH_HEAD and origin/main.
        r = self.run_fn(f'cd "{self.work}"; check_source', JUBARTE_UPSTREAM_URL=str(self.origin))
        self.assertIn("ok    source      main matches origin/main", r.stdout)
        self.assertFalse((self.work / ".git" / "FETCH_HEAD").exists())
        git("commit", "-q", "--allow-empty", "-m", "2", cwd=self.work)
        r = self.run_fn(f'cd "{self.work}"; check_source', JUBARTE_UPSTREAM_URL=str(self.origin))
        self.assertIn("FAIL  source      main differs from origin/main", r.stdout)


class ReleaseTree(Base):
    def setUp(self) -> None:
        super().setUp()
        self.up = self.tmp / "up.git"
        git("init", "-q", "--bare", "-b", "main", str(self.up), cwd=self.tmp)
        self.src = self.tmp / "src"
        git("init", "-q", "-b", "main", str(self.src), cwd=self.tmp)
        git("commit", "-q", "--allow-empty", "-m", "1", cwd=self.src)
        git("push", "-q", str(self.up), "HEAD:main", cwd=self.src)
        self.work = self.tmp / "work"

    def tree_with_origin(self, origin: str) -> None:
        git("clone", "-q", str(self.up), str(self.work / "jubarte"), cwd=self.tmp)
        git("remote", "set-url", "origin", origin, cwd=self.work / "jubarte")

    def test_a_live_release_refuses_a_rehearsal_s_tree(self) -> None:
        # Review of #328: the rehearsal's local origin took the live push.
        self.tree_with_origin(f"{self.work}/origin.git")
        r = self.run_fn(f'release_tree "{self.work}"', JUBARTE_UPSTREAM_URL=str(self.up))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("origin", r.stderr)
        self.assertIn(f"{self.work}/jubarte", r.stderr)

    def test_a_rehearsal_refuses_a_live_release_s_tree(self) -> None:
        self.tree_with_origin(str(self.up))
        r = self.run_fn(f'cd "{self.src}"; release_tree "{self.work}" "{self.src}"', JUBARTE_UPSTREAM_URL=str(self.up))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("origin", r.stderr)
        self.assertEqual(git("remote", "get-url", "origin", cwd=self.work / "jubarte"), str(self.up))

    def test_a_rerun_drops_the_bump_a_stopped_run_left(self) -> None:
        # 2026-11-30: release.sh step 1 bumps the tree, step 3 stopped, and
        # the rerun's preflight refused the dirty tree.
        tree = self.work / "jubarte"
        git("clone", "-q", str(self.up), str(tree), cwd=self.tmp)
        (tree / "x").write_text("bumped")
        (tree / "new").write_text("untracked")
        r = self.run_fn(f'drop_stale_bump "{tree}"')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(git("status", "--porcelain", cwd=tree), "")
        self.assertIn("left uncommitted", r.stdout)

    def test_a_rerun_keeps_a_release_commit_not_pushed_yet(self) -> None:
        # release.sh resumes from its own commit: never reset it away.
        tree = self.work / "jubarte"
        git("clone", "-q", str(self.up), str(tree), cwd=self.tmp)
        (tree / "x").write_text("bumped")
        git("add", "x", cwd=tree)
        git("commit", "-q", "-m", "release", cwd=tree)
        (tree / "x").write_text("more")
        head = git("rev-parse", "HEAD", cwd=tree)
        r = self.run_fn(f'drop_stale_bump "{tree}"')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(git("rev-parse", "HEAD", cwd=tree), head)
        self.assertNotEqual(git("status", "--porcelain", cwd=tree), "")

    def test_the_release_tree_must_hold_the_checked_tree(self) -> None:
        # Review of #328: a push to upstream main between the sync and the
        # clone released a commit readiness never checked.
        tree = self.work / "jubarte"
        git("clone", "-q", str(self.up), str(tree), cwd=self.tmp)
        head = git("rev-parse", "HEAD", cwd=self.src)
        r = self.run_fn(f'check_release_tree "{tree}" {head}')
        self.assertEqual(r.returncode, 0, r.stderr)
        git("commit", "-q", "--allow-empty", "-m", "merge, same tree", cwd=tree)
        self.assertEqual(self.run_fn(f'check_release_tree "{tree}" {head}').returncode, 0)
        (tree / "x").write_text("x")
        git("add", "x", cwd=tree)
        git("commit", "-q", "-m", "someone else's", cwd=tree)
        r = self.run_fn(f'check_release_tree "{tree}" {head}')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("readiness checked", r.stderr)


class AscConfig(Base):
    """Review of #328: the upload reads key_id and issuer_id too."""

    def check(self, record: str) -> str:
        key = self.tmp / "k.p8"
        key.write_text("KEY")
        cfg = self.tmp / "asc.json"
        cfg.write_text(record.replace("KEY_PATH", str(key)))
        r = self.run_fn('check_asc_config; echo "fails=$FAILS"', ASC_CONFIG=str(cfg))
        return r.stdout

    def test_a_complete_record_passes(self) -> None:
        out = self.check('{"key_path": "KEY_PATH", "key_id": "KID", "issuer_id": "ISS"}')
        self.assertIn("ok    app-store", out)
        self.assertIn("fails=0", out)

    def test_a_record_without_issuer_id_fails(self) -> None:
        out = self.check('{"key_path": "KEY_PATH", "key_id": "KID"}')
        self.assertIn("issuer_id", out)
        self.assertIn("fails=1", out)

    def test_a_record_with_an_empty_key_id_fails(self) -> None:
        out = self.check('{"key_path": "KEY_PATH", "key_id": "", "issuer_id": "ISS"}')
        self.assertIn("key_id", out)
        self.assertIn("fails=1", out)


class SetupMcp(Base):
    def test_the_version_is_unset_first_and_written_last(self) -> None:
        # Review of #328: a version written beside an old digest passed
        # readiness. Unset first, written last, it is never half done.
        write_exe(
            self.bin / "gh",
            """echo "gh $*" >> "$CALLS"
case "$*" in
  "release view"*) echo v1.2.3 ;;
  "release download"*) while [ "$1" != -D ]; do shift; done; : > "$2/mcp-publisher_linux_amd64.tar.gz" ;;
esac
""",
        )
        r = self.run_fn("setup_mcp")
        self.assertEqual(r.returncode, 0, r.stderr)
        writes = [c for c in self.calls() if c.startswith("gh variable")]
        self.assertTrue(writes[0].startswith("gh variable delete MCP_PUBLISHER_VERSION"), writes)
        self.assertTrue(writes[-1].startswith("gh variable set MCP_PUBLISHER_VERSION"), writes)
        self.assertEqual(sum("MCP_PUBLISHER_SHA256" in c for c in writes), 1)


class WorkFolder(Base):
    def test_a_relative_work_folder_is_taken_from_the_checkout(self) -> None:
        # Review of #328: a relative folder broke the rehearsal's origin
        # URL and the app folder release.sh is handed.
        r = self.run_fn(f'ROOT="{self.tmp}"; cd /; work_dir 9.9.9 release', JUBARTE_RELEASE_WORK=".scratch/x")
        self.assertEqual(r.stdout, f"{self.tmp}/.scratch/x\n")
        r = self.run_fn(f'ROOT="{self.tmp}"; work_dir 9.9.9 rehearse')
        self.assertEqual(r.stdout, f"{self.tmp}/.scratch/rehearse-v9.9.9\n")


class MainGuards(Base):
    def run_main(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        full = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", **env)
        return subprocess.run(["bash", str(PUBLISH), *args], env=full, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=60)

    def test_dry_run_is_refused_before_anything_runs(self) -> None:
        # Review of #328: release.sh --dry-run exits 0, after which the
        # live release went on to the App Store.
        r = self.run_main("9.9.9", "--dry-run")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--rehearse", r.stderr)
        self.assertNotIn("Readiness", r.stdout)

    def test_another_release_repository_is_refused(self) -> None:
        # Review of #328: release.sh releases jandira-tech/jubarte alone.
        for env in ({"JUBARTE_UPSTREAM": "someone/fork"}, {"JUBARTE_UPSTREAM_URL": "/tmp/x.git"}):
            r = self.run_main("9.9.9", **env)
            self.assertEqual(r.returncode, 1, env)
            self.assertIn("jandira-tech/jubarte", r.stderr)
            self.assertNotIn("Readiness", r.stdout)


class AppStore(Base):
    def setUp(self) -> None:
        super().setUp()
        self.tree = self.tmp / "tree"
        self.app_origin = self.tmp / "app.git"
        git("init", "-q", "--bare", "-b", "main", str(self.app_origin), cwd=self.tmp)
        self.app = self.tree / "jubarte-app"
        git("clone", "-q", str(self.app_origin), str(self.app), cwd=self.tmp)
        git("commit", "-q", "--allow-empty", "-m", "app", cwd=self.app)
        git("push", "-q", "origin", "HEAD:main", cwd=self.app)
        scripts = self.app / "scripts"
        scripts.mkdir(parents=True)
        self.build = self.tmp / "build"
        write_exe(
            scripts / "build-release-app.sh",
            'echo "build $1 $2 ENGINE_SRC=$ENGINE_SRC" >> "$CALLS"\n'
            'mkdir -p "$2/engine/jubarte-app/dist" && : > "$2/engine/jubarte-app/dist/Jubarte.pkg"\n',
        )
        # asc-build-status.sh, in the app script's own table (newest first):
        # $OTHER rows, no 9.9.9 build before the upload; then one PROCESSING
        # poll, then the state the test asks for.
        write_exe(
            scripts / "asc-build-status.sh",
            'n=$(cat "$CALLS.n" 2>/dev/null || echo 0); echo $((n+1)) > "$CALLS.n"\n'
            "printf '%-10s %-16s %-28s %s\\n' VERSION PROCESSING UPLOADED EXPIRED\n"
            'if grep -q "^upload" "$CALLS" 2>/dev/null; then\n'
            '  [ "$n" -ge 2 ] && s=$FINAL || s=PROCESSING\n'
            "  printf '%-10s %-16s %-28s %s\\n' 9.9.9 \"$s\" 2026-12-01T00:00:00Z False\n"
            'fi\n'
            "printf '%s\\n' ${OTHER:+\"$OTHER\"}\n",
        )
        write_exe(self.bin / "xcrun", 'case "$*" in *--upload-app*) echo "upload $*" >> "$CALLS" ;; esac\n')
        write_exe(self.bin / "uv", 'echo "uv $*" >> "$CALLS"\n')
        write_exe(
            self.bin / "gh",
            'echo "gh $*" >> "$CALLS.gh"\n'
            'case "$*" in "pr view release/v9.9.9 -R arthrod/jubarte-app"*) echo "${PR_STATE:-MERGED}" ;;'
            ' *) exit 9 ;; esac\n',
        )
        self.asc = self.tmp / "asc.json"
        self.asc.write_text('{"key_id": "KID", "issuer_id": "ISS", "key_path": "/k.p8"}')

    def app_store(self, final: str, **env: str) -> subprocess.CompletedProcess[str]:
        """Runs app_store 9.9.9; App Store Connect reports the uploaded build
        PROCESSING once, then `final`."""
        return self.run_fn(
            f'app_store 9.9.9 "{self.tree}"',
            JUBARTE_APP_BUILD=str(self.build),
            ASC_CONFIG=str(self.asc),
            FINAL=final,
            PUBLISH_POLL_SECONDS="0",
            **env,
        )

    def test_build_upload_wait_for_valid_then_the_version_record(self) -> None:
        r = self.app_store("VALID")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls()
        self.assertTrue(
            calls[0].startswith(f"build v9.9.9 {self.build} ENGINE_SRC=https://github.com/jandira-tech/jubarte.git"),
            calls,
        )
        self.assertIn("--upload-app -f", calls[1])
        self.assertIn("--apiKey KID --apiIssuer ISS", calls[1])
        self.assertEqual(calls[2], "uv run --with cryptography python3 scripts/asc-new-version.py 9.9.9 --apply")

    def test_an_invalid_build_stops_before_the_version_record(self) -> None:
        r = self.app_store("INVALID")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("refused", r.stderr)
        self.assertFalse(any(c.startswith("uv ") for c in self.calls()))

    def test_a_rerun_reuses_the_pkg_and_skips_a_second_upload(self) -> None:
        self.assertEqual(self.app_store("VALID").returncode, 0)
        r = self.app_store("VALID")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("reusing the built pkg", r.stdout)
        self.assertIn("no second upload", r.stdout)
        self.assertEqual(sum(c.startswith("upload") for c in self.calls()), 1)
        self.assertEqual(sum(c.startswith("build") for c in self.calls()), 1)

    def test_another_version_that_contains_this_one_is_not_this_build(self) -> None:
        # gitar on #328: 19.9.9 (or 9.9.90) matched 9.9.9 by substring and
        # suppressed the upload.
        other = "19.9.9     VALID            2026-11-01T00:00:00Z         False"
        r = self.app_store("VALID", OTHER=other)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sum(c.startswith("upload") for c in self.calls()), 1)

    def test_an_open_app_release_pull_request_stops_before_the_build(self) -> None:
        # Review of #328: the app compiles its release branch's facts in, so
        # its release/vVER pull request merges before any build.
        r = self.app_store("VALID", PR_STATE="OPEN")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("release/v9.9.9", r.stderr)
        self.assertFalse(any(c.startswith("build") for c in self.calls()))

    def test_a_merged_pull_request_brings_the_app_checkout_up_to_it(self) -> None:
        other = self.tmp / "app2"
        git("clone", "-q", str(self.app_origin), str(other), cwd=self.tmp)
        git("commit", "-q", "--allow-empty", "-m", "merge release/v9.9.9", cwd=other)
        git("push", "-q", "origin", "HEAD:main", cwd=other)
        r = self.app_store("VALID")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.app), git("rev-parse", "HEAD", cwd=other))


if __name__ == "__main__":
    unittest.main()
