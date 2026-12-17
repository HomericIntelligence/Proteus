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
  and whether it publishes to GitHub, PyPI, or both.
- Build jobs run with `contents: read` and no registry credentials. Only the
  `publish-release` job (protected by the `release` environment) receives
  `contents: write` and `packages: write`. PyPI publication uses the `pypi`
  environment and OIDC trusted publishing.
- OCI images are built and smoke-tested as `linux/amd64`, archived in the
  read-only build job, then pushed to GHCR by the publish job and recorded by
  digest in `release-manifest.json`.
- The publish job creates a draft release, uploads assets, and verifies the
  draft asset list. After PyPI succeeds (or is not configured), the finalize job
  publishes the release, downloads its assets back from GitHub, and verifies
  `SHA256SUMS`. A published release is never overwritten.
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
      contents: read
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
```

The split read-only and write jobs keep PR and `main` dry-runs from receiving
write permissions. The tag job is the only path that passes `publish: true`.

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
