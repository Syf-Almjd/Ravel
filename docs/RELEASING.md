# Releasing ravel-security

One tag, `vX.Y.Z`, releases everything. The `Release` workflow (`.github/workflows/release.yml`) runs these jobs in order, and each starts only when the ones before it have passed:

1. **verify**, before anything is published:
   - the tag is `v` and both packages' version, and the tag's commit is on `main`;
   - every link to the repository spells `Syf-Almjd/Ravel` exactly, and every version the docs pin is this one;
   - neither npm, PyPI nor ghcr.io has this version yet;
   - the Python package builds, `twine check --strict` passes, and the wheel's tests pass;
   - the npm package builds and passes its tests, and `npm publish --dry-run` accepts it.
2. **image-test**: builds the server image and runs it with the steps of `.github/workflows/engine-image.yml`, the same check every pull request gets, `docker stop` included. A test in `.github/scripts` keeps the two copies of the steps the same.
3. **npm**: publishes the TypeScript client, with provenance.
4. **pypi**: publishes the Python package, with Trusted Publishing.
5. **image**: builds the image for amd64 and arm64 and pushes it to `ghcr.io/syf-almjd/ravel-security` as `X.Y.Z`, `X.Y` and `latest`, with provenance and an SBOM. Only this job can write packages.
6. **github-release**: a GitHub Release with the wheel, the sdist, the npm package, the OpenAPI schema and a `SHA256SUMS`. It downloads the two packages' artifacts by name, and stops before creating the release if its folder holds any other file (`release_checks.py assets`, whose tests run in CI).

The repository's name has a capital R: `Syf-Almjd/Ravel`. npm compares the repository URL in `package.json` with the repository a provenance build runs in, and CI checks that every link spells it this way. Use the same spelling in the forms below. The image's name on ghcr.io is lower case, as ghcr.io requires.

## Set up once, before the first release

### GitHub: environments and a tag rule

The `npm` and `pypi` jobs run in GitHub environments of those names. Set up both before the first release:

1. **Settings → Environments → New environment**, named `npm`, and another named `pypi`. In each:
   - **Deployment branches and tags → Selected branches and tags**, and add the tag rule `v*`, so only a version tag can deploy to it;
   - **Required reviewers**: yourself, so each publish waits for your approval after `verify` and `image-test` have passed.
2. **Settings → Rules → Rulesets → New ruleset → New tag ruleset**, named `release tags`, enforced, targeting the tags `v*`. Turn on **Restrict creations**, **Restrict updates**, **Restrict deletions** and **Block force pushes**, and add yourself (or the repository admin role) to the bypass list. Only you can then create a version tag, and a tag that has been released can't be moved.

### PyPI: Trusted Publishing, no token

1. Sign in at <https://pypi.org> with two-factor authentication on.
2. Open <https://pypi.org/manage/account/publishing/>. Under **Add a new pending publisher**, choose **GitHub** and fill in:

   | Field | Value |
   |---|---|
   | PyPI Project Name | `ravel-security` |
   | Owner | `Syf-Almjd` |
   | Repository name | `Ravel` |
   | Workflow name | `release.yml` |
   | Environment name | `pypi` |

   A pending publisher does not reserve the name. The first upload creates the project, and the publisher becomes the project's own, so make the first release soon after this step.

### npm: a token for the first publish

1. Sign in at <https://www.npmjs.com> with two-factor authentication on.
2. Open **Access Tokens → Generate New Token → Granular Access Token** and set:
   - **Name:** `ravel release`;
   - **Expiration:** short;
   - **Packages and scopes:** permission **Read and write**, on all packages, since `ravel-security` does not exist yet. You narrow it in step 5.

   If the form offers **Bypass two-factor authentication**, turn it on: the workflow can't type a one-time password. Copy the token.
3. In the `npm` environment on GitHub, under **Environment secrets → Add secret**, name the secret `NPM_TOKEN` and paste the token.
4. Each published version carries provenance (`npm publish --provenance`): a signed record of the workflow run that built it, shown on the package's npm page.
5. **After the first publish, replace the token with trusted publishing:**
   1. On npmjs.com, open the package `ravel-security` → **Settings → Trusted publishing → GitHub Actions**, and enter organization or user `Syf-Almjd`, repository `Ravel`, workflow filename `release.yml`, environment `npm`.
   2. Under **Publishing access**, choose to require two-factor authentication and disallow tokens.
   3. Delete the `NPM_TOKEN` secret, and revoke the token on npmjs.com.

   The workflow needs no change: it publishes with Node 24, whose npm (11.5.1 or newer) uses trusted publishing when no token is set.

### The image on ghcr.io

The `image` job pushes with the repository's own `GITHUB_TOKEN`, so there is nothing to set up. After the first push:

1. Open <https://github.com/users/Syf-Almjd/packages/container/package/ravel-security>.
2. Under **Package settings**, check the visibility, and make it **Public** if it is not, so that `docker pull` works without logging in.

The image's `org.opencontainers.image.source` label links the package to this repository.

## Make a release

1. On a branch, set the new version in these places, then open a pull request and merge it once CI is green:
   - `packages/ravel-check/src/ravel/__init__.py` (`__version__`);
   - `packages/ravel-check/tests/test_package.py`, which pins it;
   - `packages/ravel-check-js/package.json` and its lock file: `cd packages/ravel-check-js && npm version X.Y.Z --no-git-tag-version`;
   - `packages/ravel-check/openapi.json`: `ravel-security openapi > packages/ravel-check/openapi.json`, which carries the version;
   - `SECURITY.md`, whose table of supported versions names the engine's minor version (`0.3.x`, `< 0.3`); `backend/tests/test_deployment.py` checks it;
   - the version the docs pin: every `0.1.0`-style version in `docs/for-agents.md` (steps 2, 3, 4 and 10) and any other doc that names one. CI's `release-checks` job fails until each pinned version is the packages' version.
2. Tag the merge commit on `main` and push the tag:

   ```bash
   git switch main && git pull
   git tag -a vX.Y.Z -m "ravel-security X.Y.Z"
   git push origin vX.Y.Z
   ```

3. Watch the `Release` run under **Actions**, and approve the `npm` and `pypi` deployments.
4. Check the result:

   ```bash
   pip install "ravel-security[server]==X.Y.Z" && ravel-security verify
   npm view ravel-security@X.Y.Z repository.url      # git+https://github.com/Syf-Almjd/Ravel.git
   docker pull ghcr.io/syf-almjd/ravel-security:X.Y.Z
   ```

## When a release fails part way

A version can be uploaded to npm and to PyPI only once, even after it is deleted. What to do depends on the last job that passed:

| Failed job | What is published | What to do |
|---|---|---|
| `verify` or `image-test` | nothing | Fix the cause on `main`. Delete the tag (`git push origin :refs/tags/vX.Y.Z` and `git tag -d vX.Y.Z`), tag the fixed commit with the same version, and push the tag again. |
| `npm` | nothing | If the cause is the setup (the token, the environment, an approval that timed out, an npm outage), fix it and use **Re-run failed jobs** on the same run. Otherwise do as for `verify`. |
| `pypi` | npm only | If the cause is the setup (the pending publisher, the environment, an approval that timed out, a PyPI outage), fix it and use **Re-run failed jobs**: the run publishes the same files to PyPI and goes on. If PyPI refuses the files themselves, release the next patch version, and mark the npm one: `npm deprecate ravel-security@X.Y.Z "incomplete release: use X.Y.(Z+1)"`. |
| `image` | npm and PyPI | Fix the cause and use **Re-run failed jobs**. Pushing the image again under the same tags is safe. |
| `github-release` | npm, PyPI and the image | **Re-run failed jobs**, or delete a release left half made and re-run. |

Use **Re-run failed jobs**, never **Re-run all jobs**, once anything is published: `verify` would stop the run, since a registry now has the version. The files a re-run publishes are the ones the run built and tested, kept as the run's artifacts.

## Update the image's pins

The image's base is pinned by digest and every Python package in it by hash, so a build never picks up a change by itself. To take updates, such as a Python security release, on a branch:

```bash
cd packages/ravel-check
docker buildx imagetools inspect python:3.13-slim    # the Digest line: put it in both FROM lines of Dockerfile
uv pip compile pyproject.toml --extra server --generate-hashes --python-version 3.13 --python-platform linux --no-header
echo "hatchling>=1.27" | uv pip compile - --generate-hashes --python-version 3.13 --python-platform linux --no-header
```

Put the second command's output in `docker/requirements.txt` and the third's in `docker/build-requirements.txt`, below their comments. The pull request's `Engine image` check then builds and runs the image with the new pins.
