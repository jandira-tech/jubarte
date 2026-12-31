<!-- SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Launch post

Status: draft only. Do not publish until every `[DECIDE]` is resolved.

## A self-contained DOCX engine for your agent

You can now give an agent one executable for Word document review: compare two DOCX files into native tracked changes, read paragraphs by ID, apply an edit plan, accept or reject changes, validate the result, and render pages. That engine is available as a stdio MCP server through `jubarte mcp --root DIR` and as an Agent Skill folder with the instructions beside the binary. `[DECIDE: release date, download URLs, and artifact names]` [S1] [S4] [S5]

The point is one place to do the work and one boundary for files. The server reads and writes under an absolute root. It opens no network port, starts no child process, and writes new paths instead of silent overwrites. [S4] [S5]

## What the agent can do

With the skill or the MCP tools, an agent can:

- compare an original and a revised DOCX into a redline with native Word insertions, deletions, moves, and formatting changes; [S1] [S4]
- read the document as addressable paragraphs, changes, and comments; [S4] [S14]
- apply a checked edit plan, or accept and reject changes by ID, author, or kind; [S1] [S2] [S4]
- run validation and text diffs to check that accept and reject reconstruct the expected versions; [S2] [S4] [S13]
- render PDF and PNG pages from jubarte’s own layout engine. [S1] [S2]

On hosts with MCP Apps support, results can appear as a document card: paginated pages, Tracked/Original/Accepted views, discussions, and change counts. Hosts without that support get the same text results. [S4]

## Quickstart: legal review

Use this when you have `original.docx` and `revised.docx` in one folder.

1. Download the full or slim skill package for your platform and unzip it. `[DECIDE: public download location]`
2. Point your agent at the folder that contains the unzipped skill and the two documents.
3. Ask: “Use the jubarte skill. Compare `original.docx` with `revised.docx`, list the tracked changes, then accept only the fee changes and write `reviewed.docx`.”
4. Ask: “Validate `reviewed.docx` and list the tracked changes it still has.” The list shows the non-fee changes, still tracked for review. (A text diff of `revised.docx` against `reviewed.docx` would not: the diff compares the documents with their tracked changes accepted, so the two read the same.)

The result is `reviewed.docx`, which takes the fee changes and keeps every other change tracked for review. Ask for `accept` on it once the rest is agreed to get a clean copy under a name you give. The example workflow in the repository uses a short consulting letter: the compare records 9 revisions, accepting all of them leaves no tracked changes, and rejecting all of them restores the original text. [S13]

You do not need Python, Node, LibreOffice, pandoc, or a Word process running behind the server. The engine is a single binary. [S1] [S2] [S5]

## Quickstart: agent developer

Use this when you want the tool surface directly.

```sh
"$JUBARTE_BINARY" mcp --root "$DOCUMENT_ROOT"
```

A stdio host can start that command itself. Read tools are marked read-only; write tools create new files under the root. The tool set covers capabilities, text and inspection, compare, edit plans, changes, comments, audit, accept, reject, validate, rendering, and document cards. [S4]

The skill is a folder named `jubarte/` with `SKILL.md` and references. The same text is embedded in the MCP server, so the folder and the server tell the agent the same workflow. Full packages embed fonts. Slim packages do not: reading, editing, comparing, and validating still work, while PDF and PNG rendering needs fonts on the host. [S5] [S14]

`[DECIDE: exact host config snippets for Claude Code, Codex, Gemini CLI, Claude Desktop, VS Code, ChatGPT, and any other launch host.]`

## What the numbers mean

The 0.22.0 release evidence is public. On 600 redline pairs scored against Word PDFs, jubarte’s mean was 75.1364 and Docxodus’s was 71.673 on the 543 pairs it scored; 4 jubarte redlines scored zero. On 860 DOCX-to-PDF conversions, jubarte’s mean was 79.3226 and LibreOffice’s was 58.0667; no jubarte conversion scored zero. The spec defines `failures` as documents scored zero. These numbers describe the engine, not the MCP server or skill. Missing outputs score zero, and each result file names its exact sample. [S6] [S7] [S8] [S9]

## Boundaries we state plainly

“Word-faithful” is an engineering target, not a promise of byte-for-byte or page-for-page identity. jubarte is not affiliated with Microsoft. [S1]

The repository documents where behavior differs. If inputs already contain tracked changes, Word keeps them as history while jubarte accepts them first and compares accepted documents, so accept(redline) equals the revised input and reject(redline) equals the original. Word-mode rendering also copies some Word behaviors that can hide a revision or a comment; the conventional style does not. Treat any renderer, including ours, as a working copy, not final legal review. [S11]

Known open issues include table shape parity for some mismatched tables, one float-layout case, and CJK text in WebAssembly PDFs when no font is embedded. They are listed in `KNOWN_ISSUES.md`, not hidden in launch copy. [S12]

The new server also has work outside this copy: the first publication of the new crate needs a short-lived manual bootstrap because trusted publishing cannot create a new crate, and one directory listing needs partner allow-listing. `[DECIDE: confirm both owner actions before launch.]` [S5]

## Why ship the skill with the server

A tool list says what an agent can call. A skill says when to call it, what to verify, and which files to hand back. The jubarte skill carries task tables and guardrails for the same workflow, so the instructions and executable travel together. [S14] [S5]

## Get it

`[DECIDE: link to downloads, repository release, MCP Registry entry, and skill listing.]`

jubarte is Apache-2.0. The engine and its release evidence are in `jandira-tech/jubarte`. [S1] [S9]

If you hit a DOCX that jubarte mishandles, report the file and the command in the public issue tracker. Concrete failing documents are more useful than adjectives. [S1]

## Draft status

This post is a draft. No publish date, link, contact, or community post has been set.

## Local package evidence

Layer 7 measured macOS arm64 slim at **14,360,646 extracted bytes**, **14,264,672 executable bytes**, with **1,785,786 bytes of total headroom**. These local observations do not establish sizes for other targets or a future tag. Full measured 22,873,718 extracted bytes and is exempt from the byte ceiling; the 512-file limit still applies. [S16]

MCP Registry installation is pending until the owner configures three
repository variables and OIDC publishing: `MCP_REGISTRY_NAMESPACE`,
`MCP_PUBLISHER_VERSION` (the pinned `mcp-publisher` release, as `vX.Y.Z`) and
`MCP_PUBLISHER_SHA256` (that archive's 64-character lowercase SHA-256). With
the namespace unset, the release skips Registry publication with a warning;
with the namespace set and either pin missing or malformed, the Registry job
fails. Direct release downloads work either way.

Set `JUBARTE_BINARY` to the bundled executable and `DOCUMENT_ROOT` to an
existing absolute document directory before running the command.
