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
OPERATIONS = ["read", "compare", "accept", "reject", "render"]
CLAUSE = {
    "standard": "ECMA-376-1:2016",
    "number": "17.9.18",
    "title": "numId (Numbering Definition Instance Reference)",
}
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def validate(case):
    if case["clause"] != CLAUSE:
        raise ValueError("unknown clause, title or edition")
    if [row["operation"] for row in case["rows"]] != OPERATIONS:
        raise ValueError("missing, repeated or out-of-order operations")
    for row in case["rows"]:
        if not row["claim"].strip() or not (ROOT / row["source"]).is_file():
            raise ValueError(f"missing claim or source for {row['operation']}")
        if row["status"] not in {"supported", "partial"}:
            raise ValueError(f"unsupported status for {row['operation']}")
        if row["status"] == "partial" and not row.get("limitation", "").strip():
            raise ValueError("partial claim needs a limitation")
    if case["rows"][-1]["status"] != "partial":
        raise ValueError("this PDF check only establishes partial rendering coverage")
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
    for text, fmt in (("Numbered 1", "decimal"), ("List item 1", "bullet")):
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


def replay(case, binary, corpus, word, work):
    validate(case)
    original = verified(corpus, case["original"])
    revised = verified(corpus, case["revised"])
    oracle = verified(word, case["word_rejected_pdf"])
    redline = work / "redline.docx"
    require_lines(run(binary, "read", revised, "-q"), case["read_lines"])
    run(binary, "compare", original, revised, "--datetime", "2026-01-01T00:00:00Z", "-o", redline, "-q")
    check_insertions(redline)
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
    pdf = work / "rejected.pdf"
    run(binary, "convert", work / "reject.docx", "--revisions", "word", "-o", pdf, "-q")
    for sample in (oracle, pdf):
        require_lines(run("pdftotext", "-layout", sample, "-"), case["render_lines"])


def report(case, binary_digest):
    title = case["clause"]
    lines = [
        f"# {title['standard']} §{title['number']} — {title['title']}",
        "",
        "| Operation | Evidence | Bounded claim |",
        "|---|---|---|",
    ]
    for row in case["rows"]:
        lines.append(f"| {row['operation']} | {row['status']} | {row['claim']} |")
        if row.get("limitation"):
            lines[-1] = lines[-1][:-1] + row["limitation"] + " |"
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
        replay(case, args.binary.resolve(), args.corpus, args.word_corpus, Path(directory))
    print(report(case, hashlib.sha256(args.binary.read_bytes()).hexdigest()))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError, ET.ParseError, zipfile.BadZipFile) as error:
        sys.exit(f"numbering ledger failed: {error}")
