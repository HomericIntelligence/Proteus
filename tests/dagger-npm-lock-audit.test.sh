#!/usr/bin/env bash
# Offline guard for the dagger/ npm lockfile security floors.
# Each package is limited to one allowed major line at or above its floor.
# The tar floor tracks the current override policy (^8.0.2); advisory
# GHSA-r292-9mhp-454m is fixed in 7.5.21.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOCK_FILE="${DAGGER_PACKAGE_LOCK:-$REPO_ROOT/dagger/package-lock.json}"

python3 - "$LOCK_FILE" <<'PY'
import json
import re
import sys

lock_path = sys.argv[1]
with open(lock_path, encoding="utf-8") as handle:
    lock = json.load(handle)
packages = lock.get("packages", {})

# (package name, allowed major line, minimum version, advisory)
floors = [
    ("@opentelemetry/propagator-jaeger", 2, "2.9.0", "CVE-2026-59892"),
    ("tar", 8, "8.0.2", "GHSA-r292-9mhp-454m"),
    ("protobufjs", 7, "7.6.5", "GHSA-j3f2-48v5-ccww"),
    ("uuid", 11, "11.1.1", "GHSA-w5hq-g745-h8pq"),
]
version_pattern = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def parse_version(version):
    if not isinstance(version, str):
        return None
    match = version_pattern.match(version)
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


failures = []
for package_path, metadata in packages.items():
    for name, allowed_major, floor, advisory in floors:
        if (
            package_path != f"node_modules/{name}"
            and not package_path.endswith(f"/node_modules/{name}")
        ):
            continue
        version = metadata.get("version", "") if isinstance(metadata, dict) else ""
        parsed_version = parse_version(version)
        if (
            parsed_version is None
            or parsed_version[0] != allowed_major
            or parsed_version < parse_version(floor)
        ):
            failures.append(
                f"FAIL {package_path} version={version} floor={floor} advisory={advisory}"
            )

if failures:
    print("\n".join(failures))
    sys.exit(1)

print(f"PASS: {lock_path} meets all npm security floors")
PY
