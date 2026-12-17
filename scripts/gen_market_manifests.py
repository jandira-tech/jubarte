#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""Generate committed market manifests from the single release target table."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import tomllib

ROOT = Path(__file__).resolve().parent.parent
# Sole target/variant authority for packaging and the release jobs,
# including the GitHub runner each target builds on.
TARGETS = {
    "macos-aarch64": {"rust": "aarch64-apple-darwin", "platform": "darwin", "arch": "arm64", "exe": "jubarte", "runner": "macos-latest"},
    "macos-x86_64": {"rust": "x86_64-apple-darwin", "platform": "darwin", "arch": "x64", "exe": "jubarte", "runner": "macos-15-intel"},
    "linux-musl-x86_64": {"rust": "x86_64-unknown-linux-musl", "platform": "linux", "arch": "x64", "exe": "jubarte", "runner": "ubuntu-latest"},
    "linux-musl-aarch64": {
        "rust": "aarch64-unknown-linux-musl",
        "platform": "linux",
        "arch": "arm64",
        "exe": "jubarte",
        "runner": "ubuntu-24.04-arm",
    },
    "windows-x86_64": {"rust": "x86_64-pc-windows-msvc", "platform": "win32", "arch": "x64", "exe": "jubarte.exe", "runner": "windows-latest"},
}
VARIANTS = {
    "full": {"suffix": "", "features": "cli,mcp,fast-alloc,embedded-fonts,self-update"},
    "slim": {"suffix": "-slim", "features": "cli,mcp,fast-alloc"},
}
# The variants a release ships: its skill, plugin and .mcpb assets, the
# marketplace and the MCP Registry records. Slim stays buildable and checked
# (package_skill.py, check_skill_package.py) but is left out until it meets
# its byte budget on every target: in 0.21.0 only macOS arm64 did
# (arthrod/jubarte#335).
RELEASED_VARIANTS = ("full",)
DESCRIPTION = "Read, edit, compare, validate and render Word documents with a bundled native engine."
REPO = "https://github.com/jandira-tech/jubarte"
PLUGIN_ICON = ".claude-plugin/icon.svg"
# The source marketplace describes the last published release, with its real
# archive digests (#312): scripts/pin_marketplace.py writes it after a
# release, so a version bump leaves it alone and --check validates its shape.
MARKETPLACE = ".claude-plugin/marketplace.json"
ZERO = "0" * 64
# The repository root holds no binary, so the manifests galleries read from
# it (Gemini's extension gallery, the Claude and Codex marketplaces, the MCP
# Registry's one server record) launch the PyPI launcher through uvx, on any
# platform (arthrod/jubarte#336). jubarte-python/mcp is that launcher.
SERVER_NAME = "io.github.jandira-tech/jubarte"
LAUNCHER = "jubarte-mcp"
ROOT_DESCRIPTION = "Read, edit, compare, validate and render Word .docx files, with tracked-changes redlines."


def version_at(root: Path) -> str:
    return tomllib.loads((root / "Cargo.toml").read_text())["workspace"]["package"]["version"]


def encode(value: object) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()


def slug(variant: str, target: str) -> str:
    return f"jubarte-{variant}-{target}".replace("_", "-")


def asset_platform(target: str) -> str:
    """Avoid the substring tokens used by every already-shipped self-updater."""
    return target.replace("-", ".")


def row_names(version: str, variant: str, target: str) -> tuple[str, str, str]:
    platform = asset_platform(target)
    return (
        f"jubarte-skill{VARIANTS[variant]['suffix']}-{version}-{platform}.zip",
        f"jubarte-{variant}-{version}-{platform}.mcpb",
        f"jubarte-plugin-{variant}-{version}-{platform}.zip",
    )


def record_name(variant: str, target: str) -> str:
    return f"server-{variant}-{asset_platform(target)}.json"


def manifests(version: str, target: str, variant: str, *, mcpb_sha256: str = "0" * 64) -> dict[str, bytes]:
    row = TARGETS[target]
    name = slug(variant, target)
    binary = "skills/jubarte/bin/" + row["exe"]
    metadata = {
        "name": name,
        "version": version,
        "description": DESCRIPTION,
        "author": {"name": "Jandira Technologies, LLC"},
        "homepage": "https://jubarte.pro",
        "repository": REPO,
        "license": "Apache-2.0",
        "keywords": ["docx", "word", "redline"],
    }
    claude = {
        **metadata,
        "name": name,
        "icon": "./" + PLUGIN_ICON,
        "userConfig": {
            "root": {
                "type": "directory",
                "title": "Document folder",
                "description": "Absolute folder Jubarte may read and write.",
                "required": True,
            }
        },
        "skills": "./skills/",
        "mcpServers": {
            "jubarte": {
                "command": "${CLAUDE_PLUGIN_ROOT}/" + binary,
                "args": ["mcp", "--root", "${user_config.root}"],
            }
        },
    }
    # Cached official Codex manifests establish skill loading. No guessed
    # workspace substitution or unverified native MCP launch is advertised.
    codex = {**metadata, "skills": "./skills/"}
    gemini = {
        "name": name,
        "version": version,
        "description": DESCRIPTION,
        "mcpServers": {
            "jubarte": {"command": "${extensionPath}/" + binary, "args": ["mcp", "--root", "${workspacePath}"]}
        },
        "contextFileName": "GEMINI.md",
    }
    command = "${__dirname}/" + binary
    mcpb = {
        "manifest_version": "0.4",
        "name": name,
        "display_name": "Jubarte",
        "version": version,
        "description": DESCRIPTION,
        "author": metadata["author"],
        "license": "Apache-2.0",
        "repository": {"type": "git", "url": REPO},
        "server": {
            "type": "binary",
            "entry_point": binary,
            "mcp_config": {
                "command": command,
                "args": ["mcp", "--root", "${user_config.root}"],
                "platform_overrides": {row["platform"]: {"command": command}},
            },
        },
        "compatibility": {"platforms": [row["platform"]]},
        "tools_generated": True,
        "user_config": {
            "root": {
                "type": "directory",
                "title": "Document folder",
                "description": "Absolute folder Jubarte may read and write.",
                "required": True,
            }
        },
    }
    registry = {
        "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
        "name": f"io.github.jandira-tech/{name}",
        "description": DESCRIPTION,
        "version": version,
        "repository": {"url": REPO, "source": "github"},
        "packages": [
            {
                "registryType": "mcpb",
                "identifier": f"{REPO}/releases/download/v{version}/{row_names(version, variant, target)[1]}",
                "fileSha256": mcpb_sha256,
                "transport": {"type": "stdio"},
            }
        ],
    }
    return {
        path: encode(data)
        for path, data in {
            ".claude-plugin/plugin.json": claude,
            ".codex-plugin/plugin.json": codex,
            "gemini-extension.json": gemini,
            "manifest.json": mcpb,
            "server.json": registry,
        }.items()
    }


def uvx(version: str, root: str) -> dict:
    """Run the server from jubarte-docx[mcp] of exactly this version: on PyPI
    with every release since 0.21.0, so a manifest on main always starts."""
    return {"command": "uvx", "args": ["--from", f"jubarte-docx[mcp]=={version}", LAUNCHER, "--root", root]}


def canonical_record(version: str, mcpb_sha256: dict[str, str] | None = None) -> dict:
    """The one MCP Registry server: the PyPI launcher, then each target's full
    .mcpb (its digest zero until a release measures it)."""
    digests = mcpb_sha256 or {}
    bundles = [
        {
            "registryType": "mcpb",
            "identifier": f"{REPO}/releases/download/v{version}/{row_names(version, 'full', target)[1]}",
            "fileSha256": digests.get(target, ZERO),
            "transport": {"type": "stdio"},
        }
        for target in TARGETS
    ]
    return {
        "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
        "name": SERVER_NAME,
        "title": "Jubarte",
        "description": ROOT_DESCRIPTION,
        "version": version,
        "websiteUrl": "https://jubarte.pro",
        "repository": {"url": REPO, "source": "github"},
        "packages": [
            {
                "registryType": "pypi",
                "registryBaseUrl": "https://pypi.org",
                "identifier": LAUNCHER,
                "version": version,
                "runtimeHint": "uvx",
                "transport": {"type": "stdio"},
                "packageArguments": [
                    {
                        "type": "named",
                        "name": "--root",
                        "description": "Folder Jubarte may read and write (default: the working directory).",
                        "format": "filepath",
                    }
                ],
            },
            *bundles,
        ],
    }


def root_manifests(version: str) -> dict[str, bytes]:
    """The source tree's own manifests: portable, launched through uvx."""
    metadata = {
        "name": "jubarte",
        "version": version,
        "description": ROOT_DESCRIPTION,
        "author": {"name": "Jandira Technologies, LLC"},
        "homepage": "https://jubarte.pro",
        "repository": REPO,
        "license": "Apache-2.0",
        "keywords": ["docx", "word", "redline", "mcp"],
    }
    claude = {
        **metadata,
        "icon": "./" + PLUGIN_ICON,
        "userConfig": {
            "root": {
                "type": "directory",
                "title": "Document folder",
                "description": "Absolute folder Jubarte may read and write.",
                "required": True,
            }
        },
        "skills": "./skills/",
        "mcpServers": {"jubarte": uvx(version, "${user_config.root}")},
    }
    codex = {**metadata, "skills": "./skills/", "mcpServers": "./.mcp.json"}
    gemini = {
        "name": "jubarte",
        "version": version,
        "description": ROOT_DESCRIPTION,
        "mcpServers": {"jubarte": uvx(version, "${workspacePath}")},
        "contextFileName": "GEMINI.md",
    }
    return {
        path: encode(data)
        for path, data in {
            ".claude-plugin/plugin.json": claude,
            ".codex-plugin/plugin.json": codex,
            ".mcp.json": {"mcpServers": {"jubarte": uvx(version, ".")}},
            "gemini-extension.json": gemini,
            "server.json": canonical_record(version),
        }.items()
    } | {"Dockerfile": dockerfile(version)} | directory_plugin(version, claude)


# The Claude plugin directory scans the folder it is pointed at, and the
# repository is too large to scan in time: plugins/jubarte/ is the listing's
# own small folder. The server serves the jubarte skill itself, so the
# folder holds the launch, its icon and its README alone.
DIRECTORY_PLUGIN = "plugins/jubarte"


def directory_plugin(version: str, claude: dict) -> dict[str, bytes]:
    plugin = {k: v for k, v in claude.items() if k != "skills"}
    plugin["icon"] = "./icon.svg"
    readme = (
        "<!--\nSPDX-FileCopyrightText: 2026 Jandira Technologies, LLC\n\n"
        "SPDX-License-Identifier: Apache-2.0\n-->\n"
        "# Jubarte for Claude\n\n"
        "An MCP server for Word documents. It reads, edits, compares, validates and\n"
        "renders `.docx` files with Jubarte's Word-faithful engine; every edit comes\n"
        "back as a clean copy plus a tracked-changes redline that opens in Word.\n\n"
        "Install: `/plugin install jubarte --marketplace jandira-tech/jubarte`.\n"
        "Claude asks for the one folder Jubarte may read and write. The server runs\n"
        f"through [uv](https://docs.astral.sh/uv/): `uvx --from jubarte-docx[mcp]=={version} jubarte-mcp`.\n\n"
        "Tools: `docx_text`, `docx_edit`, `docx_compare`, `docx_render`,\n"
        "`docx_changes`, `docx_accept`, `docx_reject`, `docx_inspect`,\n"
        "`docx_validate`, `docx_comments`, `docx_audit`, `docx_capabilities` and\n"
        "`docx_view` (a document card in hosts that draw MCP Apps). The jubarte\n"
        "skill comes with the server.\n\n"
        "Source, documentation and the native per-platform bundles:\n"
        "https://github.com/jandira-tech/jubarte. Apache-2.0, Jandira Technologies, LLC.\n"
    )
    return {
        f"{DIRECTORY_PLUGIN}/.claude-plugin/plugin.json": encode(plugin),
        f"{DIRECTORY_PLUGIN}/README.md": readme.encode(),
        f"{DIRECTORY_PLUGIN}/icon.svg": (ROOT / PLUGIN_ICON).read_bytes(),
    }


# python:3.12-slim's multi-architecture index, pinned by digest so a
# rebuild of the same release starts from the same image (OpenSSF Scorecard
# Pinned-Dependencies). Move it here: the Dockerfile is generated from it.
DOCKER_BASE = "python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
# The hash-locked install the image takes (scripts/docker_lock.py).
DOCKER_LOCK = "packaging/docker/requirements.txt"
# The server runs as this unprivileged user, never root (SonarCloud S6471).
DOCKER_UID = 10001


def dockerfile(version: str) -> bytes:
    """The container Glama's checks and the Docker MCP Catalog build: the
    released server from PyPI, rooted at /documents (mount your folder).

    It installs packaging/docker/requirements.txt, which pins the newest
    release on PyPI and every dependency by SHA-256 (OpenSSF Scorecard
    Pinned-Dependencies); scripts/docker_lock.py writes it at release step
    12, once the release is on PyPI, so `version` does not appear here.
    pip takes wheels only (SonarCloud S8541): no package's build script runs
    in the image. Run it as your own user so what it writes is yours.
    """
    del version  # the lock, not the tree's version, names the release
    return (
        "# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        "# Generated by scripts/gen_market_manifests.py; edit it there.\n"
        "# docker run -i --rm --user \"$(id -u):$(id -g)\" -v \"$PWD\":/documents jubarte\n"
        f"FROM {DOCKER_BASE}\n"
        f"COPY {DOCKER_LOCK} /tmp/requirements.txt\n"
        "RUN pip install --no-cache-dir --only-binary :all: --no-deps --require-hashes -r /tmp/requirements.txt \\\n"
        "    && rm /tmp/requirements.txt \\\n"
        f"    && useradd --create-home --uid {DOCKER_UID} jubarte \\\n"
        "    && mkdir /documents && chown jubarte /documents\n"
        "USER jubarte\n"
        "WORKDIR /documents\n"
        'ENTRYPOINT ["jubarte-mcp", "--root", "/documents"]\n'
    ).encode()


def marketplace(version: str) -> dict:
    """The plugin marketplace for `version`, its archive digests left zero."""
    plugins = [
        {
            "name": slug(variant, target),
            "version": version,
            "description": DESCRIPTION,
            "source": {
                "source": "archive",
                "url": f"{REPO}/releases/download/v{version}/{row_names(version, variant, target)[2]}",
                "sha256": ZERO,
            },
        }
        for variant in RELEASED_VARIANTS
        for target in TARGETS
    ]
    # First, the repository itself: portable, it launches `uvx jubarte-mcp`.
    plugins.insert(0, {"name": "jubarte", "version": version, "description": ROOT_DESCRIPTION, "source": "./"})
    return {
        "name": "jubarte",
        "owner": {"name": "Jandira Technologies, LLC"},
        "metadata": {"description": DESCRIPTION, "version": version},
        "plugins": plugins,
    }


def _without_digests(data: dict) -> dict:
    copy = json.loads(json.dumps(data))
    for plugin in copy.get("plugins", []):
        if isinstance(plugin, dict) and isinstance(plugin.get("source"), dict):
            plugin["source"].pop("sha256", None)
    return copy


def check_marketplace(data: dict) -> None:
    """Refuse a marketplace that is not the template of the version it names
    with a 64-hex digest per archive (zero until a release pins it)."""
    version = data.get("metadata", {}).get("version") if isinstance(data, dict) else None
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", version):
        raise ValueError("marketplace names no version")
    if _without_digests(data) != _without_digests(marketplace(version)):
        raise ValueError(f"marketplace differs from the {version} template")
    for plugin in data["plugins"]:
        if not isinstance(plugin["source"], dict):
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", str(plugin["source"].get("sha256"))):
            raise ValueError(f"{plugin['name']}: sha256 is not 64 lowercase hex")


def generate(version: str) -> dict[str, bytes]:
    outputs = {}
    for variant in RELEASED_VARIANTS:
        for target in TARGETS:
            folder = f"packaging/generated/{variant}/{target}"
            outputs.update(
                {f"{folder}/{path}": content for path, content in manifests(version, target, variant).items()}
            )
    # The source tree's own manifests launch the PyPI launcher; the
    # per-target wrappers above carry the native engine.
    outputs.update(root_manifests(version))
    count = len(TARGETS) * len(RELEASED_VARIANTS)
    outputs['scripts/release_skill_checklist.txt'] = (
        '# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC\n'
        '# SPDX-License-Identifier: Apache-2.0\n'
        f'12|you|Check the skill release assets: {count} skill ZIPs, {count} plugin ZIPs, '
        f'{count} MCPBs, {count} per-target Registry records, 1 server.json (the one Registry server), '
        '1 marketplace.json, 1 sizes.json, 1 skill-artifact-digests.json; '
        'all named in SHA256SUMS.txt|gh release view v@V@ --web\n'
    ).encode()
    return outputs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    outputs = generate(version_at(args.root))
    drift = []
    # The icon is a hand-maintained asset, shared by the root and every wrapper.
    # Generation must not overwrite it; check mode refuses a dangling icon path.
    if args.check and not (args.root / PLUGIN_ICON).is_file():
        drift.append(PLUGIN_ICON)
    source = args.root / MARKETPLACE
    if args.check:
        try:
            check_marketplace(json.loads(source.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError) as error:
            drift.append(f"{MARKETPLACE} ({error})")
    elif not source.is_file():
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(encode(marketplace(version_at(args.root))))
    for rel, data in outputs.items():
        path = args.root / rel
        if args.check:
            if not path.is_file() or path.read_bytes() != data:
                drift.append(rel)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    generated = args.root / "packaging/generated"
    if generated.exists():
        drift.extend(
            p.relative_to(args.root).as_posix()
            for p in generated.rglob("*")
            if (p.is_file() or p.is_symlink()) and p.relative_to(args.root).as_posix() not in outputs
        )
    if drift:
        print("Manifest drift:\n" + "\n".join(drift), file=sys.stderr)
        return 1
    print(f"{len(outputs)} manifests {'checked' if args.check else 'generated'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
