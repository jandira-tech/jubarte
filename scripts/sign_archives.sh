#!/usr/bin/env bash

# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
#
# SPDX-License-Identifier: Apache-2.0

# Sign the release archives in DIST in place with zipsign, and check each
# against every public key in KEYS (docs/SELF_UPDATE.md, "Signed releases").
# release.yml's `sign` job runs it; it runs the same on a maintainer's
# machine with a throwaway key.
#
#   ZIPSIGN_PRIVATE_KEY=<base64 key per line> scripts/sign_archives.sh DIST KEYS
#
# `zipsign` must already be on PATH: this script installs nothing, so no
# registry code runs on the machine that holds the key. The secret holds one
# base64 private key per line (two while keys rotate). Without it the
# archives stay unsigned (checksum only) until a public key is committed
# under KEYS; from then on every release must be signed, and a missing
# secret fails the release.

set -euo pipefail
shopt -s nullglob

if [[ "$#" -ne 2 ]]; then
  echo "usage: ZIPSIGN_PRIVATE_KEY=... $0 DIST KEYS" >&2
  exit 2
fi
dist="$1"
keys_dir="$2"

pubs=("$keys_dir"/*.pub)
if [[ -z "${ZIPSIGN_PRIVATE_KEY:-}" ]]; then
  if [[ "${#pubs[@]}" -gt 0 ]]; then
    echo "::error::$keys_dir/ holds a release public key but the ZIPSIGN_PRIVATE_KEY secret is not set; signed-era binaries would refuse this release"
    exit 1
  fi
  echo "ZIPSIGN_PRIVATE_KEY is not set: the archives stay unsigned (checksum only)."
  exit 0
fi
command -v zipsign >/dev/null || {
  echo "::error::zipsign is not on PATH"
  exit 1
}

keydir="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/zipsign.XXXXXX")"
# Keep the exit status: bash 3.2 (macOS) otherwise exits with the trap's.
cleanup() {
  local rc=$?
  rm -rf "$keydir"
  exit "$rc"
}
trap cleanup EXIT
n=0
while IFS= read -r line || [[ -n "$line" ]]; do
  line="${line//[$'\t\r ']/}"
  [[ -n "$line" ]] || continue
  n=$((n + 1))
  printf '%s' "$line" | base64 -d > "$keydir/key$n"
  if [[ "$(wc -c < "$keydir/key$n" | tr -d ' ')" -ne 64 ]]; then
    echo "::error::line $n of ZIPSIGN_PRIVATE_KEY is not one base64 zipsign private key (64 bytes)"
    exit 1
  fi
done <<< "$ZIPSIGN_PRIVATE_KEY"
if [[ "$n" -eq 0 ]]; then
  echo "::error::ZIPSIGN_PRIVATE_KEY holds no key (only whitespace)"
  exit 1
fi
keys=("$keydir"/key*)
archives=("$dist"/jubarte-*.tar.gz "$dist"/jubarte-*.zip)
if [[ "${#archives[@]}" -eq 0 ]]; then
  echo "::error::no release archives in $dist/ to sign"
  exit 1
fi
for a in "${archives[@]}"; do
  case "$a" in
    *.tar.gz) kind=tar ;;
    *.zip) kind=zip ;;
  esac
  # In place, no --context: the context is the file name, which is the
  # asset name the updater checks.
  zipsign sign "$kind" "$a" "${keys[@]}"
  # Every committed public key must accept every archive, so a secret that
  # does not match KEYS stops the release here.
  # ${a[@]+...}: bash 3.2 treats an empty array as unset under `set -u`.
  for pub in ${pubs[@]+"${pubs[@]}"}; do
    zipsign verify "$kind" "$a" "$pub"
  done
  echo "signed ${a#"$dist"/}"
done
