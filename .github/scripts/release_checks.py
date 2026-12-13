"""What a release relies on, checked on every pull request (ci.yml) and again before a release publishes (release.yml).

  python3 .github/scripts/release_checks.py urls OWNER/REPO
      Every link to this repository spells OWNER/REPO exactly, and package.json's repository URL is
      https://github.com/OWNER/REPO, which npm compares with the workflow's repository when it checks provenance.
  python3 .github/scripts/release_checks.py versions [--tag vX.Y.Z]
      The Python and npm packages have the same version, every version the docs pin is that version, and the tag,
      when given, is v<version>.
  python3 .github/scripts/release_checks.py assets DIR X.Y.Z
      DIR holds exactly the files a GitHub Release of X.Y.Z attaches: the wheel, the sdist, the npm package and the
      OpenAPI schema. Anything else, such as a build record another job uploaded, fails it.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE_JSON = ROOT / "packages/ravel-check-js/package.json"
PYPROJECT = ROOT / "packages/ravel-check/pyproject.toml"
INIT = ROOT / "packages/ravel-check/src/ravel/__init__.py"
DOCKERFILE = ROOT / "packages/ravel-check/Dockerfile"
DOCS = [
    ROOT / "docs/engine.md",
    ROOT / "docs/for-agents.md",
    ROOT / "docs/RELEASING.md",
    ROOT / "llms.txt",
    ROOT / "packages/ravel-check/README.md",
    ROOT / "packages/ravel-check-js/README.md",
]
LINK = re.compile(r"(?:github\.com|raw\.githubusercontent\.com)[/:]([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?(?=[/#@\s\"'`)>]|$)")
# ravel-security@1.2.3 (npm), ravel-security==1.2.3 or ravel-security[server]==1.2.3 (pip), ravel-security:1.2.3
# (image), ravel-security/1.2.3 (PyPI's JSON API), "version 1.2.3" in prose and "version": "1.2.3" in an example
PIN = re.compile(r'(?:ravel-security(?:\[server\])?(?:@|==|:|/)|\b[Vv]ersion |"version": ")'
                 r"(\d+\.\d+\.\d+(?:(?:a|b|rc|\.dev|\.post)\d+)?)")


def check_urls(repository: str) -> list[str]:
    owner, _, name = repository.partition("/")
    home = f"https://github.com/{repository}"
    problems = []

    package = json.loads(PACKAGE_JSON.read_text())
    url = package["repository"]["url"]
    normalized = url.removeprefix("git+").removesuffix(".git")
    if normalized != home:
        problems.append(f"package.json repository.url is {url!r}; it must be git+{home}.git")
    bugs = package["bugs"]["url"] if isinstance(package["bugs"], dict) else package["bugs"]
    for field, value in [("homepage", package["homepage"]), ("bugs", bugs)]:
        if not (value == home or value.startswith(home + "/")):
            problems.append(f"package.json {field} is {value!r}; it must be under {home}")

    for field, value in tomllib.loads(PYPROJECT.read_text())["project"]["urls"].items():
        if not (value == home or value.startswith(home + "/")):
            problems.append(f"pyproject.toml [project.urls] {field} is {value!r}; it must be under {home}")

    label = re.search(r'org\.opencontainers\.image\.source="([^"]+)"', DOCKERFILE.read_text())
    if not label or label.group(1) != home:
        problems.append(f"the Dockerfile's org.opencontainers.image.source must be {home}")

    for path in DOCS:
        for number, line in enumerate(path.read_text().splitlines(), 1):
            for match in LINK.finditer(line):
                link_owner, link_name = match.groups()
                same_repo = link_owner.lower() == owner.lower() and link_name.lower() == name.lower()
                if same_repo and (link_owner, link_name) != (owner, name):
                    problems.append(f"{path.relative_to(ROOT)}:{number}: {link_owner}/{link_name} must be {repository}")
    return problems


def check_versions(tag: str | None) -> list[str]:
    match = re.search(r'^__version__ = "([^"]+)"$', INIT.read_text(), re.M)
    python_version = match.group(1) if match else None
    npm_version = json.loads(PACKAGE_JSON.read_text())["version"]
    problems = []
    if python_version != npm_version:
        problems.append(f"the Python package is {python_version} and the npm package is {npm_version}")
    if tag is not None and tag != f"v{python_version}":
        problems.append(f"the tag is {tag}, not v{python_version}")
    pins = 0
    for path in DOCS:
        for number, line in enumerate(path.read_text().splitlines(), 1):
            for pinned in PIN.findall(line):
                pins += 1
                if pinned != python_version:
                    problems.append(f"{path.relative_to(ROOT)}:{number}: pins {pinned}, not {python_version}")
    if pins == 0:
        problems.append("no doc pins a version: the check would prove nothing")
    return problems


def release_files(version: str) -> set[str]:
    return {
        f"ravel_security-{version}-py3-none-any.whl",
        f"ravel_security-{version}.tar.gz",
        f"ravel-security-{version}.tgz",
        f"ravel-security-{version}-openapi.json",
    }


def check_assets(directory: Path, version: str) -> list[str]:
    expected = release_files(version)
    present = {path.name: path for path in directory.iterdir()} if directory.is_dir() else {}
    problems = [f"{directory}/{name} is not a file a release attaches" for name in sorted(set(present) - expected)]
    problems += [f"{directory}/{name} is missing" for name in sorted(expected - set(present))]
    problems += [f"{directory}/{name} is not a file" for name in sorted(expected & set(present))
                 if not present[name].is_file() or present[name].is_symlink()]
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("urls").add_argument("repository", help="OWNER/REPO, as in $GITHUB_REPOSITORY")
    commands.add_parser("versions").add_argument("--tag", help="the release tag, as in $GITHUB_REF_NAME")
    assets = commands.add_parser("assets")
    assets.add_argument("directory", type=Path)
    assets.add_argument("version")
    args = parser.parse_args()
    if args.command == "urls":
        problems = check_urls(args.repository)
    elif args.command == "versions":
        problems = check_versions(args.tag)
    else:
        problems = check_assets(args.directory, args.version)
    for problem in problems:
        print(f"::error::{problem}")
    print("ok" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
