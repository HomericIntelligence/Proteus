#!/usr/bin/env python3
"""Validate and resolve Linux x86-64 release configuration.

The release configuration (``.release/linux-x86.json``) is the contract between
a repository and Proteus' reusable release workflow.  This module uses only the
Python standard library so it can run on a bare GitHub-hosted Ubuntu runner
before any repository toolchain is installed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
PROFILES = {"python", "native", "bundle", "oci", "custom"}
TOOLS = {"uv", "pixi", "just"}
PUBLISH_TARGETS = {"github", "pypi"}
COMPONENT_KEYS = {
    "name",
    "profile",
    "runner",
    "timeout_minutes",
    "tools",
    "python_version",
    "node_version",
    "setup",
    "build",
    "smoke",
    "artifacts",
    "sbom",
    "sbom_path",
    "publish",
    "dockerfile",
    "context",
    "image",
    "build_args",
    "moving_tags",
}
TOP_LEVEL_KEYS = {
    "schema_version",
    "repository",
    "description",
    "version",
    "notes",
    "components",
}
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
IMAGE_RE = re.compile(r"^ghcr\.io/[a-z0-9][a-z0-9._/-]*$")
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
VERSION_TAG_RE = re.compile(r"^v?[0-9]")


class ConfigError(ValueError):
    """Raised when a release configuration is invalid."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ConfigError(message)


def _require_str(value: Any, path: str, *, allow_empty: bool = False) -> str:
    _require(isinstance(value, str), f"{path} must be a string")
    if not allow_empty:
        _require(bool(value.strip()), f"{path} must not be empty")
    return value


def _require_str_list(value: Any, path: str, *, allow_empty: bool = False) -> list[str]:
    _require(isinstance(value, list), f"{path} must be a list")
    if not allow_empty:
        _require(len(value) > 0, f"{path} must not be empty")
    out: list[str] = []
    for i, item in enumerate(value):
        out.append(_require_str(item, f"{path}[{i}]"))
    return out


def _check_unknown_keys(mapping: dict[str, Any], allowed: set[str], path: str) -> None:
    unknown = sorted(set(mapping) - allowed)
    _require(not unknown, f"{path} has unknown key(s): {', '.join(unknown)}")


def _normalise_version(raw: Any) -> dict[str, Any]:
    _require(isinstance(raw, dict), "version must be an object")
    _check_unknown_keys(raw, {"tag_pattern", "sources", "require_main_ancestor"}, "version")
    tag_pattern = _require_str(raw.get("tag_pattern", r"^v[0-9]+\.[0-9]+\.[0-9]+$"), "version.tag_pattern")
    try:
        re.compile(tag_pattern)
    except re.error as exc:
        raise ConfigError(f"version.tag_pattern is not a valid regex: {exc}") from exc
    sources_raw = raw.get("sources")
    _require(isinstance(sources_raw, list) and len(sources_raw) > 0, "version.sources must be a non-empty list")
    sources: list[dict[str, Any]] = []
    has_static_source = False
    for i, source in enumerate(sources_raw):
        path = f"version.sources[{i}]"
        _require(isinstance(source, dict), f"{path} must be an object")
        kind = source.get("type")
        _require(kind in {"toml", "json", "regex", "command", "command_version"},
                 f"{path}.type must be toml, json, regex, command, or command_version")
        if kind in {"toml", "json"}:
            _check_unknown_keys(source, {"type", "path", "key"}, path)
            _require_str(source.get("path"), f"{path}.path")
            _require_str(source.get("key"), f"{path}.key")
            has_static_source = True
        elif kind == "regex":
            _check_unknown_keys(source, {"type", "path", "pattern"}, path)
            _require_str(source.get("path"), f"{path}.path")
            _require_str(source.get("pattern"), f"{path}.pattern")
            try:
                compiled = re.compile(source["pattern"])
            except re.error as exc:
                raise ConfigError(f"{path}.pattern is not a valid regex: {exc}") from exc
            _require(compiled.groups == 1, f"{path}.pattern must contain exactly one capture group")
            has_static_source = True
        else:
            _check_unknown_keys(source, {"type", "command"}, path)
            _require_str(source.get("command"), f"{path}.command")
            if kind == "command_version":
                has_static_source = True
        sources.append(source)
    _require(has_static_source,
             "version.sources must include at least one toml, json, regex, or command_version source")
    require_ancestor = raw.get("require_main_ancestor", True)
    _require(isinstance(require_ancestor, bool), "version.require_main_ancestor must be a boolean")
    return {
        "tag_pattern": tag_pattern,
        "sources": sources,
        "require_main_ancestor": require_ancestor,
    }


def _normalise_notes(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {"mode": "auto"}
    _require(isinstance(raw, dict), "notes must be an object")
    _check_unknown_keys(raw, {"mode", "path"}, "notes")
    mode = raw.get("mode", "auto")
    _require(mode in {"auto", "changelog"}, "notes.mode must be auto or changelog")
    if mode == "changelog":
        return {"mode": "changelog", "path": _require_str(raw.get("path", "CHANGELOG.md"), "notes.path")}
    _require("path" not in raw, "notes.path is only valid when notes.mode is changelog")
    return {"mode": "auto"}


def _normalise_component(raw: Any, index: int) -> dict[str, Any]:
    path = f"components[{index}]"
    _require(isinstance(raw, dict), f"{path} must be an object")
    _check_unknown_keys(raw, COMPONENT_KEYS, path)
    name = _require_str(raw.get("name"), f"{path}.name")
    _require(bool(NAME_RE.fullmatch(name)), f"{path}.name must match {NAME_RE.pattern}")
    profile = raw.get("profile")
    _require(profile in PROFILES, f"{path}.profile must be one of {sorted(PROFILES)}")
    runner = _require_str(raw.get("runner", "ubuntu-24.04"), f"{path}.runner")
    _require(bool(re.fullmatch(r"ubuntu-[A-Za-z0-9._-]+", runner)), f"{path}.runner must be an ubuntu-* x86_64 runner")
    timeout = raw.get("timeout_minutes", 30)
    _require(isinstance(timeout, int) and not isinstance(timeout, bool) and 5 <= timeout <= 120,
             f"{path}.timeout_minutes must be an integer between 5 and 120")
    tools = raw.get("tools", [])
    tools = _require_str_list(tools, f"{path}.tools", allow_empty=True) if tools != [] else []
    _require(len(tools) == len(set(tools)), f"{path}.tools must not contain duplicates")
    _require(set(tools) <= TOOLS, f"{path}.tools may contain only {sorted(TOOLS)}")
    sbom = raw.get("sbom", False)
    _require(isinstance(sbom, bool), f"{path}.sbom must be a boolean")
    publish = raw.get("publish", ["github"])
    publish = _require_str_list(publish, f"{path}.publish")
    _require(len(publish) == len(set(publish)), f"{path}.publish must not contain duplicates")
    _require(set(publish) <= PUBLISH_TARGETS, f"{path}.publish may contain only {sorted(PUBLISH_TARGETS)}")
    _require("github" in publish, f"{path}.publish must include 'github'")

    python_version = raw.get("python_version", "")
    if python_version:
        python_version = _require_str(python_version, f"{path}.python_version")
    node_version = raw.get("node_version", "")
    if node_version:
        node_version = _require_str(node_version, f"{path}.node_version")

    if profile == "oci":
        _require("pypi" not in publish, f"{path}: OCI components cannot publish to PyPI")
        image = _require_str(raw.get("image"), f"{path}.image")
        _require(bool(IMAGE_RE.fullmatch(image)), f"{path}.image must be a lowercase ghcr.io image name")
        dockerfile = _require_str(raw.get("dockerfile"), f"{path}.dockerfile")
        context = _require_str(raw.get("context", "."), f"{path}.context")
        smoke = _require_str(raw.get("smoke"), f"{path}.smoke")
        _require("build" not in raw and "artifacts" not in raw,
                 f"{path}: OCI components use image/dockerfile instead of build/artifacts")
        _require(not python_version and not node_version, f"{path}: OCI components do not use python_version/node_version")
        build_args_raw = raw.get("build_args", {})
        _require(isinstance(build_args_raw, dict), f"{path}.build_args must be an object")
        build_args = []
        for key, value in build_args_raw.items():
            _require(bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(key))), f"{path}.build_args key {key!r} is invalid")
            _require(isinstance(value, str), f"{path}.build_args.{key} must be a string")
            build_args.append(f"{key}={value}")
        moving_tags = raw.get("moving_tags", [])
        moving_tags = _require_str_list(moving_tags, f"{path}.moving_tags", allow_empty=True) if moving_tags != [] else []
        for tag in moving_tags:
            _require(bool(TAG_RE.fullmatch(tag)), f"{path}.moving_tags entry {tag!r} is invalid")
            _require(not VERSION_TAG_RE.fullmatch(tag), f"{path}.moving_tags must not contain version-like tags: {tag!r}")
        return {
            "name": name,
            "profile": profile,
            "runner": runner,
            "timeout_minutes": str(timeout),
            "tools_uv": "true" if "uv" in tools else "false",
            "tools_pixi": "true" if "pixi" in tools else "false",
            "tools_just": "true" if "just" in tools else "false",
            "python_version": python_version,
            "node_version": node_version,
            "setup": _require_str(raw.get("setup", ""), f"{path}.setup", allow_empty=True),
            "build": "",
            "smoke": smoke,
            "artifacts": "",
            "sbom": "true" if sbom else "false",
            "sbom_path": _require_str(raw.get("sbom_path", "."), f"{path}.sbom_path"),
            "publish_github": "true",
            "publish_pypi": "false",
            "oci_image": image,
            "dockerfile": dockerfile,
            "context": context,
            "build_args": "\n".join(build_args),
            "moving_tags": "\n".join(moving_tags),
        }

    # Non-OCI profiles require a build command, at least one artifact, and a
    # smoke command so every packaged artifact is exercised before publishing.
    build = _require_str(raw.get("build"), f"{path}.build")
    smoke = _require_str(raw.get("smoke"), f"{path}.smoke")
    artifacts = _require_str_list(raw.get("artifacts"), f"{path}.artifacts")
    sbom_path = _require_str(raw.get("sbom_path", "."), f"{path}.sbom_path")
    if "pypi" in publish:
        _require(profile == "python", f"{path}: only profile 'python' may publish to PyPI")
        _require(any(glob.endswith((".whl", ".tar.gz")) for glob in artifacts),
                 f"{path}: pypi components must include a wheel or sdist glob in artifacts")
    _require("image" not in raw and "dockerfile" not in raw and "build_args" not in raw and "moving_tags" not in raw,
             f"{path}: image/dockerfile/build_args/moving_tags are only valid for OCI components")
    return {
        "name": name,
        "profile": profile,
        "runner": runner,
        "timeout_minutes": str(timeout),
        "tools_uv": "true" if "uv" in tools else "false",
        "tools_pixi": "true" if "pixi" in tools else "false",
        "tools_just": "true" if "just" in tools else "false",
        "python_version": python_version,
        "node_version": node_version,
        "setup": _require_str(raw.get("setup", ""), f"{path}.setup", allow_empty=True),
        "build": build,
        "smoke": smoke,
        "artifacts": "\n".join(artifacts),
        "sbom": "true" if sbom else "false",
        "sbom_path": sbom_path,
        "publish_github": "true",
        "publish_pypi": "true" if "pypi" in publish else "false",
        "oci_image": "",
        "dockerfile": "",
        "context": "",
        "build_args": "",
        "moving_tags": "",
    }


def load_config(path: Path) -> dict[str, Any]:
    _require(path.is_file(), f"release config not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} is not valid JSON: {exc}") from exc
    _require(isinstance(raw, dict), "release config root must be an object")
    _check_unknown_keys(raw, TOP_LEVEL_KEYS, "config")
    _require(raw.get("schema_version") == SCHEMA_VERSION,
             f"schema_version must be {SCHEMA_VERSION}, got {raw.get('schema_version')!r}")
    _require_str(raw.get("repository"), "repository")
    version = _normalise_version(raw.get("version"))
    notes = _normalise_notes(raw.get("notes"))
    components_raw = raw.get("components")
    _require(isinstance(components_raw, list) and len(components_raw) > 0, "components must be a non-empty list")
    components = [_normalise_component(item, i) for i, item in enumerate(components_raw)]
    names = [component["name"] for component in components]
    _require(len(names) == len(set(names)), "component names must be unique")
    _require(any(c["publish_github"] == "true" for c in components), "at least one component must publish to GitHub")
    return {
        "schema_version": SCHEMA_VERSION,
        "repository": raw["repository"],
        "description": raw.get("description", ""),
        "version": version,
        "notes": notes,
        "components": components,
        "has_pypi": any(c["publish_pypi"] == "true" for c in components),
    }


def _get_dotted(data: Any, dotted: str, path: str) -> str:
    cur = data
    for part in dotted.split("."):
        _require(isinstance(cur, dict) and part in cur, f"{path}: key {dotted!r} not found")
        cur = cur[part]
    _require(isinstance(cur, str) and bool(cur.strip()), f"{path}: key {dotted!r} must be a non-empty string")
    return cur


def _read_static_source(source: dict[str, Any]) -> tuple[str, str]:
    path = Path(source["path"])
    _require(path.is_file(), f"version source file not found: {path}")
    kind = source["type"]
    if kind == "toml":
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{path}: invalid TOML: {exc}") from exc
        return _get_dotted(data, source["key"], str(path)), f"{path} [{source['key']}]"
    if kind == "json":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{path}: invalid JSON: {exc}") from exc
        return _get_dotted(data, source["key"], str(path)), f"{path} [{source['key']}]"
    pattern = re.compile(source["pattern"])
    match = pattern.search(path.read_text(encoding="utf-8"))
    _require(match is not None, f"{path}: pattern {source['pattern']!r} did not match")
    value = match.group(1)
    _require(bool(value.strip()), f"{path}: pattern capture group is empty")
    return value, f"{path} [{source['pattern']}]"


def _run_command_version(source: dict[str, Any], tag: str, mode: str) -> str:
    env = os.environ.copy()
    env.update({"RELEASE_TAG": tag, "RELEASE_MODE": mode})
    proc = subprocess.run(
        ["bash", "-c", f"set -euo pipefail\n{source['command']}"],
        env=env,
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        raise ConfigError(
            f"version command failed with exit code {proc.returncode}: {source['command']}"
        )
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    _require(bool(lines), f"version command produced no output: {source['command']}")
    value = lines[-1]
    if value.startswith("v"):
        value = value[1:]
    _require(bool(value), f"version command produced an empty version: {source['command']}")
    return value


def _run_command_source(source: dict[str, Any], version: str, tag: str, mode: str) -> None:
    env = os.environ.copy()
    env.update({"RELEASE_VERSION": version, "RELEASE_TAG": tag, "RELEASE_MODE": mode})
    proc = subprocess.run(
        ["bash", "-c", f"set -euo pipefail\n{source['command']}"],
        env=env,
        text=True,
        capture_output=True,
    )
    if proc.stdout:
        sys.stderr.write(proc.stdout)
    if proc.returncode != 0:
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        raise ConfigError(f"version command failed with exit code {proc.returncode}: {source['command']}")


def resolve_version(config: dict[str, Any], *, tag: str, mode: str) -> str:
    sources = config["version"]["sources"]
    version: str | None = None
    for source in sources:
        if source["type"] == "command":
            continue
        if source["type"] == "command_version":
            found = _run_command_version(source, tag or "", mode)
            label = f"version command {source['command']!r}"
        else:
            found, label = _read_static_source(source)
        if version is None:
            version = found
        elif found != version:
            raise ConfigError(f"version mismatch: {label} reports {found!r}, expected {version!r}")
    assert version is not None
    if mode == "release":
        _require(bool(tag), "a release tag is required in release mode")
        pattern = config["version"]["tag_pattern"]
        _require(re.fullmatch(pattern, tag) is not None, f"tag {tag!r} does not match {pattern!r}")
        tag_version = tag[1:] if tag.startswith("v") else tag
        _require(tag_version == version, f"tag {tag!r} version {tag_version!r} does not match manifest version {version!r}")
    elif tag:
        pattern = config["version"]["tag_pattern"]
        _require(re.fullmatch(pattern, tag) is not None, f"tag {tag!r} does not match {pattern!r}")
        tag_version = tag[1:] if tag.startswith("v") else tag
        _require(tag_version == version, f"tag {tag!r} version {tag_version!r} does not match manifest version {version!r}")
    effective_tag = tag or f"v{version}"
    for source in sources:
        if source["type"] == "command":
            _run_command_source(source, version, effective_tag, mode)
    return version


def extract_notes(config: dict[str, Any], version: str) -> str:
    notes = config["notes"]
    if notes["mode"] == "auto":
        return ""
    path = Path(notes["path"])
    _require(path.is_file(), f"changelog file not found: {path}")
    lines = path.read_text(encoding="utf-8").splitlines()
    capturing = False
    out: list[str] = []
    for line in lines:
        if re.match(r"^## \[", line):
            if capturing:
                break
            if line.startswith(f"## [{version}]"):
                capturing = True
                continue
        if capturing and re.match(r"^\[[^]]+\]: ", line):
            break
        if capturing:
            out.append(line)
    text = "\n".join(out).strip()
    _require(bool(text), f"{path} has no non-empty section for version {version}")
    return text + "\n"


def cmd_validate(args: argparse.Namespace) -> int:
    config = load_config(Path(args.config))
    print(
        f"OK: {config['repository']} release config is valid "
        f"({len(config['components'])} component(s))"
    )
    return 0


def cmd_preflight(args: argparse.Namespace) -> int:
    config = load_config(Path(args.config))
    mode = args.mode
    _require(mode in {"dry-run", "release"}, "--mode must be dry-run or release")
    if mode == "release":
        _require(bool(args.tag), "release mode requires a non-empty tag")
        if args.ref_type == "tag":
            _require(args.ref == f"refs/tags/{args.tag}",
                     "release mode requires tag to equal the pushed tag ref")
    version = resolve_version(config, tag=args.tag, mode=mode)
    if config["notes"]["mode"] == "changelog":
        extract_notes(config, version)
    preflight = {
        "schema_version": SCHEMA_VERSION,
        "repository": config["repository"],
        "mode": mode,
        "tag": args.tag or f"v{version}",
        "version": version,
        "require_main_ancestor": config["version"]["require_main_ancestor"],
        "has_pypi": config["has_pypi"],
        "notes_mode": config["notes"]["mode"],
        "notes_path": config["notes"].get("path", ""),
        "matrix": {"include": config["components"]},
    }
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "preflight.json").write_text(json.dumps(preflight, indent=2) + "\n", encoding="utf-8")
    print(
        f"OK: preflight {mode} for {config['repository']} "
        f"version={version} tag={preflight['tag']} components={len(config['components'])}"
    )
    return 0


def cmd_notes(args: argparse.Namespace) -> int:
    config = load_config(Path(args.config))
    version = _require_str(args.version, "--version")
    text = extract_notes(config, version)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"OK: wrote {len(text.splitlines())} release-note line(s) to {out}")
    return 0


def cmd_component(args: argparse.Namespace) -> int:
    """Print one shell-safe field of a named component (used by publish jobs)."""
    config = load_config(Path(args.config))
    matches = [c for c in config["components"] if c["name"] == args.name]
    _require(len(matches) == 1, f"component {args.name!r} not found")
    value = matches[0].get(args.field)
    _require(value is not None, f"component {args.name!r} has no field {args.field!r}")
    print(value, end="")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("validate", help="validate release config syntax and semantics")
    p.add_argument("--config", required=True)
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("preflight", help="validate version/tag and write preflight JSON")
    p.add_argument("--config", required=True)
    p.add_argument("--mode", required=True)
    p.add_argument("--tag", default="")
    p.add_argument("--ref-type", default="")
    p.add_argument("--ref", default="")
    p.add_argument("--out-dir", required=True)
    p.set_defaults(func=cmd_preflight)

    p = sub.add_parser("notes", help="extract or prepare release notes")
    p.add_argument("--config", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_notes)

    p = sub.add_parser("component", help="print a component field")
    p.add_argument("--config", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--field", required=True)
    p.set_defaults(func=cmd_component)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
