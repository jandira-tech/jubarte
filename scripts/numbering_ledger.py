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
    "read": "crates/jubarte-markdown/src/markdown/from_docx/mod.rs",
    "compare": "crates/jubarte-redlines/src/document_comparer/mod.rs",
    "accept": "crates/jubarte-doc/src/changes.rs",
    "reject": "crates/jubarte-doc/src/changes.rs",
    "render": "crates/jubarte-render/src/convert/lists.rs",
}
INSERTED_TEXT = ("Numbered 1", "List item 1")
DELETED_TEXT = ("ONE", "a")
CLAUSE = {
    "standard": "ECMA-376-1:2016",
    "number": "17.9.18",
    "title": "numId (Numbering Definition Instance Reference)",
}
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def validate(case):
    """Check the pilot manifest against the checker's closed lists.

    `case` is the parsed case.json. Raises ValueError for an unknown or missing
    field, a clause other than CLAUSE, a missing implementation source, or
    expected lines that are missing, blank or repeated: the manifest names
    fixtures and expected lines only, never claims, sources or statuses.
    """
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


def verified(base, entry, snapshot):
    """Copy the fixture `entry` (a `path` under `base` and its `sha256`) to
    `snapshot` and return `snapshot`.

    Raises OSError when the fixture is missing and ValueError when its bytes
    do not match the pinned digest; the replay reads the private copy only.
    """
    path = base / entry["path"]
    contents = path.read_bytes()
    if hashlib.sha256(contents).hexdigest() != entry["sha256"]:
        raise ValueError(f"fixture digest mismatch: {path}")
    snapshot.write_bytes(contents)
    return snapshot


def binary_digest(binary):
    """SHA-256 of the executable at `binary`, read in 1 MiB blocks."""
    digest = hashlib.sha256()
    with binary.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def verify_executable(binary, digest):
    """Raise ValueError when `binary` no longer hashes to `digest`, so a
    report never names an executable that changed during the replay."""
    if binary_digest(binary) != digest:
        raise ValueError(f"executable changed during replay: {binary}")


def normalized(line, keep_indent=False):
    """Collapse whitespace; an agent view keeps its leading indent, which is its nesting."""
    words = " ".join(line.split())
    return line[: len(line) - len(line.lstrip())] + words if keep_indent and words else words


def require_lines(text, expected, keep_indent=False):
    """Require each of the `expected` lines exactly once in `text`, in order.

    Lines are compared after normalized(); `keep_indent` keeps an agent
    view's leading indent. Raises ValueError for a missing, repeated or
    out-of-order line.
    """
    lines = [normalized(line, keep_indent) for line in text.splitlines()]
    counts = Counter(lines)
    for line in expected:
        if counts[line] != 1:
            raise ValueError(f"expected one {line!r} line, found {counts[line]}")
    if [line for line in lines if line in expected] != expected:
        raise ValueError("numbered lines out of order")


def run(*argv):
    """Run `argv` and return its standard output; raises CalledProcessError
    on a non-zero exit."""
    return subprocess.run(argv, check=True, stdout=subprocess.PIPE, text=True).stdout


def numbering_signature(para, numbering):
    """The resolved level of a numbered paragraph and its raw numId, or (None, None)."""
    props = para.find(f"{W}pPr/{W}numPr")
    if props is None:
        return None, None
    num = props.find(f"{W}numId")
    level = props.find(f"{W}ilvl")
    if num is None or level is None:
        raise ValueError("expected explicit numId and ilvl for this pair")
    instance = num.attrib[W + "val"]
    ilvl = level.attrib[W + "val"]
    concrete = numbering.find(f"{W}num[@{W}numId='{instance}']")
    if concrete is None or (ref := concrete.find(W + "abstractNumId")) is None:
        raise ValueError(f"missing numbering instance {instance}")
    abstract_id = ref.attrib[W + "val"]
    abstract = numbering.find(f"{W}abstractNum[@{W}abstractNumId='{abstract_id}']")
    if abstract is None or (lvl := abstract.find(f"{W}lvl[@{W}ilvl='{ilvl}']")) is None:
        raise ValueError(f"missing abstract numbering level {ilvl}")
    override = concrete.find(f"{W}lvlOverride[@{W}ilvl='{ilvl}']")
    values = []
    for key in ("numFmt", "lvlText", "start"):
        prop = lvl.find(W + key)
        if override is not None:
            direct = override.find(f"{W}lvl/{W}{key}")
            if direct is not None:
                prop = direct
            if key == "start" and override.find(W + "startOverride") is not None:
                prop = override.find(W + "startOverride")
        values.append(prop.get(W + "val") if prop is not None else None)
    nsid = abstract.find(W + "nsid")
    return (ilvl, *values, nsid.get(W + "val") if nsid is not None else None), instance


def paragraphs(docx, revision=None):
    """Text-bearing top-level body paragraphs of `docx` as
    `(text, numbering signature, numId)` tuples.

    With `revision` set to `ins` or `del`, only the text inside that kind of
    revision mark counts. Raises ValueError for a package without a body.
    """
    with zipfile.ZipFile(docx) as package:
        body = ET.fromstring(package.read("word/document.xml")).find(W + "body")
        numbering = ET.fromstring(package.read("word/numbering.xml"))
    if body is None:
        raise ValueError("missing document body")
    result = []
    for para in body.findall(W + "p"):
        if revision is None:
            text = "".join(node.text or "" for node in para.iter(W + "t"))
        else:
            tag = W + ("delText" if revision == "del" else "t")
            text = "".join(node.text or "" for mark in para.iter(W + revision) for node in mark.iter(tag))
        if text:
            result.append((text, *numbering_signature(para, numbering)))
    return result


def same_instances(action, pairs):
    """Paragraphs that shared a numbering instance still share one, and only they do.

    Raw numIds are renumbered when two packages' numbering is merged, so the
    check maps each source instance to one output instance instead.
    """
    forward, backward = {}, {}
    for source_id, output_id in pairs:
        if source_id is None and output_id is None:
            continue
        if (
            forward.setdefault(source_id, output_id) != output_id
            or backward.setdefault(output_id, source_id) != source_id
        ):
            raise ValueError(f"{action}: numbering instances are merged or split")


def check_redline(redline, original, revised):
    """Check that the redline's inserted and deleted numbered paragraphs keep
    their sources' numbering signatures, and that distinct source numbering
    instances stay distinct. `original` and `revised` are paragraphs() rows;
    raises ValueError on the first mismatch.
    """
    pairs = []
    for mark, source, expected in (
        ("ins", revised, INSERTED_TEXT),
        ("del", original, DELETED_TEXT),
    ):
        actual = paragraphs(redline, mark)
        for text in expected:
            found = [(signature, instance) for name, signature, instance in source if name == text]
            output = [(signature, instance) for name, signature, instance in actual if name == text]
            if len(found) != 1 or found[0][0] is None or [sig for sig, _ in output] != [found[0][0]]:
                raise ValueError(f"{mark}: {text!r} does not resolve to the source numbering")
            pairs.append(((mark, found[0][1]), output[0][1]))
    same_instances("compare", pairs)


def check_settlement(action, source, actual):
    """Check that the accepted or rejected document (`actual`) has the source's
    text-bearing paragraphs in order, with the same numbering signatures and a
    one-to-one map of numbering instances. Raises ValueError otherwise.
    """
    if not source or [row[:2] for row in source] != [row[:2] for row in actual]:
        raise ValueError(f"{action}: text-bearing paragraphs or resolved numbering differ from source")
    same_instances(action, [(before[2], after[2]) for before, after in zip(source, actual, strict=True)])


def labels(lines):
    """`lines` as inline code, comma-separated, for a report cell."""
    return ", ".join(f"`{line}`" for line in lines)


def replay(case, binary, corpus, word, work):
    """Run the five operations on private copies under `work` and return one
    bounded observation per operation, keyed in SOURCES order.

    `corpus` holds the pinned pair and `word` the Word reference PDF. Raises
    ValueError (or the subprocess and parse errors main() reports) as soon as
    one check fails, so a partial replay never yields observations.
    """
    validate(case)
    original = verified(corpus, case["original"], work / "original.docx")
    revised = verified(corpus, case["revised"], work / "revised.docx")
    oracle = verified(word, case["word_rejected_pdf"], work / "reference.pdf")
    redline = work / "redline.docx"
    require_lines(run(binary, "read", revised, "-q"), case["read_lines"], keep_indent=True)
    observations = {"read": f"Revised agent view contains {labels(case['read_lines'])}, once each in order."}
    run(binary, "compare", original, revised, "--datetime", "2026-01-01T00:00:00Z", "-o", redline, "-q")
    base_rows, next_rows = paragraphs(original), paragraphs(revised)
    check_redline(redline, base_rows, next_rows)
    observations["compare"] = (
        f"The inserted {labels(INSERTED_TEXT)} and deleted {labels(DELETED_TEXT)} "
        "match their source text and numbering signatures (level, format, template, start, nsid), "
        "and distinct source numbering instances stay distinct."
    )
    for action, expect, absent in (("accept", "read_lines", "reject_lines"), ("reject", "reject_lines", "read_lines")):
        output = work / f"{action}.docx"
        run(binary, action, redline, "-o", output, "-q")
        source = next_rows if action == "accept" else base_rows
        check_settlement(action, source, paragraphs(output))
        if run(binary, "changes", output, "--json", "-q").strip():
            raise ValueError(f"{action} left tracked changes")
        view = run(binary, "read", output, "-q")
        require_lines(view, case[expect], keep_indent=True)
        lines = {normalized(line) for line in view.splitlines()}
        if lines.intersection(normalized(line) for line in case[absent]):
            raise ValueError(f"{action} retained discarded numbered text")
        observations[action] = (
            f"Resolved view contains {labels(case[expect])}, once each in order, "
            f"and excludes {labels(case[absent])}. All {len(source)} text-bearing top-level paragraphs "
            "match the source in order, raw text and numbering signature, with source numbering "
            "instances mapped one to one. The changes listing is empty."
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
    """The Markdown report: one row per operation with its status, the
    checker's source reference and the observation, then the executable and
    fixture digests. Raises ValueError unless every operation in SOURCES has
    an observation, in order.
    """
    if list(observations) != list(SOURCES):
        raise ValueError("incomplete operation evidence")
    title = case["clause"]
    lines = [
        f"# {title['standard']} §{title['number']} — {title['title']}",
        "",
        "One pinned fixture pair. Checks cover explicit paragraph numbering in the main body.",
        "",
        "| Operation | Evidence | Bounded claim |",
        "|---|---|---|",
    ]
    for op, observation in observations.items():
        status = "partial" if op == "render" else "witnessed"
        lines.append(f"| {op} | {status} · `{SOURCES[op]}` | {observation} |")
    lines.extend(["", f"Executable SHA-256: `{binary_digest}`.", ""])
    lines.extend(f"- {key}: `{case[key]['sha256']}`" for key in ("original", "revised", "word_rejected_pdf"))
    return "\n".join(lines)


def main():
    """Replay the pilot with the executable and corpora named on the command
    line and print the report; the executable is hashed before and after."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, default=ROOT / "tests/corpus/bench")
    parser.add_argument("--word-corpus", type=Path, required=True)
    args = parser.parse_args()
    case = json.loads(CASE.read_text())
    scratch = ROOT / ".scratch"
    scratch.mkdir(exist_ok=True)
    binary = args.binary.resolve()
    digest = binary_digest(binary)
    with tempfile.TemporaryDirectory(dir=scratch) as directory:
        observations = replay(case, binary, args.corpus, args.word_corpus, Path(directory))
    verify_executable(binary, digest)
    print(report(case, observations, digest))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError, ET.ParseError, zipfile.BadZipFile) as error:
        sys.exit(f"numbering ledger failed: {error}")
