<!--
SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC

SPDX-License-Identifier: Apache-2.0
-->

# Handoff: the jubarte skill stack (2026-11-29)

State of the work that adds the `jubarte mcp` server, the self-contained
`jubarte` skill (full and slim), the MCP Apps card, the market packages and
the launch kit. Tracking issue: arthrod/jubarte#203. Everything lives on
the fork `arthrod/jubarte`; nothing has landed on `jandira-tech/jubarte`
and nothing has been published.

## The stack

One plan, one stack, one layer per PR. Each PR's base is the layer below,
so its diff is that layer alone.

| Layer | Branch | PR | Layer issue |
|---|---|---|---|
| 1 mcp-crate | `skill/mcp-crate` | #287 | #195 |
| 2 fonts | `skill/fonts` | #288 | #196 |
| 3 confinement | `skill/confinement` | #289 | #197 |
| 4 tools | `skill/tools` | #290 | #198 |
| 5 skill-mcp | `skill/skill-mcp` | #291 | #199 |
| 6 skill-ui | `skill/skill-ui` | #292 | #200 |
| 7 package | `skill/package` | #293 | #201 |
| 8 release | `skill/release` | #294 | #202 |

Every layer contains the one below it (fixed by merging forward, no
force-push). Fixes found after layer 6 were made on `skill/release` only, so
the top layer is the complete state; merge it down the stack, or land the
stack top-first, never cherry-pick a lower layer alone.

## What was built

- `crates/jubarte-mcp`: the MCP server (rmcp 3.12), stdio, behind the
  root `mcp` feature; `jubarte mcp --root DIR`.
- The Agent Skills extension (`io.modelcontextprotocol/skills`): the server
  serves the skill it ships with.
- `docx_*` tools over the library APIs, with root confinement, safe
  publication, one job slot, cancellation and size limits.
- MCP Apps card `ui://jubarte/document.html`
  (`crates/jubarte-mcp/assets/document.html.gz`, pinned by
  `scripts/sync_ui_card.py`, cap 2,097,152 gzip bytes; now 2,046,817).
  `docx_view` returns the `docx_read` markup to the model, optional
  Word-style PNG pages (5 per call at most), and shows 1 to 3 documents
  side by side (#272, #273).
- Packages: full and slim skill ZIPs, Claude Code plugin wrappers, MCPB
  bundles, MCP Registry records, `.claude-plugin/marketplace.json`, Gemini
  extension. `scripts/package_skill.py`, `scripts/check_skill_package.py`,
  `scripts/gen_market_manifests.py`, `scripts/check_skill_release.py`.
- Slim budget: 16,146,432 bytes total, 128 files (every variant keeps the
  protocol's 512-file limit). macOS arm64 slim has
  1,730,573 bytes of headroom with the current card. Full has no byte
  ceiling (#270) but keeps the file limit and a 64 MiB decompression bound.
- Release: skill build and attestation jobs in `.github/workflows/release.yml`,
  `scripts/build_skill.sh`. Skill, plugin and MCPB assets are attested
  (`gh attestation verify`), not zipsigned; CLI archives are zipsigned.
- Launch kit (not published): `docs/launch/`.

## Review findings, all fixed on `skill/release`

#270, #271, #274, #275-#283 (layer 8 review), #284-#286 (review of #272 and
#273), #295 (Claude Code plugin validator: icon, one-step install line).
Each issue has a comment naming its fix commit. Pushed back: layer 8
finding 7 (Registry publication skips with a warning when unconfigured; see
#202).

CI on #294 found ten more, each filed and fixed on `skill/release`:

- From the stack: #296 (curve25519-dalek 5.1.0, RUSTSEC-2026-0620), #297
  (doctor JSON test needs `cli`), #298 (sdist: `it_mcp` gated in the file,
  not `[[test]]`; the binding lockfile), #299 (runner checks resolve the
  release `skill` job's computed matrix), #301 (no `--offline` in the
  network tripwire's `cargo tree --target all`; no `#[tokio::test]` in
  `jubarte-mcp`), #302 (bump-version fixtures carry both SKILL.md copies),
  #303 (card picture-loader test resolves inside `act`).
- Older than the stack, on main too (main's CI runs were cancelled): #300
  (md_fixed_point views after #128), #304 (`cargo doc -D warnings`: private
  intra-doc links in the word-windows compare code), #305 (`check_links`
  skips the vendored premirror README).

The serious one was #275: the skill assets' names contained the
`self-update` target token (`macos-aarch64`), and `self_update` picks the
first asset whose name contains it. They are now named
`...-macos.aarch64.zip`; `test_integration_only_cli_archives_match_every_self_update_token`
pins it.

## Verification so far (local, top layer)

- `cargo nextest run --features mcp --test it_mcp`: 115 passed.
- `cargo nextest run -p jubarte-mcp`: 33 passed.
- `jubarte-mcp-ui`: `pnpm test` 288 passed.
- Packaging and release script tests: 723 passed.
- `cargo fmt --check`, `cargo clippy --features mcp -- -D warnings`,
  `actionlint`, and the `--check` modes of `gen_market_manifests.py`,
  `sync_ui_card.py`, `sync_skill.py`, `library_readmes.py`,
  `sync_license_files.py`: clean.
- `claude plugin validate` on both plugin wrappers and the marketplace:
  passed (warnings fixed by #295; re-run it on rebuilt wrappers).
- `mcpb info` opens both MCPBs (unsigned by design; attested in release).

CI: the fork's Linux jobs wait for `vars.LINUX_RUNNER || 'self-hosted'`
and the fork has no self-hosted runner. `LINUX_RUNNER=ubuntu-latest` was set
on arthrod/jubarte on 2026-11-29 and CI was re-run on #294. At 91b612381
(after #296-#305) no job had failed; the test matrix, coverage, MSRV,
fmt + clippy, npm and fuzz jobs were still running at the 10-minute cap. CI is only
awaited on the top layer; the lower layers' runs were cancelled.

## Open, needs the owner

1. Read the rest of CI on #294 (91b612381) and fix what it finds.
2. MCP Registry: set `MCP_REGISTRY_NAMESPACE`, `MCP_PUBLISHER_VERSION`,
   `MCP_PUBLISHER_SHA256` (and OIDC publishing) to publish the records.
3. crates.io: first publish of `jubarte-mcp` and its trusted publisher.
4. OpenAI listing: allow-listing step before submission.
5. Land on `jandira-tech/jubarte` through `land/<date>`, one commit per
   fork PR, then close jandira #2552, #2553, #2556 and resync the fork.
6. After landing, resync `jubarte-mcp-ui/src/desk/styles.css` (left
   pending from earlier work).
7. The marketing blitz in `docs/launch/` is drafted only: no post, no
   submission, no outreach has been made.

## Scratch

Plans, prompts, agent reports and review findings are under the main
checkout's `.scratch/skill-plan/` (`runs/L*-report.md`,
`runs/L*-review-findings.md`); built artifacts under
`.scratch/l8-fix/dist/` of this worktree. Neither is committed.
