"""Tests for the reusable Linux x86-64 release tooling."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "scripts" / "release"
CONFIG_SCRIPT = SCRIPTS / "release_config.py"
ASSETS_SCRIPT = SCRIPTS / "release_assets.py"


def run_script(script: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=cwd,
        text=True,
        capture_output=True,
    )


def write_config(tmp_path: Path, **overrides: object) -> Path:
    config: dict[str, object] = {
        "schema_version": 1,
        "repository": "Example",
        "version": {
            "tag_pattern": r"^v[0-9]+\.[0-9]+\.[0-9]+$",
            "sources": [{"type": "toml", "path": "pyproject.toml", "key": "project.version"}],
        },
        "notes": {"mode": "changelog", "path": "CHANGELOG.md"},
        "components": [
            {
                "name": "python-package",
                "profile": "python",
                "tools": ["uv"],
                "setup": "true",
                "build": "python -m build",
                "smoke": "python -m pip install dist/*.whl",
                "artifacts": ["dist/*.whl", "dist/*.tar.gz"],
                "sbom": True,
                "publish": ["github", "pypi"],
            }
        ],
    }
    config.update(overrides)
    path = tmp_path / ".release" / "linux-x86.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


@pytest.fixture
def example_repo(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "example"\nversion = "1.2.3"\n', encoding="utf-8"
    )
    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n## [1.2.3] - 2026-01-02\n\n### Added\n\n- A thing.\n\n[Unreleased]: https://example/compare/v1.2.3...HEAD\n",
        encoding="utf-8",
    )
    write_config(tmp_path)
    return tmp_path


def test_validate_accepts_valid_config(example_repo: Path) -> None:
    proc = run_script(CONFIG_SCRIPT, "validate", "--config", ".release/linux-x86.json", cwd=example_repo)
    assert proc.returncode == 0, proc.stderr
    assert "release config is valid" in proc.stdout


def test_validate_rejects_oci_with_build_command(example_repo: Path) -> None:
    config_path = write_config(
        example_repo,
        components=[
            {
                "name": "image",
                "profile": "oci",
                "image": "ghcr.io/homericintelligence/example",
                "dockerfile": "Dockerfile",
                "build": "docker build .",
                "smoke": "true",
            }
        ],
    )
    assert config_path.is_file()
    proc = run_script(CONFIG_SCRIPT, "validate", "--config", ".release/linux-x86.json", cwd=example_repo)
    assert proc.returncode != 0
    assert "OCI components use image/dockerfile" in proc.stderr


def test_preflight_release_requires_matching_tag(example_repo: Path) -> None:
    out_dir = example_repo / "preflight"
    proc = run_script(
        CONFIG_SCRIPT,
        "preflight",
        "--config",
        ".release/linux-x86.json",
        "--mode",
        "release",
        "--tag",
        "v1.2.3",
        "--ref-type",
        "tag",
        "--ref",
        "refs/tags/v1.2.3",
        "--out-dir",
        str(out_dir),
        cwd=example_repo,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads((out_dir / "preflight.json").read_text(encoding="utf-8"))
    assert data["version"] == "1.2.3"
    assert data["tag"] == "v1.2.3"
    assert data["has_pypi"] is True
    assert data["matrix"]["include"][0]["publish_pypi"] == "true"

    bad = run_script(
        CONFIG_SCRIPT,
        "preflight",
        "--config",
        ".release/linux-x86.json",
        "--mode",
        "release",
        "--tag",
        "v1.2.4",
        "--ref-type",
        "tag",
        "--ref",
        "refs/tags/v1.2.4",
        "--out-dir",
        str(out_dir),
        cwd=example_repo,
    )
    assert bad.returncode != 0
    assert "does not match manifest version" in bad.stderr


def test_preflight_release_allows_workflow_call_from_main_for_existing_tag(example_repo: Path) -> None:
    """Release-please creates a GITHUB_TOKEN tag; the caller invokes the workflow
    from main via workflow_call. The workflow separately verifies that the tag
    points at the checked-out commit and is reachable from main."""
    out_dir = example_repo / "preflight-call"
    proc = run_script(
        CONFIG_SCRIPT,
        "preflight",
        "--config",
        ".release/linux-x86.json",
        "--mode",
        "release",
        "--tag",
        "v1.2.3",
        "--ref-type",
        "branch",
        "--ref",
        "refs/heads/main",
        "--out-dir",
        str(out_dir),
        cwd=example_repo,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads((out_dir / "preflight.json").read_text(encoding="utf-8"))
    assert data["mode"] == "release"
    assert data["tag"] == "v1.2.3"


def test_preflight_release_rejects_mismatched_tag_ref(example_repo: Path) -> None:
    proc = run_script(
        CONFIG_SCRIPT,
        "preflight",
        "--config",
        ".release/linux-x86.json",
        "--mode",
        "release",
        "--tag",
        "v1.2.3",
        "--ref-type",
        "tag",
        "--ref",
        "refs/tags/v9.9.9",
        "--out-dir",
        str(example_repo / "preflight-bad-ref"),
        cwd=example_repo,
    )
    assert proc.returncode != 0
    assert "pushed tag ref" in proc.stderr


def test_command_version_source_resolves_dynamic_version(example_repo: Path) -> None:
    write_config(
        example_repo,
        version={
            "tag_pattern": r"^v[0-9]+\.[0-9]+\.[0-9]+$",
            "sources": [
                {"type": "command_version", "command": "printf 'v2.3.4\\n'"},
            ],
        },
        notes={"mode": "auto"},
    )
    out_dir = example_repo / "preflight-dynamic"
    proc = run_script(
        CONFIG_SCRIPT, "preflight", "--config", ".release/linux-x86.json",
        "--mode", "dry-run", "--out-dir", str(out_dir), cwd=example_repo,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads((out_dir / "preflight.json").read_text(encoding="utf-8"))
    assert data["version"] == "2.3.4"


def test_command_version_source_matches_release_tag(example_repo: Path) -> None:
    write_config(
        example_repo,
        version={
            "tag_pattern": r"^v[0-9]+\.[0-9]+\.[0-9]+$",
            "sources": [
                {"type": "command_version", "command": "printf 'v2.3.4\\n'"},
            ],
        },
        notes={"mode": "auto"},
    )
    proc = run_script(
        CONFIG_SCRIPT, "preflight", "--config", ".release/linux-x86.json",
        "--mode", "release", "--tag", "v2.3.4",
        "--ref-type", "branch", "--ref", "refs/heads/main",
        "--out-dir", str(example_repo / "preflight-dynamic-release"), cwd=example_repo,
    )
    assert proc.returncode == 0, proc.stderr


def test_preflight_rejects_version_mismatch_between_sources(example_repo: Path) -> None:
    (example_repo / "package.json").write_text('{"version": "9.9.9"}\n', encoding="utf-8")
    write_config(
        example_repo,
        version={
            "tag_pattern": r"^v[0-9]+\.[0-9]+\.[0-9]+$",
            "sources": [
                {"type": "toml", "path": "pyproject.toml", "key": "project.version"},
                {"type": "json", "path": "package.json", "key": "version"},
            ],
        },
    )
    proc = run_script(
        CONFIG_SCRIPT, "preflight", "--config", ".release/linux-x86.json",
        "--mode", "dry-run", "--out-dir", str(example_repo / "preflight"), cwd=example_repo,
    )
    assert proc.returncode != 0
    assert "version mismatch" in proc.stderr


def test_notes_extracts_dated_changelog_section(example_repo: Path) -> None:
    out = example_repo / "notes.md"
    proc = run_script(
        CONFIG_SCRIPT, "notes", "--config", ".release/linux-x86.json",
        "--version", "1.2.3", "--out", str(out), cwd=example_repo,
    )
    assert proc.returncode == 0, proc.stderr
    text = out.read_text(encoding="utf-8")
    assert "A thing." in text
    assert "[Unreleased]" not in text


def test_stage_copies_glob_matches_and_rejects_collisions(example_repo: Path) -> None:
    (example_repo / "dist").mkdir()
    (example_repo / "dist" / "example-1.2.3-py3-none-any.whl").write_bytes(b"wheel")
    (example_repo / "dist" / "example-1.2.3.tar.gz").write_bytes(b"sdist")
    staging = example_repo / "staging"
    proc = run_script(
        ASSETS_SCRIPT, "stage", "--artifacts",
        "dist/*.whl\ndist/*.tar.gz", "--out", str(staging), cwd=example_repo,
    )
    assert proc.returncode == 0, proc.stderr
    assert (staging / "example-1.2.3-py3-none-any.whl").is_file()
    assert (staging / "example-1.2.3.tar.gz").is_file()

    (example_repo / "other").mkdir()
    (example_repo / "other" / "example-1.2.3.tar.gz").write_bytes(b"other")
    bad = run_script(
        ASSETS_SCRIPT, "stage", "--artifacts",
        "dist/*.tar.gz\nother/*.tar.gz", "--out", str(example_repo / "staging2"), cwd=example_repo,
    )
    assert bad.returncode != 0
    assert "artifact name collision" in bad.stderr


def test_collect_manifest_and_verify_round_trip(example_repo: Path) -> None:
    downloads = example_repo / "downloads"
    component = downloads / "linux-x86-build-python-package"
    component.mkdir(parents=True)
    (component / "example-1.2.3-py3-none-any.whl").write_bytes(b"wheel-bytes")
    (component / "sbom-python-package.spdx.json").write_text("{}\n", encoding="utf-8")
    oci = downloads / "linux-x86-build-image"
    oci.mkdir(parents=True)
    (oci / "oci-image.tar").write_bytes(b"tar-bytes")
    (oci / "oci-meta.json").write_text(json.dumps({
        "image": "ghcr.io/homericintelligence/example",
        "moving_tags": ["latest"],
    }), encoding="utf-8")

    dist = example_repo / "dist"
    work = example_repo / "work"
    proc = run_script(
        ASSETS_SCRIPT, "collect", "--downloads", str(downloads), "--dist", str(dist),
        "--work", str(work), cwd=example_repo,
    )
    assert proc.returncode == 0, proc.stderr
    plan = json.loads((work / "oci-plan.json").read_text(encoding="utf-8"))
    assert plan[0]["component"] == "image"
    assert not (dist / "oci-image.tar").exists()
    assert (dist / "example-1.2.3-py3-none-any.whl").is_file()

    images = work / "images.jsonl"
    proc = run_script(
        ASSETS_SCRIPT, "record-image", "--file", str(images), "--component", "image",
        "--image", "ghcr.io/homericintelligence/example", "--digest", "sha256:" + "a" * 64,
        "--tags", "v1.2.3,latest", cwd=example_repo,
    )
    assert proc.returncode == 0, proc.stderr
    proc = run_script(
        ASSETS_SCRIPT, "manifest", "--dist", str(dist), "--repository", "Example",
        "--tag", "v1.2.3", "--commit", "deadbeef", "--images", str(images), cwd=example_repo,
    )
    assert proc.returncode == 0, proc.stderr
    manifest = json.loads((dist / "release-manifest.json").read_text(encoding="utf-8"))
    assert manifest["architecture"] == "linux-x86_64"
    assert manifest["images"][0]["digest"].startswith("sha256:")
    assert {a["name"] for a in manifest["assets"]} >= {
        "example-1.2.3-py3-none-any.whl", "sbom-python-package.spdx.json",
    }
    proc = run_script(
        ASSETS_SCRIPT, "verify-checksums", "--dir", str(dist),
        "--checksums", str(dist / "SHA256SUMS"), cwd=example_repo,
    )
    assert proc.returncode == 0, proc.stderr

    (dist / "example-1.2.3-py3-none-any.whl").write_bytes(b"tampered")
    bad = run_script(
        ASSETS_SCRIPT, "verify-checksums", "--dir", str(dist),
        "--checksums", str(dist / "SHA256SUMS"), cwd=example_repo,
    )
    assert bad.returncode != 0
    assert "checksum mismatch" in bad.stderr


def test_reusable_workflow_does_not_publish_pypi_from_reusable_job() -> None:
    """PyPI Trusted Publishing rejects reusable workflows as the publisher.

    The shared workflow must export has_pypi and leave the pypa publish action
    to a caller-repository job that runs in the caller's own workflow file.
    """
    workflow = REPO_ROOT / ".github" / "workflows" / "linux-x86-release.yml"
    text = workflow.read_text(encoding="utf-8")
    assert "pypa/gh-action-pypi-publish" not in text
    assert "outputs:" in text
    assert "has_pypi:" in text
    assert "jobs.preflight.outputs.has_pypi" in text


def test_check_remote_reports_missing_asset(example_repo: Path, tmp_path: Path) -> None:
    expected = tmp_path / "expected"
    expected.mkdir()
    (expected / "a.whl").write_text("a", encoding="utf-8")
    (expected / "b.tar.gz").write_text("b", encoding="utf-8")
    actual = tmp_path / "actual.txt"
    actual.write_text("a.whl\n", encoding="utf-8")
    proc = run_script(
        ASSETS_SCRIPT, "check-remote", "--expected-dir", str(expected),
        "--actual-file", str(actual), cwd=example_repo,
    )
    assert proc.returncode != 0
    assert "b.tar.gz" in proc.stderr
