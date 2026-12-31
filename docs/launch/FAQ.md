<!-- SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# FAQ

Status: draft only. Nothing here is published. Resolve every `[DECIDE]` before using this copy in public.

Bracketed keys such as `[S4]` are internal citations. Remove them from public copy; keep the facts they support.

## Product

### What is jubarte?

jubarte is a DOCX engine. It compares two Word documents into native tracked changes, reads paragraphs and comments by ID, applies checked edit plans, accepts or rejects changes, validates output, and renders PDF or PNG pages. The launch packages expose it as one stdio MCP server and one Agent Skill folder. [S1] [S2] [S4] [S5]

### Does it automate Microsoft Word?

No. The engine reads and writes DOCX directly. “Word-faithful” is an engineering target, not byte-for-byte or page-for-page identity, and jubarte is not affiliated with Microsoft. [S1]

### Do I need Python, Node, LibreOffice, pandoc, or Word for the server?

No. The planned server is one executable invoked as `jubarte mcp --root DIR`. It calls library APIs and starts no child processes. The full skill package embeds fonts; the slim package uses host fonts for PDF and PNG rendering, while read, edit, compare, and validate still work without them. [S1] [S2] [S5]

### What does the MCP server expose?

Read tools such as `docx_capabilities`, `docx_read`, `docx_changes`, `docx_comments_list`; compare and edit tools such as `docx_compare` and `docx_edit_plan`; comment writing with `docx_comments`; resolution tools `docx_accept` and `docx_reject`; validation and rendering tools; and card tools `docx_view` and `docx_preview`. The current tool contract is documented in `docs/adoption/mcp.md`. [S4]

### What is the MCP Apps card?

On hosts that support MCP Apps, results can show as a paginated document card with Tracked, Original, and Accepted views, discussion threads, and change counts. Hosts without MCP Apps support get the same text results. The launch plan embeds the built card in both full and slim packages. [S4] [S5]

### Can the agent edit a named clause and keep it as a tracked change?

Yes. The skill describes exact edit plans and tracked-change output. The server exposes `docx_edit_plan` with a source-hash-bound plan and a new output path. It writes a redline DOCX and returns a checked plan report. Use `docx_accept` for a clean copy and `docx_diff` for a paragraph patch. [S2] [S4] [S14]

### How does the user know the redline is correct?

List changes, accept or reject by ID, author, or kind, then run validation and a text diff. The checked consulting-letter example records 9 revisions; `jubarte changes` lists no changes in the accepted files, and `jubarte reject` returns the original text exactly. [S4] [S13]

### Is output identical to Word?

No. Word-faithful is a target. The repository documents cases where Word keeps pre-existing tracked changes as history while jubarte accepts them first, so jubarte can guarantee `accept(redline) ≡ B` and `reject(redline) ≡ A`. It also documents Word-mode rendering behaviors that can hide a revision or a comment. [S1] [S11]

### Where are the limits?

`KNOWN_ISSUES.md` lists open items, including mismatched-table parity, one float-layout case, and CJK text in WebAssembly PDFs when a font is not embedded. `WORD_DIFFERENCES.md` records where the engine deliberately differs from Word. [S11] [S12]

## Packaging and installation

### What is in a skill package?

A folder named `jubarte/` with `SKILL.md`, references, and the bundled binary at `bin/jubarte[.exe]`. The same text is used for the folder and MCP delivery. The existing repository skill is named `jubarte-documents`; the new one is named `jubarte`. `[DECIDE: migration notes for existing users.]` [S5] [S14]

### What is the difference between full and slim?

Full packages build with embedded fonts on by default. Slim packages build without embedded fonts and must use host fonts for PDF and PNG rendering. Reading, editing, comparing, and validating work in slim without host fonts. A font-less render is planned to fail with a typed `FONT_UNAVAILABLE` before anything is published. [S5]

### Does slim have a size limit?

Its enforced budget is: executable at or below 15,728,640 bytes, `SKILL.md` at or below 24,576 bytes and under 500 lines, references at or below 262,144 bytes, notices and manifests at or below 131,072 bytes, total at or below 16,146,432 bytes, and at most 128 files. `[DECIDE: publish measured artifact sizes only after the packages are built.]` [S5]

### Which platforms are planned?

macos-aarch64, macos-x86_64, linux-musl-x86_64, linux-musl-aarch64, and windows-x86_64. `[DECIDE: confirm which targets have release artifacts at launch.]` [S5]

### Why did older instructions show `uvx`?

The older README documented the Python adapter. The native installation guide now uses the bundled binary directly; host installation still needs release validation. `[DECIDE: final install command per host.]` [S3] [S5]

## Security and operations

### How are files confined?

`--root` is required and absolute. Paths are resolved relative to that root. The plan rejects traversal, absolute paths, escaping symlinks, junctions, special files, and aliases. Writes need an explicit new output path; the MCP server does not overwrite through a tool call. [S4] [S5]

### Does the server use the network or spawn processes?

No. The plan states no network and no child processes, and no font-index writes in server mode. One heavy job runs at a time behind a bounded queue; cancellation before commit prevents publication. [S5]

### Are read tools marked read-only?

Yes. The current MCP contract marks read paths as read-only so hosts can approve writes separately. [S4]

## Evidence

### What do the benchmark numbers cover?

The 0.22.0 release evidence scores redlines on 600 pairs and conversion on 860 documents, with Word PDFs as references. Redline mean was 75.1364 for jubarte and 71.673 for Docxodus on the 543 pairs it scored, with 4 jubarte failures. Conversion mean was 79.3226 for jubarte and 58.0667 for LibreOffice, with no jubarte failures. `failures` means documents scored zero. These are engine numbers, not MCP server or skill numbers. [S6] [S7] [S8] [S9]

### Are the samples fully consistent?

The release evidence spec describes the redline and conversion samples as 600-item samples, but the 0.22.0 conversion results JSON records `sample.n = 860`. Use the results JSON for the scored count and say what it measures. `[DECIDE: whether to call out this discrepancy in public copy.]` [S6] [S8]

### What does a failure mean?

A missing output, or output Word cannot open or convert, scores zero. The evidence spec defines `failures` as documents scored zero. [S6] [S15]

### Can you claim a speed improvement?

No. This kit makes no speed claim. Fidelity gates precede speed claims in the repository rules. [S15]

## Availability and blockers

### Where can people get it?

`[DECIDE: public download URLs, MCP Registry entry, and skill listing.]` The repository is `jandira-tech/jubarte`, and the issue tracker is linked from the README. [S1]

### What is still blocked?

Crates.io trusted publishing cannot create a new crate, so the first publication of `jubarte-mcp` needs a manual, short-lived bootstrap. The OpenAI local-MCP directory needs partner allow-listing. Slim needs host fonts to render PDFs and PNGs. `[DECIDE: owner and timing for each action.]` [S5]

### Has anything been posted or submitted?

No. This file is part of a draft-only kit. No community post, listing, manifest, contact, or release action has been performed.

## Local package evidence

Layer 7 measured macOS arm64 slim at **14,360,646 extracted bytes**, **14,264,672 executable bytes**, with **1,785,786 bytes of total headroom**. These local observations do not establish sizes for other targets or a future tag. Full measured 22,873,718 extracted bytes and is exempt from the byte ceiling; the 512-file limit still applies. [S16]

MCP Registry installation is pending until the owner configures three
repository variables and OIDC publishing: `MCP_REGISTRY_NAMESPACE`,
`MCP_PUBLISHER_VERSION` (the pinned `mcp-publisher` release, as `vX.Y.Z`) and
`MCP_PUBLISHER_SHA256` (that archive's 64-character lowercase SHA-256). With
the namespace unset, the release skips Registry publication with a warning;
with the namespace set and either pin missing or malformed, the Registry job
fails. Direct release downloads work either way.
