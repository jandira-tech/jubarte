#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""Replay the ECMA-376 numbering instance reference pilot and print its report."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "docs/maintainers/numbering-ledger/case.json"
SOURCES = {
    "read": "crates/jubarte-opc/src/numbering.rs",
    "compare": "crates/jubarte-redlines/src/document_comparer/mod.rs",
    "accept": "crates/jubarte-doc/src/changes.rs",
    "reject": "crates/jubarte-doc/src/changes.rs",
    "render": "crates/jubarte-render/src/convert/lists.rs",
}
INSERTED_FORMATS = (("Numbered 1", "decimal"), ("List item 1", "bullet"))
CLAUSE = {
    "standard": "ECMA-376-1:2016",
    "number": "17.9.18",
    "title": "numId (Numbering Definition Instance Reference)",
}
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def validate(case):
    fields = {"clause", "original", "revised", "word_rejected_pdf", "read_lines", "reject_lines", "render_lines"}
    if set(case) != fields:
        raise ValueError("unknown or missing manifest fields")
    if case["clause"] != CLAUSE:
        raise ValueError("unknown clause, title or edition")
    for key in ("original", "revised", "word_rejected_pdf"):
        if set(case[key]) != {"path", "sha256"}:
            raise ValueError(f"unknown or missing manifest fields for {key}")
    for op, source in SOURCES.items():
        if not (ROOT / source).is_file():
            raise ValueError(f"missing implementation source for {op}")
    for key, size in (("read_lines", 3), ("reject_lines", 2), ("render_lines", 2)):
        lines = case[key]
        if len(lines) != size or len(set(lines)) != size or not all(line.strip() for line in lines):
            raise ValueError(f"missing or repeated expectations in {key}")


def verified(base, entry):
    path = base / entry["path"]
    if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
        raise ValueError(f"fixture digest mismatch: {path}")
    return path


def require_lines(text, expected):
    lines = [" ".join(line.split()) for line in text.splitlines()]
    counts = Counter(lines)
    for line in expected:
        if counts[line] != 1:
            raise ValueError(f"expected one {line!r} line, found {counts[line]}")
    if [line for line in lines if line in expected] != expected:
        raise ValueError("numbered lines out of order")


def run(*argv):
    return subprocess.run(argv, check=True, stdout=subprocess.PIPE, text=True).stdout


def check_insertions(redline):
    with zipfile.ZipFile(redline) as package:
        document = ET.fromstring(package.read("word/document.xml"))
        numbering = ET.fromstring(package.read("word/numbering.xml"))
    for text, fmt in INSERTED_FORMATS:
        matches = [
            para
            for para in document.iter(W + "p")
            if "".join(t.text or "" for ins in para.iter(W + "ins") for t in ins.iter(W + "t")) == text
        ]
        if len(matches) != 1:
            raise ValueError(f"expected exactly one inserted paragraph {text!r}")
        props = matches[0].find(f"{W}pPr/{W}numPr")
        if props is None:
            raise ValueError(f"missing numbering for {text!r}")
        num = props.find(f"{W}numId")
        level = props.find(f"{W}ilvl")
        if num is None or level is None or level.get(W + "val") != "0":
            raise ValueError(f"missing level-zero instance for {text!r}")
        instance = num.attrib[W + "val"]
        abstract = numbering.find(f"{W}num[@{W}numId='{instance}']/{W}abstractNumId")
        if abstract is None:
            raise ValueError(f"missing numbering definition for {text!r}")
        ident = abstract.attrib[W + "val"]
        actual = numbering.find(f"{W}abstractNum[@{W}abstractNumId='{ident}']/{W}lvl[@{W}ilvl='0']/{W}numFmt")
        override = numbering.find(f"{W}num[@{W}numId='{instance}']/{W}lvlOverride[@{W}ilvl='0']/{W}lvl/{W}numFmt")
        if override is not None:
            actual = override
        if actual is None or actual.get(W + "val") != fmt:
            raise ValueError(f"{text!r} does not resolve to {fmt}")


def labels(lines):
    return ", ".join(f"`{line}`" for line in lines)


def replay(case, binary, corpus, word, work):
    validate(case)
    original = verified(corpus, case["original"])
    revised = verified(corpus, case["revised"])
    oracle = verified(word, case["word_rejected_pdf"])
    redline = work / "redline.docx"
    require_lines(run(binary, "read", revised, "-q"), case["read_lines"])
    observations = {"read": f"Revised agent view contains {labels(case['read_lines'])}, once each in order."}
    run(binary, "compare", original, revised, "--datetime", "2026-01-01T00:00:00Z", "-o", redline, "-q")
    check_insertions(redline)
    observations["compare"] = (
        "Inserted paragraphs resolve at level zero: "
        + ", ".join(f"`{text}` to `{fmt}`" for text, fmt in INSERTED_FORMATS)
        + "."
    )
    for action, expect, absent in (("accept", "read_lines", "reject_lines"), ("reject", "reject_lines", "read_lines")):
        output = work / f"{action}.docx"
        run(binary, action, redline, "-o", output, "-q")
        if run(binary, "changes", output, "--json", "-q").strip():
            raise ValueError(f"{action} left tracked changes")
        view = run(binary, "read", output, "-q")
        require_lines(view, case[expect])
        lines = {" ".join(line.split()) for line in view.splitlines()}
        if lines.intersection(case[absent]):
            raise ValueError(f"{action} retained discarded numbered text")
        observations[action] = (
            f"Resolved view contains {labels(case[expect])}, once each in order, "
            f"and excludes {labels(case[absent])}. The changes listing is empty."
        )
    pdf = work / "rejected.pdf"
    run(binary, "convert", work / "reject.docx", "--revisions", "word", "-o", pdf, "-q")
    word_text = run("pdftotext", "-layout", oracle, "-")
    candidate_text = run("pdftotext", "-layout", pdf, "-")
    for text in (word_text, candidate_text):
        require_lines(text, case["render_lines"])
    standalone = [sum(line.strip() == "1." for line in text.splitlines()) for text in (word_text, candidate_text)]
    observations["render"] = (
        f"Word and candidate reject PDFs contain {labels(case['render_lines'])}, once each in order. "
        f"Standalone `1.` lines: Word {standalone[0]}, candidate {standalone[1]}. "
        "This check covers selected text lines only."
    )
    return observations


def report(case, observations, binary_digest):
    if list(observations) != list(SOURCES):
        raise ValueError("incomplete operation evidence")
    title = case["clause"]
    lines = [
        f"# {title['standard']} §{title['number']} — {title['title']}",
        "",
        "| Operation | Evidence | Bounded claim |",
        "|---|---|---|",
    ]
    for op, observation in observations.items():
        status = "partial" if op == "render" else "supported"
        lines.append(f"| {op} | {status} · `{SOURCES[op]}` | {observation} |")
    lines.extend(["", f"Executable SHA-256: `{binary_digest}`.", ""])
    lines.extend(f"- {key}: `{case[key]['sha256']}`" for key in ("original", "revised", "word_rejected_pdf"))
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, default=ROOT / "tests/corpus/bench")
    parser.add_argument("--word-corpus", type=Path, required=True)
    args = parser.parse_args()
    case = json.loads(CASE.read_text())
    scratch = ROOT / ".scratch"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as directory:
        observations = replay(case, args.binary.resolve(), args.corpus, args.word_corpus, Path(directory))
    print(report(case, observations, hashlib.sha256(args.binary.read_bytes()).hexdigest()))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError, ET.ParseError, zipfile.BadZipFile) as error:
        sys.exit(f"numbering ledger failed: {error}")
