# Releasing

The package is `atlas-governed`. The import stays `atlas`.

`atlas-orchestrator` on PyPI is a different project that already holds the
name, which is why the distribution is named differently from the repository.

## One-time: let GitHub publish on your behalf

This uses PyPI Trusted Publishing, so there is no API token to create, store as
a repository secret, or rotate. PyPI verifies the identity of the workflow run
itself.

1. Sign in to PyPI, then open
   <https://pypi.org/manage/account/publishing/>.
2. Under **Add a new pending publisher**, fill in exactly:

   | Field | Value |
   |---|---|
   | PyPI project name | `atlas-governed` |
   | Owner | `MuhammadAiez` |
   | Repository name | `atlas-orchestrator` |
   | Workflow name | `publish.yml` |
   | Environment name | `pypi` |

   It is a *pending* publisher because the project does not exist yet; PyPI
   creates it on the first successful upload, with your account as owner.
3. In the repository, open **Settings → Environments → New environment** and
   create one named `pypi`. The name must match what you entered above. Adding
   yourself as a required reviewer there means every upload waits for your
   approval.

If any of the five fields differs from the table, the upload is rejected and
nothing is published.

## Each release

1. Bump `version` in `pyproject.toml`.
2. Commit it, and push to `main`.
3. Create a GitHub release whose tag is `v<version>` — `v0.1.0` for version
   `0.1.0`. Publishing the release starts the workflow.

The workflow refuses to upload unless all of the following pass:

- the full test suite,
- `twine check` on both the wheel and the sdist,
- the release tag matching the version in `pyproject.toml`,
- the unpacked sdist running its own test suite.

After the upload, the workflow signs the checksums and attaches `SHA256SUMS`
and an SBOM to the GitHub release. Anyone can check a file against them:

```bash
gh attestation verify atlas_governed-X.Y.Z-py3-none-any.whl --repo MuhammadAiez/atlas-orchestrator
```

A version already on PyPI cannot be replaced, so a bad release needs a new
version number rather than a re-upload.

## Dry run

Run the **publish** workflow manually from the Actions tab
(`workflow_dispatch`). It builds, tests and validates, then stops without
uploading, and attaches the artefacts to the run so you can inspect them.

## Checking it locally first

```bash
python -m pip install --require-hashes -r .github/release-tools.txt
python -m atlas.systems.agentgate release --check .
rm -rf dist build *.egg-info
python -m build
python -m twine check dist/*
```

The second line is the supply-chain check, and the workflow stops if it finds
anything. To move a pinned build tool, edit `.github/release-tools.in` and run
the command at the top of `release-tools.txt`. Dependabot proposes the rest.

To confirm the sdist is self-contained, which is what the workflow does:

```bash
mkdir -p /tmp/sdist && tar xzf dist/*.tar.gz -C /tmp/sdist
cd /tmp/sdist/*/ && python -m unittest discover -s tests -t .
```
