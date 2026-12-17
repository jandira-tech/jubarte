<!-- SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Executable numbering ledger

Run from the repository root with Python 3, Poppler's `pdftotext`, the bench submodule and a checkout of neurotic_docx_bench containing its Word corpus. Build the CLI from the checkout under investigation.

```sh
cargo build --locked --release --bin jubarte
PYTHONPATH=scripts python3 -m pytest -q scripts/test_numbering_ledger.py
python3 scripts/numbering_ledger.py --binary target/release/jubarte \
    --word-corpus ../neurotic_docx_bench/corpus/word
```

The command prints a Markdown report and exits successfully only after replaying all five operations. Archive the output with the build commit. The report identifies the actual executable and input bytes. Use `--corpus PATH` to select a separate checkout of the pinned jubarte-test-corpus submodule. The replay takes private copies of the pinned input bytes. A missing fixture or digest mismatch fails verification. Supply an immutable executable and keep it unchanged for the entire run. The checker hashes it before and after replay and refuses to report if the digests differ.

## What this case measures

ECMA-376 Part 1, fifth edition, §17.9.18 defines the numbering instance reference. The [case](case.json) pins a pair in which the original and revised numbering definitions collide. The check covers specific consequences of resolving that reference. The manifest holds fixture identities and expected lines. Each successful operation emits its own bounded observation, including the labels it checked. The checker owns source references, status and limitations. It rejects manifest-supplied claims. The checker has a closed list of clause identities and operation witnesses for this pilot. Add both a witness and negative tests before extending its scope.

- **Read** checks the revised agent view for three ordered top-level decimal labels. Agent-view lines keep their leading indent, so a label at another nesting level fails; the reject view's lettered item is the nested `   1. <u>a</u>`.
- **Compare** follows two inserted and two deleted paragraphs through their instance and abstract numbering references. Each must retain its source level, format, label template, starting value and abstract numbering identifier (nsid). Raw `numId` and `abstractNumId` values are not compared: the comparer renumbers the revised definitions when the two packages' numbering collides (here numId 2 and 3 become 20 and 21). Instead, each source instance must map to exactly one output instance, and distinct source instances must stay distinct.
- **Accept and reject** check the surviving numbered text in document order, the absence of the discarded numbered lines, and an empty revision listing. All text-bearing, top-level body paragraphs must match the appropriate input in order, raw text and numbering signature, with the same one-to-one instance mapping. This detects discarded paragraphs even if their labels or formatting change.
- **Render** runs Word-mode conversion on the rejected candidate. An independent PDF reader extracts the exact, ordered text-bearing list labels from both PDFs. This is a text observation with no positional or pixel-level claim.

The Word PDF is the successful reject output for comparison `e56790bd63` in neurotic_docx_bench's `corpus/word/comparisons.csv` and `corpus/word/pools/reject_all.csv` at bench commit `4dc11246cc9d12eba51cb71f09e91238d416c693`. Its pair IDs are the two source hash prefixes in the case. The Word PDF includes an additional standalone `1.` below the two text-bearing labels. The candidate observed when developing this pilot omitted it. In the reject DOCX indexed by the same pool row, Word adds a level-zero numId 21 to the final empty body paragraph. The original input and the Jubarte reject DOCX both end with an empty paragraph without direct numbering. This package difference already exists before rendering. The report gives the observed standalone-line counts for both PDFs on each replay. Rendering therefore has partial coverage, even when the two checked labels pass. The read, compare and accept rows use structural or text expectations and make no Word comparison.

To measure a new Word reference, use the bench repository's Word scripts and verify the pair identity before updating the fixture and SHA-256. Retain third-party documents in their respective corpus repositories.
