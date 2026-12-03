<!--
SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
SPDX-License-Identifier: Apache-2.0
-->

# Benchmark and conformance evidence plan

Review baseline: Docboss commit `2bf47d5a96286e412424f4b2eb7d2eff41855418`.
Track delivery in [#2571](https://github.com/jandira-tech/jubarte/issues/2571).

## Benchmark diagnostics · #2569

The existing Criterion suites time compare, accept/reject, validation, Markdown
and PDF conversion. The allocation counter in `examples/mem_profile.rs` measures
live heap during compare. Add two measurements for questions those tools leave
open.

| Deliverable | Acceptance criterion |
| --- | --- |
| CLI measurement on a real pair | Run compare, accept, reject and Word-mode render in fresh processes. Record the two input digests, executable digest, commands, elapsed wall time and per-child peak RSS in bytes. Check RSS against an independent observation. |
| Failure accounting | A successful sample has four usable outputs. An unsuccessful compare leaves an explicit blocked row for each dependent operation. Exercise missing output, invalid output, a nonzero exit and a deadline. |
| Internal phase measurement | Run Criterion on package opening and main-part XML parsing. Prepare the input outside each timed closure and exercise the real APIs. Report these as isolated measurements. |
| Replay | Run the documented command on the consulting-letter pair. Keep diagnostics under a new scratch directory and retain the six-file release evidence contract. |

## Numbering ledger · #2570

The existing numbering regression tests inspect OOXML. Some return early when
corpus inputs are absent. A report claiming conformance must establish that the
fixture actually ran. Use one pair for which Word's reject-all output and the
input identities can be traced to the benchmark corpus.

| Deliverable | Acceptance criterion |
| --- | --- |
| Operation-specific inventory | Identify the standard edition, clause, operation, scope and evidence. Distinguish compare, accept, reject and the visible label after rendering. |
| Executable evidence | Verify both input digests. Run the production commands and check actual numbering behavior. Show that a changed expectation fails even while its clause citation is present. |
| Word corroboration | Identify the source of the reference and check its digest before claiming a match. State what the observation covers, including differences on empty paragraphs. |
| Reproducible report | On unchanged inputs, produce the same substantive claims. Missing inputs, failed commands and unresolved evidence must never promote a claim. |

## Decisions from the file review

The benchmark project already owns Word conversion, matching pair identity,
native/WASM fidelity comparisons and release sample hashes. Keep those as
the reference when interpreting timings. Docboss's LibreOffice pixel scores,
shared-success timing totals and five-leading-page cap answer different questions
from Jubarte's release gates. Its pinned corpus acquisition and before/after
images reinforce existing corpus provenance and visual diagnosis practices.

The ledger pilot borrows Docboss's clause addressing, evidence obligations and
negative checks. A source citation can locate code but cannot establish a
visible list label. The pilot checks a bounded behavior before introducing a
proof toolchain or creating a catalogue of every ECMA and Microsoft clause.
