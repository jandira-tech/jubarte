<!-- SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Sources

Status: draft only. This is the internal evidence ledger for the marketing kit.

Bracketed keys such as `[S4]` point to tracked files relative to the repository root. Remove the keys from public copy, not the facts they support. Line ranges below refer to this checkout; tests check that they remain in bounds.

## Evidence keys

| Key | Repository file | Lines or fields used | Facts supported |
| --- | --- | --- | --- |
| S1 | `README.md` | lines 12-47, 53-60 | Product framing, native tracked changes, rendering, Word-faithful caveat, issue URL and Apache-2.0 badge. |
| S2 | `skills/jubarte/SKILL.md` | lines 16-56 | Native read, edit, validation and accept/reject workflow in both delivery contexts. |
| S3 | `docs/adoption/skill.md` | lines 66-135 | Native Claude Code, Claude Desktop, Gemini CLI, Codex and Agent Skills installation commands. |
| S4 | `docs/adoption/mcp.md` | lines 23-77 | Registered native tools and arguments; read-only marking; root confinement; new output paths; protocol and card. |
| S5 | `docs/adoption/mcp.md` | lines 6-21, 52-77 | Native adapter, font boundary, root confinement, protocol versions, skill delivery and card. |
| S6 | `release_info/README.md` | lines 47-61, 85-138 | Samples, Word references, per-document scores, zero-score failures and candidate identity. |
| S7 | `release_info/results_redline_0.22.0_12-25-26_01-24.json` | `sample.n = 600`; `tools.jubarte`: `n = 600`, `mean = 75.1364`, `median = 83.915`, `exact_100 = 60`, `at_least_90 = 136`, `failures = 4`, `version = "jubarte 0.22.0"`, `candidate_reports = "jubarte 0.21.0+55af17c9"`; `tools.docxodus`: `n = 543`, `not_run = 57`, `mean = 71.673`, `median = 80.3672`; `comparison`: `comparator = "docxodus"`, `median_delta = 0.3058`, `ci95 = [0.089, 0.6818]`, `wins = 310`, `losses = 149`, `ties = 84` | Exact redline evidence. Docxodus: `tools.docxodus.n = 543`, mean 71.673; not a like-for-like 600-pair mean. |
| S8 | `release_info/results_conversion_0.22.0_12-25-26_01-24.json` | `sample.n = 860`; `tools.jubarte`: `n = 860`, `mean = 79.3226`, `median = 82.5429`, `exact_100 = 1`, `at_least_90 = 202`, `failures = 0`, `version = "jubarte 0.22.0"`, `candidate_reports = "jubarte 0.21.0+55af17c9"`; `tools.soffice`: `n = 860`, `mean = 58.0667`, `median = 55.3892`; `comparison`: `comparator = "soffice"`, `median_delta = 19.3132`, `ci95 = [17.7044, 21.1893]`, `wins = 801`, `losses = 59`, `ties = 0` | Exact conversion evidence. The scored count is 860 in this file even though the evidence spec describes a 600-item conversion sample. |
| S9 | `release_info/README.md` | lines 107-138 | Scores describe engine release samples and binaries, not skill or MCP host performance. |
| S10 | `docs/adoption/install-matrix.md` | lines 32-42 | Ubuntu 24.04 install measurement dated 2026-10-04: 0.11.2 binary 36 MB installed, 14 MB downloaded; not a new skill measurement. |
| S11 | `docs/WORD_DIFFERENCES.md` | lines 9-51, 119-134, 538-543 | Word comparison rules, pre-existing changes, and intentional rendering differences. |
| S12 | `KNOWN_ISSUES.md` | lines 35-126 | Open mismatched-table, square-wrap layout and CJK font issues. |
| S13 | `examples/adoption/08-accept-reject/README.md` | lines 13-24, 54-93 | Consulting-letter example, 9 revisions, accept removes changes and reject restores original text. |
| S14 | `skills/jubarte/SKILL.md` | lines 1-56 | Canonical skill name, triggers and native workflow. |
| S15 | `AGENTS.md` | fields Word comparison, release evidence and scratch-work sections | Word references, failures score zero, explicit Word revision styling, no default inline comment icons and scratch-work policy. |
| S5b | `scripts/check_skill_package.py` | fields byte and file budget constants | Enforced slim package budgets and full-package limits. |
| S16 | `packaging/README.md` | lines 38-52 | Historical layer 7 local macOS arm64 package measurements; not all-target release evidence. |

## Numeric claim map

| Claim | Key |
| --- | --- |
| `jubarte mcp --root DIR`; one executable; absolute root; no network; no child processes | S5 |
| rmcp 3.12.0; MCP protocol 2026-07-28 and legacy 2025-11-25 | S5 |
| Slim budgets: 15,728,640; 24,576; 500 lines; 262,144; 131,072; 16,146,432; 16,777,216; 128 files | S5b |
| Release sample and scores: 600 pairs, 75.1364, 71.673, 4 failures | S7 |
| Conversion sample and scores: 860 documents, 79.3226, 58.0667, 0 failures | S8 |
| Consulting-letter example: 9 revisions | S13 |
| Install-size comparison: 36 MB, 14 MB, 0.11.2, 2026-10-04 | S10 |
| Apache-2.0; not affiliated with Microsoft; Word-faithful caveat | S1 |

## Editorial numbers

The brief specifies a 90-second screen recording, a six-post X thread, and named deliverables. Timecodes, numbered lists, and post numbers in this kit are production structure, not factual claims about jubarte. They are not cited to repository evidence.

## Layer 7 measured artifact evidence (S16)

Source: [packaging/README.md](../../packaging/README.md), "Observed macOS arm64
measurements for 0.20.0". The checked package contained 9 files. Slim: 14,360,646 extracted
bytes, 14,264,672 executable bytes, 1,785,786 bytes remaining against the
16,146,432-byte total budget. Full: 22,873,718 extracted bytes, 22,777,744
executable bytes. Full is exempt from the byte ceiling (#270), retaining the
512-file limit. These are local measurements, not all-target release evidence.

Current native installation and tool contracts are S3 and S4. This kit remains draft only.
