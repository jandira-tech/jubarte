<!-- SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Product Hunt draft

Status: draft only. Do not submit. Resolve every `[DECIDE]` first.

## Name

jubarte MCP + Agent Skill

`[DECIDE: final listing name]`

## Tagline options

1. Tracked-change DOCX work for your agent
2. One self-contained DOCX engine for agents
3. Compare, edit, and validate Word documents without an office automation stack

`[DECIDE: tagline]`

## Short description

jubarte gives agents one executable for Word document review: compare two DOCX files into native tracked changes, list and resolve changes, validate the result, and render pages. Run it as a stdio MCP server with an absolute file root, or use the self-contained Agent Skill folder. [S1] [S4] [S5]

## Long description

Most DOCX agent workflows depend on a converter, a scripting runtime, and an office suite. jubarte puts the review work in one binary.

The server runs as `jubarte mcp --root DIR`. It confines paths to that root, writes new output paths, opens no network port, and starts no child process. Agents can read paragraphs by ID, compare documents into native tracked changes, apply checked edit plans, accept or reject changes, validate results, and render PDF or PNG pages. MCP Apps hosts can show a paginated document card with Tracked, Original, and Accepted views; other hosts get text results. [S1] [S2] [S4]

The Agent Skill bundles `SKILL.md`, references, and the binary. Full packages embed fonts. Slim packages leave PDF and PNG rendering to host fonts, while read, edit, compare, and validate still work. [S5] [S14]

The 0.22.0 engine evidence is in the repository: redline mean 75.1364 on 600 pairs and PDF mean 79.3226 on 860 documents, both scored against Word PDFs. Those numbers describe the engine, not the new packages. Word-faithful is an engineering target, not byte-for-byte identity. [S6] [S7] [S8] [S1]

`[DECIDE: launch URL and gallery link]`

## Topics

`[DECIDE: choose from the live Product Hunt topic list. Candidate themes: Developer Tools, Productivity, Legal Tech, Artificial Intelligence, Open Source.]`

## Gallery plan

1. **Cover:** the one-line position: “Tracked-change DOCX work for your agent.” Show the `jubarte mcp --root DIR` command and a redline card.
2. **Tool surface:** the tool names grouped as read, compare/edit, resolve, validate, and render. [S4]
3. **Root boundary:** an absolute root, new output paths, no network, no child processes. [S4] [S5]
4. **Legal workflow:** compare → list changes → accept selected changes → validate → clean copy. [S2] [S13]
5. **Evidence:** the 600-pair and 860-document numbers with the explicit note that they are engine evidence. [S7] [S8] [S9]
6. **Limits:** Word-faithful is a target, slim font behavior, and the link to known issues. [S1] [S5] [S12]

`[DECIDE: image files and alt text owner]`

## Maker comment

Hello Product Hunt,

I work on jubarte. We built an in-process DOCX engine because document review in agents kept picking up extra runtimes and losing tracked-change detail.

This launch packages that engine in two ways: a stdio MCP server with one absolute file root, and a self-contained Agent Skill folder. The server calls library APIs directly; it does not launch Word, LibreOffice, Python, or Node. [S1] [S4] [S5]

The workflow we would like people to try is simple: give the agent two versions of a DOCX, ask for a tracked-change redline, ask it to list changes by ID, accept or reject only the ones you name, then validate the result. [S2] [S4] [S13]

The release evidence and known issues are public. The benchmark numbers are for the engine release, not the MCP server or skill. We will answer questions about the boundary, the per-release package sizes, and the Word differences. `[DECIDE: confirm who is answering and when.] [S7] [S8] [S9] [S11] [S12]`

## Do not include

- No testimonials, customer names, user counts, or invented dates.
- No claim that the server or skill has its own benchmark.
- No claim of Word identity.
- No publish or contact action before `[DECIDE]` is resolved.
