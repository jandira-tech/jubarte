<!-- SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Reddit drafts and rule notes

Status: draft only. Do not post, contact moderators, or create accounts. Resolve every `[DECIDE]` first.

## Rule lookup notes

I looked up the rules before drafting. Direct automated retrieval of the rule pages was blocked for three communities, so those entries record what an official search snippet or an indexed third-party summary said, with confidence and a verification step. Rules can change; moderators have the final say. `[DECIDE: verify each rule in a real browser before any post.]`

| Community | What I could read | Relevant rule text | Confidence |
| --- | --- | --- | --- |
| r/ClaudeAI | Official rules page blocked to automated fetch; third-party summary at `https://www.threadotter.com/subreddit-rules/claudeai`, which points back to `https://www.reddit.com/r/claudeai/about/rules` | “Promotion is allowed only with moderator permission (or inside designated threads).” The summary also says links are permitted. | Medium. Treat mod permission as required. |
| r/LocalLLaMA | Official search result for `https://www.reddit.com/r/LocalLLaMA/wiki/index` | “Limit Self-Promotion.” The snippet also says affiliation must be disclosed. | Medium. Verify the full rule in a browser. |
| r/legaltech | Direct scrape of `https://www.reddit.com/mod/legaltech/rules/` succeeded | “Posts promoting a product, service, or company are not allowed, such as ‘looking for beta testers’ thinly veiled case studies, and open-source/free projects.” Exceptions listed: the weekly self-promotion thread, paid research opportunities, vendor whitepapers, and mod-approved vendor AMAs. | High for the scraped page. |
| r/rust | Official search result for `https://www.reddit.com/r/rust/wiki/rules` | “Self-promotion is allowed, but only within limits. When submitting links to content that you yourself have been involved in creating, please limit yourself …” | Medium. Verify the full rule in a browser. |

These are external rule sources, not product-evidence sources. Product numbers in the drafts cite `SOURCES.md`.

---

## r/ClaudeAI

**Fit:** Promotion appears gated. Draft a modmail first. Post only if approved. Use a short, first-person showcase without a link in the title. `[DECIDE: modmail approval before posting.]`

### Modmail draft

> Hello mods, I work on jubarte. We have packaged our DOCX engine as a self-contained stdio MCP server and an Agent Skill folder. I would like to post a short technical showcase: what the tools are, how the root boundary works, and where the limits are documented. I am not asking for a product promotion thread. May I post it? Happy to adjust the title or move it to a designated thread.

### Post draft, if approved

**Title**

> jubarte mcp: a stdio server for tracked-change DOCX work

**Body**

I work on jubarte. We now package it as one executable that runs as `jubarte mcp --root DIR` and as an Agent Skill folder.

The server confines paths to an absolute root, opens no network port, and starts no child process. The tools cover read, compare, edit as tracked changes, accept, reject, validate, comments, audit, and render. On hosts with MCP Apps support, results can show as a document card; other hosts get text results. [S4] [S5]

The skill carries the workflow beside the binary, so the agent does not need a separate document-processing runtime. Full packages embed fonts. Slim packages leave PDF and PNG fonts to the host, but read, edit, compare, and validate still work. [S5] [S14]

I would like feedback on the tool boundary and on whether the skill instructions are specific enough. `[DECIDE: link]`

---

## r/LocalLLaMA

**Fit:** Promotion is limited, not banned outright, and affiliation must be disclosed. Keep this technical and disclose affiliation in the first line. `[DECIDE: verify the rule in a browser before posting.]`

**Title**

> jubarte: a single-binary DOCX MCP server, no Python or Node in the loop

**Body**

Affiliation: I work on jubarte.

We packaged our DOCX engine as a self-contained stdio MCP server. The command is `jubarte mcp --root DIR`. The server resolves files under an absolute root, writes new output paths, opens no network port, and starts no child processes. It does not need Python, Node, LibreOffice, pandoc, or a Word process. [S1] [S4] [S5]

Tools include document read/inspect, compare to native tracked changes, edit plans, changes, accept/reject, validate, comments, audit, render, and a document view. MCP Apps hosts can show a card with Tracked/Original/Accepted views; hosts without that support get text. [S4]

The Agent Skill is a folder with `SKILL.md`, references, and the binary. Full packages embed fonts. Slim packages do not; they still read, edit, compare, and validate, while PDF and PNG rendering uses host fonts. [S5] [S14]

Engine evidence for 0.22.0 is in the repo: redline mean 75.1364 on 600 pairs versus Docxodus 71.673 (Docxodus scored 543 of the 600 pairs), and PDF mean 79.3226 on 860 documents versus LibreOffice 58.0667, with Word PDFs as references. These are engine numbers, not MCP-server numbers. [S6] [S7] [S8] [S9]

`[DECIDE: link]`

---

## r/legaltech

**Fit:** Promotional posts are not allowed in the main feed, including open-source/free projects. Use only the weekly self-promotion thread, with the required Vendor flair, or ask the mods first. `[DECIDE: set flair and confirm the thread.]`

**Thread comment draft**

> Vendor / Affiliate flair set. Affiliation: I work on jubarte.
>
> We built a way for an agent to compare two Word documents into a redline with native tracked changes, list each change by ID, accept or reject only the changes you name, validate the result, and render pages. It is one self-contained binary used as an MCP server or an Agent Skill; it does not automate Word or LibreOffice. [S1] [S2] [S4] [S5]
>
> For document review, the check we care about is that accept(redline) reconstructs the revised input and reject(redline) reconstructs the original. In the repository’s consulting-letter example, the compare records 9 revisions, accept leaves no changes, and reject restores the original text. [S13]
>
> This is not legal advice, and Word-faithful is an engineering target, not a promise of page-for-page identity. Differences and open issues are documented. `[DECIDE: link]` [S1] [S11] [S12]

---

## r/rust

**Fit:** Self-promotion is allowed with limits. Keep it about the crate and design, not the launch. `[DECIDE: verify the full rule in a browser and track any submission cadence it sets.]`

**Title**

> jubarte-mcp: a confined stdio MCP adapter over the jubarte engine

**Body**

I work on jubarte. The planned `jubarte-mcp` crate is a sibling adapter over the engine crates, reached through one `jubarte mcp --root DIR` dispatch in the facade binary. It calls library APIs, not the CLI parser or subprocesses. [S5]

It uses rmcp 3.12.0 with `server`, `transport-io`, and `macros`, and speaks both the 2026-07-28 MCP protocol path and the legacy 2025-11-25 initialize path. Stdout carries JSON-RPC only; diagnostics go to stderr. [S5]

Design constraints that shaped it:

- `--root` is required and absolute. Handle-relative access rejects traversal, absolute paths, escaping symlinks, junctions, special files, and aliases. [S5]
- Writes require an explicit new output path. No network, no child processes, no font-index writes in server mode. [S5]
- One heavy job runs at a time behind a bounded queue; cancellation before commit prevents publication. [S5]
- The skill and UI card are embedded from immutable bytes, so the package does not need `skills-fs` or a loose HTML file. [S5]

The Agent Skill packages have a strict slim budget: executable at or below 15,728,640 bytes, `SKILL.md` at or below 24,576 bytes and under 500 lines, references at or below 262,144 bytes, notices and manifests at or below 131,072 bytes, total at or below 16,146,432 bytes, and at most 128 files. Those are limits, not measured sizes. [S5]

`[DECIDE: link]`
