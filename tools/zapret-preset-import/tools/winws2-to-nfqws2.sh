#!/bin/bash
# winws2 (Windows zapret) preset  ->  zapret2 nfqws2 options (Linux)
#
# Usage: winws2-to-nfqws2.sh [-e root] [-l lua_dir] [-b bin_dir] [-i lists_dir]
#                             [-w writable_dir] <preset> <snapshot|active>
#
#   -e root   installation root inside the container (/share/zapret2 by default).
#             --lua-init=@lua/x.lua, --blob=..:@bin/x.bin and --hostlist=lists/y.txt
#             are rewritten relative to it. Absolute paths that start with the target
#             directory are re-rooted as well, so one -e moves a whole preset.
#   -l dir    directory for --lua-init (default <root>/lua)
#   -b dir    directory for --blob (default <root>/bin)
#   -i dir    directory for --hostlist/--ipset and the other list options
#             (default <root>/lists). Set them when lua, blobs and lists live apart.
#             A preset path that starts with the directory of its kind is re-expressed
#             relative to it, so one -e or -l moves the whole preset; anything else
#             absolute stays verbatim.
#   -w dir    directory for Lua state files. Only pass one that already works for the
#             daemon user: nfqws2 EXITS if it cannot use it. Without -w the Windows
#             --writable is dropped and reported.
#
#   snapshot  everything the preset has, options only (stdout)
#   active    same minus zapret-lib, which the init script adds itself.
#             Every other lua module and ALL blobs stay: strategies reference both by
#             name, and a missing one aborts nfqws2 instead of just skipping a trick.
#
# stdout carries ONLY nfqws2 options (paste them between NFQWS2_OPT=" and ").
# stderr carries the report: ports for NFQWS2_PORTS_*, list files, warnings.
#
# Windows-only options (--wf-*, --ssid-*, --nlm-*) are dropped, never passed through:
# nfqws2 would die with "unrecognized option". An option outside the known nfqws2 set,
# or a blob used but never defined, makes conversion FAIL (exit 1) instead of emitting
# a block that cannot start.
#
# Input must be LF-terminated: run lib/convert-crlf.sh first for presets copied from
# Windows. Exit status: 0 = written, 2 = usage error, 1 = failed.
set -u
set -f   # no globbing: options carry ipv4 masks such as 0x40000000

SELF_DIR=$(cd "$(dirname "$0")" && pwd)
LIB_DIR="$SELF_DIR/../lib"
SCAN="$LIB_DIR/winws2-scan.awk"
CONV="$LIB_DIR/winws2-to-nfqws2.awk"
WFRAW="$LIB_DIR/wf-raw-part.awk"

# ============================================================================
# PATHS WRITTEN INTO NFQWS2_OPT -- one variable per kind of file
# ============================================================================
# Install root used when a more specific directory below is left empty. A relative
# reference from the preset (lua/x.lua, bin/y.bin, lists/z.txt) becomes <root>/<that>.
ROOT=${ROOT:-/share/zapret2}
# Directories for --lua-init (@file), --blob (name:@file) and list options
# (--hostlist, --ipset, ...). Empty = <ROOT>/lua, <ROOT>/bin, <ROOT>/lists.
# Set them only when the files really live elsewhere, e.g.
#   LUA_DIR=/opt/zapret2/lua  BIN_DIR=/share/zapret2/bin
LUA_DIR=${LUA_DIR:-}
BIN_DIR=${BIN_DIR:-}
LISTS_DIR=${LISTS_DIR:-}
# Absolute paths already present in a preset are kept verbatim, never re-rooted.
# ============================================================================
WRITABLE=""

die() { echo "winws2-to-nfqws2: $*" >&2; exit 1; }
usage() { echo "usage: $(basename "$0") [-e root] [-l lua_dir] [-b bin_dir] [-i lists_dir] [-w writable_dir] <preset> <snapshot|active>" >&2; exit 2; }

while getopts "e:l:b:i:w:h" opt; do
	case $opt in
		e) ROOT=${OPTARG%/} ;;
		l) LUA_DIR=${OPTARG%/} ;;
		b) BIN_DIR=${OPTARG%/} ;;
		i) LISTS_DIR=${OPTARG%/} ;;
		w) WRITABLE=$OPTARG ;;
		h) usage ;;
		*) usage ;;
	esac
done
shift $((OPTIND - 1))
[ $# -eq 2 ] || usage
PRESET=$1
MODE=$2
case $MODE in
	snapshot|active) ;;
	*) die "unknown mode '$MODE' (expected snapshot or active)" ;;
esac
[ -f "$PRESET" ] || die "preset not found: $PRESET"
[ -f "$SCAN" ] || die "missing scanner: $SCAN"
[ -f "$CONV" ] || die "missing converter: $CONV"
[ -f "$WFRAW" ] || die "missing windivert table: $WFRAW"

if LC_ALL=C grep -q "$(printf '\r')" "$PRESET" 2>/dev/null; then
	die "preset has CRLF line endings: run $LIB_DIR/convert-crlf.sh \"$PRESET\" first"
fi

SCANOUT=$(mktemp "${TMPDIR:-/tmp}/winws2scan.XXXXXX") || die "mktemp failed"
REPORT=$(mktemp "${TMPDIR:-/tmp}/winws2report.XXXXXX") || die "mktemp failed"
trap 'rm -f "$SCANOUT" "$REPORT"' EXIT INT TERM

LC_ALL=C awk -v fname="$(basename "$PRESET")" -f "$SCAN" "$PRESET" > "$SCANOUT" || die "parse failed"

# stdout carries ONLY the nfqws2 options (they may be pasted between the quotes of
# NFQWS2_OPT); the explanatory comment block goes to stderr, so it can never end up in
# the option list. Progress warnings also go to stderr.
LC_ALL=C awk \
	-v mode="$MODE" \
	-v root="$ROOT" \
	-v dir_lua="$LUA_DIR" \
	-v dir_bin="$BIN_DIR" \
	-v dir_lists="$LISTS_DIR" \
	-v title="$(basename "$PRESET" .txt)" \
	-v preset="$PRESET" \
	-v "repfile=$REPORT" \
	-v "writable_dir=$WRITABLE" \
	-f "$WFRAW" \
	-f "$CONV" \
	"$SCANOUT" || die "conversion failed"

cat "$REPORT" >&2
exit 0