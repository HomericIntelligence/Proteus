# Linux x86-64 reusable release workflow

`Proteus` owns the Linux x86-64 packaging and tag-triggered release pipeline for
the HomericIntelligence ecosystem. A repository consumes it through
`.github/workflows/linux-x86-release.yml@<full-commit-sha>` and declares its
artifacts in `.release/linux-x86.json`.

## Contract

- A release is identified by a tag matching the repository's
  `version.tag_pattern` (normally `vX.Y.Z`). Publishing is allowed only from a
  tag ref and the tag commit must be reachable from `origin/main`.
- The repository release config declares every shipped component, its
  authoritative version sources, build command, smoke command, artifact globs,
  and whether it publishes to GitHub, PyPI, or both. Version sources support
  TOML/JSON keys, single-capture regexes, `command_version` (for dynamic version
  tools such as VCS-derived versions), and post-resolution `command` checks.
- Build jobs run with `contents: read` and no registry credentials. Only the
  `publish-release` job (protected by the `release` environment) receives
  `contents: write` and `packages: write`.
- PyPI Trusted Publishing rejects reusable workflows, so the shared workflow
  never calls the PyPI publish action. It uploads `linux-x86-pypi-*` artifacts
  and returns `has_pypi=true`; the caller repository adds its own
  `publish-pypi` job (same repository, `pypi` environment, OIDC `id-token:
  write`) that downloads those artifacts and runs `pypa/gh-action-pypi-publish`.
- OCI images are built and smoke-tested as `linux/amd64`, archived in the
  read-only build job, then pushed to GHCR by the publish job and recorded by
  digest in `release-manifest.json`.
- The publish job creates a draft release, uploads assets, and verifies the
  draft asset list. The finalize job publishes the release, downloads its
  assets back from GitHub, and verifies `SHA256SUMS`. A published release is
  never overwritten.
- Callers must pin both `uses:` and `tooling_ref:` to the same full 40-character
  Proteus commit SHA. `tooling_ref` is validated by the workflow.

## Caller shape

```yaml
name: Release (Linux x86-64)

on:
  pull_request:
    branches: [main]
  push:
    branches: [main]
    tags: ["v*.*.*"]

permissions:
  contents: read

jobs:
  package-linux-x86:
    if: github.ref_type != 'tag'
    permissions:
      contents: write
      packages: write
      id-token: write
      attestations: write
    uses: HomericIntelligence/Proteus/.github/workflows/linux-x86-release.yml@<PROTEUS_SHA>
    with:
      tooling_ref: <PROTEUS_SHA>
      config_path: .release/linux-x86.json
      publish: false

  release-linux-x86:
    if: github.ref_type == 'tag'
    permissions:
      contents: write
      packages: write
      id-token: write
      attestations: write
    uses: HomericIntelligence/Proteus/.github/workflows/linux-x86-release.yml@<PROTEUS_SHA>
    with:
      tooling_ref: <PROTEUS_SHA>
      config_path: .release/linux-x86.json
      publish: true
      tag: ${{ github.ref_name }}

  # Required only when the release config publishes to PyPI.
  publish-pypi:
    needs: [release-linux-x86]
    if: github.ref_type == 'tag' && needs.release-linux-x86.outputs.has_pypi == 'true'
    runs-on: ubuntu-24.04
    environment: pypi
    permissions:
      id-token: write
      contents: read
    steps:
      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333  # v8.0.2
        with:
          pattern: linux-x86-pypi-*
          path: dist
          merge-multiple: true
      - uses: pypa/gh-action-pypi-publish@7245906fb61fa33a13554f9d5fb856fe61758086  # v1.14.3
        with:
          packages-dir: dist/
```

GitHub requires a reusable-workflow caller to allow every permission a possible
called job declares, even when that job is skipped. The `package-linux-x86`
caller therefore grants the full set, while the called preflight/build jobs
explicitly downgrade to `contents: read` and every publishing job is skipped
when `publish=false`. The tag job is the only path that passes `publish: true`.

## Local validation

```bash
python3 scripts/release/release_config.py validate --config .release/linux-x86.json
python3 scripts/release/release_config.py preflight \
  --config .release/linux-x86.json --mode dry-run --out-dir /tmp/preflight
jq . /tmp/preflight/preflight.json
python3 -m pytest tests/unit/test_release_tooling.py -q
```

The same scripts are used by the reusable workflow and covered by
`tests/unit/test_release_tooling.py`.
