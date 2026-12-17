# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""Documentation integration contracts for the native distribution."""
from pathlib import Path

from gen_market_manifests import TARGETS, slug

ROOT = Path(__file__).resolve().parents[1]


def test_native_install_guide_has_real_artifact_names_and_font_boundary():
    guide = (ROOT / 'docs/adoption/skill.md').read_text(encoding='utf-8')
    for target in TARGETS:
        assert target in guide
    for command in ['gh release download', 'claude plugin', 'gemini extensions',
                    'codex mcp add', 'jubarte mcp --root', 'doctor --json']:
        assert command in guide
    for market in ['Claude Desktop', 'MCP Registry', 'Agent Skills', 'Smithery', 'skills.sh']:
        assert market in guide
    assert slug('slim', 'macos-aarch64') in guide
    assert 'FONT_UNAVAILABLE' in guide
    for doc in ['README.md', 'docs/adoption/install-matrix.md', 'docs/adoption/mcp.md']:
        assert 'skill.md' in (ROOT / doc).read_text(encoding='utf-8')


def test_native_mcp_docs_do_not_advertise_legacy_python_arguments():
    text = (ROOT / 'docs/adoption/mcp.md').read_text(encoding='utf-8')
    for obsolete in ['uvx', 'overwrite=false', 'default: the current', 'serves the Python']:
        assert obsolete not in text
    assert '--root /absolute/documents' in text


def test_crate_bootstrap_is_explicit_and_drafts_stay_drafts():
    guide = (ROOT / 'packaging/README.md').read_text(encoding='utf-8')
    assert 'cargo publish -p jubarte-mcp --locked' in guide
    assert 'short-lived' in guide
    folder = ROOT / 'docs/launch'
    assert len(list(folder.glob('*.md'))) == 12
    for p in folder.glob('*.md'):
        text = p.read_text(encoding='utf-8')
        assert 'SPDX-License-Identifier: Apache-2.0' in text[:4096]
        assert 'draft only' in text
    assert '[DECIDE]' in (folder / 'LAUNCH_CHECKLIST.md').read_text(encoding='utf-8')
    assert '14,360,646' in (folder / 'SOURCES.md').read_text(encoding='utf-8')


def test_integration_documented_mcp_tools_are_registered():
    import re
    source = (ROOT / 'crates/jubarte-mcp/src/tools/mod.rs').read_text(encoding='utf-8')
    registered = set(re.findall(r'tool::<[^>]+>\(\s*"(docx_\w+)"', source))
    assert registered
    invalid = {}
    for folder in ['docs/launch', 'docs/adoption']:
        for path in (ROOT / folder).rglob('*.md'):
            names = set(re.findall(r'\bdocx_\w+\b', path.read_text(encoding='utf-8')))
            if names - registered:
                invalid[str(path.relative_to(ROOT))] = sorted(names - registered)
    assert not invalid, invalid


def test_integration_launch_sources_resolve_to_repository_lines():
    import re
    ledger = (ROOT / 'docs/launch/SOURCES.md').read_text(encoding='utf-8')
    rows = [line.split('|') for line in ledger.splitlines() if re.match(r'\| S\d+[a-z]? \|', line)]
    assert rows
    for row in rows:
        paths = re.findall(r'`([^`]+)`', row[2])
        assert paths, row
        for name in paths:
            path = Path(name)
            assert not path.is_absolute() and '..' not in path.parts and '.scratch' not in path.parts, row
            assert (ROOT / path).is_file(), row
            count = len((ROOT / path).read_text(encoding='utf-8').splitlines())
            if 'lines ' in row[3]:
                for first, last in re.findall(r'(\d+)(?:[\u2013-](\d+))?', row[3]):
                    assert 1 <= int(first) <= int(last or first) <= count, row
            else:
                assert row[3].strip(), row
    for path in (ROOT / 'docs/launch').glob('*.md'):
        text = path.read_text(encoding='utf-8')
        assert '.scratch' not in text and not re.search(r'(?<![:/\w])/(?:Users|home|tmp|opt|absolute)(?:/|\b)', text), path


def test_signature_docs_distinguish_cli_zipsign_from_skill_attestations():
    text = (ROOT / 'docs/SELF_UPDATE.md').read_text(encoding='utf-8')
    assert 'signs every archive' not in text
    assert 'zipsign signs only CLI archives' in text
    for artifact in ['jubarte-skill-slim-X.Y.Z-macos.aarch64.zip',
                     'jubarte-plugin-slim-X.Y.Z-macos.aarch64.zip',
                     'jubarte-slim-X.Y.Z-macos.aarch64.mcpb']:
        assert f'gh attestation verify {artifact} --repo jandira-tech/jubarte' in text
    assert 'zipsign verify tar jubarte-X.Y.Z-linux-x86_64.tar.gz' in text
    assert 'zipsign verify zip jubarte-X.Y.Z-windows-x86_64.zip' in text
    guide = (ROOT / 'docs/adoption/skill.md').read_text(encoding='utf-8')
    assert 'zipsign' in guide and 'gh attestation verify' in guide
    assert 'pending' in guide and 'MCP_REGISTRY_NAMESPACE' in guide and 'OIDC' in guide


def test_readme_mcpb_download_uses_the_asset_platform_label():
    # The README's install table points at the installation guide for the
    # per-platform download (#336); the guide spells the asset's name.
    guide = (ROOT / 'docs/adoption/skill.md').read_text(encoding='utf-8')
    assert '"jubarte-$VARIANT-$VERSION-$PLATFORM.mcpb"' in guide
    for name in ['README.md', 'docs/adoption/skill.md']:
        text = (ROOT / name).read_text(encoding='utf-8')
        assert '"jubarte-$VARIANT-$VERSION-$TARGET.mcpb"' not in text


def test_integration_plugin_docs_offer_one_step_and_legacy_install():
    guide = (ROOT / 'docs/adoption/skill.md').read_text(encoding='utf-8')
    assert '/plugin install jubarte-slim-macos-aarch64 --marketplace jandira-tech/jubarte' in guide
    assert '2.1.275' in guide
    assert 'plugin marketplace add' in guide
    assert 'plugin install jubarte-slim-macos-aarch64@jubarte' in guide
    # The README leads with the portable plugin (#336) and keeps the pinned
    # per-platform archive; the root plugin is full, so its validator also
    # needs its own install line.
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    assert '/plugin install jubarte --marketplace jandira-tech/jubarte' in readme
    assert '2.1.275' in readme
    assert '/plugin install jubarte-full-macos-aarch64 --marketplace jandira-tech/jubarte' in readme


def test_integration_plugin_icon_is_the_licensed_whale_svg():
    import xml.etree.ElementTree as ET

    text = (ROOT / '.claude-plugin/icon.svg').read_text(encoding='utf-8')
    assert 'SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC' in text[:4096]
    assert 'SPDX-License-Identifier: Apache-2.0' in text[:4096]
    svg = ET.fromstring(text)
    assert svg.attrib['viewBox'] == '0 0 1024 1024'
    assert len(svg.findall('.//{http://www.w3.org/2000/svg}path')) == 3


def test_skill_mcp_guidance_matches_the_server():
    """Review of #327 (CodeRabbit): three claims the server does not keep."""
    skill = ' '.join((ROOT / 'skills/jubarte/SKILL.md').read_text(encoding='utf-8').split())
    # `read --no-page-markers` still lays out a file with no cached breaks.
    assert 'skips the layout pass' not in skill
    assert 'still runs the layout pass' in skill
    # docx_convert reads a .docx or Markdown, never a legacy .doc.
    assert 'No MCP tool reads a `.doc`' in skill
    # Kept revisions keep their authors: not every change is yours.
    assert 'every change carries your author' not in skill
    assert 'keep their own authors' in skill
