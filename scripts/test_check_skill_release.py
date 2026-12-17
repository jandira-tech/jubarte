# SPDX-FileCopyrightText: 2026 Jandira Technologies, LLC
# SPDX-License-Identifier: Apache-2.0
"""Release gate: pure inventory tests and explicitly filesystem integration tests."""
import io
import json
import stat
from pathlib import Path
import zipfile

import pytest
from gen_market_manifests import row_names, ROOT, TARGETS, VARIANTS, manifests, version_at
from package_skill import package, zip_bytes
from test_package_skill import native_header

from check_skill_release import artifact_names, check_inventory, check_release, prepare, main

VERSION = version_at(ROOT)


def test_inventory_requires_every_target_variant_and_kind():
    names = artifact_names(VERSION)
    assert len(names) == 30
    check_inventory([Path(n) for n in names], VERSION)
    for name in names:
        with pytest.raises(ValueError, match="missing"):
            check_inventory([Path(n) for n in names if n != name], VERSION)
        with pytest.raises(ValueError, match="duplicate"):
            check_inventory([Path(n) for n in names] + [Path("other") / name], VERSION)
    with pytest.raises(ValueError, match="unexpected"):
        check_inventory([Path(n) for n in names] + [Path("jubarte-skill-stale.zip")], VERSION)


@pytest.fixture(autouse=True)
def every_variant_released(request, monkeypatch):
    """The gate's tests run on every variant, slim included, so it is ready
    when slim rejoins RELEASED_VARIANTS (arthrod/jubarte#335)."""
    if request.node.name == "test_the_release_ships_full_alone_until_slim_meets_its_budget":
        return
    monkeypatch.setattr("check_skill_release.RELEASED_VARIANTS", tuple(VARIANTS))
    monkeypatch.setattr("gen_market_manifests.RELEASED_VARIANTS", tuple(VARIANTS))


def test_the_release_ships_full_alone_until_slim_meets_its_budget():
    from check_skill_release import RELEASED_VARIANTS as gate_variants
    from gen_market_manifests import RELEASED_VARIANTS as generated_variants
    assert generated_variants == ("full",)
    assert gate_variants is generated_variants


def bundle(folder):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(folder).as_posix())
    return output.getvalue()


@pytest.fixture
def dist(tmp_path):
    """Filesystem integration fixture; real packaging with synthetic format headers."""
    output = tmp_path / "dist"
    for target in TARGETS:
        binary = tmp_path / target
        binary.write_bytes(native_header(target))
        for variant in VARIANTS:
            market = tmp_path / f"market-{variant}-{target}"
            desktop = tmp_path / f"desktop-{variant}-{target}"
            package(ROOT, variant, target, binary, output, mcpb_dir=desktop)
            _, mcpb, plugin = row_names(VERSION, variant, target)
            (output / mcpb).write_bytes(bundle(desktop))
            package(ROOT, variant, target, binary, output, market_dir=market)
            (output / plugin).write_bytes(bundle(market))
    return output


def test_integration_prepare_hashes_and_gate_then_stage(dist, tmp_path):
    prepare(dist, VERSION)
    sizes = check_release(dist, VERSION)
    assert len(sizes) == 10
    assert all(s['total'] > 0 for s in sizes.values())
    assert main([str(dist), "--version", VERSION, "--stage", str(tmp_path / "published")]) == 0
    assert (tmp_path / "published/server.json").read_bytes() == (dist / "server.json").read_bytes()
    assert main([str(dist), "--version", VERSION]) == 0


@pytest.mark.parametrize("kind", ["server", "marketplace"])
def test_integration_wrong_hash_is_refused(dist, kind):
    prepare(dist, VERSION)
    path = dist / ("server-full-macos.aarch64.json" if kind == "server" else "marketplace.json")
    data = json.loads(path.read_text())
    if kind == "server":
        data['packages'][0]['fileSha256'] = '0' * 64
    else:
        data['plugins'][1]['source']['sha256'] = '0' * 64
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match=r"hash|metadata"):
        check_release(dist, VERSION)
    assert main([str(dist), "--version", VERSION]) == 1


def rewrite_skill(dist, variant, transform):
    suffix = VARIANTS[variant]['suffix']
    path = dist / f"jubarte-skill{suffix}-{VERSION}-macos.aarch64.zip"
    with zipfile.ZipFile(path) as z:
        files = {n.removeprefix('jubarte/'): z.read(n) for n in z.namelist()}
    transform(files)
    path.write_bytes(zip_bytes(files))
    # Keep both wrappers identical to the changed skill.
    for name in [f"jubarte-plugin-{variant}-{VERSION}-macos.aarch64.zip", f"jubarte-{variant}-{VERSION}-macos.aarch64.mcpb"]:
        p = dist / name
        with zipfile.ZipFile(p) as z:
            entries = {n: z.read(n) for n in z.namelist() if not n.startswith('skills/jubarte/')}
        entries.update({'skills/jubarte/' + n: b for n, b in files.items()})
        with zipfile.ZipFile(p, 'w', zipfile.ZIP_DEFLATED) as z:
            for n, b in entries.items():
                z.writestr(n, b)

    # A changed Desktop payload must have a matching Registry hash in the plugin.
    import hashlib
    _, desktop, plugin = row_names(VERSION, variant, 'macos-aarch64')
    def update_hash(entries):
        record = json.loads(entries['server.json'])
        record['packages'][0]['fileSha256'] = hashlib.sha256((dist / desktop).read_bytes()).hexdigest()
        entries['server.json'] = (json.dumps(record, indent=2) + '\n').encode()
    rewrite_wrapper(dist / plugin, update_hash)


def test_integration_full_over_16_mib_is_accepted_slim_is_refused(dist):
    def grow(files):
        files['bin/jubarte'] += bytes(17_000_000)
    rewrite_skill(dist, 'full', grow)
    prepare(dist, VERSION)
    assert check_release(dist, VERSION)['full/macos-aarch64']['total'] > 16_777_216
    rewrite_skill(dist, 'slim', grow)
    with pytest.raises(ValueError, match=r"bytes|budget|total"):
        prepare(dist, VERSION)


def test_integration_wrong_architecture_is_refused_even_with_correct_name(dist):
    rewrite_skill(dist, 'slim', lambda f: f.update({'bin/jubarte': native_header('macos-x86_64')}))
    with pytest.raises(ValueError, match=r"binary.*target"):
        prepare(dist, VERSION)


def test_integration_duplicate_zip_entry_refused_before_extraction(dist):
    path = dist / f"jubarte-skill-slim-{VERSION}-macos.aarch64.zip"
    with zipfile.ZipFile(path, 'a') as z, pytest.warns(UserWarning):
        z.writestr('jubarte/SKILL.md', 'duplicate')
    with pytest.raises(ValueError, match="duplicate"):
        prepare(dist, VERSION)


def test_integration_mcpb_payload_must_match_skill(dist):
    path = dist / f"jubarte-slim-{VERSION}-macos.aarch64.mcpb"
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('manifest.json', manifests(VERSION, 'macos-aarch64', 'slim')['manifest.json'])
    with pytest.raises(ValueError, match="payload"):
        prepare(dist, VERSION)


def test_integration_only_cli_archives_match_every_self_update_token():
    import re
    import yaml
    from check_skill_release import metadata
    source = (ROOT / "crates/jubarte-cli/src/update.rs").read_text()
    body = source.split("fn asset_target_for(", 1)[1].split("\n}", 1)[0]
    tokens = re.findall(r'=> "([^" ]+)"', body)
    assert tokens
    jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
    cli = {f"jubarte-{VERSION}-{row['artifact']}" +
           (".zip" if row['artifact'].startswith("windows") else ".tar.gz")
           for row in jobs["binaries"]["strategy"]["matrix"]["include"]}
    # metadata only needs read_bytes; no disk/network in the hash calculation.
    class Bytes:
        def read_bytes(self):
            return b"artifact"
    assets = artifact_names(VERSION)
    records = metadata({name: Bytes() for name in assets}, {}, VERSION)
    names = cli | assets | set(records) | {"SHA256SUMS.txt"}
    for token in tokens:
        matching = {name for name in names if token in name}
        assert len(matching) == 1 and matching <= cli, (token, matching)


@pytest.mark.parametrize('extra', ['bin/helper', 'references/extra.md'])
def test_integration_extra_skill_file_refused_even_when_wrappers_agree(dist, tmp_path, extra):
    rewrite_skill(dist, 'slim', lambda files: files.update({extra: b'extra'}))
    with pytest.raises(ValueError, match='inventory'):
        prepare(dist, VERSION)
    with pytest.raises(ValueError, match='inventory'):
        check_release(dist, VERSION, tmp_path / 'stage')
    assert not (tmp_path / 'stage').exists()


def rewrite_wrapper(path, transform):
    with zipfile.ZipFile(path) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    transform(files)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)


def test_integration_zero_wrapper_registry_hash_is_refused(dist):
    from check_skill_release import row_names
    plugin = dist / row_names(VERSION, 'slim', 'macos-aarch64')[2]
    def zero(files):
        record = json.loads(files['server.json'])
        record['packages'][0]['fileSha256'] = '0' * 64
        files['server.json'] = (json.dumps(record, indent=2) + '\n').encode()
    rewrite_wrapper(plugin, zero)
    with pytest.raises(ValueError, match='manifest'):
        prepare(dist, VERSION)


@pytest.mark.parametrize('variant', ['full', 'slim'])
def test_integration_missing_plugin_icon_is_refused(dist, variant):
    plugin = dist / row_names(VERSION, variant, 'macos-aarch64')[2]
    rewrite_wrapper(plugin, lambda files: files.pop('.claude-plugin/icon.svg', None))
    with pytest.raises(ValueError, match=r'icon\.svg'):
        prepare(dist, VERSION)


@pytest.mark.parametrize('variant', ['full', 'slim'])
def test_integration_changed_plugin_icon_is_refused(dist, variant):
    plugin = dist / row_names(VERSION, variant, 'macos-aarch64')[2]
    rewrite_wrapper(plugin, lambda files: files.update({'.claude-plugin/icon.svg': b'<svg/>'}))
    with pytest.raises(ValueError, match=r'icon\.svg'):
        prepare(dist, VERSION)


def test_integration_staged_wrapper_hash_names_the_uploaded_mcpb(dist):
    import hashlib
    from check_skill_release import row_names
    for variant in VARIANTS:
        for target in TARGETS:
            _, desktop, plugin = row_names(VERSION, variant, target)
            with zipfile.ZipFile(dist / plugin) as archive:
                record = json.loads(archive.read('server.json'))
            assert record['packages'][0]['fileSha256'] == hashlib.sha256((dist / desktop).read_bytes()).hexdigest()


@pytest.mark.parametrize('name', ['README.md', 'GEMINI.md'])
def test_integration_changed_wrapper_instructions_are_refused(dist, name):
    plugin = dist / row_names(VERSION, 'slim', 'macos-aarch64')[2]
    rewrite_wrapper(plugin, lambda files: files.update({name: b'wrong version or install name'}))
    with pytest.raises(ValueError, match='content'):
        prepare(dist, VERSION)


def test_integration_changed_desktop_readme_is_refused(dist):
    desktop = dist / row_names(VERSION, 'slim', 'macos-aarch64')[1]
    rewrite_wrapper(desktop, lambda files: files.update({'README.md': b'wrong install instructions'}))
    import hashlib
    plugin = dist / row_names(VERSION, 'slim', 'macos-aarch64')[2]
    def refresh_hash(files):
        record = json.loads(files['server.json'])
        record['packages'][0]['fileSha256'] = hashlib.sha256(desktop.read_bytes()).hexdigest()
        files['server.json'] = (json.dumps(record, indent=2) + '\n').encode()
    rewrite_wrapper(plugin, refresh_hash)
    with pytest.raises(ValueError, match='content'):
        prepare(dist, VERSION)


def test_integration_gate_records_all_artifact_digests_and_refuses_drift(dist):
    import hashlib
    prepare(dist, VERSION)
    digests = dist / 'skill-artifact-digests.json'
    assert digests.is_file(), 'gate must record the bytes to attest in the next job'
    expected = {name: hashlib.sha256((dist / name).read_bytes()).hexdigest()
                for name in artifact_names(VERSION)}
    assert json.loads(digests.read_bytes()) == expected
    data = json.loads(digests.read_bytes())
    data[next(iter(data))] = '0' * 64
    digests.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='metadata/hash'):
        check_release(dist, VERSION)


def test_gate_metadata_is_independent_of_download_discovery_order():
    from check_skill_release import metadata
    class Artifact:
        def __init__(self, name):
            self.name = name
        def read_bytes(self):
            return self.name.encode()
    names = sorted(artifact_names(VERSION))
    forward = {name: Artifact(name) for name in names}
    reverse = {name: Artifact(name) for name in reversed(names)}
    assert metadata(forward, {}, VERSION) == metadata(reverse, {}, VERSION)


def test_integration_gate_verifies_reordered_download(dist, tmp_path):
    import shutil
    prepare(dist, VERSION)
    downloaded = tmp_path / 'downloaded'
    downloaded.mkdir()
    for path in sorted(dist.iterdir(), reverse=True):
        shutil.copyfile(path, downloaded / path.name)
    assert check_release(downloaded, VERSION) == check_release(dist, VERSION)


def test_integration_a_failed_copy_leaves_no_partial_stage(dist, tmp_path, monkeypatch):
    # Review of #294: a copy that fails halfway must not leave some assets
    # staged and others missing.
    import shutil

    prepare(dist, VERSION)
    calls = []
    real = shutil.copyfile

    def failing(source, destination, *args, **kwargs):
        calls.append(destination)
        if len(calls) == 3:
            raise OSError("disk full")
        return real(source, destination, *args, **kwargs)

    monkeypatch.setattr("check_skill_release.shutil.copyfile", failing)
    stage = tmp_path / "stage"
    with pytest.raises(OSError, match="disk full"):
        check_release(dist, VERSION, stage)
    assert not stage.exists() or not any(stage.iterdir()), sorted(p.name for p in stage.iterdir())
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".stage-")], "temporary copy removed"


def test_integration_the_staging_copy_is_made_on_the_stage_file_system(dist, tmp_path, monkeypatch):
    # Review of #294: the renames into `stage` stay on one file system only
    # when the temporary copy is made inside `stage`; its parent can be on
    # another (a mounted volume), and `replace` cannot cross that boundary.
    import tempfile

    prepare(dist, VERSION)
    made = []
    real = tempfile.mkdtemp

    def recording(*args, **kwargs):
        if kwargs.get("prefix") == ".stage-":
            made.append(Path(kwargs["dir"]))
        return real(*args, **kwargs)

    monkeypatch.setattr("check_skill_release.tempfile.mkdtemp", recording)
    stage = tmp_path / "mount" / "stage"
    check_release(dist, VERSION, stage)
    assert made == [stage]
    assert not [p for p in stage.iterdir() if p.name.startswith(".stage-")], "temporary copy removed"


@pytest.mark.parametrize('kind', [1, 2], ids=['mcpb', 'plugin'])
@pytest.mark.parametrize(
    'name, mode',
    [('README.md', stat.S_IFDIR | 0o755), ('skills/jubarte/', stat.S_IFREG | 0o644)],
    ids=['file-named-record-with-directory-mode', 'directory-named-record-with-file-mode'],
)
def test_integration_wrapper_record_whose_mode_contradicts_its_name_is_refused(dist, kind, name, mode):
    """The wrappers get the skill ZIP's record-mode check (CodeAnt on #317)."""
    path = dist / row_names(VERSION, 'slim', 'macos-aarch64')[kind]
    with zipfile.ZipFile(path) as archive:
        records = [(info, archive.read(info)) for info in archive.infolist()]
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for info, data in records:
            if info.filename != name:
                archive.writestr(info, data)
        record = zipfile.ZipInfo(name)
        record.external_attr = mode << 16
        archive.writestr(record, {i.filename: d for i, d in records}.get(name, b''))
    with pytest.raises(ValueError, match='mode contradicts its name'):
        prepare(dist, VERSION)


@pytest.mark.parametrize('kind', [1, 2], ids=['mcpb', 'plugin'])
def test_integration_wrapper_record_name_python_truncated_at_nul_is_refused(dist, kind):
    """A wrapper record named `manifest.json\\0tail` reads back as manifest.json;
    the wrappers get the skill ZIP's original-name check (review of #327)."""
    path = dist / row_names(VERSION, 'slim', 'macos-aarch64')[kind]
    with zipfile.ZipFile(path) as archive:
        records = [(info.filename, archive.read(info)) for info in archive.infolist()]
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in records:
            archive.writestr('manifest.jsonXtail' if name == 'manifest.json' else name, data)
    data = path.read_bytes()
    assert data.count(b'manifest.jsonXtail') == 2  # the local and the central header
    path.write_bytes(data.replace(b'manifest.jsonXtail', b'manifest.json\x00tail'))
    with zipfile.ZipFile(path) as archive:
        assert 'manifest.json' in archive.namelist()
    with pytest.raises(ValueError, match='unsafe archive name'):
        prepare(dist, VERSION)
