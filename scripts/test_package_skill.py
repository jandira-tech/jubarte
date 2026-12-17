# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""Pure deterministic ZIP tests; filesystem integration tests are labelled below."""

import io
import stat
import zipfile

import pytest
from package_skill import zip_bytes


def test_zip_is_sorted_reproducible_with_fixed_metadata_and_executable_mode():
    files = {
        "bin/jubarte": b"native executable",
        "SKILL.md": b"---\nname: jubarte\n---\n",
        "references/a.md": b"hello\n",
    }
    first = zip_bytes(files)
    assert first.startswith(b"PK"), "packager must emit a ZIP"
    assert first == zip_bytes(dict(reversed(list(files.items()))))
    with zipfile.ZipFile(io.BytesIO(first)) as archive:
        assert archive.namelist() == ["jubarte/SKILL.md", "jubarte/bin/jubarte", "jubarte/references/a.md"]
        for info in archive.infolist():
            assert archive.read(info) == files[info.filename.removeprefix("jubarte/")]
            assert info.date_time == (1980, 1, 1, 0, 0, 0)
            assert info.extra == info.comment == b""
            mode = info.external_attr >> 16
            assert stat.S_ISREG(mode)
            assert stat.S_IMODE(mode) == (0o755 if "/bin/" in info.filename else 0o644)


@pytest.mark.parametrize("path", ["../escape", "/absolute", "bin/../bad"])
def test_zip_refuses_unsafe_names(path):
    with pytest.raises(ValueError, match="path"):
        zip_bytes({path: b"x"})


def test_windows_executable_has_unix_execute_bits_too():
    data = zip_bytes({"bin/jubarte.exe": b"MZ"})
    assert data.startswith(b"PK")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert stat.S_IMODE(archive.infolist()[0].external_attr >> 16) == 0o755


def test_integration_packages_canonical_bytes_and_stages_native_wrapper(tmp_path):
    from pathlib import Path
    from package_skill import package
    from check_skill_package import check_tree

    root = Path(__file__).resolve().parents[1]
    binary = tmp_path / "native"
    binary.write_bytes(native_header("macos-aarch64"))
    stage = tmp_path / "market"
    from gen_market_manifests import row_names, version_at
    (tmp_path / "one").mkdir()
    (tmp_path / "one" / row_names(version_at(root), "slim", "macos-aarch64")[1]).write_bytes(b"bundle bytes")
    archive = package(root, "slim", "macos-aarch64", binary, tmp_path / "one", stage)
    second = package(root, "slim", "macos-aarch64", binary, tmp_path / "two")
    import tomllib

    version = tomllib.loads((root / "Cargo.toml").read_text())["workspace"]["package"]["version"]
    assert archive.name == f"jubarte-skill-slim-{version}-macos.aarch64.zip"
    assert archive.read_bytes() == second.read_bytes()
    extracted = stage / "skills/jubarte"
    for source in (root / "skills/jubarte").rglob("*"):
        if source.is_file():
            assert (extracted / source.relative_to(root / "skills/jubarte")).read_bytes() == source.read_bytes()
    assert (extracted / "bin/jubarte").stat().st_mode & 0o111 == 0o111
    assert check_tree(extracted, "slim", archive)["executable"] == 32
    assert (stage / "manifest.json").is_file()
    assert (stage / ".claude-plugin/icon.svg").read_bytes() == (root / ".claude-plugin/icon.svg").read_bytes()
    with pytest.raises(ValueError, match="new"):
        package(root, "slim", "macos-aarch64", binary, tmp_path / "three", stage)


def test_integration_binary_symlink_is_refused(tmp_path):
    from pathlib import Path
    from package_skill import package, main

    binary = tmp_path / "native"
    binary.write_bytes(b"x")
    link = tmp_path / "link"
    link.symlink_to(binary)
    with pytest.raises(ValueError, match="symlink"):
        package(Path(__file__).resolve().parents[1], "slim", "macos-aarch64", link, tmp_path / "out")
    from gen_market_manifests import ROOT, row_names, version_at
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / row_names(version_at(ROOT), "slim", "macos-aarch64")[1]).write_bytes(b"bundle bytes")
    assert (
        main(
            [
                "--variant",
                "slim",
                "--target",
                "windows-x86_64",
                "--binary",
                str(link),
                "--output",
                str(tmp_path / "out"),
            ]
        )
        == 1
    )


def test_integration_package_cli_full_windows(tmp_path):
    from package_skill import main

    binary = tmp_path / "native"
    binary.write_bytes(native_header("windows-x86_64"))
    from gen_market_manifests import ROOT, row_names, version_at
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / row_names(version_at(ROOT), "slim", "macos-aarch64")[1]).write_bytes(b"bundle bytes")
    assert (
        main(
            [
                "--variant",
                "full",
                "--target",
                "windows-x86_64",
                "--binary",
                str(binary),
                "--output",
                str(tmp_path / "out"),
            ]
        )
        == 0
    )
    [archive] = (tmp_path / "out").glob("*.zip")
    with zipfile.ZipFile(archive) as zipped:
        assert zipped.read("jubarte/bin/jubarte.exe") == native_header("windows-x86_64")


def native_header(target):
    """Small format fixtures: Mach-O mach_header_64, ELF64 Ehdr, PE32+."""
    import struct

    if target.startswith("macos"):
        cpu = 0x0100000C if target.endswith("aarch64") else 0x01000007
        return struct.pack("<8I", 0xFEEDFACF, cpu, 0, 2, 0, 0, 0, 0)
    if target.startswith("linux"):
        cpu = 183 if target.endswith("aarch64") else 62
        return b"\x7fELF\x02\x01\x01" + bytes(9) + struct.pack("<HHI", 2, cpu, 1) + bytes(40)
    data = bytearray(328)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 64)
    data[64:68] = b"PE\0\0"
    struct.pack_into("<H", data, 68, 0x8664)
    struct.pack_into("<H", data, 84, 240)
    struct.pack_into("<H", data, 86, 0x22)
    struct.pack_into("<H", data, 88, 0x20B)
    return bytes(data)


@pytest.mark.parametrize(
    "target",
    [
        "macos-aarch64",
        "macos-x86_64",
        "linux-musl-x86_64",
        "linux-musl-aarch64",
        "windows-x86_64",
    ],
)
def test_integration_binary_format_and_cpu_must_match_target(tmp_path, target):
    from pathlib import Path
    from package_skill import package

    root = Path(__file__).resolve().parents[1]
    binary = tmp_path / "binary"
    for wrong in ["macos-aarch64", "macos-x86_64", "linux-musl-x86_64", "linux-musl-aarch64", "windows-x86_64"]:
        if wrong != target:
            binary.write_bytes(native_header(wrong))
            with pytest.raises(ValueError, match=r"binary.*target"):
                package(root, "slim", target, binary, tmp_path / "out")
            assert not (tmp_path / "out").exists()
    binary.write_bytes(native_header(target))
    assert package(root, "slim", target, binary, tmp_path / "out").is_file()


@pytest.mark.parametrize("data", [b"", b"MZ", b"native test fixture", b"\xcf\xfa\xed\xfe", b"\x7fELF"])
def test_integration_truncated_or_unknown_binary_is_refused(tmp_path, data):
    from pathlib import Path
    from package_skill import package

    binary = tmp_path / "binary"
    binary.write_bytes(data)
    with pytest.raises(ValueError, match=r"binary.*target"):
        package(Path(__file__).resolve().parents[1], "slim", "macos-aarch64", binary, tmp_path / "out")


def test_integration_mcpb_stage_contains_only_desktop_payload_and_user_readme(tmp_path):
    from pathlib import Path
    from package_skill import main

    binary = tmp_path / "native"
    binary.write_bytes(native_header("macos-aarch64"))
    market = tmp_path / "market"
    desktop = tmp_path / "desktop"
    from gen_market_manifests import ROOT, row_names, version_at
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / row_names(version_at(ROOT), "slim", "macos-aarch64")[1]).write_bytes(b"bundle bytes")
    common = ["--variant", "slim", "--target", "macos-aarch64", "--binary", str(binary), "--output", str(tmp_path / "out")]
    # The Desktop bundle first, then the market wrapper that records its digest.
    assert main([*common, "--mcpb-dir", str(desktop)]) == 0
    assert main([*common, "--market-dir", str(market)]) == 0
    assert {p.name for p in desktop.iterdir()} == {"README.md", "manifest.json", "skills"}
    assert (desktop / "skills/jubarte/bin/jubarte").read_bytes() == binary.read_bytes()
    user_readme = (market / "README.md").read_text()
    assert "/plugin install jubarte-slim-macos-aarch64@jubarte" in user_readme
    assert "/plugin install jubarte-slim-macos-aarch64 --marketplace jandira-tech/jubarte" in user_readme
    from gen_market_manifests import ROOT, version_at

    assert f"/plugin marketplace add https://github.com/jandira-tech/jubarte/releases/download/v{version_at(ROOT)}/marketplace.json" in user_readme
    assert "Claude Code 2.1.275 or later" in user_readme
    assert "For older Claude Code, use the two-step form" in user_readme
    assert "jubarte mcp --root" in user_readme
    assert "Layer 8" not in user_readme
    assert "Document folder" in (desktop / "README.md").read_text()
    assert (Path(__file__).resolve().parents[1] / "packaging/README.md").read_text() != user_readme


def test_integration_git_attributes_pin_skill_text_to_lf():
    import subprocess

    result = subprocess.run(
        [
            "git",
            "check-attr",
            "eol",
            "--",
            "skills/jubarte/SKILL.md",
            "skills/jubarte/references/commands.md",
            "skills/jubarte/references/example.txt",
            "GEMINI.md",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert all(line.endswith(": eol: lf") for line in result.stdout.splitlines())
    assert len(result.stdout.splitlines()) == 4


@pytest.mark.parametrize("desktop", [False, True])
def test_integration_failed_stage_is_removed_and_retry_reports_original_error(tmp_path, desktop):
    from package_skill import stage_wrapper, zip_bytes

    # Real post-write failures: missing Gemini context, or a missing required
    # package file in Desktop's extracted-tree verification.
    files = {
        "SKILL.md": b"skill\n",
        "bin/jubarte": native_header("macos-aarch64"),
        "LICENSE": b"license",
        "NOTICE": b"notice",
        "THIRD_PARTY_NOTICES.md": b"notices",
    }
    if desktop:
        del files["LICENSE"]
    archive = tmp_path / "input.zip"
    archive.write_bytes(zip_bytes(files))
    from gen_market_manifests import row_names
    (tmp_path / row_names("1.2.3", "slim", "macos-aarch64")[1]).write_bytes(b"bundle")
    folder = tmp_path / "stage"
    for _ in range(2):
        error = ValueError if desktop else FileNotFoundError
        message = "required" if desktop else "GEMINI"
        with pytest.raises(error, match=message):
            stage_wrapper(tmp_path, folder, files, "1.2.3", "macos-aarch64", "slim", archive, desktop)
        assert not folder.exists()
    assert not list(tmp_path.glob("stage.partial*"))


def test_integration_failed_staging_leaves_no_archive_or_wrapper(tmp_path, monkeypatch):
    # Review of #293 (gitar-bot): a failed wrapper stage publishes nothing.
    from pathlib import Path

    from gen_market_manifests import ROOT, row_names, version_at
    from package_skill import check_tree, package

    binary = tmp_path / "native"
    binary.write_bytes(native_header("macos-aarch64"))
    out = tmp_path / "out"
    out.mkdir()
    (out / row_names(version_at(ROOT), "slim", "macos-aarch64")[1]).write_bytes(b"bundle bytes")
    calls = []
    real = check_tree

    def fail_second(*args, **kwargs):
        calls.append(args)
        if len(calls) == 2:
            raise ValueError("staged tree refused")
        return real(*args, **kwargs)

    monkeypatch.setattr("package_skill.check_tree", fail_second)
    with pytest.raises(ValueError, match="staged tree refused"):
        package(Path(ROOT), "slim", "macos-aarch64", binary, out, tmp_path / "market", tmp_path / "desktop")
    assert sorted(p.name for p in out.iterdir()) == [row_names(version_at(ROOT), "slim", "macos-aarch64")[1]]
    assert not (tmp_path / "market").exists() and not (tmp_path / "desktop").exists()


def test_integration_full_payload_over_the_archive_bound_is_refused_before_writing(tmp_path):
    # Review of #293 (CodeRabbit): the gate refuses a full archive past 64 MiB.
    from pathlib import Path

    from check_skill_package import FULL_ARCHIVE_BOUND
    from gen_market_manifests import ROOT
    from package_skill import package

    binary = tmp_path / "native"
    binary.write_bytes(native_header("macos-aarch64") + b"\0" * FULL_ARCHIVE_BOUND)
    with pytest.raises(ValueError, match="full archive bytes"):
        package(Path(ROOT), "full", "macos-aarch64", binary, tmp_path / "out")
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())


def test_integration_market_and_mcpb_dirs_in_one_call_are_refused(tmp_path, capsys):
    # Review of #327 (CodeRabbit): the market wrapper records the .mcpb's
    # digest, and in one call it was staged before that .mcpb existed (or
    # beside a stale one). Two calls, the Desktop bundle first, are the way.
    from package_skill import main

    binary = tmp_path / "native"
    binary.write_bytes(native_header("macos-aarch64"))
    output = tmp_path / "out"
    code = main(["--variant", "slim", "--target", "macos-aarch64", "--binary", str(binary),
                 "--output", str(output), "--market-dir", str(tmp_path / "market"),
                 "--mcpb-dir", str(tmp_path / "desktop")])
    assert code == 1
    assert "--market-dir" in capsys.readouterr().err
    assert not output.exists()
    assert not (tmp_path / "market").exists() and not (tmp_path / "desktop").exists()
