#!/usr/bin/env bash
# Negative and boundary fixtures for tests/dagger-npm-lock-audit.test.sh.
# The test is offline and uses temporary copies of the dagger lockfile.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GUARD="$REPO_ROOT/tests/dagger-npm-lock-audit.test.sh"
LOCKFILE="$REPO_ROOT/dagger/package-lock.json"
WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT

python3 - "$LOCKFILE" "$WORK_DIR" <<'PY'
import json
import os
import sys

source_path, work_dir = sys.argv[1:]
with open(source_path, encoding="utf-8") as handle:
    base = json.load(handle)


def write_fixture(name, versions):
    lock = json.loads(json.dumps(base))
    packages = lock["packages"]
    for package_path, version in versions.items():
        packages.setdefault(package_path, {})["version"] = version
    with open(os.path.join(work_dir, name), "w", encoding="utf-8") as handle:
        json.dump(lock, handle)


write_fixture(
    "vulnerable-floors.json",
    {
        "node_modules/@opentelemetry/propagator-jaeger": "2.8.0",
        "node_modules/@dagger.io/dagger/node_modules/tar": "7.5.19",
        "node_modules/@dagger.io/dagger/node_modules/protobufjs": "7.6.4",
        "node_modules/uuid": "8.3.2",
    },
)
write_fixture("uuid-12.0.0.json", {"node_modules/uuid": "12.0.0"})
write_fixture("uuid-13.0.0.json", {"node_modules/uuid": "13.0.0"})
write_fixture("protobufjs-8.0.0.json", {"node_modules/protobufjs": "8.0.0"})
write_fixture("protobufjs-8.6.5.json", {"node_modules/protobufjs": "8.6.5"})
write_fixture(
    "at-floors.json",
    {
        "node_modules/@opentelemetry/propagator-jaeger": "2.9.0",
        "node_modules/tar": "8.0.2",
        "node_modules/protobufjs": "7.6.5",
        "node_modules/uuid": "11.1.1",
    },
)
PY

expect_fail() {
    local fixture="$WORK_DIR/$1"
    local label="$2"
    shift 2
    local output status=0
    output=$(DAGGER_PACKAGE_LOCK="$fixture" bash "$GUARD" 2>&1) || status=$?
    if [ "$status" -eq 0 ]; then
        echo "FAIL [$label]: expected nonzero exit, got exit 0"
        echo "$output"
        exit 1
    fi
    local expected
    for expected in "$@"; do
        if ! grep -Fqx -- "$expected" <<<"$output"; then
            echo "FAIL [$label]: missing expected line '$expected'"
            echo "$output"
            exit 1
        fi
    done
    echo "PASS [$label]"
}

expect_pass() {
    local fixture="$WORK_DIR/$1"
    local label="$2"
    local output
    if ! output=$(DAGGER_PACKAGE_LOCK="$fixture" bash "$GUARD" 2>&1); then
        echo "FAIL [$label]: expected exit 0, got nonzero exit"
        echo "$output"
        exit 1
    fi
    if ! grep -q '^PASS: ' <<<"$output"; then
        echo "FAIL [$label]: missing PASS line"
        echo "$output"
        exit 1
    fi
    echo "PASS [$label]"
}

expect_fail \
    "vulnerable-floors.json" \
    "all four known floors fail" \
    'FAIL node_modules/@opentelemetry/propagator-jaeger version=2.8.0 floor=2.9.0 advisory=CVE-2026-59892' \
    'FAIL node_modules/@dagger.io/dagger/node_modules/tar version=7.5.19 floor=8.0.2 advisory=GHSA-r292-9mhp-454m' \
    'FAIL node_modules/@dagger.io/dagger/node_modules/protobufjs version=7.6.4 floor=7.6.5 advisory=GHSA-j3f2-48v5-ccww' \
    'FAIL node_modules/uuid version=8.3.2 floor=11.1.1 advisory=GHSA-w5hq-g745-h8pq'

expect_fail \
    "uuid-12.0.0.json" \
    "uuid major 12 is rejected" \
    'FAIL node_modules/uuid version=12.0.0 floor=11.1.1 advisory=GHSA-w5hq-g745-h8pq'

expect_fail \
    "uuid-13.0.0.json" \
    "uuid major 13 is rejected" \
    'FAIL node_modules/uuid version=13.0.0 floor=11.1.1 advisory=GHSA-w5hq-g745-h8pq'

expect_fail \
    "protobufjs-8.0.0.json" \
    "protobufjs 8.0.0 is rejected" \
    'FAIL node_modules/protobufjs version=8.0.0 floor=7.6.5 advisory=GHSA-j3f2-48v5-ccww'

expect_fail \
    "protobufjs-8.6.5.json" \
    "protobufjs 8.6.5 is rejected" \
    'FAIL node_modules/protobufjs version=8.6.5 floor=7.6.5 advisory=GHSA-j3f2-48v5-ccww'

expect_pass "at-floors.json" "exact floors and allowed majors pass"
