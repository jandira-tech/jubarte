#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
#
# SPDX-License-Identifier: Apache-2.0
#
# The one command a release needs. It publishes every channel at once:
# crates.io, npm, PyPI, the MCP Registry, the GitHub release and the Mac
# App Store, up to Apple's "Submit for Review" click.
#
#   scripts/publish.sh --check [VERSION]
#       Readiness only. Each channel is checked and reported as ok, warn or
#       FAIL, with the fix beside it. Nothing is written, pushed or published.
#       Exits 1 when any FAIL stands.
#
#   scripts/publish.sh --init-notes VERSION
#       Writes the notes template (.scratch/release-vVERSION/notes.md). The
#       release reads its six summaries from that file.
#
#   scripts/publish.sh --promote-changelog VERSION
#       Turns ## [Unreleased] into the dated ## [VERSION] section and adds
#       its link footer. The release does this itself (and commits it) when
#       the section is missing; this flag does it alone, uncommitted, to
#       review.
#
#   scripts/publish.sh --setup-github
#       Once: protects the release on jandira-tech/jubarte. Only admins may
#       push a v* tag, and the release and signing environments take v* tags
#       only. (--setup-mcp, the other one-time step, sets the MCP Registry
#       variables.)
#
#   scripts/publish.sh --setup-signing VERSION
#       Once: turns on signed self-update from VERSION (the next release).
#       Generates the zipsign key (the private half stays outside the
#       repository), stores it in the signing environment, builds the public
#       key into the updater and commits it. docs/SELF_UPDATE.md has the why.
#
#   scripts/publish.sh --rehearse VERSION
#       The whole release without publishing. Readiness is reported but does
#       not stop the run. Upstream is not synced. The release tree is a clone
#       of this checkout's HEAD. release.sh runs with --dry-run, and the App
#       Store commands are printed instead of run.
#
#   scripts/publish.sh VERSION [release.sh flags…]
#       The release. It runs these steps in order and stops at the first
#       failure. Rerunning resumes, because every step skips what is
#       already done.
#         1. readiness: the --check above; any FAIL stops here
#         2. upstream: jandira-tech/jubarte main is fast-forwarded to this
#            checkout's main. The trusted publishers of crates.io, npm and
#            PyPI, and the MCP Registry's GitHub namespace, trust only that
#            repository's release.yml.
#         3. release tree: a fresh clone of jandira-tech/jubarte (origin is
#            the upstream) with the app beside it, under
#            .scratch/release-vVERSION/. The canonical checkout is never the
#            release tree.
#         4. scripts/release.sh VERSION, with the six summaries from the
#            notes file. It adds --local-publish-crates when a crate has never
#            been on crates.io, because only a token can publish a new crate.
#            release.sh keeps its own confirmation, its point of no return.
#            release.yml then publishes crates.io, npm and PyPI through OIDC,
#            and the MCP Registry through mcp-publisher.
#         5. App Store: the app's build-release-app.sh (the signed pkg), the
#            altool upload, a wait for VALID, and asc-new-version.py --apply.
#            Apple's "Submit for Review" stays a human click.
#         6. The fork's main follows the upstream again. The steps left to a
#            human are printed.
#
# Flags for the release: --skip-app-store, --skip-upstream-sync. Any other
# flag (for example --local-publish or --skip-gates) passes through to
# release.sh.
#
# Environment (each optional):
#   JUBARTE_UPSTREAM      the repository --check reads (default jandira-tech/jubarte);
#                         a release refuses any other, as release.sh releases that one
#   JUBARTE_APP_REPO      the app repository (default arthrod/jubarte-app)
#   JUBARTE_RELEASE_WORK  the release work folder (default .scratch/release-vVER)
#   JUBARTE_APP_BUILD     the app build folder, which must lie outside both
#                         checkouts (default ~/Library/Caches/jubarte-release/app-vVER)
#   JUBARTE_NOTES         the notes file (default $JUBARTE_RELEASE_WORK/notes.md)
#   ASC_CONFIG            the App Store Connect key record
#                         (default ~/.appstoreconnect/jubarte.json)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$ROOT"

UPSTREAM=${JUBARTE_UPSTREAM:-jandira-tech/jubarte}
APP_REPO=${JUBARTE_APP_REPO:-arthrod/jubarte-app}
UPSTREAM_URL=${JUBARTE_UPSTREAM_URL:-https://github.com/$UPSTREAM.git}
APP_URL=${JUBARTE_APP_URL:-https://github.com/$APP_REPO.git}
ASC_CONFIG=${ASC_CONFIG:-$HOME/.appstoreconnect/jubarte.json}
CRATES_IO=${CRATES_IO_API:-https://crates.io/api/v1/crates}
NPM_REGISTRY=${NPM_REGISTRY:-https://registry.npmjs.org}
PYPI_JSON=${PYPI_JSON:-https://pypi.org/pypi}
UA="jubarte-release (github.com/$UPSTREAM)"
# The repository variables release.yml's MCP Registry job reads.
MCP_VARS="MCP_REGISTRY_NAMESPACE MCP_PUBLISHER_VERSION MCP_PUBLISHER_SHA256"
TAG_RULESET="release tags"
SIGNING_KEYS="$ROOT/keys"
UPDATE_RS="$ROOT/crates/jubarte-cli/src/update.rs"
NOTE_KEYS="changelog crates npm pypi github docs"

# The app's StoreKit library and altool need Xcode, not the Command Line
# Tools: where xcode-select names the latter and Xcode is installed, use
# Xcode for this run (DEVELOPER_DIR needs no sudo, unlike xcode-select -s).
if [[ -z "${DEVELOPER_DIR:-}" ]] && [[ "$(uname -s)" = Darwin ]] \
   && xcode-select -p 2>/dev/null | grep -q CommandLineTools \
   && [[ -d /Applications/Xcode.app/Contents/Developer ]] \
   && DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer xcrun --find altool >/dev/null 2>&1; then
  # Only a usable Xcode: one whose license is not accepted fails every xcrun
  # shim, git included. --check then reports the license instead.
  export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer
fi

say()  { printf '\n\033[1m== %s\033[0m\n' "$*"; }
step() { printf '  - %s\n' "$*"; }
die()  { printf '\033[31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

FAILS=0
WARNS=0
ok()   { printf '  ok    %-11s %s\n' "$1" "$2"; }
warn() { printf '  warn  %-11s %s\n' "$1" "$2"; WARNS=$((WARNS + 1)); }
fail() { printf '  FAIL  %-11s %s\n' "$1" "$2"; FAILS=$((FAILS + 1)); }

usage() { sed -n '6,/^# Environment/p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

valid_version() { [[ "$1" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; }

# HTTP status of a registry GET (000 when the network fails).
http_status() {
  curl -sS -o /dev/null -w '%{http_code}' -A "$UA" --max-time 20 "$1" 2>/dev/null || true
}

# The crates release.sh publishes, in its order (publish_crates.sh is the source).
workspace_crates() {
  sed -n '/^CRATES=(/,/)/p' scripts/publish_crates.sh | tr -d '()' | sed 's/CRATES=//' | tr -s ' \n' '\n' | grep -v '^$'
}

npm_packages() {
  local f
  for f in jubarte-wasm/npm/package.json jubarte-wasm/cli/package.json; do
    sed -n 's/^  "name": "\(.*\)",$/\1/p' "$f" | head -1
  done
}

pypi_packages() { printf '%s\n' jubarte-docx jubarte-redlines; }

notes_file() { printf '%s\n' "${JUBARTE_NOTES:-${JUBARTE_RELEASE_WORK:-$ROOT/.scratch/release-v$1}/notes.md}"; }

# The text under "## KEY" in the notes file, joined into one line, with the
# template's guidance lines (starting with ">") left out.
note() {
  awk -v key="$2" '
    /^## / { on = ($2 == key); next }
    on && !/^>/ { sub(/^[ \t]+/, ""); sub(/[ \t]+$/, ""); if ($0 != "") out = out (out ? " " : "") $0 }
    END { print out }' "$1"
}

init_notes() {
  local ver=$1 file
  file=$(notes_file "$ver")
  [[ ! -e "$file" ]] || die "$file exists; edit it instead"
  mkdir -p "$(dirname "$file")"
  cat > "$file" <<EOF
# Release notes for v$ver — every section is required; one paragraph each.

## changelog
> The \`> **Summary.**\` line under ## [$ver] in CHANGELOG.md.

## crates
> crates.io: [package.metadata.release-notes] in Cargo.toml.

## npm
> npm: releaseNotes in jubarte-wasm/npm/package.json.

## pypi
> PyPI: the release-notes comment in pyproject.toml.

## github
> The GitHub release: the annotated tag's body.

## docs
> How the README and the other docs were updated for this release.
EOF
  step "wrote $file — fill in each section, then: scripts/publish.sh $ver"
}

# ---- readiness ---------------------------------------------------------------

# release.sh's own tool list (its preflight line), so the two never drift.
release_tools() {
  sed -n 's/^for t in \(.*\); do$/\1/p' scripts/release.sh | grep -w cargo-deny | head -1
}

check_tools() {
  local t missing="" want listed
  listed=$(release_tools || true)
  [[ -n "$listed" ]] || fail tools "cannot read release.sh's tool list (its one-line 'for t in …; do' preflight loop)"
  want="git pnpm curl jq python3 $listed"
  for t in $want; do
    command -v "$t" >/dev/null 2>&1 || missing="$missing $t"
  done
  if [[ -n "$missing" ]]; then fail tools "missing:$missing"
  elif [[ -n "$listed" ]]; then ok tools "$want"; fi
  if gh auth status >/dev/null 2>&1; then
    local perm
    perm=$(gh repo view "$UPSTREAM" --json viewerPermission -q .viewerPermission 2>/dev/null || true)
    case "$perm" in
      ADMIN|MAINTAIN) ok github "gh can release $UPSTREAM ($perm)" ;;
      *) fail github "gh cannot release $UPSTREAM (permission: ${perm:-none}) → gh auth login with an account that maintains it" ;;
    esac
  else
    fail github "gh is not logged in → gh auth login"
  fi
}

check_source() {
  local ver=${1:-}
  local branch dirty
  branch=$(git rev-parse --abbrev-ref HEAD)
  dirty=$(git status --porcelain --untracked-files=no)
  [[ "$branch" = main ]] && ok source "on main" || fail source "on $branch, not main → git switch main"
  [[ -z "$dirty" ]] && ok source "no uncommitted changes" || fail source "uncommitted changes → commit or set them aside"
  # ls-remote, not fetch: --check writes nothing, FETCH_HEAD included.
  local origin_main
  if origin_main=$(git ls-remote --exit-code origin refs/heads/main 2>/dev/null | cut -f1) \
     && [[ "$(git rev-parse HEAD)" = "$origin_main" ]]; then
    ok source "main matches origin/main"
  else
    fail source "main differs from origin/main → git pull --ff-only / git push"
  fi
  local up
  if up=$(git ls-remote "$UPSTREAM_URL" refs/heads/main 2>/dev/null | cut -f1) && [[ -n "$up" ]]; then
    if [[ "$up" = "$(git rev-parse HEAD)" ]]; then
      ok upstream "$UPSTREAM main is this main"
    elif git merge-base --is-ancestor "$up" HEAD 2>/dev/null; then
      ok upstream "$UPSTREAM main is behind by $(git rev-list --count "$up"..HEAD) commits; the release fast-forwards it"
    elif git cat-file -e "$up^{commit}" 2>/dev/null; then
      fail upstream "$UPSTREAM main has commits this main lacks → git pull $UPSTREAM_URL main"
    else
      fail upstream "$UPSTREAM main ($up) is unknown here → git fetch $UPSTREAM_URL main, then merge it"
    fi
  else
    fail upstream "cannot read $UPSTREAM's main (git ls-remote)"
  fi
  [[ -n "$ver" ]] || return 0
  if git ls-remote --tags "$UPSTREAM_URL" "refs/tags/v$ver" 2>/dev/null | grep . >/dev/null; then
    warn version "v$ver is already tagged on $UPSTREAM; the release resumes it"
  else
    ok version "v$ver is not tagged yet"
  fi
  if grep -q "^## \[$ver\]" CHANGELOG.md; then
    ok changelog "CHANGELOG.md has ## [$ver]"
  elif unreleased_has_content; then
    warn changelog "## [Unreleased] becomes ## [$ver] - $(date +%F) when the release starts (release.sh step 2 then checks its PR citations)"
  else
    fail changelog "CHANGELOG.md has no ## [$ver] section and ## [Unreleased] is empty → write the release's changes"
  fi
  if python3 scripts/check_release_info.py "$ver" >/dev/null 2>&1; then
    ok evidence "release_info/ holds v$ver's six files"
  else
    fail evidence "release_info/ lacks v$ver's benchmark evidence → run neurotic_docx_bench's jubarte_release_info flow (release_info/README.md), then commit the six files"
  fi
  local file key missing=""
  file=$(notes_file "$ver")
  if [[ -f "$file" ]]; then
    for key in $NOTE_KEYS; do [[ -n "$(note "$file" "$key")" ]] || missing="$missing $key"; done
    if [[ -z "$missing" ]]; then ok notes "$file"; else fail notes "$file leaves empty:$missing"; fi
  else
    fail notes "no notes file → scripts/publish.sh --init-notes $ver"
  fi
}

# A crates.io token where cargo (and release.sh's preflight) reads one.
cargo_credentials() {
  [[ -n "${CARGO_REGISTRY_TOKEN:-}" ]] || [[ -s "${CARGO_HOME:-$HOME/.cargo}/credentials.toml" ]] \
    || [[ -s "${CARGO_HOME:-$HOME/.cargo}/credentials" ]]
}

# Crates that crates.io has never seen. Trusted publishing cannot create a
# crate, so those need a token from this machine.
NEW_CRATES=""
check_crates() {
  local c code
  NEW_CRATES=""
  for c in $(workspace_crates); do
    code=$(http_status "$CRATES_IO/$c")
    case "$code" in
      200) ;;
      404) NEW_CRATES="$NEW_CRATES $c" ;;
      *) fail crates.io "cannot ask crates.io about $c (HTTP $code)"; return ;;
    esac
  done
  if [[ -z "$NEW_CRATES" ]]; then
    ok crates.io "every crate exists; release.yml publishes through OIDC"
  elif cargo_credentials; then
    warn crates.io "new on crates.io:$NEW_CRATES — the first publish goes from here (--local-publish-crates, token found); add its trusted publisher afterwards"
  else
    fail crates.io "new on crates.io:$NEW_CRATES and no token → cargo login (a crates.io token with publish-new)"
  fi
}

check_npm() {
  local p code bad=""
  for p in $(npm_packages); do
    code=$(http_status "$NPM_REGISTRY/$p")
    [[ "$code" = 200 ]] || bad="$bad $p($code)"
  done
  if [[ -z "$bad" ]]; then ok npm "$(npm_packages | tr '\n' ' ')exist; release.yml publishes through OIDC"
  else fail npm "not on npm:$bad → the first publish needs npm login, then a trusted publisher"; fi
}

# A project PyPI has never seen 404s until its first upload, even with the
# pending trusted publisher that upload needs, and only its owner's account
# can read that: a warning to confirm, not a failure.
check_pypi() {
  local p code bad="" new=""
  for p in $(pypi_packages); do
    code=$(http_status "$PYPI_JSON/$p/json")
    case "$code" in
      200) ;;
      404) new="$new $p" ;;
      *) bad="$bad $p($code)" ;;
    esac
  done
  if [[ -n "$bad" ]]; then fail pypi "cannot ask PyPI about:$bad"
  elif [[ -n "$new" ]]; then warn pypi "new on PyPI:$new — release.yml creates it only through a pending trusted publisher; confirm one at https://pypi.org/manage/account/publishing/"
  else ok pypi "jubarte-docx jubarte-redlines exist; release.yml publishes through OIDC"; fi
}

check_github_settings() {
  local envs vars v missing=""
  envs=$(gh api "repos/$UPSTREAM/environments" -q '.environments[].name' 2>/dev/null || true)
  if printf '%s\n' "$envs" | grep -x release >/dev/null; then
    ok github "environment 'release' exists (the trusted publishers name it)"
  else
    fail github "$UPSTREAM has no 'release' environment → create it (Settings → Environments)"
  fi
  if ls "$SIGNING_KEYS"/*.pub >/dev/null 2>&1 && ! printf '%s\n' "$envs" | grep -x signing >/dev/null; then
    fail signing "keys/ holds a public key but $UPSTREAM has no 'signing' environment → docs/SELF_UPDATE.md, Signed releases"
  fi
  # #332: only a maintainer may push a v* tag, and only a v* tag may deploy
  # to the environments that hold the trusted publishers and the signing key.
  if v_tag_ruleset >/dev/null; then
    ok tags "an active tag ruleset limits who may push a v* tag"
  else
    fail tags "$UPSTREAM has no active tag ruleset over refs/tags/v* → scripts/publish.sh --setup-github"
  fi
  for v in release signing; do
    [[ "$v" = release ]] || printf '%s\n' "$envs" | grep -x "$v" >/dev/null || continue
    if gh api "repos/$UPSTREAM/environments/$v/deployment-branch-policies" --jq '.branch_policies[] | select(.type == "tag") | .name' 2>/dev/null | grep -xF 'v*' >/dev/null; then
      ok github "environment '$v' deploys v* tags only"
    else
      fail github "environment '$v' takes any branch or tag → scripts/publish.sh --setup-github"
    fi
  done
  vars=$(gh variable list -R "$UPSTREAM" 2>/dev/null | cut -f1 || true)
  for v in $MCP_VARS; do printf '%s\n' "$vars" | grep -x "$v" >/dev/null || missing="$missing $v"; done
  if [[ -z "$missing" ]]; then
    ok mcp "MCP Registry variables set; release.yml publishes the server records"
  else
    fail mcp "unset on $UPSTREAM:$missing → scripts/publish.sh --setup-mcp (release.yml would skip the MCP Registry)"
  fi
}

# #334: self-update trusts SHA256SUMS.txt alone until the updater carries
# a release key, so a release is not ready until one is committed and built in.
check_signing() {
  local pubs
  pubs=$(find "$SIGNING_KEYS" -maxdepth 1 -name '*.pub' 2>/dev/null | head -1 || true)
  if [[ -z "$pubs" ]]; then
    fail signing "self-update trusts no release key (an archive and its SHA256SUMS.txt can be replaced together) → scripts/publish.sh --setup-signing VERSION"
  elif grep -q 'const RELEASE_KEYS: &\[ReleaseKey\] = &\[\];' "$UPDATE_RS"; then
    fail signing "keys/ holds a public key but RELEASE_KEYS in crates/jubarte-cli/src/update.rs is empty → scripts/publish.sh --setup-signing VERSION"
  else
    ok signing "self-update checks release signatures ($(grep -o 'FIRST_SIGNED_RELEASE: Option<&str> = Some("[^"]*")' "$UPDATE_RS" | cut -d'"' -f2) on)"
  fi
}

check_app() {
  local skip=$1
  if [[ "$skip" = 1 ]]; then warn app-store "skipped (--skip-app-store)"; return; fi
  if [[ "$(uname -s)" != Darwin ]] || [[ "$(uname -m)" != arm64 ]]; then
    fail app-store "the Mac app builds on Apple silicon macOS only"; return
  fi
  if command -v bench >/dev/null 2>&1 && [[ -f "${BENCH_ROOT:-$HOME/T/bench}/repos.toml" ]]; then
    ok app "bench (bench-ops): bench fetch pins the site's benchmark release"
  elif command -v bench >/dev/null 2>&1; then
    fail app "bench has no repos.toml → clone https://github.com/arthrod/bench-ops into its default root, $HOME/T/bench, or set BENCH_ROOT to a clone"
  else
    fail app "no bench command → uv tool install git+https://github.com/arthrod/bench-ops"
  fi
  if gh repo view "$APP_REPO" --json name >/dev/null 2>&1; then ok app-store "app repository $APP_REPO reachable"
  else fail app-store "cannot read $APP_REPO → gh auth with access to it"; fi
  if [[ -n "${2:-}" ]]; then
    local log
    log=$(gh api "repos/$APP_REPO/contents/CHANGELOG.md" -H "Accept: application/vnd.github.raw" 2>/dev/null || true)
    if printf '%s\n' "$log" | grep -q "^## \[$2\]" && printf '%s\n' "$log" | grep -qF "jubarte-redlines $2"; then
      ok app "$APP_REPO's CHANGELOG.md has ## [$2] on the jubarte-redlines $2 engine"
    else
      fail app "$APP_REPO's CHANGELOG.md needs a ## [$2] section naming the jubarte-redlines $2 engine (release.sh step 0 runs the app's preflight)"
    fi
  fi
  check_asc_config
  local ids
  ids=$(security find-identity -v 2>/dev/null || true)
  if printf '%s\n' "$ids" | grep "Apple Distribution: Jandira Technologies" >/dev/null; then ok app-store "Apple Distribution certificate"
  else fail app-store "no 'Apple Distribution: Jandira Technologies' identity in the keychain"; fi
  if printf '%s\n' "$ids" | grep "3rd Party Mac Developer Installer: Jandira Technologies" >/dev/null; then ok app-store "Mac installer certificate"
  else fail app-store "no '3rd Party Mac Developer Installer: Jandira Technologies' identity in the keychain"; fi
  # altool through the Xcode this run uses (DEVELOPER_DIR, set above when
  # Xcode is usable), else through the installed Xcode, to tell a missing
  # Xcode from one whose license is not accepted.
  local altool dev=${DEVELOPER_DIR:-}
  [[ -n "$dev" ]] || [[ ! -d /Applications/Xcode.app/Contents/Developer ]] \
    || dev=/Applications/Xcode.app/Contents/Developer
  if altool=$(DEVELOPER_DIR=$dev xcrun --find altool 2>&1) && [[ -n "$dev" ]]; then
    ok app-store "xcrun altool, Xcode at $dev (it builds the app's StoreKit library too)"
  elif printf '%s' "$altool" | grep -q "license"; then
    fail app-store "Xcode's license is not accepted → sudo xcodebuild -license (the app gate and the upload need Xcode)"
  else
    fail app-store "no Xcode with altool → install Xcode (the app gate builds the StoreKit library with it, and the upload uses altool)"
  fi
  local app
  app=$(app_checkout)
  if [[ -f "$app/src-tauri/embedded.provisionprofile" ]] && [[ -f "$app/src-tauri/finder.provisionprofile" ]]; then
    ok app-store "provisioning profiles in $app/src-tauri"
  else
    fail app-store "no provisioning profiles in $app/src-tauri (embedded + finder) → download them from developer.apple.com"
  fi
}

# The App Store Connect key record the upload reads: a readable key_path,
# and key_id and issuer_id as non-empty strings.
check_asc_config() {
  if [[ ! -s "$ASC_CONFIG" ]]; then
    fail app-store "no $ASC_CONFIG ({\"key_path\",\"issuer_id\",\"key_id\"}) → MAC_APP_STORE_RELEASE.md, One-time setup"
    return
  fi
  local key f missing=""
  key=$(jq -r '.key_path // empty' "$ASC_CONFIG" 2>/dev/null || true)
  key=${key/#\~/$HOME}
  [[ -n "$key" ]] && [[ -s "$key" ]] || missing="$missing key_path(readable)"
  for f in key_id issuer_id; do
    jq -e --arg f "$f" '.[$f] | type == "string" and . != ""' "$ASC_CONFIG" >/dev/null 2>&1 || missing="$missing $f"
  done
  if [[ -z "$missing" ]]; then ok app-store "App Store Connect API key ($ASC_CONFIG)"
  else fail app-store "$ASC_CONFIG lacks:$missing"; fi
}

# The app checkout holding the provisioning profiles: JUBARTE_APP_DIR, else
# jubarte-app/ in this checkout (the layout release.sh reads).
app_checkout() { printf '%s\n' "${JUBARTE_APP_DIR:-$ROOT/jubarte-app}"; }

readiness() {
  local ver=${1:-} skip_app=${2:-0}
  say "Readiness${ver:+ for v$ver}"
  check_tools
  check_source "$ver"
  check_crates
  check_npm
  check_pypi
  check_github_settings
  check_signing
  check_app "$skip_app" "$ver"
  printf '\n  %d FAIL, %d warn\n' "$FAILS" "$WARNS"
  [[ "$FAILS" = 0 ]]
}

# ---- the changelog -------------------------------------------------------------

# Whether ## [Unreleased] holds any line before the next ## heading.
unreleased_has_content() {
  awk '/^## \[Unreleased\]/ { on = 1; next } on && /^## / { exit } on && NF { found = 1 } END { exit !found }' CHANGELOG.md
}

# Turns ## [Unreleased] into the dated ## [VER] section release.sh asks for,
# with a fresh empty ## [Unreleased] above it and the [VER] link footer
# above the newest one.
promote_changelog() {
  local ver=$1 day
  day=$(date +%F)
  grep -q "^## \[$ver\]" CHANGELOG.md && { step "CHANGELOG.md already has ## [$ver]"; return 0; }
  unreleased_has_content || die "## [Unreleased] is empty: there is nothing to release as $ver"
  awk -v ver="$ver" -v day="$day" -v up="$UPSTREAM" '
    !done_h && /^## \[Unreleased\]/ { print; print ""; print "## [" ver "] - " day; done_h = 1; next }
    !done_f && /^\[[0-9]+\.[0-9]+\.[0-9]+\]: / { print "[" ver "]: https://github.com/" up "/releases/tag/v" ver; done_f = 1 }
    { print }' CHANGELOG.md > CHANGELOG.md.tmp
  mv CHANGELOG.md.tmp CHANGELOG.md
  grep -q "^\[$ver\]: " CHANGELOG.md || die "CHANGELOG.md has no release-link footer to add [$ver] above"
  step "CHANGELOG.md: ## [Unreleased] is now ## [$ver] - $day"
}

# Flips each docs/adoption table row whose last cell says main (bare, `main`
# or **main**) to released: release.sh refuses a release that leaves one, the
# rows that the release ships. Prints the files it changed.
release_adoption_rows() {
  local f
  [[ -d docs/adoption ]] || return 0
  for f in $(grep -rlE '^\|.*\|[[:space:]]*(`main`|\*\*main\*\*|main)[[:space:]]*\|[[:space:]]*$' --include='*.md' docs/adoption || true); do
    perl -pi -e 's/^(\|.*\|[ \t]*)(`|\*\*)?main(`|\*\*)?([ \t]*\|[ \t]*)$/$1$2released$3$4/' "$f"
    printf '%s\n' "$f"
  done
}

# ---- one-time setup ------------------------------------------------------------

# Sets the three variables release.yml's MCP Registry job reads, pinning the
# newest mcp-publisher release by its linux_amd64 archive's sha256.
setup_mcp() {
  local tag tmp sha
  tag=$(gh release view -R modelcontextprotocol/registry --json tagName -q .tagName)
  [[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "unexpected mcp-publisher tag: $tag"
  mkdir -p "$ROOT/.scratch"
  tmp=$(mktemp -d "$ROOT/.scratch/mcp-publisher.XXXXXX")
  gh release download "$tag" -R modelcontextprotocol/registry -p mcp-publisher_linux_amd64.tar.gz -D "$tmp"
  sha=$(shasum -a 256 "$tmp/mcp-publisher_linux_amd64.tar.gz" | cut -d' ' -f1)
  rm -rf "$tmp"
  # The version goes first and comes back last: a run stopped between the
  # writes leaves it unset, which readiness reports, never a new version
  # beside the old digest.
  gh variable delete MCP_PUBLISHER_VERSION -R "$UPSTREAM" >/dev/null 2>&1 || true
  gh variable set MCP_REGISTRY_NAMESPACE -R "$UPSTREAM" --body "io.github.${UPSTREAM%%/*}"
  gh variable set MCP_PUBLISHER_SHA256 -R "$UPSTREAM" --body "$sha"
  gh variable set MCP_PUBLISHER_VERSION -R "$UPSTREAM" --body "$tag"
  step "MCP Registry: namespace io.github.${UPSTREAM%%/*}, mcp-publisher $tag ($sha)"
}

# The id of an active tag ruleset whose includes name refs/tags/v*, whatever
# it is called (the upstream's own is "Release tags"); fails when none does.
v_tag_ruleset() {
  local id
  for id in $(gh api "repos/$UPSTREAM/rulesets" --jq '.[] | select(.target == "tag" and .enforcement == "active") | .id' 2>/dev/null || true); do
    if gh api "repos/$UPSTREAM/rulesets/$id" --jq '.conditions.ref_name.include[]' 2>/dev/null | grep -xF 'refs/tags/v*' >/dev/null; then
      printf '%s\n' "$id"
      return 0
    fi
  done
  return 1
}

# The required reviewers of environment $1 as [{type, id}]; fails when the
# environment cannot be read.
env_reviewers() {
  gh api "repos/$UPSTREAM/environments/$1" --jq '[.protection_rules[]? | select(.type == "required_reviewers") | .reviewers[] | {type, id: .reviewer.id}]' 2>/dev/null
}

# Protects the release on the upstream (#332): a tag ruleset lets only
# repository admins create, move or delete a v* tag, and the release and
# signing environments take deployments from v* tags only. Each
# environment keeps the reviewers it already has. Rerunning changes nothing.
setup_github() {
  local v reviewers
  if v_tag_ruleset >/dev/null; then
    step "an active tag ruleset already covers refs/tags/v*"
  else
    gh api -X POST "repos/$UPSTREAM/rulesets" --input - >/dev/null <<JSON
{"name":"$TAG_RULESET","target":"tag","enforcement":"active","conditions":{"ref_name":{"include":["refs/tags/v*"],"exclude":[]}},"rules":[{"type":"creation"},{"type":"update"},{"type":"deletion"}],"bypass_actors":[{"actor_id":5,"actor_type":"RepositoryRole","bypass_mode":"always"}]}
JSON
    step "tag ruleset '$TAG_RULESET': only admins push v* tags"
  fi
  for v in release signing; do
    # A missing environment (404) has no reviewers; gh prints the error
    # body on stdout, so only a successful read is kept.
    reviewers=$(env_reviewers "$v") || reviewers='[]'
    case "$reviewers" in \[*) ;; *) reviewers='[]' ;; esac
    gh api -X PUT "repos/$UPSTREAM/environments/$v" --input - >/dev/null <<JSON
{"reviewers":$reviewers,"deployment_branch_policy":{"protected_branches":false,"custom_branch_policies":true}}
JSON
    gh api -X POST "repos/$UPSTREAM/environments/$v/deployment-branch-policies" -f name='v*' -f type=tag >/dev/null 2>&1 || true
    step "environment '$v': v* tags only"
  done
}

# Turns release signing on (#334, docs/SELF_UPDATE.md "Signed releases"):
# generates the zipsign key pair, keeps the private key outside the
# repository (JUBARTE_SIGNING_KEY, default ~/.config/jubarte/release-signing.key),
# stores it as the signing environment's ZIPSIGN_PRIVATE_KEY with the
# maintainer as its required reviewer, builds the public key into the
# updater from VERSION on, and commits keys/release-signing.pub with that
# change. Keep a backup of the private key offline: it is the trust root.
setup_signing() {
  local ver=$1 key pub me bytes
  key=${JUBARTE_SIGNING_KEY:-$HOME/.config/jubarte/release-signing.key}
  case "$key" in "$ROOT"/*) die "the private key must live outside the repository, not at $key" ;; esac
  command -v zipsign >/dev/null || die "no zipsign → cargo install zipsign --locked --version 0.2.1"
  pub="$SIGNING_KEYS/release-signing.pub"
  if [[ -s "$pub" ]]; then
    step "keys/release-signing.pub already exists; its private key is $key"
  else
    [[ -e "$key" ]] && die "$key exists but keys/release-signing.pub does not; restore the public key or move the old key aside"
    mkdir -p "$(dirname "$key")" "$SIGNING_KEYS"
    chmod 700 "$(dirname "$key")"
    (umask 077; zipsign gen-key "$key" "$pub") >/dev/null
    chmod 600 "$key"
    step "generated the release key: private $key, public keys/release-signing.pub"
  fi
  [[ "$(wc -c < "$pub" | tr -d ' ')" = 32 ]] || die "$pub is not a 32-byte ed25519 public key"
  setup_github
  # The signing environment needs a required reviewer (release.sh step 0):
  # the maintainer, unless it already has one.
  local held
  held=$(env_reviewers signing) || held='[]'
  if [[ "$held" = "[]" ]]; then
    me=$(gh api user --jq .id)
    gh api -X PUT "repos/$UPSTREAM/environments/signing" --input - >/dev/null <<JSON
{"reviewers":[{"type":"User","id":$me}],"deployment_branch_policy":{"protected_branches":false,"custom_branch_policies":true}}
JSON
    step "environment 'signing': you are its required reviewer"
  fi
  base64 < "$key" | tr -d '\n' | gh secret set ZIPSIGN_PRIVATE_KEY --env signing --repo "$UPSTREAM"
  step "environment 'signing': ZIPSIGN_PRIVATE_KEY set"
  bytes=$(od -An -v -tx1 "$pub" | tr -s ' \n' ' ' | sed 's/^ //; s/ $//; s/\([0-9a-f][0-9a-f]\)/0x\1,/g')
  KEY_BYTES="$bytes" VER="$ver" perl -0pi -e '
    s/const RELEASE_KEYS: &\[ReleaseKey\] = &\[[^;]*\];/const RELEASE_KEYS: &[ReleaseKey] = &[[$ENV{KEY_BYTES}]];/;
    s/const FIRST_SIGNED_RELEASE: Option<&str> = [^;]*;/const FIRST_SIGNED_RELEASE: Option<&str> = Some("$ENV{VER}");/;
  ' "$UPDATE_RS"
  if command -v rustfmt >/dev/null; then rustfmt --edition 2024 "$UPDATE_RS" || true; fi
  git -C "$ROOT" add "$pub" "$UPDATE_RS"
  git -C "$ROOT" commit -q -m "feat(self-update): trust the release signing key from $ver" -- "$pub" "$UPDATE_RS"
  step "committed keys/release-signing.pub and the updater's RELEASE_KEYS; FIRST_SIGNED_RELEASE is $ver"
  step "back up $key offline now: whoever holds it can sign releases every signed-era binary installs"
}

# ---- the release ---------------------------------------------------------------

sync_upstream() {
  local head up
  head=$(git rev-parse HEAD)
  up=$(git ls-remote "$UPSTREAM_URL" refs/heads/main | cut -f1)
  if [[ "$up" = "$head" ]]; then step "$UPSTREAM main is already $head"; return; fi
  git merge-base --is-ancestor "$up" "$head" || die "$UPSTREAM main is not an ancestor of main; merge it first"
  # A direct fast-forward first. Where a ruleset or branch protection
  # refuses it (GH013, GH006), the commits go up as a branch and a pull
  # request merges them (push_main.sh's way). Any other refusal (auth, the
  # network, a race) stops here with git's own words.
  local err
  if err=$(git push -q "$UPSTREAM_URL" "$head:refs/heads/main" 2>&1); then
    step "$UPSTREAM main fast-forwarded to $head"
    return
  fi
  printf '%s\n' "$err" | grep -qE 'GH013|GH006|[Rr]ule violations|[Pp]rotected branch' \
    || die "pushing main to $UPSTREAM failed: $err"
  local branch="sync/main-${head:0:12}"
  git push -q --force "$UPSTREAM_URL" "$head:refs/heads/$branch"
  gh pr view "$branch" -R "$UPSTREAM" --json state -q .state 2>/dev/null | grep -x OPEN >/dev/null \
    || gh pr create -R "$UPSTREAM" --base main --head "$branch" \
         --title "sync: main up to ${head:0:12}" \
         --body "Brings $UPSTREAM main up to the development fork's main ($head) before the release." >/dev/null
  local try
  for try in 1 2 3 4 5 6; do
    gh pr merge "$branch" -R "$UPSTREAM" --merge >/dev/null 2>&1 && { step "$UPSTREAM main merged up to $head ($branch)"; return; }
    [[ "$try" = 6 ]] || sleep "${PUBLISH_RETRY_SECONDS:-5}"
  done
  die "could not bring $UPSTREAM main up to $head; merge $branch's pull request, then rerun"
}

# A fresh clone of the upstream, with the corpus submodule and the app beside
# it. A clone that already exists (a resumed release) is reused, but only by
# its own mode: a live tree's origin is the upstream, a rehearsal's is its
# own bare origin.git (or this checkout, before that was set). A rehearsal
# tree is reset to start clean, since its dry run leaves the bump behind.
# A live release tree whose HEAD is still origin/main holds no release commit:
# whatever it has uncommitted is a bump release.sh left when an earlier run
# stopped (step 1 bumps, a later step refused). release.sh's preflight
# refuses a dirty tree and the rerun bumps again, so drop it. A tree with
# its own commit keeps everything: release.sh resumes from that commit.
drop_stale_bump() {
  local tree=$1
  [[ -n "$(git -C "$tree" status --porcelain)" ]] || return 0
  [[ -z "$(git -C "$tree" rev-list origin/main..HEAD 2>/dev/null)" ]] || return 0
  git -C "$tree" reset -q --hard
  git -C "$tree" clean -fdq
  step "dropped the version bump an earlier run left uncommitted in $tree"
}

release_tree() {
  local work=$1 tree="$1/jubarte" src=${2:-$UPSTREAM_URL} origin
  if [[ -d "$tree/.git" ]]; then
    origin=$(git -C "$tree" remote get-url origin 2>/dev/null || true)
    if [[ "$src" = "$UPSTREAM_URL" ]]; then
      [[ "$origin" = "$UPSTREAM_URL" ]] \
        || die "$tree's origin is $origin, not $UPSTREAM_URL (a rehearsal's tree?); move it aside, then rerun"
    else
      [[ "$origin" = "$work/origin.git" ]] || [[ "$origin" = "$src" ]] \
        || die "$tree's origin is $origin, not this rehearsal's (a live release's tree?); use another JUBARTE_RELEASE_WORK"
    fi
  fi
  if [[ -d "$tree/.git" ]] && [[ "$src" != "$UPSTREAM_URL" ]]; then
    git -C "$tree" reset -q --hard
    git -C "$tree" clean -fdq
    git -C "$tree" fetch -q "$src" HEAD
  elif [[ -d "$tree/.git" ]]; then
    git -C "$tree" fetch -q origin main
    drop_stale_bump "$tree"
    git -C "$tree" checkout -q main
    git -C "$tree" merge -q --ff-only origin/main
  else
    mkdir -p "$work"
    git clone -q --recurse-submodules "$src" "$tree"
  fi
  if [[ "$src" != "$UPSTREAM_URL" ]]; then
    # A rehearsal: this checkout's HEAD is the tree's main, and origin is a
    # throwaway bare repository whose main is that HEAD, so release.sh's
    # preflight (main == origin/main) holds and nothing can reach GitHub.
    local head
    head=$(git rev-parse HEAD)
    rm -rf "$work/origin.git"
    git init -q --bare "$work/origin.git"
    git -C "$tree" checkout -q -B main "$head"
    git -C "$tree" remote set-url origin "$work/origin.git"
    git -C "$tree" push -q origin main
    git -C "$tree" fetch -q origin
  fi
  if [[ ! -d "$tree/jubarte-app/.git" ]]; then
    git clone -q "$APP_URL" "$tree/jubarte-app"
  else
    git -C "$tree/jubarte-app" pull -q --ff-only
  fi
  # The provisioning profiles stay out of every commit: copy them from the
  # local app checkout when there is one.
  local p src
  src=$(app_checkout)
  for p in embedded.provisionprofile finder.provisionprofile; do
    [[ ! -f "$src/src-tauri/$p" ]] || cp "$src/src-tauri/$p" "$tree/jubarte-app/src-tauri/$p"
  done
  (cd "$tree" && python3 scripts/fetch_fixtures.py >/dev/null)
  # What the app's preflight asks of its checkout: the site's packages and
  # the pinned benchmark release the site builds from.
  (cd "$tree/jubarte-app/jubarte-site" && pnpm install -s --frozen-lockfile)
  bench fetch --repo "$tree/jubarte-app" >/dev/null
  step "release tree $tree at $(git -C "$tree" rev-parse --short HEAD)"
}

# The release tree must hold the tree readiness checked (HEAD of this
# checkout): a commit pushed upstream between the sync and the clone, or an
# upstream --skip-upstream-sync left elsewhere, stops the release. Trees,
# not commits, so the pull-request merge of sync_upstream passes.
check_release_tree() {
  local tree=$1 head=$2 want got
  want=$(git -C "$tree" rev-parse -q --verify "$head^{tree}" 2>/dev/null || true)
  got=$(git -C "$tree" rev-parse "HEAD^{tree}")
  [[ -n "$want" ]] && [[ "$want" = "$got" ]] \
    || die "the release tree ($tree, $(git -C "$tree" rev-parse --short HEAD)) is not the commit readiness checked ($head); review upstream main's new commits, then rerun"
}

# The work folder of a release or a rehearsal, as an absolute path: the
# rehearsal's origin URL and release.sh's JUBARTE_APP_DIR are read from
# inside the clone.
work_dir() {
  local ver=$1 kind=$2 w
  w=${JUBARTE_RELEASE_WORK:-$ROOT/.scratch/$kind-v$ver}
  case "$w" in /*) ;; *) w="$ROOT/$w" ;; esac
  printf '%s\n' "$w"
}

# release.sh's Python scripts need 3.12 (tomllib; ruff.toml's floor), but
# the Mac's own python3 is older. The release runs with uv's 3.12 first on
# PATH as python3.
python312_path() {
  local work=$1 py
  py=$(uv python find 3.12 2>/dev/null) || { uv python install -q 3.12 && py=$(uv python find 3.12); }
  mkdir -p "$work/bin"
  ln -sf "$py" "$work/bin/python3"
  printf '%s\n' "$work/bin"
}

run_release() {
  local ver=$1 tree=$2 file=$3
  shift 3
  local args=("$ver"
    --changelog-summary "$(note "$file" changelog)"
    --crates-summary "$(note "$file" crates)"
    --npm-summary "$(note "$file" npm)"
    --pypi-summary "$(note "$file" pypi)"
    --github-summary "$(note "$file" github)"
    --how-readme-and-other-docs-were-updated "$(note "$file" docs)")
  [[ -z "$NEW_CRATES" ]] || args+=(--local-publish-crates)
  [[ "$#" = 0 ]] || args+=("$@")
  local pybin
  pybin=$(python312_path "$(dirname "$tree")")
  # release.sh step 3 hashes the evidence's samples against the bench's own
  # files when it finds a bench checkout; the release tree has none beside
  # it, so point it at the one beside this checkout.
  local bench=${NEUROTIC_DOCX_BENCH:-$(dirname "$ROOT")/neurotic_docx_bench}
  [[ -d "$bench" ]] || bench=""
  (cd "$tree" && PATH="$pybin:$PATH" JUBARTE_APP_DIR="$tree/jubarte-app" NEUROTIC_DOCX_BENCH="$bench" \
    scripts/release.sh "${args[@]}")
}

asc_field() { jq -r ".$1" "$ASC_CONFIG"; }

# The state of $ver's newest build in App Store Connect (VALID, PROCESSING,
# INVALID, FAILED), empty when it has none. asc-build-status.sh prints a
# header, then one row per build, newest first: VERSION PROCESSING UPLOADED
# EXPIRED. The version is matched as its whole column, not a substring.
asc_build_state() {
  local ver=$1 tree=$2
  (cd "$tree/jubarte-app" && scripts/asc-build-status.sh 2>/dev/null || true) \
    | awk -v v="$ver" '$1 == v { print $2; exit }'
}

app_store() {
  local ver=$1 tree=$2 build pkg pr
  build=${JUBARTE_APP_BUILD:-$HOME/Library/Caches/jubarte-release/app-v$ver}
  pkg="$build/engine/jubarte-app/dist/Jubarte.pkg"
  if [[ -f "$pkg" ]]; then
    step "reusing the built pkg $pkg"
  else
    # The app compiles its release/vVER branch's facts in, so that pull
    # request (release.sh step 13) merges before any build, and the build
    # clones the app checkout's main with the merge in it.
    pr=$(gh pr view "release/v$ver" -R "$APP_REPO" --json state -q .state 2>/dev/null || true)
    case "$pr" in
      ""|MERGED) ;;
      *) die "$APP_REPO's release/v$ver pull request is $pr: merge it once its checks pass (gh pr merge release/v$ver -R $APP_REPO --merge), then rerun" ;;
    esac
    git -C "$tree/jubarte-app" pull -q --ff-only
    mkdir -p "$(dirname "$build")"
    (cd "$tree/jubarte-app" && ENGINE_SRC="$UPSTREAM_URL" APP_SRC="$tree/jubarte-app" \
      scripts/build-release-app.sh "v$ver" "$build")
  fi
  [[ -f "$pkg" ]] || die "the app build left no pkg at $pkg"
  local key_id issuer
  key_id=$(asc_field key_id)
  issuer=$(asc_field issuer_id)
  local state
  state=$(asc_build_state "$ver" "$tree")
  if [[ -n "$state" ]]; then
    step "App Store Connect already holds a $ver build ($state); no second upload"
  else
    xcrun altool --upload-app -f "$pkg" -t macos --apiKey "$key_id" --apiIssuer "$issuer"
  fi
  local status=""
  for _ in $(seq 1 60); do
    status=$(asc_build_state "$ver" "$tree")
    case "$status" in
      INVALID|FAILED) die "App Store Connect refused the $ver build: $status" ;;
      VALID) break ;;
    esac
    sleep "${PUBLISH_POLL_SECONDS:-30}"
  done
  [[ "$status" = VALID ]] || die "the $ver build is not VALID after 30 minutes; rerun to resume"
  (cd "$tree/jubarte-app" && uv run --with cryptography python3 scripts/asc-new-version.py "$ver" --apply)
}

follow_upstream() {
  git fetch -q "$UPSTREAM_URL" main
  if git merge-base --is-ancestor HEAD FETCH_HEAD; then
    git merge -q --ff-only FETCH_HEAD \
      || die "cannot fast-forward this main to $UPSTREAM main (an untracked file in the way?); merge it by hand"
    git push -q origin HEAD:main
    step "this main and origin follow $UPSTREAM main ($(git rev-parse --short HEAD))"
  else
    step "this main has moved on since the release; merge $UPSTREAM main by hand"
  fi
}

# A resumed release: release.sh already pushed this version's commits and
# tag upstream (then a later step stopped), so upstream main is ahead of
# this main. Where v$ver is tagged upstream and this main is clean, on main
# and an ancestor of upstream main, it follows upstream first; readiness
# then checks that state. Anything else is left to readiness to report.
resume_upstream() {
  local ver=$1
  git ls-remote --tags "$UPSTREAM_URL" "refs/tags/v$ver" 2>/dev/null | grep . >/dev/null || return 0
  [[ "$(git rev-parse --abbrev-ref HEAD)" = main ]] || return 0
  [[ -z "$(git status --porcelain --untracked-files=no)" ]] || return 0
  say "Resuming v$ver (tagged on $UPSTREAM)"
  follow_upstream
}

release() {
  local ver=$1 skip_app=$2 skip_sync=$3
  shift 3
  local work file head
  work=$(work_dir "$ver" release)
  file=$(notes_file "$ver")
  [[ "$skip_sync" = 1 ]] || resume_upstream "$ver"
  readiness "$ver" "$skip_app" || die "readiness failed; fix every FAIL above, then rerun"
  say "Changelog and adoption docs"
  local rows
  rows=$(release_adoption_rows)
  if ! grep -q "^## \[$ver\]" CHANGELOG.md; then promote_changelog "$ver"; else step "## [$ver] is in place"; fi
  [[ -z "$rows" ]] || step "docs/adoption rows labelled main are now released: $(printf '%s' "$rows" | tr '\n' ' ')"
  local docs=(CHANGELOG.md)
  [[ ! -d docs/adoption ]] || docs+=(docs/adoption)
  if ! git diff --quiet -- "${docs[@]}"; then
    git commit -q -m "docs: $ver ships the changelog section and the adoption rows" -- "${docs[@]}"
    git push -q origin HEAD:main
    step "committed and pushed as $(git rev-parse --short HEAD)"
  fi
  head=$(git rev-parse HEAD)
  say "Upstream"
  if [[ "$skip_sync" = 1 ]]; then step "skipped (--skip-upstream-sync)"; else sync_upstream; fi
  say "Release tree"
  release_tree "$work"
  check_release_tree "$work/jubarte" "$head"
  say "release.sh $ver"
  run_release "$ver" "$work/jubarte" "$file" "$@"
  if [[ "$skip_app" = 1 ]]; then
    say "App Store — skipped (--skip-app-store)"
  else
    say "App Store"
    app_store "$ver" "$work/jubarte"
  fi
  say "Afterwards"
  [[ "$skip_sync" = 1 ]] || follow_upstream
  [[ -z "$NEW_CRATES" ]] || step "add a trusted publisher on crates.io for:$NEW_CRATES (repository $UPSTREAM, workflow release.yml, environment release)"
  [[ "$skip_app" = 1 ]] || step "App Store Connect: refresh the description and screenshots, write What's New, then Submit for Review (MAC_APP_STORE_RELEASE.md, After the upload)"
  step "v$ver is out on crates.io, npm, PyPI, the MCP Registry and GitHub"
}

rehearse() {
  local ver=$1
  shift
  local work file
  work=$(work_dir "$ver" rehearse)
  file=$(notes_file "$ver")
  readiness "$ver" 0 || step "readiness has FAILs (above); a rehearsal goes on, a release would stop here"
  say "Upstream — not synced in a rehearsal"
  say "Release tree (a clone of this checkout)"
  release_tree "$work" "$ROOT"
  say "release.sh $ver --dry-run"
  [[ -f "$file" ]] || die "no notes file → scripts/publish.sh --init-notes $ver"
  # Stand-ins for what a human writes, only in the rehearsal's own clones,
  # so the dry run shows what else would stop: the engine's dated section
  # (the release promotes [Unreleased]) and the app's section on this engine.
  (cd "$work/jubarte" && promote_changelog "$ver" >/dev/null && release_adoption_rows >/dev/null \
    && docs=(CHANGELOG.md) && { [[ ! -d docs/adoption ]] || docs+=(docs/adoption); } \
    && git -c user.name=rehearsal -c user.email=rehearsal@localhost commit -q -m "docs(changelog): $ver (rehearsal)" -- "${docs[@]}" \
    && git push -q origin main)
  if [[ -f "$work/jubarte/jubarte-app/CHANGELOG.md" ]] \
     && ! grep -q "^## \[$ver\]" "$work/jubarte/jubarte-app/CHANGELOG.md"; then
    (cd "$work/jubarte/jubarte-app" \
      && printf '## [%s] - %s\n\nRehearsal stand-in: the app on the jubarte-redlines %s engine.\n\n' "$ver" "$(date +%F)" "$ver" > CHANGELOG.rehearsal \
      && awk 'NR == FNR { add = add $0 "\n"; next } !done && /^## \[/ { printf "%s", add; done = 1 } { print }' CHANGELOG.rehearsal CHANGELOG.md > CHANGELOG.tmp \
      && mv CHANGELOG.tmp CHANGELOG.md && rm CHANGELOG.rehearsal \
      && git -c user.name=rehearsal -c user.email=rehearsal@localhost commit -q -am "rehearsal: $ver section" \
      && rm -rf "$work/app-origin.git" && git init -q --bare "$work/app-origin.git" \
      && git remote set-url origin "$work/app-origin.git" \
      && git push -q origin "HEAD:$(git rev-parse --abbrev-ref HEAD)" && git fetch -q origin)
    step "rehearsal stand-in: the app's ## [$ver] section (write the real one in $APP_REPO)"
  fi
  # A dry run publishes nothing, so a new crate's token is not needed yet;
  # readiness above already reported it.
  NEW_CRATES=""
  run_release "$ver" "$work/jubarte" "$file" --dry-run "$@"
  say "App Store — what a release runs"
  step "build:  ENGINE_SRC=$UPSTREAM_URL jubarte-app/scripts/build-release-app.sh v$ver ${JUBARTE_APP_BUILD:-$HOME/Library/Caches/jubarte-release/app-v$ver}"
  step "upload: xcrun altool --upload-app -f …/Jubarte.pkg -t macos --apiKey <key_id> --apiIssuer <issuer_id>"
  step "then:   asc-build-status.sh until VALID; asc-new-version.py $ver --apply"
}

main() {
  local mode=release ver="" skip_app=0 skip_sync=0 pass=()
  while [[ "$#" -gt 0 ]]; do
    case "$1" in
      -h|--help) usage 0 ;;
      --check) mode=check ;;
      --rehearse) mode=rehearse ;;
      --init-notes) mode=init ;;
      --setup-mcp) mode=setup ;;
      --setup-github) mode=setup-github ;;
      --setup-signing) mode=setup-signing ;;
      --promote-changelog) mode=promote ;;
      --skip-app-store) skip_app=1 ;;
      --skip-upstream-sync) skip_sync=1 ;;
      -*) pass+=("$1") ;;
      *) if [[ -z "$ver" ]]; then ver=$1; else pass+=("$1"); fi ;;
    esac
    shift
  done
  [[ -z "$ver" ]] || valid_version "$ver" || die "VERSION must be X.Y.Z, got '$ver'"
  case "$mode" in
    check) readiness "$ver" "$skip_app" ;;
    init) [[ -n "$ver" ]] || usage 2; init_notes "$ver" ;;
    setup) setup_mcp ;;
    setup-github) setup_github ;;
    setup-signing) [[ -n "$ver" ]] || usage 2; setup_signing "$ver" ;;
    promote) [[ -n "$ver" ]] || usage 2; promote_changelog "$ver" ;;
    rehearse) [[ -n "$ver" ]] || usage 2; rehearse "$ver" ${pass[@]+"${pass[@]}"} ;;
    release)
      [[ -n "$ver" ]] || usage 2
      # release.sh --dry-run exits 0 having published nothing; the App Store
      # step after it would still run for real.
      local a
      for a in ${pass[@]+"${pass[@]}"}; do
        [[ "$a" != --dry-run ]] || die "--dry-run is not a release: scripts/publish.sh --rehearse $ver"
      done
      # release.sh reads and publishes jandira-tech/jubarte alone.
      [[ "$UPSTREAM" = jandira-tech/jubarte ]] && [[ "$UPSTREAM_URL" = https://github.com/jandira-tech/jubarte.git ]] \
        || die "a release goes to jandira-tech/jubarte, the repository release.sh publishes; unset JUBARTE_UPSTREAM and JUBARTE_UPSTREAM_URL"
      release "$ver" "$skip_app" "$skip_sync" ${pass[@]+"${pass[@]}"} ;;
  esac
}

# Sourced by scripts/test_publish_sh.py for its function tests.
if [[ "${BASH_SOURCE[0]}" = "$0" ]]; then
  main "$@"
fi
