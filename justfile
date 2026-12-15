# ===========================
# Proteus — justfile
# CI/CD pipeline automation hub
# ===========================

REGISTRY := env_var_or_default("REGISTRY", "ghcr.io/homeric-intelligence")
IMAGE_TAG := env_var_or_default("IMAGE_TAG", "latest")
GITHUB_TOKEN := env_var_or_default("GITHUB_TOKEN", "")
MYRMIDONS_REPO := env_var_or_default("MYRMIDONS_REPO", "HomericIntelligence/Myrmidons")

# ===========================
# Default
# ===========================

# List all available recipes
default:
    @just --list

# ===========================
# Core Pipeline
# ===========================

# Build an OCI image using Dagger (local only — does NOT push; use `just publish` to publish)
build NAME:
    dagger -m dagger call build --context . --name {{NAME}} --tag {{IMAGE_TAG}} --registry {{REGISTRY}}

# Build and publish an OCI image to REGISTRY/NAME:IMAGE_TAG-staging
publish NAME:
    dagger -m dagger call build --context . --name {{NAME}} --tag {{IMAGE_TAG}} --registry {{REGISTRY}} --publish

# Run tests for a given repo using Dagger
test NAME:
    dagger -m dagger call test --source . --command "just test {{NAME}}"

# Full pipeline driven by configs/pipelines/<NAME>.yaml
# (build → test → promote staging→latest → dispatch, per the config's stages)
pipeline NAME HOST="hermes":
    pixi run bootstrap-proteus
    pixi run python -m proteus run configs/pipelines/{{NAME}}.yaml \
        --service {{NAME}} --host {{HOST}}

# Config-driven pipeline from configs/pipelines/<CONFIG>.yaml (topological stage run).
# Example: just pipeline-config achaean-fleet
pipeline-config CONFIG:
    pixi run bootstrap-proteus
    pixi run python -m proteus.pipeline run configs/pipelines/{{CONFIG}}.yaml

# ===========================
# Promotion
# ===========================

# Promote (copy) an image from source registry to destination using skopeo
promote SRC DEST:
    ./scripts/promote-image.sh "{{SRC}}" "{{DEST}}"

# ===========================
# Dispatch
# ===========================

# Send repository_dispatch to trigger Myrmidons apply on HOST
dispatch-apply HOST:
    GITHUB_TOKEN={{GITHUB_TOKEN}} MYRMIDONS_REPO={{MYRMIDONS_REPO}} ./scripts/dispatch-apply.sh {{HOST}}

# ===========================
# Branch Protection
# ===========================

# Apply branch protection to enforce CODEOWNERS reviews on main (#102)
branch-protection-apply:
    ./scripts/branch-protection-apply.sh

# Print the protection payload that would be applied, without calling PUT (#102)
branch-protection-dry-run:
    DRY_RUN=1 ./scripts/branch-protection-apply.sh

# Print the preserving merge-queue ruleset payload without mutating GitHub (#214)
merge-queue-plan:
    ./scripts/activate-merge-queue.sh --dry-run

# Activate the staged merge queue with automatic rollback on failed postconditions (#214)
merge-queue-activate:
    ./scripts/activate-merge-queue.sh --apply

# ===========================
# Setup
# ===========================

# Install pixi environment
bootstrap:
    pixi install

# ===========================
# Quality
# ===========================

# Run lint checks via Dagger
#
# The Dagger module lives in dagger/ (dagger/dagger.json), not at the repo root,
# so the module reference must be passed explicitly. Without `-m dagger` the CLI
# looks for dagger.json in the working directory and fails with
# "no dagger.json found in directory . or any parents up to git root".
# Requires the dagger CLI to be at least the engineVersion pinned in
# dagger/dagger.json (v0.20.6); `just ci-lint` is the podman-based equivalent
# that needs no local dagger engine.
lint:
    dagger -m dagger call lint --source .

# Static check that issue #92's lintTsc invariants are still present
lint-verify-92:
    bash scripts/verify-issue-92-invariants.sh

# Verify remediation-plan checkboxes match expected issue state (#183)
test-plan-sync:
	bash tests/remediation-plan-sync.test.sh

# Apply branch protection ruleset to main (requires admin GITHUB_TOKEN) — Refs #95, #102.
apply-branch-protection:
    GITHUB_TOKEN={{GITHUB_TOKEN}} ./scripts/apply-branch-protection.sh

# Verify live branch protection matches .github/branch-protection.main.json — Refs #95.
verify-branch-protection:
    GITHUB_TOKEN={{GITHUB_TOKEN}} ./scripts/verify-branch-protection.sh

# Offline shim test — runs in CI without secrets.
test-branch-protection:
    bash tests/branch-protection.test.sh

# Run lint + validate + plan-sync + branch-protection test together
check: lint validate test-plan-sync test-branch-protection

# Run the full local test suite (shell integration tests + config validation)
test-all:
	#!/usr/bin/env bash
	set -euo pipefail
	echo "== Running pipeline test suite =="
	failed=0
	shopt -s nullglob
	for t in tests/*.test.sh; do
	    echo "--- $t ---"
	    bash "$t" || failed=1
	done
	if command -v pixi >/dev/null 2>&1; then
	    just validate || failed=1
	else
	    echo "WARNING: pixi not on PATH — skipping config validation (install pixi to enable)"
	fi
	if [ "$failed" -ne 0 ]; then
	    echo "FAILED: one or more test suites failed" >&2
	    exit 1
	fi
	echo "PASSED: all test suites passed"

# Schema-validate all pipeline configs in configs/pipelines/
validate:
    pixi run bootstrap-proteus
    pixi run python -m proteus validate configs/pipelines/

# Verify version is consistent across pixi.toml, dagger/package.json, CHANGELOG.md
version:
	bash tests/version-consistency.test.sh

# === Containerized CI (podman by default) ===

# Build the CI container image (podman first, docker fallback)
ci-build:
    podman build --ignorefile ci/.dockerignore -f ci/Containerfile -t proteus-ci:local . || docker build -f ci/Containerfile -t proteus-ci:local .

# Run CI lint checks in container
ci-lint:
    ./scripts/run_ci_local.sh lint

# Run CI markdownlint checks in container
ci-markdownlint:
    ./scripts/run_ci_local.sh markdownlint

# Run CI pixi-check checks in container
ci-pixi-check:
    ./scripts/run_ci_local.sh pixi-check

# Run CI unit-tests checks in container
ci-unit-tests:
    ./scripts/run_ci_local.sh unit-tests

# Run CI integration-tests checks in container
ci-integration-tests:
    ./scripts/run_ci_local.sh integration-tests

# Run CI schema-validation checks in container
ci-schema-validation:
    ./scripts/run_ci_local.sh schema-validation

# Run CI security-secrets-scan checks in container
ci-security-secrets-scan:
    ./scripts/run_ci_local.sh security-secrets-scan

# Run CI deps-version-sync checks in container
ci-deps-version-sync:
    ./scripts/run_ci_local.sh deps-version-sync

# Run CI forbid-suppressions checks in container
ci-forbid-suppressions:
    ./scripts/run_ci_local.sh forbid-suppressions

# Run CI justfile-check checks in container
ci-justfile-check:
    ./scripts/run_ci_local.sh justfile-check

# Run CI symlink-check checks in container
ci-symlink-check:
    ./scripts/run_ci_local.sh symlink-check

# Run all CI checks in container
ci-all:
    ./scripts/run_ci_local.sh all
