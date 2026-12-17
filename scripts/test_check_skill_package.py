# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""Pure inventory tests: disk IO is covered separately by integration tests."""

import json

import stat

import pytest
from check_skill_package import Entry, _children, check_entries, check_tree, tree_entries


def test_archive_refuses_overlapping_member_payloads():
    import io
    import struct
    import zipfile
    import zlib
    from check_skill_package import archive_entries

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("jubarte/a", b"A")
        archive.writestr("jubarte/b", b"B")
    data = bytearray(buffer.getvalue())
    central = data.index(b"PK\x01\x02")
    payload_start = 30 + len("jubarte/a")
    payload = data[payload_start:central]
    for offset in [14, central + 16]:
        struct.pack_into("<I", data, offset, zlib.crc32(payload))
    for offset in [18, 22, central + 20, central + 24]:
        struct.pack_into("<I", data, offset, len(payload))
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        with pytest.raises((ValueError, zipfile.BadZipFile), match=r"[Oo]verlap"):
            archive_entries(archive)


def test_archive_refuses_central_directory_encryption_flag():
    import io
    import struct
    import zipfile
    from check_skill_package import archive_entries

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("jubarte/a", b"A")
    data = bytearray(buffer.getvalue())
    central = data.index(b"PK\x01\x02")
    struct.pack_into("<H", data, central + 8, 1)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        with pytest.raises(ValueError, match=r"encrypt|flag"):
            archive_entries(archive)


@pytest.mark.parametrize(
    ("entries", "reason"),
    [
        ([Entry("bin/jubarte", 16_777_216)], "protocol bytes"),
        ([Entry(f"references/{i}.md", 0) for i in range(513)], "protocol files"),
        ([Entry("bin/jubarte", 1, "symlink")], "symlink"),
        ([Entry("SKILL.md", 1), Entry("SKILL.md", 1)], "duplicate"),
        ([Entry("references/a.md", 1), Entry("references/A.md", 1)], "duplicate"),
        ([Entry("manifest.json", 1, content=b'{"server":{"mcp_config":{"command":"uvx"}}}')], "launcher"),
        ([Entry("/etc/passwd", 1)], "path"),
        ([Entry("../outside", 1)], "path"),
        ([Entry("a/../outside", 1)], "path"),
        ([Entry("C:\\outside", 1)], "path"),
        ([Entry("a//b", 1)], "path"),
        ([Entry("pipe", 1, "special")], "special"),
    ],
)
def test_refuses_unsafe_inventory(entries, reason):
    with pytest.raises(ValueError, match=reason):
        check_entries(entries, "protocol")


@pytest.mark.parametrize(
    "command",
    [
        *[
            "${__dirname}/bin/server." + ext
            for ext in ["py", "js", "mjs", "cjs", "ts", "bat", "ps1", "com", "pl", "rb", "jar"]
        ],
        ["uvx", "jubarte"],
        ["${__dirname}/bin/jubarte"],
        {"run": "uvx jubarte"},
        None,
        "uvx",
        "npx",
        "python",
        "python3",
        "python3.15",
        "node",
        "uv",
        "pip",
        "pip3",
        "/usr/bin/python3",
        r"C:\\bin\\node.exe",
        "env uvx",
        'sh -c "npx run"',
    ],
)
def test_refuses_dependency_launchers(command):
    content = json.dumps({"platform_overrides": {"win32": {"command": command}}}).encode()
    with pytest.raises(ValueError, match="launcher"):
        check_entries([Entry("manifest.json", len(content), content=content)])


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        (Entry("bin/jubarte", 15_728_641), "executable"),
        (Entry("SKILL.md", 24_577), "SKILL.md bytes"),
        (Entry("SKILL.md", 500, content=b"\n" * 500), "SKILL.md lines"),
        (Entry("references/a.md", 262_145), "references"),
        (Entry("NOTICE", 131_073), "notices"),
    ],
)
def test_slim_component_budgets(entry, reason):
    with pytest.raises(ValueError, match=reason):
        check_entries([entry])


def test_slim_total_budget():
    with pytest.raises(ValueError, match="slim total"):
        check_entries(
            [
                Entry("bin/jubarte", 15_728_640),
                Entry("references/a", 262_144),
                Entry("NOTICE", 131_072),
                Entry("extra", 24_577),
            ]
        )


def test_slim_file_budget():
    with pytest.raises(ValueError, match="slim files"):
        check_entries([Entry(f"references/{i}", 0) for i in range(129)])


def test_exact_budgets_are_accepted_and_headroom_measured():
    result = check_entries(
        [
            Entry("bin/jubarte", 15_728_640),
            Entry("SKILL.md", 24_576, content=b"x\n" * 499),
            Entry("references/a", 262_144),
            Entry("NOTICE", 131_072),
        ]
    )
    assert result["total"] == 16_146_432
    assert result["headroom"] == 0
    assert result["files"] == 4


def test_full_skips_slim_component_budgets_only():
    result = check_entries([Entry("bin/jubarte", 16_000_000)], "full")
    assert result["total"] == 16_000_000
    assert result["headroom"] is None


def test_full_carries_embedded_fonts_past_the_byte_ceiling():
    # The full variant exists because it does not fit (#270): no byte ceiling.
    result = check_entries([Entry("bin/jubarte", 22_873_718)], "full")
    assert result["total"] == 22_873_718
    assert result["headroom"] is None


def test_full_still_refuses_the_protocol_file_limit():
    with pytest.raises(ValueError, match="protocol files"):
        check_entries([Entry(f"references/{i}", 0) for i in range(513)], "full")


def test_protocol_exact_file_limit_and_below_byte_limit():
    entries = [Entry(f"references/{i}", 0) for i in range(511)] + [Entry("bin/jubarte", 16_777_215)]
    assert check_entries(entries, "protocol")["headroom"] == 0


@pytest.mark.parametrize("name", ["bin/JUBARTE/child", "BIN/other"])
def test_parent_file_collisions_and_case_alias_directories_are_refused(name):
    with pytest.raises(ValueError, match=r"collision|alias"):
        check_entries([Entry("bin/jubarte", 1), Entry(name, 1)])


@pytest.mark.parametrize(
    "name",
    [
        "CON",
        "references/a.",
        "references/a:stream",
        "references/a ",
        "a|b",
        "a*b",
        "a?b",
        "a<b",
        "a>b",
        'a"b',
        "a\x01b",
        "a\x1fb",
        "x" * 256,
        "\U0001f600" * 128,
    ],
)
def test_names_unsafe_on_windows_are_refused_on_every_host(name):
    with pytest.raises(ValueError, match="path"):
        check_entries([Entry(name, 1)])


def test_invalid_json_and_invalid_variant_are_refused():
    with pytest.raises(ValueError, match="JSON"):
        check_entries([Entry("manifest.json", 1, content=b"{")])
    with pytest.raises(ValueError, match="variant"):
        check_entries([], "typo")
    with pytest.raises(ValueError, match="negative"):
        check_entries([Entry("bad", -1)])


def test_directories_do_not_count_as_files_and_native_command_is_accepted():
    content = b'{"command":"${__dirname}/bin/jubarte", "args":["mcp","--root","/docs"]}'
    result = check_entries([Entry("bin", 0, "directory"), Entry("manifest.json", len(content), content=content)])
    assert result["files"] == 1


def test_integration_tree_checks_symlink_special_file_and_root(tmp_path):
    from check_skill_package import tree_entries

    link = tmp_path / "link"
    link.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="symlink"):
        tree_entries(tmp_path)
    with pytest.raises(ValueError, match="root"):
        tree_entries(link)
    link.unlink()
    import os

    os.mkfifo(tmp_path / "fifo")
    with pytest.raises(ValueError, match="special"):
        tree_entries(tmp_path)


def test_integration_archive_preserves_duplicate_evidence(tmp_path):
    import zipfile
    from check_skill_package import check_tree, main

    root = tmp_path / "jubarte"
    (root / "bin").mkdir(parents=True)
    for name in ["SKILL.md", "LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md", "bin/jubarte"]:
        (root / name).write_bytes(b"x")
    archive = tmp_path / "duplicate.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        for path in root.rglob("*"):
            if path.is_file():
                zipped.write(path, "jubarte/" + path.relative_to(root).as_posix())
        with pytest.warns(UserWarning, match="Duplicate"):
            zipped.writestr("jubarte/SKILL.md", b"x")
    with pytest.raises(ValueError, match="duplicate"):
        check_tree(root, "slim", archive)
    assert main([str(root)]) == 0
    assert main([str(root), "--archive", str(archive)]) == 1
    (root / "NOTICE").unlink()
    with pytest.raises(ValueError, match="required"):
        check_tree(root)


@pytest.mark.parametrize("name", ["../outside", "jubarte/../outside", "jubarte//absolute"])
def test_integration_archive_paths_are_checked_before_reading(tmp_path, name):
    import zipfile
    from check_skill_package import archive_entries

    archive = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr(name, b"x")
    with zipfile.ZipFile(archive) as zipped:
        with pytest.raises(ValueError, match="path"):
            check_entries(archive_entries(zipped))


@pytest.mark.parametrize("command", ["/usr/bin/env", "sh", "bash", "cmd.exe", "powershell.exe"])
def test_indirect_runtime_launches_are_refused(command):
    content = json.dumps({"command": command, "args": ["uvx", "server"]}).encode()
    with pytest.raises(ValueError, match="launcher"):
        check_entries([Entry("manifest.json", len(content), content=content)])


def test_integration_archive_cannot_hide_modified_extracted_bytes(tmp_path):
    import zipfile
    from check_skill_package import check_tree

    root = tmp_path / "jubarte"
    (root / "bin").mkdir(parents=True)
    names = ["SKILL.md", "LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md", "bin/jubarte"]
    for name in names:
        (root / name).write_bytes(b"x")
    archive = tmp_path / "skill.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("jubarte/", b"")
        zipped.writestr("jubarte/bin/", b"")
        for name in names:
            zipped.writestr("jubarte/" + name, b"x")
    assert check_tree(root, "slim", archive)["files"] == 5
    (root / "NOTICE").write_bytes(b"y")
    with pytest.raises(ValueError, match="bytes differ"):
        check_tree(root, "slim", archive)
    (root / "NOTICE").write_bytes(b"yy")
    with pytest.raises(ValueError, match="inventory differ"):
        check_tree(root, "slim", archive)


@pytest.mark.parametrize("mode", [0o120777, 0o010644])
def test_integration_zip_links_and_special_files_are_refused(tmp_path, mode):
    import zipfile
    from check_skill_package import archive_entries

    archive = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        entry = zipfile.ZipInfo("jubarte/bad")
        entry.external_attr = mode << 16
        zipped.writestr(entry, b"outside")
    with zipfile.ZipFile(archive) as zipped:
        with pytest.raises(ValueError, match=r"symlink|special"):
            check_entries(archive_entries(zipped))


@pytest.mark.parametrize("compression", [0, 8])
def test_archive_refuses_forged_uncompressed_size_and_prefix_crc(compression):
    import io
    import struct
    import zipfile
    import zlib
    from check_skill_package import archive_entries

    payload = b"B" * 400_000
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        archive.writestr("jubarte/bin/jubarte", payload)
    data = bytearray(buffer.getvalue())
    central = data.index(b"PK\x01\x02")
    for offset in [14, central + 16]:
        struct.pack_into("<I", data, offset, zlib.crc32(payload[:10]))
    for offset in [22, central + 24]:
        struct.pack_into("<I", data, offset, 10)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        with pytest.raises(ValueError, match=r"archive.*size"):
            archive_entries(archive)


def test_archive_bounded_decompression_refuses_actual_protocol_overflow():
    import io
    import struct
    import zipfile
    import zlib
    from check_skill_package import archive_entries

    payload = b"x" * 16_777_216
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("jubarte/bin/jubarte", payload)
    data = bytearray(buffer.getvalue())
    central = data.index(b"PK\x01\x02")
    for offset in [14, central + 16]:
        struct.pack_into("<I", data, offset, zlib.crc32(payload[:1]))
    for offset in [22, central + 24]:
        struct.pack_into("<I", data, offset, 1)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        with pytest.raises(ValueError, match=r"archive.*size"):
            archive_entries(archive)


@pytest.mark.parametrize("compression", [0, 8])
def test_archive_measures_complete_valid_payloads(compression):
    import io
    import zipfile
    from check_skill_package import archive_entries

    buffer = io.BytesIO()
    payload = b"valid data" * 10000
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        archive.writestr("jubarte/references/data.md", payload)
    with zipfile.ZipFile(io.BytesIO(buffer.getvalue())) as archive:
        [entry] = archive_entries(archive)
    assert entry.size == len(payload)
    assert entry.content == payload


@pytest.mark.parametrize("name", ["SKILL.md", "references/guide.md"])
def test_skill_text_requires_lf_for_reproducibility(name):
    with pytest.raises(ValueError, match="LF"):
        check_entries([Entry(name, 6, content=b"text\r\n")])


def test_integration_tree_refuses_crlf_references(tmp_path):
    from check_skill_package import tree_entries

    (tmp_path / "references").mkdir()
    (tmp_path / "references/guide.md").write_bytes(b"text\r\n")
    with pytest.raises(ValueError, match="LF"):
        check_entries(tree_entries(tmp_path))


def _deflated_zeros(size):
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("jubarte/bin/jubarte", bytes(size))
    return buffer


def test_full_archive_past_the_protocol_ceiling_is_read(tmp_path):
    # A full skill zip is ~22.9 MB extracted (#270); its archive must be readable.
    import zipfile
    from check_skill_package import archive_entries

    with zipfile.ZipFile(_deflated_zeros(20_000_000)) as archive:
        [entry] = archive_entries(archive, "full")
    assert entry.size == 20_000_000


def test_full_archive_still_has_a_decompression_bound():
    import zipfile
    from check_skill_package import archive_entries

    with zipfile.ZipFile(_deflated_zeros(67_108_865)) as archive:
        with pytest.raises(ValueError):
            archive_entries(archive, "full")


# Review of #293 (gitar-bot, CodeRabbit): archive and tree preflight.
def _zip(members):
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for info, data in members:
            archive.writestr(info, data)
    return buffer.getvalue()


def test_slim_archive_preflight_uses_slim_limits_before_reading_payloads():
    import io
    import zipfile

    from check_skill_package import archive_entries

    members = [(f"jubarte/references/r{i}.md", b"x") for i in range(129)]
    with zipfile.ZipFile(io.BytesIO(_zip(members))) as archive:
        with pytest.raises(ValueError, match="slim files"):
            archive_entries(archive, "slim")


def test_archive_member_names_python_truncated_at_nul_are_refused():
    import io
    import zipfile

    from check_skill_package import archive_entries

    data = _zip([("jubarte/SKILL.mdXtail", b"---\n")]).replace(b"jubarte/SKILL.mdXtail", b"jubarte/SKILL.md\x00tail")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.infolist()[0].filename == "jubarte/SKILL.md"
        with pytest.raises(ValueError, match="unsafe archive name"):
            archive_entries(archive, "slim")


def test_root_record_with_link_mode_is_refused():
    import io
    import stat
    import zipfile

    from check_skill_package import archive_entries

    root = zipfile.ZipInfo("jubarte/")
    root.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(io.BytesIO(_zip([(root, b""), ("jubarte/SKILL.md", b"---\n")]))) as archive:
        with pytest.raises(ValueError, match="symlink"):
            archive_entries(archive, "slim")


@pytest.mark.parametrize(
    ("name", "mode"),
    [
        # A directory's name with a regular file's mode: is_dir() reads only
        # the trailing slash, so the mode must agree with it.
        ("jubarte/", stat.S_IFREG | 0o644),
        ("jubarte/references/", stat.S_IFREG | 0o644),
        # And a file's name with a directory's mode.
        ("jubarte/SKILL.txt", stat.S_IFDIR | 0o755),
    ],
)
def test_record_whose_mode_contradicts_its_name_is_refused(name, mode):
    import io
    import zipfile

    from check_skill_package import archive_entries

    record = zipfile.ZipInfo(name)
    record.external_attr = mode << 16
    with zipfile.ZipFile(io.BytesIO(_zip([(record, b""), ("jubarte/SKILL.md", b"---\n")]))) as archive:
        with pytest.raises(ValueError, match="mode contradicts its name"):
            archive_entries(archive, "slim")


def test_integration_oversized_text_is_refused_before_it_is_read(tmp_path, monkeypatch):
    from pathlib import Path

    from check_skill_package import tree_entries

    (tmp_path / "SKILL.md").touch()
    with open(tmp_path / "SKILL.md", "r+b") as handle:
        handle.truncate(2 * 1024 * 1024 * 1024)  # sparse: no disk used

    # tree_entries opens files through os.open: the sentinel sits there (and
    # on the Path readers), so opening SKILL.md before the size check fails
    # the test (review of #294; CodeAnt on #319: Path.open alone no longer
    # sees the read). Directories may still be opened to walk them.
    import os

    real_open = os.open

    def refuse(self, *args, **kwargs):
        raise AssertionError(f"read {self}")

    def guarded_open(path, flags, *args, **kwargs):
        if os.fspath(path).endswith("SKILL.md"):
            raise AssertionError(f"opened {path}")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(Path, "open", refuse)
    monkeypatch.setattr(Path, "read_bytes", refuse)
    monkeypatch.setattr(os, "open", guarded_open)
    with pytest.raises(ValueError, match="too large"):
        tree_entries(tmp_path)


def test_integration_a_file_swapped_for_a_symlink_after_the_walk_is_refused(tmp_path, monkeypatch):
    # Review of #315 (CodeAnt): between the walk and the read, SKILL.md is
    # replaced by a same-sized symlink to a file outside the root. The read
    # must not follow it.
    from check_skill_package import tree_entries

    root = tmp_path / "skill"
    root.mkdir()
    (root / "SKILL.md").write_bytes(b"---\nname: x\n---\n")
    outside = tmp_path / "secret"
    outside.write_bytes(b"S" * len((root / "SKILL.md").read_bytes()))
    real = Entry
    swapped = []

    # The walk records an entry after its stat: the swap lands there,
    # whichever calls (paths or descriptors) the walk makes.
    def swapping_entry(name, *args, **kwargs):
        if name == "SKILL.md" and not swapped:
            swapped.append(name)
            (root / "SKILL.md").unlink()
            (root / "SKILL.md").symlink_to(outside)
        return real(name, *args, **kwargs)

    monkeypatch.setattr("check_skill_package.Entry", swapping_entry)
    with pytest.raises(ValueError, match=r"symlink|changed"):
        entries = tree_entries(root)
        assert all(b"SSS" not in (e.content or b"") for e in entries), "read outside bytes"
    assert swapped


def test_integration_a_parent_swapped_for_a_symlink_during_the_walk_is_refused(tmp_path, monkeypatch):
    # CodeAnt on #319: O_NOFOLLOW guards only the last name. Once the walk
    # has seen references/ as a directory, it is swapped for a symlink to an
    # outside folder; listing or reading through it would capture and read
    # an outside inode. Every lookup must stay inside the directory seen.
    from check_skill_package import tree_entries

    root = tmp_path / "skill"
    (root / "references").mkdir(parents=True)
    (root / "SKILL.md").write_bytes(b"---\nname: x\n---\n")
    (root / "references" / "guide.md").write_bytes(b"inside\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_bytes(b"SECRET\n")
    real = Entry
    swapped = []

    def swapping_entry(name, *args, **kwargs):
        if name == "references" and not swapped:
            swapped.append(name)
            (root / "references").rename(tmp_path / "moved")
            (root / "references").symlink_to(outside, target_is_directory=True)
        return real(name, *args, **kwargs)

    monkeypatch.setattr("check_skill_package.Entry", swapping_entry)
    with pytest.raises(ValueError, match=r"symlink|changed"):
        entries = tree_entries(root)
        assert all(b"SECRET" not in (e.content or b"") for e in entries), "read outside bytes"
    assert swapped


def test_tree_refuses_a_text_file_over_the_read_bound(tmp_path, monkeypatch):
    monkeypatch.setattr("check_skill_package.TEXT_READ_BOUND", 8)
    (tmp_path / "SKILL.md").write_bytes(b"x" * 9)
    with pytest.raises(ValueError, match="too large to check"):
        tree_entries(tmp_path)


def test_tree_refuses_a_text_file_that_grows_after_its_size_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr("check_skill_package.TEXT_READ_BOUND", 8)
    skill = tmp_path / "SKILL.md"
    skill.write_bytes(b"x" * 64)
    # The walk takes each size from its own stat (the read checks the inode).
    _stat_reports(monkeypatch, skill, 4)
    with pytest.raises(ValueError, match="changed size"):
        tree_entries(tmp_path)


def _stat_reports(monkeypatch, target, reported):
    """The walk's own stat of `target` reports `reported` bytes.

    The seam is _children, which both walks (directory descriptors, or
    paths where the platform lacks them) list each folder through.
    """
    import os

    real_children = _children

    def children(folder):
        found = real_children(folder)
        if os.path.samestat(os.fstat(folder) if isinstance(folder, int) else folder.lstat(), target.parent.lstat()):
            found = [
                (name, os.stat_result((st.st_mode, st.st_ino, st.st_dev, 0, 0, 0, reported, 0, 0, 0)))
                if name == target.name else (name, st)
                for name, st in found
            ]
        return found

    monkeypatch.setattr("check_skill_package._children", children)


def _record_file_opens(monkeypatch):
    """Every file (not directory) the checker opens, by os.open or Path."""
    import os
    from pathlib import Path

    opened = []
    real_open = os.open
    real_path_open = Path.open

    def guarded(path, flags, *args, **kwargs):
        if not flags & getattr(os, "O_DIRECTORY", 0):
            opened.append(path)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", guarded)
    monkeypatch.setattr(Path, "open", lambda self, *a, **k: opened.append(self) or real_path_open(self, *a, **k))
    return opened


def test_tree_refuses_a_text_file_that_grows_below_the_read_bound(tmp_path, monkeypatch):
    # Review of #293 (CodeRabbit): growth under the bound kept the old size.
    monkeypatch.setattr("check_skill_package.TEXT_READ_BOUND", 64)
    skill = tmp_path / "SKILL.md"
    skill.write_bytes(b"x" * 6)
    _stat_reports(monkeypatch, skill, 4)
    with pytest.raises(ValueError, match="changed size"):
        tree_entries(tmp_path)


def test_tree_refuses_many_small_text_files_past_the_total_text_budget(tmp_path, monkeypatch):
    # Each file is under the bound; together they are not. Refused before
    # any of them is read into memory.
    monkeypatch.setattr("check_skill_package.TEXT_READ_BOUND", 8)
    (tmp_path / "references").mkdir()
    for n in range(3):
        (tmp_path / "references" / f"r{n}.md").write_bytes(b"x" * 4)
    reads = _record_file_opens(monkeypatch)
    with pytest.raises(ValueError, match="text budget"):
        tree_entries(tmp_path)
    assert reads == []


def test_tree_refuses_more_than_512_files_before_reading_any(tmp_path, monkeypatch):
    (tmp_path / "references").mkdir()
    for n in range(513):
        (tmp_path / "references" / f"r{n:03}.md").write_bytes(b"x")
    reads = _record_file_opens(monkeypatch)
    with pytest.raises(ValueError, match="513 > 512"):
        tree_entries(tmp_path)
    assert reads == []


def test_integration_a_file_swapped_for_a_fifo_after_the_walk_is_refused_without_blocking(tmp_path, monkeypatch):
    # Review of #327 (CodeRabbit): a read-only open of a FIFO waits for a
    # writer. The swapped name must be refused, not waited on.
    import os
    import threading

    from check_skill_package import tree_entries

    root = tmp_path / "skill"
    root.mkdir()
    (root / "SKILL.md").write_bytes(b"---\nname: x\n---\n")
    real = Entry
    swapped = []

    def swapping_entry(name, *args, **kwargs):
        if name == "SKILL.md" and not swapped:
            swapped.append(name)
            (root / "SKILL.md").unlink()
            os.mkfifo(root / "SKILL.md")
        return real(name, *args, **kwargs)

    monkeypatch.setattr("check_skill_package.Entry", swapping_entry)
    outcome = []

    def walk():
        try:
            tree_entries(root)
            outcome.append("read")
        except ValueError as error:
            outcome.append(str(error))

    worker = threading.Thread(target=walk, daemon=True)
    worker.start()
    worker.join(5)
    if worker.is_alive():
        # Release the blocked open so the test process can exit.
        os.close(os.open(root / "SKILL.md", os.O_WRONLY | os.O_NONBLOCK))
        worker.join(5)
        pytest.fail("the walk blocked on a FIFO")
    assert swapped
    assert outcome and "changed" in outcome[0], outcome


def _archived_tree(tmp_path, bin_bytes=b"x"):
    import zipfile

    root = tmp_path / "jubarte"
    (root / "bin").mkdir(parents=True)
    names = ["SKILL.md", "LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"]
    for name in names:
        (root / name).write_bytes(b"x")
    (root / "bin/jubarte").write_bytes(bin_bytes)
    archive = tmp_path / "skill.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("jubarte/", b"")
        zipped.writestr("jubarte/bin/", b"")
        for name in names:
            zipped.writestr("jubarte/" + name, b"x")
        zipped.writestr("jubarte/bin/jubarte", bin_bytes)
    return root, archive


def test_integration_archive_comparison_reads_only_through_the_walk(tmp_path, monkeypatch):
    # Review of #327 (gitar-bot, CodeRabbit): after the walk, NOTICE is
    # swapped for a symlink to a file outside the root. The --archive
    # comparison must compare the bytes the walk read, and open nothing by
    # path: the outside file is never read.
    from pathlib import Path

    root, archive = _archived_tree(tmp_path)
    outside = tmp_path / "outside"
    outside.write_bytes(b"y")
    real_tree_entries = tree_entries

    def walk_then_swap(*args, **kwargs):
        entries = real_tree_entries(*args, **kwargs)
        (root / "NOTICE").unlink()
        (root / "NOTICE").symlink_to(outside)
        return entries

    def refuse(self, *args, **kwargs):
        raise AssertionError(f"read by path: {self}")

    monkeypatch.setattr("check_skill_package.tree_entries", walk_then_swap)
    monkeypatch.setattr(Path, "read_bytes", refuse)
    assert check_tree(root, "slim", archive)["files"] == 5


def test_integration_archive_comparison_reads_the_executable_by_its_walked_size(tmp_path, monkeypatch):
    # The executable is read by the walk's reader too, bounded by its size:
    # one that grows after its stat is refused, not read whole.
    root, archive = _archived_tree(tmp_path, b"MZ" * 4)
    assert check_tree(root, "slim", archive)["files"] == 5
    _stat_reports(monkeypatch, root / "bin/jubarte", 4)
    with pytest.raises(ValueError, match="changed size"):
        check_tree(root, "slim", archive)
