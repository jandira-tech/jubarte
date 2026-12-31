<!-- SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Social drafts

Status: draft only. Do not post. Resolve every `[DECIDE]` first.

Citation keys in brackets are for internal checking; remove them from the posted text.

## X thread

**Post 1**

jubarte now has a self-contained DOCX MCP server and Agent Skill.

One executable. One absolute root for files. Native tracked changes for compare and edit. No Python, Node, LibreOffice, pandoc, or Word process behind the server.

`jubarte mcp --root DIR` [S1] [S4] [S5]

`[DECIDE: link]`

**Post 2**

The server exposes the document work an agent actually needs: read paragraphs and comments, compare two DOCX files, apply an edit plan, list changes, accept or reject by ID or author, validate, and render pages. [S4]

**Post 3**

The skill ships as a folder named `jubarte/`: `SKILL.md`, references, and the bundled binary. Full packages embed fonts. Slim packages leave PDF and PNG fonts to the host, but read, edit, compare, and validate still work. [S5] [S14]

**Post 4**

On MCP Apps hosts, results can appear as a card with paginated pages and Tracked, Original, and Accepted views. Hosts without MCP Apps get the same text results. [S4]

**Post 5**

The 0.22.0 engine evidence: redline mean 75.1364 on 600 pairs against Docxodus 71.673 (Docxodus scored 543 of the 600 pairs); PDF mean 79.3226 on 860 documents against LibreOffice 58.0667. Word PDFs were the references. These are engine numbers, not MCP-server numbers. [S7] [S8] [S6]

**Post 6**

Limits are in the repo: Word-faithful is a target, not identity; known issues are listed; the first crate publication needs a manual bootstrap; one directory needs partner allow-listing.

Downloads and docs: `[DECIDE: link]` [S1] [S12] [S5]

## LinkedIn

**Headline**

A self-contained DOCX engine for agents

**Body**

jubarte is a DOCX engine that works without a Word automation stack. We have packaged it as a stdio MCP server and a self-contained Agent Skill.

The server runs as `jubarte mcp --root DIR`. It confines paths to that root, opens no network port, and starts no child process. An agent can compare two documents into native tracked changes, read paragraphs and comments, apply a checked edit plan, accept or reject changes, validate the result, and render pages. MCP Apps hosts can show a paginated document card; other hosts get text results. [S1] [S4] [S5]

For legal and legal-ops work, the useful part is the chain: compare, list each change by ID, resolve only the changes you name, and verify that the resolved text matches the expected version. The repository’s consulting-letter example records 9 revisions; its reject output restores the original text. [S13]

The 0.22.0 evidence is public. On 600 redline pairs scored against Word PDFs, jubarte’s mean was 75.1364 and Docxodus’s was 71.673 on the 543 pairs it scored, with 4 jubarte redlines scored zero. On 860 conversion documents, jubarte’s mean was 79.3226 and LibreOffice’s was 58.0667, with no jubarte conversion scored zero. Those numbers describe the engine, not the new packages. [S7] [S8] [S6] [S9]

Word-faithful remains an engineering target, not byte-for-byte identity. Known differences and open issues are documented in the repository. [S1] [S11] [S12]

`[DECIDE: link]`

## Bluesky

A three-post thread; each post stays under Bluesky's 300-character limit without its `[S#]` keys and with the link added to the last.

1/3 jubarte now ships its DOCX engine as a self-contained MCP server and Agent Skill.

2/3 One binary, an absolute file root, native tracked changes, validation, and a document card on MCP Apps hosts. No Python, Node, LibreOffice, pandoc, or Word process behind the server. [S1] [S4] [S5]

3/3 0.22.0 engine evidence: 600 redline pairs, mean 75.1364 vs Docxodus 71.673 (Docxodus scored 543 of the 600 pairs); 860 conversions, mean 79.3226 vs LibreOffice 58.0667. Word PDFs were references. Not MCP-server numbers. [S7] [S8] [S6]

`[DECIDE: link]`

## Mastodon

jubarte is a DOCX engine for agents. It now has a self-contained stdio MCP server and an Agent Skill folder.

The server takes an absolute root, writes new output paths under it, opens no network port, and starts no child process. Agents can compare documents into native tracked changes, resolve them, validate results, and render pages. [S4] [S5]

Full packages embed fonts. Slim packages do not; they still read, edit, compare, and validate, but PDF and PNG output needs host fonts. [S5]

0.22.0 engine evidence: 600 redline pairs and 860 conversion documents scored against Word PDFs. The results JSONs name the exact samples. [S7] [S8] [S9]

`[DECIDE: link]`
