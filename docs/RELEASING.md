# Releasing ravel-security

One tag, `vX.Y.Z`, releases everything:

- **The `Release` workflow** (`.github/workflows/release.yml`):
  - checks that the tag matches both packages' versions;
  - builds and tests both packages;
  - publishes the Python package to PyPI and the TypeScript client to npm, both named `ravel-security`;
  - creates a GitHub Release with the wheel, the sdist, the npm package, the OpenAPI schema and a `SHA256SUMS`.
- **The `Engine image` workflow** (`.github/workflows/engine-image.yml`) builds the server image, runs it and checks it, then pushes it to `ghcr.io/syf-almjd/ravel-security` as `X.Y.Z`, `X.Y` and `latest`.

Neither registry gets a package unless both packages pass their tests.

## Set up once, before the first release

### PyPI: Trusted Publishing, no token

1. Sign in at <https://pypi.org> with two-factor authentication on.
2. Open <https://pypi.org/manage/account/publishing/>. Under **Add a new pending publisher**, choose **GitHub** and fill in:

   | Field | Value |
   |---|---|
   | PyPI Project Name | `ravel-security` |
   | Owner | `Syf-Almjd` |
   | Repository name | `ravel` |
   | Workflow name | `release.yml` |
   | Environment name | `pypi` |

   A pending publisher does not reserve the name. The first upload creates the project, and the publisher becomes the project's own, so make the first release soon after this step.
3. On GitHub, open **Settings → Environments → New environment** and name it `pypi`. It needs no secret. Optionally:
   - **Deployment branches and tags → Selected branches and tags**, add the tag rule `v*`;
   - **Required reviewers**: yourself, so each upload waits for your approval.

### npm: a token for the first publish

1. Sign in at <https://www.npmjs.com> with two-factor authentication on.
2. Open **Access Tokens → Generate New Token → Granular Access Token** and set:
   - **Name:** `ravel release`;
   - **Expiration:** short;
   - **Packages and scopes:** permission **Read and write**, on all packages, since `ravel-security` does not exist yet. You narrow it in step 5.

   If the form offers **Bypass two-factor authentication**, turn it on: the workflow can't type a one-time password. Copy the token.
3. On GitHub, open **Settings → Environments → New environment** and name it `npm`. Under **Environment secrets → Add secret**, name the secret `NPM_TOKEN` and paste the token. The tag rule and reviewers from the PyPI section work here too.
4. Each published version carries provenance (`npm publish --provenance`): a signed record of the workflow run that built it, shown on the package's npm page.
5. **After the first publish, replace the token with trusted publishing:**
   1. On npmjs.com, open the package `ravel-security` → **Settings → Trusted publishing → GitHub Actions**, and enter organization or user `Syf-Almjd`, repository `ravel`, workflow filename `release.yml`, environment `npm`.
   2. Under **Publishing access**, choose to require two-factor authentication and disallow tokens.
   3. Delete the `NPM_TOKEN` secret, and revoke the token on npmjs.com.

   The workflow needs no change: it publishes with Node 24, whose npm (11.5.1 or newer) uses trusted publishing when no token is set.

### The image on ghcr.io

The workflow pushes with the repository's own `GITHUB_TOKEN`, so there is nothing to set up. After the first push:

1. Open <https://github.com/users/Syf-Almjd/packages/container/package/ravel-security>.
2. Under **Package settings**, check the visibility, and make it **Public** if it is not, so that `docker pull` works without logging in.

The image's `org.opencontainers.image.source` label links the package to this repository.

## Make a release

1. On a branch, set the new version in four places, then open a pull request and merge it once CI is green:
   - `packages/ravel-check/src/ravel/__init__.py` (`__version__`);
   - `packages/ravel-check/tests/test_package.py`, which pins it;
   - `packages/ravel-check-js/package.json` and its lock file: `cd packages/ravel-check-js && npm version X.Y.Z --no-git-tag-version`;
   - `packages/ravel-check/openapi.json`: `ravel-security openapi > packages/ravel-check/openapi.json`, which carries the version.
2. Tag the merge commit on `main` and push the tag:

   ```bash
   git switch main && git pull
   git tag -a vX.Y.Z -m "ravel-security X.Y.Z"
   git push origin vX.Y.Z
   ```

3. Watch both workflows under **Actions**, and approve the `pypi` and `npm` deployments if you added reviewers.
4. Check the result:

   ```bash
   pip install "ravel-security[server]==X.Y.Z" && ravel-security verify
   npm view ravel-security@X.Y.Z
   docker pull ghcr.io/syf-almjd/ravel-security:X.Y.Z
   ```

A version can be uploaded to PyPI and to npm only once. If a release fails after one registry has it, fix the cause and release the next patch version.
