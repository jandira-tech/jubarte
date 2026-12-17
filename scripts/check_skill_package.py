#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""Check an extracted jubarte/ folder; optionally verify its source ZIP inventory."""

from __future__ import annotations

import argparse
from collections.abc import Iterator
import contextlib
from dataclasses import dataclass
import json
from pathlib import Path, PureWindowsPath
import re
import os
import stat
import struct
import sys
import zipfile
import zlib


@dataclass(frozen=True)
class Entry:
    name: str
    size: int
    kind: str = "file"
    content: bytes = b""


LIMITS = {"executable": 15_728_640, "SKILL.md bytes": 24_576, "references": 262_144, "notices": 131_072}
LAUNCHER = re.compile(
    r"(?i)(?<![\w-])(?:py|js|mjs|cjs|ts|bat|ps1|com|pl|rb|jar|env|sh|bash|zsh|cmd|powershell|pwsh|uvx|npx|python(?:\d+(?:\.\d+)*)?|node|uv|pip\d*)(?:\.exe)?(?![\w.-])"
)


def check_commands(value: object) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"command", "runtime", "runtimeHint"} and (not isinstance(item, str) or LAUNCHER.search(item)):
                raise ValueError(f"forbidden launcher: {item}")
            check_commands(item)
    elif isinstance(value, list):
        for item in value:
            check_commands(item)


def check_entries(entries: list[Entry], variant: str = "slim") -> dict:
    """Pure validation, including original archive names before extraction loses them."""
    if variant not in {"slim", "full", "protocol"}:
        raise ValueError(f"unknown variant: {variant}")
    sizes = dict.fromkeys(LIMITS, 0)
    seen = set()
    spellings = {}
    kinds = {e.name.casefold(): e.kind for e in entries}
    files = 0
    lines = 0
    for entry in entries:
        name = entry.name
        if (
            not name
            or "\\" in name
            or PureWindowsPath(name).drive
            or any(p in {"", ".", ".."} for p in name.split("/"))
            or "\x00" in name
        ):
            raise ValueError(f"unsafe path: {name!r}")
        parts = name.split("/")
        for part in parts:
            if (
                re.search(r'[<>:"|?*\x00-\x1f]', part)
                or len(part.encode("utf-16-le")) // 2 > 255
                or part.endswith((" ", "."))
                or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part)
            ):
                raise ValueError(f"unsafe Windows path: {name}")
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            folded = prefix.casefold()
            if folded in spellings and spellings[folded] != prefix:
                raise ValueError(f"duplicate name / directory alias: {name}")
            spellings[folded] = prefix
            if i < len(parts) and kinds.get(folded, "directory") != "directory":
                raise ValueError(f"parent file collision: {name}")
        key = name.casefold()
        if key in seen:
            raise ValueError(f"duplicate name: {name}")
        seen.add(key)
        if entry.kind not in {"file", "directory"}:
            raise ValueError(f"{entry.kind} refused: {name}")
        if entry.kind == "directory":
            continue
        if entry.size < 0:
            raise ValueError(f"negative size: {name}")
        files += 1
        if name.startswith("bin/"):
            component = "executable"
        elif name == "SKILL.md":
            component = "SKILL.md bytes"
            lines = len(entry.content.splitlines())
        elif name.startswith("references/"):
            component = "references"
        else:
            # Unknown files count against notices/manifests too: no unbudgeted bucket.
            component = "notices"
        if (name == "SKILL.md" or name.startswith("references/")) and b"\r\n" in entry.content:
            raise ValueError(f"skill text must use LF line endings: {name}")
        sizes[component] += entry.size
        if name.lower().endswith(".json"):
            try:
                check_commands(json.loads(entry.content))
            except (UnicodeError, json.JSONDecodeError) as error:
                raise ValueError(f"invalid JSON manifest: {name}") from error
    total = sum(sizes.values())
    # Full carries the embedded fonts and is exempt from the byte ceiling by
    # design (#270); the file limit still applies to every variant.
    if variant != "full" and total >= 16_777_216:
        raise ValueError(f"protocol bytes: {total} >= 16777216")
    if files > 512:
        raise ValueError(f"protocol files: {files} > 512")
    if variant == "slim":
        if total > 16_146_432:
            raise ValueError(f"slim total: {total} > 16146432")
        if files > 128:
            raise ValueError(f"slim files: {files} > 128")
        for component, limit in LIMITS.items():
            if sizes[component] > limit:
                raise ValueError(f"{component}: {sizes[component]} > {limit}")
        if lines >= 500:
            raise ValueError(f"SKILL.md lines: {lines} >= 500")
    ceiling = {"slim": 16_146_432, "protocol": 16_777_215, "full": None}[variant]
    return {
        **sizes,
        "total": total,
        "files": files,
        "lines": lines,
        "headroom": None if ceiling is None else ceiling - total,
    }


# The most bytes a text file the checks read (SKILL.md, references, JSON
# manifests) may hold: the protocol's archive ceiling.
TEXT_READ_BOUND = 16_777_216


# Where the platform has directory descriptors (Linux, macOS), the walk and
# the reads look every name up relative to a directory already opened
# without following a link and checked to be the one the walk saw: a parent
# swapped for a symlink cannot redirect a lookup (CodeAnt on #319). Windows
# lacks dir_fd; it keeps path lookups, each directory checked by lstat.
DIR_FD = (
    os.open in os.supports_dir_fd
    and os.scandir in os.supports_fd
    and hasattr(os, "O_DIRECTORY")
    and hasattr(os, "O_NOFOLLOW")
)


def _identity(status: os.stat_result) -> tuple[int, int]:
    return (status.st_dev, status.st_ino)


def _enter(parent: int | Path | None, name: str | Path, label: str, identity: tuple[int, int]) -> int | Path:
    """Open directory `name` of `parent` without following a link; it must be the one the walk saw."""
    changed = f"{label} changed while checked: not the directory the walk saw"
    if isinstance(parent, Path) or not DIR_FD:
        path = Path(name) if parent is None or isinstance(parent, int) else parent / name
        status = path.lstat()
        if not stat.S_ISDIR(status.st_mode) or _identity(status) != identity:
            raise ValueError(changed)
        return path
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except OSError as error:
        raise ValueError(changed) from error
    if _identity(os.fstat(descriptor)) != identity:
        os.close(descriptor)
        raise ValueError(changed)
    return descriptor


@contextlib.contextmanager
def _entered(parent: int | Path | None, name: str | Path, label: str, identity: tuple[int, int]) -> Iterator[int | Path]:
    """`_enter`, closing the directory's descriptor (where it has one) on the way out."""
    folder = _enter(parent, name, label, identity)
    try:
        yield folder
    finally:
        if isinstance(folder, int):
            os.close(folder)


def _children(folder: int | Path) -> list[tuple[str, os.stat_result]]:
    """The names in `folder` with their own (never followed) status, sorted."""
    if isinstance(folder, int):
        with os.scandir(folder) as listing:
            found = [(entry.name, entry.stat(follow_symlinks=False)) for entry in listing]
    else:
        found = [(path.name, path.lstat()) for path in folder.iterdir()]
    return sorted(found, key=lambda item: item[0])


def _open_file(folder: int | Path, name: str) -> int:
    # O_NONBLOCK: a name swapped for a FIFO after the walk opens at once,
    # and the identity check refuses it, instead of the open waiting for a
    # writer (review of #327). A regular file reads the same either way.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    if isinstance(folder, int):
        return os.open(name, flags, dir_fd=folder)
    return os.open(folder / name, flags)


def _is_link(folder: int | Path, name: str) -> bool:
    try:
        if isinstance(folder, int):
            return stat.S_ISLNK(os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode)
        return (folder / name).is_symlink()
    except OSError:
        return False


def tree_entries(root: Path, read_all_within: int | None = None) -> list[Entry]:
    """Do not follow directory links or read special files.

    The text files the checks read (SKILL.md, references, JSON) come back
    with their bytes. With `read_all_within`, every file does, the
    executable too, their total bounded by it: the `--archive` comparison
    then reads nothing but what this walk read.
    """
    if root.is_symlink() or not root.is_dir():
        raise ValueError("root must be a real directory, not a symlink")
    entries: list[Entry] = []
    # Each directory's (device, inode) as the walk saw it, by its parts.
    directories: dict[tuple[str, ...], tuple[int, int]] = {(): _identity(root.lstat())}
    # Each text file to read, with the walk's (device, inode) of it.
    to_read: list[tuple[int, tuple[str, ...], tuple[int, int]]] = []

    def visit(folder: int | Path, prefix: tuple[str, ...]) -> None:
        for child, status in _children(folder):
            parts = (*prefix, child)
            name = "/".join(parts)
            mode = status.st_mode
            if stat.S_ISLNK(mode):
                raise ValueError(f"symlink refused: {name}")
            if stat.S_ISDIR(mode):
                directories[parts] = _identity(status)
                entries.append(Entry(name, 0, "directory"))
                with _entered(folder, child, name, directories[parts]) as inner:
                    visit(inner, parts)
            elif stat.S_ISREG(mode):
                size = status.st_size
                text = name == "SKILL.md" or name.startswith("references/") or name.lower().endswith(".json")
                # No text file this check reads may pass the protocol ceiling:
                # refuse it before reading it into memory.
                if text and size > TEXT_READ_BOUND:
                    raise ValueError(f"{name} too large to check: {size} > {TEXT_READ_BOUND}")
                if text or read_all_within is not None:
                    to_read.append((len(entries), parts, _identity(status)))
                entries.append(Entry(name, size))
            else:
                raise ValueError(f"special file refused: {name}")

    def open_within(folder: int | Path, depth: int, parts: tuple[str, ...]) -> int:
        """The file at `parts`, opened through each parent re-entered and
        checked in turn. The parents are left, innermost first, once the file
        is open."""
        if depth < len(parts):
            with _entered(folder, parts[depth - 1], "/".join(parts[:depth]), directories[parts[:depth]]) as inner:
                return open_within(inner, depth + 1, parts)
        try:
            return _open_file(folder, parts[-1])
        except OSError as error:
            if _is_link(folder, parts[-1]):
                raise ValueError(f"symlink refused: {'/'.join(parts)}") from error
            raise

    with _entered(None, root, "root", directories[()]) as top:
        # First pass: names and sizes only. The file count and the total text
        # to read are refused here, before any file is held in memory (#313).
        visit(top, ())
        files = sum(1 for entry in entries if entry.kind == "file")
        if files > 512:
            raise ValueError(f"protocol files: {files} > 512")
        to_hold = sum(entries[index].size for index, _, _ in to_read)
        if read_all_within is None and to_hold > TEXT_READ_BOUND:
            raise ValueError(f"text budget: {to_hold} > {TEXT_READ_BOUND}")
        if read_all_within is not None and to_hold > read_all_within:
            raise ValueError(f"read budget: {to_hold} > {read_all_within}")
        # Second pass: read each text file with one byte to spare, so a file
        # that changed after its stat, larger or smaller, is refused.
        # No open follows a link, each parent is re-entered and checked, and
        # the file opened must be the one the walk saw: a path swapped for a
        # symlink or another file after the walk is refused, never read
        # (review of #315; CodeAnt on #319).
        for index, parts, identity in to_read:
            entry = entries[index]
            descriptor = open_within(top, 1, parts)
            with os.fdopen(descriptor, "rb") as handle:
                opened = os.fstat(handle.fileno())
                if not stat.S_ISREG(opened.st_mode) or _identity(opened) != identity:
                    raise ValueError(f"{entry.name} changed while checked: not the file the walk saw")
                content = handle.read(entry.size + 1)
            if len(content) != entry.size:
                raise ValueError(f"{entry.name} changed size while checked: {entry.size} -> {len(content)}+")
            entries[index] = Entry(entry.name, entry.size, content=content)
    return entries


def archive_content(archive: zipfile.ZipFile, info: zipfile.ZipInfo, budget: int) -> bytes:
    """Decode raw STORE/DEFLATE bytes with a bound independent of ZIP's size.

    ZipExtFile truncates at file_size, so reading it to EOF cannot detect a
    forged size plus a matching prefix CRC. Other compression methods fail closed.
    """
    stream = archive.fp
    if stream is None:
        raise ValueError("archive is closed")
    # Preserve the standard reader's overlap, encryption and local-header
    # validation. Do not read from ZipExtFile: its decoded size is untrusted.
    try:
        with archive.open(info):
            pass
    except RuntimeError as error:
        raise ValueError(f"archive encryption/flags refused: {error}") from error
    stream.seek(info.header_offset)
    header = stream.read(30)
    if len(header) != 30 or header[:4] != b"PK\x03\x04":
        raise ValueError("archive local header is invalid")
    flags, method = struct.unpack_from("<HH", header, 6)
    name_size, extra_size = struct.unpack_from("<HH", header, 26)
    name = stream.read(name_size).decode("utf-8" if flags & 0x800 else "cp437")
    if name != info.orig_filename or method != info.compress_type or flags != info.flag_bits or flags & 1:
        raise ValueError("archive local header disagrees or is encrypted")
    stream.seek(extra_size, 1)
    if method not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
        raise ValueError("archive compression must be STORE or DEFLATE")
    # Even a tiny declared size gets one extra decoded byte, exposing a lie.
    limit = min(info.file_size, budget)
    if limit < 0 or info.file_size > budget:
        raise ValueError("archive size exceeds protocol budget")
    decoder = zlib.decompressobj(-15) if method == zipfile.ZIP_DEFLATED else None
    remaining = info.compress_size
    output = bytearray()
    while remaining:
        chunk = stream.read(min(65536, remaining))
        if not chunk:
            raise ValueError("archive compressed size exceeds available bytes")
        remaining -= len(chunk)
        try:
            decoded = decoder.decompress(chunk, limit + 1 - len(output)) if decoder else chunk
        except zlib.error as error:
            raise ValueError("archive compressed data is invalid") from error
        output.extend(decoded)
        if len(output) > limit:
            raise ValueError("archive size header lies or protocol budget exceeded")
    if decoder and (not decoder.eof or decoder.unused_data or decoder.unconsumed_tail):
        raise ValueError("archive compressed size or stream is invalid")
    if len(output) != info.file_size:
        raise ValueError("archive size header lies")
    if zlib.crc32(output) != info.CRC:
        raise ValueError("archive CRC mismatch")
    return bytes(output)


# Bytes an archive may expand to before reading stops. Full is exempt from the
# 16 MiB ceiling (#270) but still gets a bound against decompression bombs.
FULL_ARCHIVE_BOUND = 67_108_864


def record_kind(info: zipfile.ZipInfo) -> str:
    """The kind of a ZIP record: directory, file, symlink or special.

    is_dir() reads only the trailing slash: a record whose Unix mode says
    the other type is refused, never trusted by its name. The skill ZIP and
    its .mcpb and plugin wrappers share this check (CodeAnt on #317).
    """
    mode = info.external_attr >> 16
    if stat.S_ISLNK(mode):
        return "symlink"
    if stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}:
        return "special"
    if stat.S_IFMT(mode) == (stat.S_IFREG if info.is_dir() else stat.S_IFDIR):
        raise ValueError(f"record mode contradicts its name: {info.filename}")
    return "directory" if info.is_dir() else "file"


def archive_entries(archive: zipfile.ZipFile, variant: str = "protocol") -> list[Entry]:
    entries = []
    for info in archive.infolist():
        # Require exactly one top-level skill folder, never normalize untrusted
        # names: Python cuts a name at NUL and rewrites separators, so the
        # name it reports must be the one the archive holds.
        if info.orig_filename != info.filename:
            raise ValueError(f"unsafe archive name: {info.orig_filename!r}")
        if not info.filename.startswith("jubarte/"):
            raise ValueError(f"archive path outside jubarte/: {info.filename}")
        name = info.filename[len("jubarte/") :]
        kind = record_kind(info)
        if info.is_dir():
            name = name[:-1]
            # The root record is skipped only once its type is a directory.
            if not name:
                if kind != "directory":
                    raise ValueError(f"{kind} refused: jubarte/")
                continue
        # Sizes come from the central directory before any decompression.
        entries.append(Entry(name, info.file_size, kind))
    # Validate names/kinds and advertised sizes before touching payloads.
    check_entries(
        [Entry(e.name, e.size, e.kind, b"{}" if e.name.lower().endswith(".json") else b"") for e in entries],
        variant if variant in {"slim", "full"} else "protocol",
    )
    if variant == "full" and sum(e.size for e in entries) > FULL_ARCHIVE_BOUND:
        raise ValueError(f"full archive bytes: over {FULL_ARCHIVE_BOUND}")
    verified = []
    remaining = FULL_ARCHIVE_BOUND if variant == "full" else 16_777_215
    by_name = {i.filename: i for i in archive.infolist()}
    for entry in entries:
        suffix = "/" if entry.kind == "directory" else ""
        content = archive_content(archive, by_name["jubarte/" + entry.name + suffix], remaining)
        remaining -= len(content)
        verified.append(Entry(entry.name, len(content), entry.kind, content))
    return verified


def check_tree(root: Path, variant: str = "slim", archive_path: Path | None = None) -> dict:
    inventory = None
    if archive_path is not None:
        with zipfile.ZipFile(archive_path) as archive:
            inventory = archive_entries(archive, variant)
        check_entries(inventory, variant)
    # With an archive, the walk reads every file within the archive's own
    # bound, through its no-follow, identity-checked reader; the comparison
    # below reads nothing by path (review of #327).
    bound = None if inventory is None else FULL_ARCHIVE_BOUND if variant == "full" else 16_777_215
    entries = tree_entries(root, read_all_within=bound)
    result = check_entries(entries, variant)
    required = {"SKILL.md", "LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"}
    names = {e.name for e in entries if e.kind == "file"}
    if not required <= names or len(names & {"bin/jubarte", "bin/jubarte.exe"}) != 1:
        raise ValueError("missing required package files or ambiguous executable")
    if inventory is not None:
        if {(e.name, e.size) for e in inventory if e.kind == "file"} != {
            (e.name, e.size) for e in entries if e.kind == "file"
        }:
            raise ValueError("archive and extracted inventory differ")
        walked = {e.name: e.content for e in entries if e.kind == "file"}
        for entry in inventory:
            if entry.kind == "file" and entry.content != walked[entry.name]:
                raise ValueError(f"archive and extracted bytes differ: {entry.name}")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="extracted jubarte/ skill folder")
    parser.add_argument("--variant", choices=["slim", "full", "protocol"], default="slim")
    parser.add_argument("--archive", type=Path, help="also reject original ZIP duplicates and unsafe paths")
    args = parser.parse_args(argv)
    try:
        result = check_tree(args.directory, args.variant, args.archive)
    except (ValueError, OSError, zipfile.BadZipFile) as error:
        print(f"REFUSED: {error}", file=sys.stderr)
        return 1
    for name, size in result.items():
        limit = LIMITS.get(name)
        extra = f"; headroom {limit - size} bytes" if limit is not None and args.variant == "slim" else ""
        print(f"{name}: {size}{extra}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
