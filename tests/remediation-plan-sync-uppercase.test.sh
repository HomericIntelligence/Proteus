#!/usr/bin/env bash
# Regression test for issue #194. tests/remediation-plan-sync.test.sh must
# accept uppercase [X] checkboxes and normalize them to lowercase before the
# state compare. Uppercase [X] is valid GitHub-Flavored Markdown.
#
# This test is hermetic and offline. It builds fixtures in a temporary
# directory and does not change docs/audit-2026-04-28/remediation-plan.md.
# Usage: bash tests/remediation-plan-sync-uppercase.test.sh

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SYNC_TEST="$REPO_ROOT/tests/remediation-plan-sync.test.sh"
WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT

# This fixture has one line for each EXPECT key in
# tests/remediation-plan-sync.test.sh. Each line has the correct state:
# [ ] for open rows and [x] for closed rows.
BASE="$WORK_DIR/base-plan.md"
cat >"$BASE" <<'EOF'
# Fixture plan with all 25 EXPECT keys in lowercase form
- [ ] #88 open
- [x] #85 closed
- [x] #86 closed
- [x] #87 closed
- [ ] #94 open
- [ ] #95 open
- [x] #99 closed
- [x] #100 closed
- [ ] #102 open
- [ ] #83 open
- [x] #84 closed
- [ ] #82 open
- [ ] #97 open
- [ ] #93 open
- [x] #92 closed
- [x] PR-A bundle
- [x] PR-B bundle
- [ ] PR-C bundle
- [x] PR-D bundle
- [ ] PR-E bundle
- [x] PR-F bundle
- [x] PR-G bundle
- [x] PR-H bundle
- [ ] Re-audit row
- [ ] Close #81 row
EOF

expect_pass() {
  local plan="$1" label="$2" out
  if ! out=$(bash "$SYNC_TEST" "$plan" 2>&1); then
    echo "FAIL [$label]: expected exit 0, got nonzero exit"
    echo "$out"
    exit 1
  fi
  grep -q "OK: all 25 tracked checkboxes match expected state." <<<"$out" \
    || { echo "FAIL [$label]: unexpected output"; echo "$out"; exit 1; }
  echo "PASS [$label]"
}

expect_fail() {
  local plan="$1" label="$2" pattern="$3" out status=0
  out=$(bash "$SYNC_TEST" "$plan" 2>&1) || status=$?
  if [ "$status" -eq 0 ]; then
    echo "FAIL [$label]: expected nonzero exit, got exit 0"
    echo "$out"
    exit 1
  fi
  grep -qF "$pattern" <<<"$out" \
    || { echo "FAIL [$label]: expected '$pattern' in output"; echo "$out"; exit 1; }
  echo "PASS [$label]"
}

# Case 1: each row that expects x uses uppercase [X]. The test must pass
# because it normalizes the box to lowercase.
CASE1="$WORK_DIR/case1-uppercase-valid.md"
sed 's/^- \[x\] /- [X] /' "$BASE" >"$CASE1"
expect_pass "$CASE1" "uppercase [X] rows match expected x"

# Case 2: add a new untracked uppercase row to the lowercase base fixture.
# The test must flag the row. The lowercase base isolates the untracked-row
# check from normalization.
CASE2="$WORK_DIR/case2-untracked-uppercase.md"
{
  cat "$BASE"
  echo "- [X] #999 bogus untracked uppercase row"
} >"$CASE2"
expect_fail "$CASE2" "untracked uppercase [X] row is flagged" \
  "untracked checkbox line '#999'"

# Case 3: write an expected-open row with uppercase [X]. Normalization must
# still report drift.
CASE3="$WORK_DIR/case3-uppercase-drift.md"
sed 's/^- \[ \] #94 /- [X] #94 /' "$BASE" >"$CASE3"
expect_fail "$CASE3" "uppercase [X] on open row is drift" \
  "FAIL: '#94' has [x] but expected [ ]"

# Case 4: write an expected-closed row as lowercase [ ]. The test must still
# fail closed.
CASE4="$WORK_DIR/case4-lowercase-drift.md"
sed 's/^- \[x\] #84 /- [ ] #84 /' "$BASE" >"$CASE4"
expect_fail "$CASE4" "tracked lowercase drift is still flagged" \
  "FAIL: '#84' has [ ] but expected [x]"

echo "OK: remediation-plan-sync uppercase regression checks passed."
