<!-- SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Positioning: jubarte MCP server + self-contained Agent Skill

Status: draft only. Nothing in this kit is published, posted, or sent.

## One-line position

jubarte gives an agent a self-contained DOCX engine: read, compare, edit as tracked changes, accept, reject, validate, and render, behind one `jubarte mcp --root DIR` command and one Agent Skill folder. [S1] [S4] [S5]

## Who this is for

### Lawyers and legal-ops teams

You receive two versions of a Word document and need a review copy that keeps insertions, deletions, moves, formatting changes, and comments as native tracked changes. You want to check what changed, resolve changes by ID or author, and produce a clean copy without installing Word, LibreOffice, Python, or Node. [S1] [S2] [S14]

### Agent developers

You need a tool surface that an agent can call over stdio, with paths confined to a root directory, no network calls, and no child processes. You also need the agent to know the workflow, so the skill ships as text files beside the binary rather than as a long prompt you maintain yourself. [S4] [S5]

## The problem

DOCX work in agents usually splits across converters, scripting runtimes, and office suites. Each extra runtime is another install, another failure mode, and another place where a tracked change can be lost. jubarte keeps the workflow in one engine: compare, inspect, edit, resolve, validate, and render. [S1] [S2]

The MCP server exposes that engine as tools. The Agent Skill tells the host when to use them and how to verify the result. Full packages embed fonts; slim packages leave fonts to the host but still read, edit, compare, and validate without them. [S5]

## What to say

1. **One engine, one boundary.** The planned server is one executable at `jubarte mcp --root DIR`. Every path stays under that root; writes need a new output path; the server opens no network port and starts no child process. [S5] [S4]
2. **Native tracked changes, not a text dump.** Compare writes Word insertions, deletions, moves, and formatting changes into the DOCX. Changes can be listed and resolved by ID, author, or kind. [S1] [S2]
3. **An agent can check its own work.** `changes`, `validate`, `diff`, and `accept`/`reject` are part of the same tool set, so the agent can verify that accept and reject reconstruct the expected sides. [S2] [S4] [S13]
4. **A card when the host supports it.** MCP Apps hosts show paginated pages with Tracked, Original, and Accepted views, discussion threads, and change counts. Hosts without MCP Apps get the same text results. [S4]
5. **Measured, with limits stated.** The 0.22.0 release evidence scores redlines on 600 pairs and PDF conversion on 860 documents, with Word PDFs as references. The scores are engine evidence, not a measurement of the new MCP server or skill package. [S6] [S7] [S8] [S9]

## What not to say

- Do not say “byte-identical to Word.” The repository explicitly says Word-faithful is an engineering target, not identity. [S1]
- Do not say “no Word anywhere.” The engine does not launch Word; a reviewer may still open the DOCX in their normal review tool. [S2]
- Do not say the skill or MCP server has a benchmark score. Only the engine release has scored evidence. [S9]
- Do not say “installs everywhere.” A valid package is not an accepted listing; marketplace and directory acceptance are separate decisions. [S5]
- Do not say slim renders PDFs and PNGs without fonts. It does not; that path needs host fonts. [S5]

## Proof points, with their honest scope

| Claim | Scope | Source |
| --- | --- | --- |
| Native tracked changes, clean copies, validation, PDF and PNG from one engine | Engine capability | [S1] [S2] |
| Redline mean 75.1364 against Docxodus 71.673 on the 543 of those pairs it completed; 4 scored-zero redlines | jubarte 0.22.0 engine, Word PDF references | [S7] [S6] |
| PDF mean 79.3226 against LibreOffice 58.0667 on 860 documents; 0 scored-zero conversions | jubarte 0.22.0 engine, Word PDF references | [S8] [S6] |
| Existing install added 36 MB to a fresh container, with a 14 MB download | jubarte 0.11.2, measured on 2026-10-04; not the new skill package | [S10] |
| Slim total budget of at most 16,146,432 bytes (the protocol ceiling is 16,777,216) | Plan limit for the new package, not a measured artifact | [S5] |
| The example redline has 9 revisions and reject restores the original text | One checked example, not a benchmark | [S13] |

## Message hierarchy

**Primary:** Give your agent a DOCX engine that keeps tracked changes intact.

**Secondary:** Use it as a stdio MCP server, as a self-contained Agent Skill folder, or both.

**Tertiary:** The engine already ships under Apache-2.0 with scored evidence and documented Word differences. [S1] [S6] [S7] [S8] [S11]

## Voice

Use short, concrete sentences. Name the command or file. State the limit next to the claim. Avoid hype language, customer quotes, user counts, and invented dates.

## Reusable copy blocks

### Short

> A self-contained DOCX engine for agents. Compare two Word documents into native tracked changes, list and resolve changes, validate the result, and render pages. Run it as `jubarte mcp --root DIR` or from one Agent Skill folder. [S1] [S4] [S5]

### Medium

> jubarte puts read, compare, edit, accept, reject, validate, and render behind one stdio MCP server and one Agent Skill. The server confines paths to an absolute root, opens no network port, and starts no child processes. MCP Apps hosts can show a paginated document card; other hosts get text results. Full packages embed fonts; slim packages use host fonts for PDF and PNG output. [S4] [S5] [S14]

### For legal ops

> You do not need an office automation stack to review a changed contract. Give your agent the two DOCX files and the jubarte skill. It can produce a redline with native tracked changes, list each change by ID, accept or reject the ones you name, and check that the resolved text matches the expected version. [S1] [S2] [S4] [S13]

## Open decisions

- `[DECIDE]` Public download URLs, artifact names, and the exact release date.
- `[DECIDE]` Whether launch host snippets use the binary directly everywhere, or whether some listings still show `uvx`; older instructions showed `uvx`; the native installation guide now calls the bundled binary. [S3] [S5]
- `[DECIDE]` Which launch channel goes first, and who owns each listing.
- `[DECIDE]` The first publication path for the new `jubarte-mcp` crate: trusted publishing cannot create a new crate, so a manual short-lived bootstrap is needed. [S5]

## Local package evidence

Layer 7 measured macOS arm64 slim at **14,360,646 extracted bytes**, **14,264,672 executable bytes**, with **1,785,786 bytes of total headroom**. These local observations do not establish sizes for other targets or a future tag. Full measured 22,873,718 extracted bytes and is exempt from the byte ceiling; the 512-file limit still applies. [S16]
