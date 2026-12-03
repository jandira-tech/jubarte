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

Choose a new run directory for each repetition. The directory holds all outputs, operation logs and a JSON report. Each row records the command actually executed, monotonic elapsed seconds from launch to exit observation, the direct child's kernel-reported peak resident set in bytes, and exit status. The launcher checks for exit at intervals of up to one millisecond. Startup, I/O, allocator overhead and exit are included. A deadline kills the process group. After timing stops, the harness checks that each DOCX has a content-types part and a package relationship resolving to a Word main document. For the PDF it checks the header, final trailer and cross-reference offset. Missing, empty or unrecognized artifacts fail the operation. A failed compare leaves three explicitly blocked rows. Failed and blocked rows make the script exit 1 after writing the report.

The report identifies both input files and the executable by SHA-256 and records the working directory, platform and Jubarte font overrides. Retain the binary's build provenance and installed font inventory with comparisons across machines. Absolute paths in the report point to this run. To replay elsewhere, supply the same binary and input bytes to the profiler using a new output directory. Inspect all samples and keep their failure counts when aggregating. Passing the artifact checks establishes that the expected container was produced. Use the existing validation and Word fidelity gates to assess output correctness.

For phase-level measurements, run the Criterion target on the checked-in canonical fixture, with the comment-heavy redline included when available.

```sh
cargo bench --bench document -- document_phase
```

The `package_open` case opens the in-memory DOCX through `PartFs::open`, including ZIP reading, part admission and relationship processing. The `main_dom_parse` case parses main-document XML into a fresh arena after extracting and decoding that part outside the timed closure. Both include destruction of their result. These independent measurements help distinguish package work from main-part parsing. Their times do not add up to the CLI total. Criterion's existing PDF and compare cases exercise full operations. Use the allocator example in [mem_profile.rs](../../examples/mem_profile.rs) to investigate heap allocation separately from resident memory.
