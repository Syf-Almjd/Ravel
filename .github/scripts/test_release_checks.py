"""Tests for release_checks.py, run in CI by the release-checks job. The assets check guards a step that runs only on
a release tag, so it is tested here, on every pull request."""

import re
import subprocess

import pytest
import release_checks
from release_checks import check_assets, release_files

VERSION = "1.2.3"


def make(directory, names):
    for name in names:
        (directory / name).write_bytes(b"x")
    return directory


def test_the_release_files_are_the_wheel_the_sdist_the_npm_package_and_the_schema():
    assert release_files(VERSION) == {
        "ravel_security-1.2.3-py3-none-any.whl",
        "ravel_security-1.2.3.tar.gz",
        "ravel-security-1.2.3.tgz",
        "ravel-security-1.2.3-openapi.json",
    }


def test_exactly_the_release_files_pass(tmp_path):
    assert check_assets(make(tmp_path, release_files(VERSION)), VERSION) == []


def test_a_build_record_or_any_other_file_fails(tmp_path):
    make(tmp_path, [*release_files(VERSION), "Syf-Almjd~Ravel~2ER68H.dockerbuild"])
    assert check_assets(tmp_path, VERSION) == [f"{tmp_path}/Syf-Almjd~Ravel~2ER68H.dockerbuild is not a file a "
                                               "release attaches"]


def test_a_missing_file_or_another_version_fails(tmp_path):
    make(tmp_path, [name for name in release_files(VERSION) if not name.endswith(".tgz")])
    assert check_assets(tmp_path, VERSION) == [f"{tmp_path}/ravel-security-1.2.3.tgz is missing"]
    assert len(check_assets(tmp_path, "1.2.4")) == 7  # three of 1.2.3 that don't belong, four of 1.2.4 missing


def test_a_directory_or_a_link_in_place_of_a_file_fails(tmp_path):
    names = sorted(release_files(VERSION))
    make(tmp_path, names[1:])
    (tmp_path / names[0]).mkdir()
    assert check_assets(tmp_path, VERSION) == [f"{tmp_path}/{names[0]} is not a file"]
    (tmp_path / names[0]).rmdir()
    (tmp_path / names[0]).symlink_to(tmp_path / names[1])
    assert check_assets(tmp_path, VERSION) == [f"{tmp_path}/{names[0]} is not a file"]


def test_an_empty_or_missing_directory_fails(tmp_path):
    assert len(check_assets(tmp_path, VERSION)) == 4
    assert len(check_assets(tmp_path / "absent", VERSION)) == 4


def test_the_pin_pattern_finds_each_form_and_no_file_name():
    line = ('npm install ravel-security@1.2.3; pip install "ravel-security[server]==1.2.3"; '
            "ghcr.io/syf-almjd/ravel-security:1.2.3; pypi.org/pypi/ravel-security/1.2.3/json; version 1.2.3; "
            '"version": "1.2.3"; ravel-security-9.9.9.tgz; ravel-security:<version>')
    assert release_checks.PIN.findall(line) == ["1.2.3"] * 6


def test_the_release_builds_and_runs_the_image_with_the_steps_every_pull_request_runs():
    import yaml  # a local reusable workflow is not an action pinned by commit, so the release copies the steps

    workflows = release_checks.ROOT / ".github" / "workflows"
    pull_request = yaml.safe_load((workflows / "engine-image.yml").read_text())["jobs"]["image"]
    release = yaml.safe_load((workflows / "release.yml").read_text())["jobs"]["image-test"]
    assert release["steps"] == pull_request["steps"]
    assert release["needs"] == "verify" and release["permissions"] == {"contents": "read"}


def tarballs_published(text: str) -> list[str]:
    """The file each `npm publish` in a workflow names (its first argument that ends in .tgz)."""
    return [m.group(1) for m in re.finditer(r'npm publish[^\n]*?"?([^\s"]+\.tgz)"?', text)]


def test_npm_publish_names_its_file_as_a_path_npm_cannot_read_as_a_github_repository():
    # npm reads "dir/name.tgz" as the GitHub repository dir/name.tgz and tries to clone it; "./dir/name.tgz" or a
    # bare "name.tgz" is a file
    workflows = release_checks.ROOT / ".github" / "workflows"
    found = [f for w in sorted(workflows.glob("*.yml")) for f in tarballs_published(w.read_text())]
    assert found, "no npm publish found in the workflows"
    for name in found:
        assert name.startswith("./") or "/" not in name, name


def test_the_publish_path_check_refuses_the_form_npm_reads_as_a_repository():
    assert tarballs_published('run: npm publish "npm/ravel-security-$VERSION.tgz" --provenance') == [
        "npm/ravel-security-$VERSION.tgz"]
    assert tarballs_published('run: npm publish "./npm/ravel-security-$VERSION.tgz"') == [
        "./npm/ravel-security-$VERSION.tgz"]
    assert tarballs_published('npm publish --dry-run "ravel-security-1.tgz" --access public') == [
        "ravel-security-1.tgz"]

def pypi_check() -> str:
    """docs/for-agents.md step 2's PyPI check, as the doc writes it."""
    doc = (release_checks.ROOT / "docs" / "for-agents.md").read_text()
    start = doc.index("curl -s https://pypi.org/pypi/ravel-security/")
    return doc[start:doc.index("\n# published:", start)]


@pytest.mark.parametrize("answer, printed", [
    ('{"message": "Not Found"}', "not published"),  # PyPI's answer for a version it doesn't have
    ("", "not published"),  # no answer at all
    ('{"info": {"project_urls": null}}', "not published"),
    ('{"info": {"project_urls": {"Source": "https://github.com/Syf-Almjd/Ravel/tree/main/packages/ravel-check"}}}',
     "https://github.com/Syf-Almjd/Ravel/tree/main/packages/ravel-check"),
])
def test_the_docs_pypi_check_prints_one_clean_line_whatever_pypi_answers(tmp_path, answer, printed):
    (tmp_path / "answer").write_text(answer)
    fake_curl = f'curl() {{ cat "{tmp_path / "answer"}"; }}\n'
    r = subprocess.run(["bash", "-c", fake_curl + pypi_check()], capture_output=True, text=True, timeout=30)
    assert (r.stdout, r.stderr) == (printed + "\n", "")
