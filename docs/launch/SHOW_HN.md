<!-- SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Show HN draft

Status: draft only. Do not submit. Resolve every `[DECIDE]` first.

## Title options

1. `Show HN: jubarte – a self-contained DOCX MCP server and Agent Skill`
2. `Show HN: tracked-change DOCX workflows from one Rust binary`
3. `Show HN: jubarte mcp – compare, edit and validate Word documents without an office automation stack`

`[DECIDE: title]`

## URL

`[DECIDE: public URL. Prefer the repository release page or a page that works without sign-in.]`

## Submission text

Hi HN,

I work on jubarte, an in-process DOCX engine. We are packaging it as one self-contained executable that runs as a stdio MCP server and as an Agent Skill folder.

The server command is `jubarte mcp --root DIR`. The root must be an absolute path. Files are resolved under that root, outputs need new paths, the server opens no network port, and it starts no child processes. The tools cover read, inspect, compare, edit as tracked changes, changes, accept, reject, validate, comments, scrub, diff, render, and a document view. [S4] [S5]

The skill is a folder named `jubarte/` with `SKILL.md` and references. The same text is embedded in the MCP server, so the folder and server describe the same workflow. There are full and slim packages. Full packages embed fonts. Slim packages leave PDF and PNG rendering to host fonts, but read, edit, compare, and validate work without them. [S5] [S14]

The engine writes native Word insertions, deletions, moves, and formatting changes. It does not automate Microsoft Word or LibreOffice. “Word-faithful” here is an engineering target measured against Microsoft Word behavior, not byte-for-byte identity, and the differences are documented. [S1] [S2] [S11]

For the 0.22.0 engine release, the repository carries scored evidence. On a fixed set of 600 redline pairs with Word PDFs as references, jubarte’s mean was 75.1364; Docxodus’s was 71.673 on the 543 pairs it scored. Four jubarte redlines were scored zero; the evidence spec defines `failures` as documents scored zero. On a fixed set of 860 conversion documents, jubarte’s mean was 79.3226; LibreOffice’s was 58.0667; no jubarte conversion in that sample scored zero. Those are engine numbers, not measurements of the MCP server or skill. [S6] [S7] [S8] [S9]

The known issues are public too: some mismatched-table shapes, one float-layout case, and CJK text in WebAssembly PDFs when no font is embedded. [S12]

I would value comments on the tool boundary, the skill packaging, and whether the release evidence is clear enough. `[DECIDE: submitter identity and whether to disclose affiliation in the first line.]`

## First comment

A few details that tend to come up:

- The MCP tool names are `docx_capabilities`, `docx_read`, `docx_compare`, `docx_edit_plan`, `docx_changes`, `docx_accept`, `docx_reject`, `docx_validate`, `docx_comments`, `docx_view`, and `docx_preview`. [S4]
- MCP Apps hosts get a card with paginated pages and Tracked/Original/Accepted views. Other hosts get text results. [S4]
- The example workflow under `examples/adoption/08-accept-reject` records 9 revisions; accept leaves no tracked changes and reject restores the original text. [S13]
- The first publication of the new crate needs a manual bootstrap because trusted publishing cannot create a new crate. One directory listing also needs partner allow-listing. `[DECIDE: confirm owner actions.] [S5]`

## Do not include in the submission

- No customer names, quotes, or user counts.
- No claim that the MCP server or skill has a benchmark score.
- No claim of byte-for-byte or page-for-page Word identity.
- No launch date until `[DECIDE]` is resolved.
