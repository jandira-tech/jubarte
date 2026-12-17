# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""Check emitted host contracts, using literal independent target expectations."""

import json
import importlib.util
import os
import re
from pathlib import Path
import shutil
import subprocess
import pytest
from gen_market_manifests import encode, generate, marketplace


TARGETS = ["macos-aarch64", "macos-x86_64", "linux-musl-x86_64", "linux-musl-aarch64", "windows-x86_64"]


@pytest.fixture(autouse=True)
def every_variant_released(request, monkeypatch):
    """Generation is tested for every variant, slim included, so it is ready
    when slim rejoins RELEASED_VARIANTS (arthrod/jubarte#335). The repository
    check reads the committed tree, which holds the released set alone."""
    if "repository" in request.node.name:
        return
    import gen_market_manifests
    monkeypatch.setattr(gen_market_manifests, "RELEASED_VARIANTS", ("full", "slim"))


def test_the_repository_generates_the_released_variants_alone():
    import gen_market_manifests
    assert gen_market_manifests.RELEASED_VARIANTS == ("full",)
    outputs = gen_market_manifests.generate("1.2.3")
    assert not any(path.startswith("packaging/generated/slim/") for path in outputs)
    assert all("-slim-" not in p["name"] for p in gen_market_manifests.marketplace("1.2.3")["plugins"])


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("variant", ["full", "slim"])
def test_market_launches_are_native_and_target_specific(target, variant):
    outputs = generate("1.2.3")
    prefix = f"packaging/generated/{variant}/{target}/"
    assert prefix + "manifest.json" in outputs, "target MCPB manifest must be generated"
    mcpb = json.loads(outputs[prefix + "manifest.json"])
    executable = "jubarte.exe" if target.startswith("windows") else "jubarte"
    assert mcpb["manifest_version"] == "0.4"
    assert mcpb["version"] == "1.2.3"
    assert mcpb["server"]["type"] == "binary"
    assert mcpb["server"]["entry_point"] == f"skills/jubarte/bin/{executable}"
    config = mcpb["server"]["mcp_config"]
    assert config["command"] == "${__dirname}/skills/jubarte/bin/" + executable
    assert config["args"] == ["mcp", "--root", "${user_config.root}"]
    assert mcpb["user_config"]["root"]["type"] == "directory"
    assert mcpb["user_config"]["root"]["required"] is True
    assert not mcpb["compatibility"].get("runtimes")
    plugin = json.loads(outputs[prefix + ".claude-plugin/plugin.json"])
    assert plugin["skills"] == "./skills/"
    assert plugin["icon"] == "./.claude-plugin/icon.svg"
    assert plugin["mcpServers"]["jubarte"]["command"] == "${CLAUDE_PLUGIN_ROOT}/skills/jubarte/bin/" + executable
    assert plugin["mcpServers"]["jubarte"]["args"] == ["mcp", "--root", "${user_config.root}"]
    gemini = json.loads(outputs[prefix + "gemini-extension.json"])
    assert gemini["mcpServers"]["jubarte"]["command"] == "${extensionPath}/skills/jubarte/bin/" + executable
    assert gemini["mcpServers"]["jubarte"]["args"] == ["mcp", "--root", "${workspacePath}"]
    codex = json.loads(outputs[prefix + ".codex-plugin/plugin.json"])
    assert codex["skills"] == "./skills/"
    registry = json.loads(outputs[prefix + "server.json"])
    assert registry["name"].endswith("/jubarte-" + variant + "-" + target.replace("_", "-"))
    package = registry["packages"][0]
    assert package["registryType"] == "mcpb"
    assert package["transport"] == {"type": "stdio"}
    assert package["identifier"].endswith(f"jubarte-{variant}-1.2.3-{target.replace(chr(45), chr(46))}.mcpb")
    assert package["fileSha256"] == "0" * 64


def test_marketplace_lists_all_ten_qualified_artifacts():
    market = marketplace("1.2.3")
    archives = [p for p in market["plugins"] if p["name"] != "jubarte"]
    assert len(archives) == 10
    assert len({p["name"] for p in archives}) == 10


def test_marketplace_leads_with_the_portable_repository_plugin():
    """`/plugin install jubarte@jubarte` installs the repository root, which
    launches `uvx jubarte-mcp` on any platform (arthrod/jubarte#336)."""
    first = marketplace("1.2.3")["plugins"][0]
    assert first["name"] == "jubarte"
    assert first["source"] == "./"


def test_marketplace_uses_installable_archives_and_kebab_names():
    import re

    market = marketplace("1.2.3")
    for plugin in market["plugins"][1:]:
        assert re.fullmatch(r"[a-z0-9-]+", plugin["name"])
        assert isinstance(plugin["source"], dict), "metadata-only directories are not installable plugins"
        assert plugin["source"]["source"] == "archive"
        assert plugin["source"]["url"].endswith(".zip")


def test_codex_skill_only_until_native_launch_variables_are_verified():
    for path, data in generate("1.2.3").items():
        if path.startswith("packaging/") and path.endswith(".codex-plugin/plugin.json"):
            assert "mcpServers" not in json.loads(data)


UVX = ["uvx", "--from", "jubarte-docx[mcp]==1.2.3", "jubarte-mcp"]


def test_root_manifests_are_platform_neutral_and_launch_uvx():
    """The source tree holds no binary, so the manifests a gallery reads from
    the repository root launch the PyPI server through uvx (#336)."""
    out = generate("1.2.3")
    gemini = json.loads(out["gemini-extension.json"])
    assert gemini["name"] == "jubarte"
    launch = gemini["mcpServers"]["jubarte"]
    assert [launch["command"], *launch["args"]] == [*UVX, "--root", "${workspacePath}"]
    claude = json.loads(out[".claude-plugin/plugin.json"])
    assert claude["name"] == "jubarte"
    launch = claude["mcpServers"]["jubarte"]
    assert [launch["command"], *launch["args"]] == [*UVX, "--root", "${user_config.root}"]
    codex = json.loads(out[".codex-plugin/plugin.json"])
    assert codex["name"] == "jubarte"
    assert codex["mcpServers"] == "./.mcp.json"
    launch = json.loads(out[".mcp.json"])["mcpServers"]["jubarte"]
    assert [launch["command"], *launch["args"]] == [*UVX, "--root", "."]
    for path in ("gemini-extension.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json", ".mcp.json", "server.json"):
        assert b"bin/jubarte" not in out[path], path
        assert b"macos-aarch64" not in out[path], path


def test_root_registry_record_is_the_one_canonical_server():
    record = json.loads(generate("1.2.3")["server.json"])
    assert record["name"] == "io.github.jandira-tech/jubarte"
    assert record["version"] == "1.2.3"
    pypi, *bundles = record["packages"]
    assert pypi["registryType"] == "pypi"
    assert pypi["identifier"] == "jubarte-mcp"
    assert pypi["version"] == "1.2.3"
    assert pypi["runtimeHint"] == "uvx"
    assert pypi["transport"] == {"type": "stdio"}
    assert [b["registryType"] for b in bundles] == ["mcpb"] * len(TARGETS)
    assert all(b["identifier"].startswith("https://github.com/jandira-tech/jubarte/releases/download/v1.2.3/jubarte-full-1.2.3-") for b in bundles)


def test_integration_generator_detects_missing_changed_and_stale_outputs(tmp_path):
    from gen_market_manifests import main

    (tmp_path / "Cargo.toml").write_text('[workspace.package]\nversion="1.2.3"\n')
    args = ["--root", str(tmp_path)]
    assert main([*args, "--check"]) == 1
    assert main(args) == 0
    shutil.copyfile(ROOT / ".claude-plugin/icon.svg", tmp_path / ".claude-plugin/icon.svg")
    assert main([*args, "--check"]) == 0
    manifest = tmp_path / "gemini-extension.json"
    manifest.write_text("{}")
    assert main([*args, "--check"]) == 1
    assert main(args) == 0
    (tmp_path / "packaging/generated/stale.json").write_text("{}")
    assert main([*args, "--check"]) == 1


def test_claude_root_is_required_user_config_not_conditional_project_variable():
    for path, data in generate("1.2.3").items():
        if path.startswith("packaging/") and path.endswith(".claude-plugin/plugin.json"):
            plugin = json.loads(data)
            assert plugin["mcpServers"]["jubarte"]["args"] == ["mcp", "--root", "${user_config.root}"]
            root = plugin["userConfig"]["root"]
            assert root["type"] == "directory"
            assert root["required"] is True
            assert root["title"] and root["description"]


@pytest.mark.parametrize("name", ["README.md", ".claude-plugin/icon.png", "nested/extra.txt"])
def test_integration_generator_refuses_unexpected_non_json_files(tmp_path, name):
    from gen_market_manifests import main

    (tmp_path / "Cargo.toml").write_text('[workspace.package]\nversion="1.2.3"\n')
    args = ["--root", str(tmp_path)]
    assert main(args) == 0
    shutil.copyfile(ROOT / ".claude-plugin/icon.svg", tmp_path / ".claude-plugin/icon.svg")
    assert main([*args, "--check"]) == 0
    extra = tmp_path / "packaging/generated/slim/macos-aarch64" / name
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_bytes(b"unexpected")
    assert main([*args, "--check"]) == 1


# These are filesystem/subprocess integration tests. No runtime installation or
# schema download is performed; offline developer/CI installations opt in.
ROOT = Path(__file__).resolve().parents[1]
MCPB = os.environ.get("MCPB_CLI") or shutil.which("mcpb")
CLAUDE = shutil.which("claude")
REGISTRY_SCHEMA = Path(os.environ.get("MCP_REGISTRY_SCHEMA", "packaging/schemas/2025-12-11/server.schema.json"))


@pytest.mark.skipif(not MCPB, reason="mcpb CLI unavailable (set MCPB_CLI)")
@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("variant", ["slim", "full"])
def test_integration_installed_validator_mcpb(tmp_path, target, variant):
    prefix = f"packaging/generated/{variant}/{target}/"
    path = tmp_path / "manifest.json"
    path.write_bytes(generate("1.2.3")[prefix + "manifest.json"])
    result = subprocess.run([MCPB, "validate", str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    invalid = json.loads(path.read_text())
    invalid["server"]["type"] = "not-a-server-type"
    path.write_text(json.dumps(invalid))
    result = subprocess.run([MCPB, "validate", str(path)], capture_output=True, text=True)
    assert result.returncode != 0, "validator must reject an invalid server type"


@pytest.mark.skipif(not CLAUDE, reason="Claude CLI unavailable")
@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("variant", ["slim", "full"])
def test_integration_installed_validator_claude(tmp_path, target, variant):
    prefix = f"packaging/generated/{variant}/{target}/"
    path = tmp_path / ".claude-plugin/plugin.json"
    path.parent.mkdir()
    path.write_bytes(generate("1.2.3")[prefix + ".claude-plugin/plugin.json"])
    shutil.copyfile(ROOT / ".claude-plugin/icon.svg", path.parent / "icon.svg")
    from package_skill import user_readme
    (tmp_path / "README.md").write_bytes(user_readme(variant, target, False, "1.2.3"))
    shutil.copytree(ROOT / "skills", tmp_path / "skills")
    env = dict(
        os.environ,
        CLAUDE_CONFIG_DIR=str(tmp_path / "config"),
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        DISABLE_TELEMETRY="1",
        DISABLE_ERROR_REPORTING="1",
    )
    result = subprocess.run(
        [CLAUDE, "plugin", "validate", "--strict", str(tmp_path)], capture_output=True, text=True, env=env
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "These checks found nothing to report" in result.stdout, result.stdout + result.stderr
    assert "Advice" not in result.stdout, result.stdout
    invalid = json.loads(path.read_text())
    invalid["userConfig"]["root"]["type"] = "not-a-config-type"
    path.write_text(json.dumps(invalid))
    result = subprocess.run(
        [CLAUDE, "plugin", "validate", "--strict", str(tmp_path)], capture_output=True, text=True, env=env
    )
    assert result.returncode != 0, "validator must reject an invalid userConfig type"


@pytest.mark.skipif(not CLAUDE, reason="Claude CLI unavailable")
def test_integration_installed_validator_marketplace(tmp_path):
    path = tmp_path / ".claude-plugin/marketplace.json"
    path.parent.mkdir()
    path.write_bytes(encode(marketplace("1.2.3")))
    env = dict(
        os.environ,
        CLAUDE_CONFIG_DIR=str(tmp_path / "config"),
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        DISABLE_TELEMETRY="1",
        DISABLE_ERROR_REPORTING="1",
    )
    result = subprocess.run(
        [CLAUDE, "plugin", "validate", "--strict", str(path)], capture_output=True, text=True, env=env
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(
    not REGISTRY_SCHEMA.is_file() or importlib.util.find_spec("jsonschema") is None,
    reason="offline pinned Registry schema/jsonschema unavailable (set MCP_REGISTRY_SCHEMA)",
)
def test_integration_installed_validator_registry():
    from jsonschema import Draft202012Validator
    from referencing import Registry

    schema = json.loads(REGISTRY_SCHEMA.read_text())
    assert schema["$id"] == "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
    # Empty registry deliberately prevents remote reference retrieval.
    validator = Draft202012Validator(schema, registry=Registry())
    for path, data in generate("1.2.3").items():
        if path.endswith("server.json"):
            validator.validate(json.loads(data))


def test_market_identities_share_unique_portable_slugs():
    import re

    names = []
    outputs = generate("1.2.3")
    for variant in ["slim", "full"]:
        for target in TARGETS:
            prefix = f"packaging/generated/{variant}/{target}/"
            expected = f"jubarte-{variant}-{target}".replace("_", "-")
            for suffix in [
                ".claude-plugin/plugin.json",
                ".codex-plugin/plugin.json",
                "gemini-extension.json",
                "manifest.json",
                "server.json",
            ]:
                name = json.loads(outputs[prefix + suffix])["name"].split("/")[-1]
                assert name == expected
                assert re.fullmatch(r"[a-z0-9-]+", name)
            names.append(expected)
    assert len(set(names)) == 10


def test_integration_generator_check_refuses_missing_plugin_icon(tmp_path):
    from gen_market_manifests import main

    (tmp_path / "Cargo.toml").write_text('[workspace.package]\nversion="1.2.3"\n')
    assert main(["--root", str(tmp_path)]) == 0
    assert main(["--root", str(tmp_path), "--check"]) == 1
    icon = tmp_path / ".claude-plugin/icon.svg"
    shutil.copyfile(ROOT / ".claude-plugin/icon.svg", icon)
    assert main(["--root", str(tmp_path), "--check"]) == 0
    icon.unlink()
    assert main(["--root", str(tmp_path), "--check"]) == 1


def test_the_dockerfile_installs_the_hash_locked_server_rooted_at_documents():
    text = generate("1.2.3")["Dockerfile"].decode()
    assert "COPY packaging/docker/requirements.txt /tmp/requirements.txt" in text
    assert "pip install --no-cache-dir --only-binary :all: --no-deps --require-hashes -r /tmp/requirements.txt" in text
    # The lock names the release, so a version bump leaves the Dockerfile alone.
    assert "1.2.3" not in text and generate("9.9.9")["Dockerfile"].decode() == text
    assert 'ENTRYPOINT ["jubarte-mcp", "--root", "/documents"]' in text


def test_the_docker_build_context_sends_the_lock_alone():
    lines = [l for l in (ROOT / ".dockerignore").read_text().splitlines() if l and not l.startswith("#")]
    assert lines == ["*", "!packaging/docker/requirements.txt"]


def test_the_repository_docker_lock_hashes_every_requirement():
    from docker_lock import LOCK, problems

    assert problems((ROOT / LOCK).read_text(encoding="utf-8")) == []


def test_the_dockerfile_base_is_pinned_by_digest_and_the_server_is_not_root():
    lines = generate("1.2.3")["Dockerfile"].decode().splitlines()
    base = next(l for l in lines if l.startswith("FROM "))
    assert re.fullmatch(r"FROM python:3\.12-slim@sha256:[0-9a-f]{64}", base), base
    users = [l for l in lines if l.startswith("USER ")]
    assert users == ["USER jubarte"], users
    # USER comes before the entry point, so the server never runs as root.
    assert lines.index("USER jubarte") < next(i for i, l in enumerate(lines) if l.startswith("ENTRYPOINT"))
    # Every pip install takes wheels only: no build script runs.
    pips = [l for l in lines if "pip install" in l]
    assert pips and all("--only-binary :all:" in l for l in pips), pips


def test_the_directory_plugin_folder_is_small_and_launches_uvx():
    """The Claude directory scans only plugins/jubarte/ (#336)."""
    out = generate("1.2.3")
    folder = sorted(p for p in out if p.startswith("plugins/jubarte/"))
    assert folder == ["plugins/jubarte/.claude-plugin/plugin.json", "plugins/jubarte/README.md", "plugins/jubarte/icon.svg"]
    plugin = json.loads(out["plugins/jubarte/.claude-plugin/plugin.json"])
    assert plugin["name"] == "jubarte"
    assert plugin["icon"] == "./icon.svg"
    launch = plugin["mcpServers"]["jubarte"]
    assert [launch["command"], *launch["args"]] == [*UVX, "--root", "${user_config.root}"]
