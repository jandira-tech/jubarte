<!-- SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC -->
<!-- SPDX-License-Identifier: Apache-2.0 -->

# Profile a document pair

Use the native CLI profiler to investigate time and memory for a specific pair on Linux or macOS. Each operation starts a fresh child. Compare reads the original and modified files, then accept, reject and Word-mode PDF conversion each read that same redline.

```sh
cargo build --release --locked --bin jubarte
python3 scripts/profile_document.py \
    --binary target/release/jubarte \
    --run-dir .scratch/profile-letter/run-1 \
    examples/adoption/08-accept-reject/original.docx \
    examples/adoption/08-accept-reject/revised.docx
```

Choose a new run directory for each repetition. The profiler creates it with owner-only permissions. The directory holds private copies of the executable and both inputs under `inputs/`, all outputs, operation logs and a JSON report. Every row has the same fields. Each row records the command actually executed, monotonic elapsed seconds from launch to exit observation, the direct child's kernel-reported peak resident set in bytes, and exit status. The launcher checks for exit at intervals of up to one millisecond. Startup, I/O, allocator overhead and exit are included. Linux can include the pre-exec child high-water mark in this whole-lifetime peak. Use the native Jubarte executable directly. The launcher waits for that child and kills its process group on timeout, falling back to the direct child if group signalling is unavailable. A wrapper that exits while its workers continue falls outside this measurement. After timing stops, the harness checks that each DOCX declares the correct main-part content type and resolves its package relationship to a Word main document that parses through the end of its XML. For the PDF it checks the header, final trailer and cross-reference offset. Missing, empty or unrecognized artifacts fail the operation. A failed compare leaves three explicitly blocked rows. A spawn error keeps the elapsed time of the launch attempt, with exit status and peak resident set `null`. Blocked and interrupted rows leave all three measurements `null`. Failed and blocked rows make the script exit 1 after writing the report. The report is rewritten after each operation. An interrupt (SIGINT or SIGTERM) kills the running child, records it as `interrupted` (an operation whose row was already written keeps that row), hashes the input copies again, writes the report and exits 128 plus the signal number. The profiler's `--timeout` is the only deadline: it removes `JUBARTE_TIMEOUT` from the children's environment and records the inherited value.

Before measuring, the profiler copies the executable and both inputs into `inputs/`, hashing the bytes as it copies them, and every operation runs on those copies. The report identifies each copy and its source path, with the SHA-256 of the measured bytes. It hashes the copies again afterwards, records any changed identities and exits 1 when they differ. The report also records the working directory, platform, Jubarte font overrides and the inherited engine timeout. Retain the binary's build provenance and installed font inventory with comparisons across machines. Absolute paths in the report point to this run. To replay elsewhere, supply the same binary and input bytes to the profiler using a new output directory. Inspect all samples and keep their failure counts when aggregating. Passing the artifact checks establishes that the expected container was produced. Use the existing validation and Word fidelity gates to assess output correctness.

For phase-level measurements, run the Criterion target on the checked-in canonical fixture, with the comment-heavy redline included when available.

```sh
cargo bench --bench document -- document_phase
```

The `package_open` case opens the in-memory DOCX through `PartFs::open`, including ZIP reading, part admission and relationship processing. The `main_dom_parse` case parses main-document XML into a fresh arena after extracting and decoding that part outside the timed closure. Both include destruction of their result. These independent measurements help distinguish package work from main-part parsing. Their times do not add up to the CLI total. Criterion's existing PDF and compare cases exercise full operations. Use the allocator example in [mem_profile.rs](../../examples/mem_profile.rs) to investigate heap allocation separately from resident memory.
