#!/usr/bin/env python3
"""Collect, checksum, and verify Linux x86-64 release artifacts.

Uses only the Python standard library.  The workflow separates read-only build
jobs from the publishing job; this script handles the files between them.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BUILD_PREFIX = "linux-x86-build-"
MANIFEST_NAME = "release-manifest.json"
CHECKSUMS_NAME = "SHA256SUMS"


class AssetError(ValueError):
    """Raised when downloaded artifacts are invalid or incomplete."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssetError(message)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cmd_collect(args: argparse.Namespace) -> int:
    downloads = Path(args.downloads)
    dist = Path(args.dist)
    work = Path(args.work)
    _require(downloads.is_dir(), f"downloads directory not found: {downloads}")
    dist.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)

    entries: list[tuple[str, Path]] = []
    oci_plan: list[dict[str, Any]] = []
    component_dirs = sorted(p for p in downloads.iterdir() if p.is_dir() and p.name.startswith(BUILD_PREFIX))
    _require(len(component_dirs) > 0, f"no {BUILD_PREFIX}* artifacts found under {downloads}")
    for component_dir in component_dirs:
        component = component_dir.name[len(BUILD_PREFIX):]
        _require(bool(component), f"malformed component artifact directory: {component_dir.name}")
        oci_meta = component_dir / "oci-meta.json"
        if oci_meta.is_file():
            meta = json.loads(oci_meta.read_text(encoding="utf-8"))
            image = meta.get("image")
            tar = component_dir / "oci-image.tar"
            _require(isinstance(image, str) and image, f"{component}: oci-meta.json has no image")
            _require(tar.is_file(), f"{component}: oci-image.tar missing from build artifact")
            moving = meta.get("moving_tags", [])
            _require(isinstance(moving, list) and all(isinstance(t, str) for t in moving),
                     f"{component}: moving_tags must be a list of strings")
            oci_plan.append({
                "component": component,
                "image": image,
                "moving_tags": moving,
                "tar": str(tar),
            })
            continue
        for path in sorted(component_dir.iterdir()):
            if path.is_file():
                entries.append((component, path))

    _require(len(entries) > 0 or len(oci_plan) > 0, "build artifacts contained no files")

    basename_counts: dict[str, int] = {}
    for _, path in entries:
        basename_counts[path.name] = basename_counts.get(path.name, 0) + 1

    for component, source in entries:
        name = source.name
        if basename_counts[name] > 1:
            name = f"{component}--{name}"
        dest = dist / name
        _require(not dest.exists(), f"duplicate release asset name after disambiguation: {name}")
        shutil.copy2(source, dest)

    (work / "oci-plan.json").write_text(json.dumps(oci_plan, indent=2) + "\n", encoding="utf-8")
    print(f"OK: collected {len(entries)} asset file(s) from {len(component_dirs)} component(s)")
    print(f"OK: {len(oci_plan)} OCI image component(s) queued for registry publication")
    return 0


def cmd_stage(args: argparse.Namespace) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    patterns = [line.strip() for line in args.artifacts.splitlines() if line.strip()]
    _require(len(patterns) > 0, "no artifact globs configured")
    seen_names: dict[str, Path] = {}
    copied = 0
    for pattern in patterns:
        matches = sorted(Path(p) for p in glob.glob(pattern, recursive=True))
        files = [p for p in matches if p.is_file()]
        _require(len(files) > 0, f"artifact glob matched no files: {pattern}")
        for source in files:
            name = source.name
            _require(name not in seen_names or seen_names[name].resolve() == source.resolve(),
                     f"artifact name collision in staging: {name} ({seen_names.get(name)} and {source})")
            if name in seen_names:
                continue
            seen_names[name] = source
            shutil.copy2(source, out / name)
            copied += 1
    _require(copied > 0, "no artifact files were staged")
    print(f"OK: staged {copied} artifact file(s) into {out}")
    return 0


def cmd_manifest(args: argparse.Namespace) -> int:
    dist = Path(args.dist)
    _require(dist.is_dir(), f"dist directory not found: {dist}")
    images: list[dict[str, Any]] = []
    images_path = Path(args.images)
    if images_path.is_file():
        for lineno, line in enumerate(images_path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise AssetError(f"{images_path}:{lineno}: invalid JSON: {exc}") from exc
            _require(isinstance(record, dict), f"{images_path}:{lineno}: expected object")
            for key in ("component", "image", "digest"):
                _require(isinstance(record.get(key), str) and record[key],
                         f"{images_path}:{lineno}: missing {key}")
            _require(record["digest"].startswith("sha256:"),
                     f"{images_path}:{lineno}: digest must start with sha256:")
            tags = record.get("tags", [])
            _require(isinstance(tags, list) and all(isinstance(t, str) for t in tags),
                     f"{images_path}:{lineno}: tags must be a list of strings")
            record["tags"] = tags
            images.append(record)

    manifest_path = dist / MANIFEST_NAME
    checksums_path = dist / CHECKSUMS_NAME
    for stale in (manifest_path, checksums_path):
        if stale.exists():
            stale.unlink()

    assets: list[dict[str, Any]] = []
    for path in sorted(p for p in dist.iterdir() if p.is_file()):
        assets.append({"name": path.name, "sha256": _sha256(path), "size": path.stat().st_size})
    _require(len(assets) > 0, "no release assets to include in manifest")

    manifest = {
        "schema_version": 1,
        "repository": args.repository,
        "tag": args.tag,
        "commit": args.commit,
        "architecture": "linux-x86_64",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "assets": assets,
        "images": images,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    lines = []
    for path in sorted(p for p in dist.iterdir() if p.is_file() and p.name != CHECKSUMS_NAME):
        lines.append(f"{_sha256(path)}  {path.name}")
    checksums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"OK: wrote {MANIFEST_NAME} ({len(assets)} asset(s), {len(images)} image(s)) and {CHECKSUMS_NAME}")
    return 0


def cmd_verify_checksums(args: argparse.Namespace) -> int:
    directory = Path(args.dir)
    checksums = Path(args.checksums)
    _require(checksums.is_file(), f"checksum file not found: {checksums}")
    seen: set[str] = set()
    count = 0
    for lineno, line in enumerate(checksums.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split("  ", 1)
        _require(len(parts) == 2, f"{checksums}:{lineno}: malformed checksum line")
        expected, name = parts
        _require(len(expected) == 64 and all(c in "0123456789abcdef" for c in expected),
                 f"{checksums}:{lineno}: malformed sha256 digest")
        _require(Path(name).name == name and name not in {"", ".", ".."},
                 f"{checksums}:{lineno}: invalid asset name {name!r}")
        _require(name not in seen, f"{checksums}:{lineno}: duplicate asset name {name!r}")
        seen.add(name)
        path = directory / name
        _require(path.is_file(), f"missing release asset listed in checksums: {name}")
        actual = _sha256(path)
        _require(actual == expected, f"checksum mismatch for {name}: expected {expected}, got {actual}")
        count += 1
    _require(count > 0, "checksum file is empty")
    _require(MANIFEST_NAME in seen, f"{CHECKSUMS_NAME} does not cover {MANIFEST_NAME}")
    manifest = json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))
    _require(isinstance(manifest, dict) and isinstance(manifest.get("assets"), list),
             f"{MANIFEST_NAME} has invalid structure")
    manifest_names = {a.get("name") for a in manifest["assets"] if isinstance(a, dict)}
    for name in manifest_names:
        _require(name in seen, f"asset {name!r} listed in manifest is missing from {CHECKSUMS_NAME}")
    print(f"OK: verified {count} checksummed release file(s)")
    return 0


def cmd_check_remote(args: argparse.Namespace) -> int:
    expected_dir = Path(args.expected_dir)
    actual_file = Path(args.actual_file)
    _require(expected_dir.is_dir(), f"expected directory not found: {expected_dir}")
    _require(actual_file.is_file(), f"actual asset list not found: {actual_file}")
    actual = {line.strip() for line in actual_file.read_text(encoding="utf-8").splitlines() if line.strip()}
    expected = {p.name for p in expected_dir.iterdir() if p.is_file()}
    _require(len(expected) > 0, "expected directory has no files")
    missing = sorted(expected - actual)
    _require(not missing, f"release is missing expected asset(s): {', '.join(missing)}")
    print(f"OK: release contains all {len(expected)} expected asset(s)")
    return 0


def cmd_record_image(args: argparse.Namespace) -> int:
    _require(bool(args.component) and bool(args.image), "component and image are required")
    _require(args.digest.startswith("sha256:") and len(args.digest) == 71,
             f"invalid image digest: {args.digest!r}")
    tags = [t for t in args.tags.split(",") if t]
    record = {"component": args.component, "image": args.image, "digest": args.digest, "tags": tags}
    out = Path(args.file)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
    print(f"OK: recorded {args.image}@{args.digest}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("collect", help="collect downloaded build artifacts into release assets")
    p.add_argument("--downloads", required=True)
    p.add_argument("--dist", required=True)
    p.add_argument("--work", required=True)
    p.set_defaults(func=cmd_collect)

    p = sub.add_parser("stage", help="copy glob-matched build artifacts into a flat staging dir")
    p.add_argument("--artifacts", required=True, help="newline-separated glob patterns")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_stage)

    p = sub.add_parser("manifest", help="write release-manifest.json and SHA256SUMS")
    p.add_argument("--dist", required=True)
    p.add_argument("--repository", required=True)
    p.add_argument("--tag", required=True)
    p.add_argument("--commit", required=True)
    p.add_argument("--images", required=True)
    p.set_defaults(func=cmd_manifest)

    p = sub.add_parser("verify-checksums", help="verify downloaded assets against SHA256SUMS")
    p.add_argument("--dir", required=True)
    p.add_argument("--checksums", required=True)
    p.set_defaults(func=cmd_verify_checksums)

    p = sub.add_parser("check-remote", help="verify remote release contains expected files")
    p.add_argument("--expected-dir", required=True)
    p.add_argument("--actual-file", required=True)
    p.set_defaults(func=cmd_check_remote)

    p = sub.add_parser("record-image", help="record a pushed image digest")
    p.add_argument("--file", required=True)
    p.add_argument("--component", required=True)
    p.add_argument("--image", required=True)
    p.add_argument("--digest", required=True)
    p.add_argument("--tags", default="")
    p.set_defaults(func=cmd_record_image)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except AssetError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
