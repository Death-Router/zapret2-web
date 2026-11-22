#!/usr/bin/env bash
# Local regression tests for the vendored winws2 -> nfqws2 converter.
#
# Usage:
#   bash scripts/test-preset-converter.sh
#   bash scripts/test-preset-converter.sh /path/to/winws2_builtin
#
# The optional directory is checked through the active conversion; all *.txt
# presets must convert successfully (CRLF is normalised for the test).
set -u

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
TOOL="$ROOT/tools/zapret-preset-import/tools/winws2-to-nfqws2.sh"
PORTLIST="$ROOT/tools/zapret-preset-import/lib/portlist.awk"
PRESETS_DIR=${1:-}
TMP=$(mktemp -d "${TMPDIR:-/tmp}/winws2-test.XXXXXX") || exit 1
trap 'rm -rf "$TMP"' EXIT INT TERM

failures=0

fail() {
    printf 'FAIL: %s\n' "$*" >&2
    failures=$((failures + 1))
}

run_case() {
    local name=$1
    shift
    printf '%s\n' "$@" > "$TMP/$name.txt"
    bash "$TOOL" -e /var/lib/zapret2 "$TMP/$name.txt" active \
        > "$TMP/$name.out" 2> "$TMP/$name.err"
    return $?
}

expect_ok() {
    local name=$1 rc
    run_case "$name" "${@:2}"
    rc=$?
    if [ "$rc" -ne 0 ]; then
        fail "$name: expected success, got exit $rc"
        sed 's/^/  /' "$TMP/$name.err" >&2
        return 1
    fi
    return 0
}

expect_fail() {
    local name=$1
    shift
    run_case "$name" "$@"
    if [ $? -eq 0 ]; then
        fail "$name: expected failure, got success"
        return 1
    fi
    return 0
}

contains() {
    local name=$1 pattern=$2 file=$3
    grep -Fq -- "$pattern" "$file" || fail "$name: missing '$pattern' in $file"
}

# --- normal and quoted values -------------------------------------------

expect_ok normal \
    '--lua-init=@lua/zapret-lib.lua' \
    '--filter-tcp=80 --lua-desync=fake'
contains normal '--filter-tcp=80' "$TMP/normal.out"
contains normal '--lua-desync=fake' "$TMP/normal.out"

expect_ok quoted-ok \
    '--lua-init=@lua/zapret-lib.lua' \
    '--filter-tcp=80 --hostlist="lists/foo.txt" --lua-desync=fake'
contains quoted-ok '--hostlist=/var/lib/zapret2/lists/foo.txt' "$TMP/quoted-ok.out"

# a UTF-8 BOM before the first option must not be treated as stray text
{
    printf '\357\273\277'
    printf '%s\n' '--lua-init=@lua/zapret-lib.lua' \
        '--filter-tcp=80 --lua-desync=fake'
} > "$TMP/bom.txt"
if bash "$TOOL" -e /var/lib/zapret2 "$TMP/bom.txt" active \
    > "$TMP/bom.out" 2> "$TMP/bom.err"; then
    contains bom '--filter-tcp=80' "$TMP/bom.out"
else
    fail 'bom: converter rejected a UTF-8 BOM'
fi

expect_ok name-space \
    '--lua-init=@lua/zapret-lib.lua' \
    '--name=My strategy' \
    '--filter-tcp=80 --lua-desync=fake'
contains name-space '--name=My strategy' "$TMP/name-space.out"

expect_ok description \
    '--lua-init=@lua/zapret-lib.lua' \
    '--description=My preset' \
    '--filter-tcp=80 --lua-desync=fake'
if grep -Fq -- '--description=' "$TMP/description.out"; then
    fail 'description: --description leaked into output'
fi

# --- P0: malformed input must fail --------------------------------------

expect_fail stray \
    '--lua-init=@lua/zapret-lib.lua' \
    'hello --filter-tcp=80 --lua-desync=fake'
contains stray 'parse error' "$TMP/stray.err"

expect_fail space-path \
    '--lua-init=@lua/zapret-lib.lua' \
    '--filter-tcp=80 --hostlist="lists/my file.txt" --lua-desync=fake'
contains space-path 'contains spaces/tabs' "$TMP/space-path.err"

expect_fail space-value \
    '--lua-init=@lua/zapret-lib.lua' \
    '--filter-tcp=80 --lua-desync="foo bar"'
contains space-value 'contains spaces/tabs' "$TMP/space-value.err"

# --- P1: auto-list, inline Lua, port arithmetic -------------------------

expect_ok auto \
    '--lua-init=@lua/zapret-lib.lua' \
    '--filter-tcp=80 --hostlist-auto=lists/auto.txt --lua-desync=fake'
contains auto '--hostlist-auto=/var/lib/zapret2/lists/auto.txt' "$TMP/auto.out"

expect_ok auto-debug \
    '--lua-init=@lua/zapret-lib.lua' \
    '--filter-tcp=80 --hostlist-auto-debug=logs/auto.log --lua-desync=fake'
contains auto-debug 'relative --hostlist-auto-debug' "$TMP/auto-debug.err"

expect_ok inline-lua \
    '--lua-init=print("hi")' \
    '--filter-tcp=80 --lua-desync=fake'
contains inline-lua 'DROPPED' "$TMP/inline-lua.err"

if printf 'contains\t1-50,50-100\t1-100\n' \
    | LC_ALL=C awk -f "$PORTLIST"; then
    :
else
    fail 'portlist contains: adjacent intervals must cover 1-100'
fi
if printf 'contains\t1-50\t1-100\n' \
    | LC_ALL=C awk -f "$PORTLIST"; then
    fail 'portlist contains: 1-50 must not cover 1-100'
fi

# --- optional: all shipped presets --------------------------------------

if [ -n "$PRESETS_DIR" ]; then
    total=0
    failed=0
    for preset in "$PRESETS_DIR"/*.txt; do
        [ -f "$preset" ] || continue
        total=$((total + 1))
        tr -d '\r' < "$preset" > "$TMP/preset.txt"
        if ! bash "$TOOL" -e /var/lib/zapret2 "$TMP/preset.txt" active \
            > /dev/null 2> "$TMP/preset.err"; then
            failed=$((failed + 1))
            fail "preset $(basename "$preset")"
            grep -E 'refusing|parse error' "$TMP/preset.err" >&2 || true
        fi
    done
    printf 'presets: %d converted, %d failed\n' "$total" "$failed"
fi

if [ "$failures" -ne 0 ]; then
    printf 'FAILED: %d\n' "$failures" >&2
    exit 1
fi
printf 'OK\n'
