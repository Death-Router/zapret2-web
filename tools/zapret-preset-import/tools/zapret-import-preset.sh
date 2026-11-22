#!/bin/bash
# Import one winws2 (Windows zapret / Zapret2 GUI) preset into a zapret2 config and
# optionally restart the daemon with zapret2's own init script.
#
#   zapret-import-preset.sh [options] <preset|preset-name> [<config>]
#
#     <preset>  a winws2 preset file or just its name, e.g.
#                 "C:\Zapret\Dev\presets\winws2_builtin\Ростелеком.txt"
#                 Ростелеком            (searched for in the presets directory)
#               (CRLF is converted on the fly; the original file is never touched)
#     <config>  target zapret2 config file (default: $CONFIG_DEFAULT if it exists)
#
# What it does
#   1. LF-copies the preset into $OUT/lf/
#   2. writes two sibling files, named after the preset:
#        $OUT/<preset>.snapshot   all options, lua-init and blobs included
#        $OUT/<preset>.active     the block that goes between NFQWS2_OPT quotes
#        $OUT/<preset>.report     ports, lists and warnings for this preset
#   3. with a config given: installs the block, widens NFQWS2_PORTS_* and keeps a
#      timestamped backup
#   4. with --restart: restarts zapret2 through its own init script
#
# Everything the script touches is a variable in the "paths" block below.
set -u

# ============================================================================
# PATHS AND COMMANDS -- change these to match your installation
# ============================================================================
# The ONE path that decides where every file referenced inside NFQWS2_OPT lives: its
# lua/, bin/, lists/ and presets/ subdirectories. This is what a preset means by
# "lua/x.lua", "bin/y.bin", "lists/z.txt", and it is also where a bare preset NAME is
# looked up. Pass -i/--install to override it per run, or edit the default here.
ROOT_DEFAULT=${ROOT:-/share/zapret2}

# The same directory as seen when generating paths on disk. Usually identical to
# ROOT_DEFAULT; set it separately only if you generate files elsewhere than the
# runtime view (for example an exported share with a different mount point).
HOSTROOT_DEFAULT=${HOSTROOT:-$ROOT_DEFAULT}

# zapret2 config file used when no <config> argument is given. An explicit <config>
# argument wins over this. When neither is present the script only generates files.
CONFIG_DEFAULT=${CONFIG_DEFAULT:-/opt/zapret2/config}

# Where the generated .snapshot/.active/.report files are written
OUT_DEFAULT=${OUT:-$PWD/zapret-presets}

# Directory for Lua state files (state=... arguments). Leave empty to drop the
# Windows-only --writable and report it; set it only to a directory that really
# works for the daemon user, because nfqws2 exits when it cannot use it.
WRITABLE_DEFAULT=${WRITABLE:-}

# Per-kind overrides of ROOT: set them only when lua, blobs or lists live in different
# trees. Empty = <ROOT>/<lua|bin|lists>. A path in the preset that starts with the
# directory of its kind is re-expressed relative to it, so ROOT alone moves everything;
# anything else absolute stays verbatim.
LUA_DIR_DEFAULT=${LUA_DIR:-}
BIN_DIR_DEFAULT=${BIN_DIR:-}
LISTS_DIR_DEFAULT=${LISTS_DIR:-}

# zapret2 init script used for restart (its own sysv script, not systemctl)
INIT_SCRIPT_DEFAULT=${INIT_SCRIPT:-/opt/zapret2/init.d/sysv/zapret2}

# Privilege escalation used for installing into the config and for the restart.
# Set SUDO="" explicitly to run without sudo (for example when you are root or when
# the target files and the init script are writable by your user).
if [ -v SUDO ]; then
	SUDO_DEFAULT=$SUDO
else
	SUDO_DEFAULT=sudo
fi
# ============================================================================

SELF_DIR=$(cd "$(dirname "$0")" && pwd)
LIB="$SELF_DIR/../lib"
CONVERT="$LIB/convert-crlf.sh"
TOOL="$SELF_DIR/winws2-to-nfqws2.sh"
PORTLIST="$SELF_DIR/portlist.sh"

ROOT=$ROOT_DEFAULT
HOSTROOT=$HOSTROOT_DEFAULT
CONFIG_DEFAULT_PATH=$CONFIG_DEFAULT
OUT=$OUT_DEFAULT
INIT_SCRIPT=$INIT_SCRIPT_DEFAULT
SUDO=$SUDO_DEFAULT

# prefix for messages that suggest a command, so an empty SUDO does not leave a
# double space ("   journalctl ..." instead of "  sudo journalctl ...")
SUDO_HINT=""
[ -n "$SUDO" ] && SUDO_HINT="$SUDO "

die() { echo "zapret-import-preset: $*" >&2; exit 1; }

usage() {
	cat >&2 <<EOF
usage: $(basename "$0") [options] <winws2-preset.txt | preset-name> [<zapret2-config>]

  -i, --install=DIR the directory that holds lua/, bin/, lists/ and presets/
                    (default: $ROOT_DEFAULT). Everything referenced inside
                    NFQWS2_OPT is taken from there, and a bare preset name is looked
                    up in DIR/presets. Overrides ROOT and HOSTROOT.
  --ports=merge     (default) widen NFQWS2_PORTS_TCP/UDP to include what the preset
                    needs, keeping the ports already there
  --ports=replace   set the port lines to exactly what the preset needs
  --ports=keep      never touch the port lines
  --restart         after installing, run: $INIT_SCRIPT restart
  --no-restart      (default) do not touch the running daemon
  --dry-run         show the plan without writing the config or restarting
  -h, --help        this text

Defaults:
  install   : $ROOT_DEFAULT   (lua/ bin/ lists/ presets/)
  config    : $CONFIG_DEFAULT_PATH
  output    : $OUT
  restart   : $INIT_SCRIPT restart
Change them by editing the paths block at the top of this script, or through the
environment variables ROOT, HOSTROOT, LUA_DIR, BIN_DIR, LISTS_DIR, CONFIG_DEFAULT,
OUT, WRITABLE, INIT_SCRIPT, SUDO.

Ports are only changed when a config is given. NFQWS2_PORTS_TCP_KEEPALIVE and
NFQWS2_PORTS_UDP_KEEPALIVE are never modified.
EOF
	exit 2
}

PORTS=merge
RESTART=0
DRYRUN=0
INSTALL_ARG=""
args=()
orig=("$@")      # kept for the "config is a separate argument" hint below
while [ $# -gt 0 ]; do
	a=$1
	case $a in
		--ports=merge|--ports=replace|--ports=keep) PORTS=${a#--ports=} ;;
		--restart) RESTART=1 ;;
		--no-restart) RESTART=0 ;;
		--dry-run) DRYRUN=1 ;;
		-i|--install)
			[ $# -ge 2 ] || { echo "zapret-import-preset: $a needs a directory" >&2; usage; }
			INSTALL_ARG=$2; shift ;;
		-i=*|--install=*) INSTALL_ARG=${a#*=} ;;
		-h|--help) usage ;;
		--*) echo "zapret-import-preset: unknown option $a" >&2; usage ;;
		*) args+=("$a") ;;
	esac
	shift
done
[ ${#args[@]} -ge 1 ] && [ ${#args[@]} -le 2 ] || usage
PRESET=${args[0]}
CONFIG=${args[1]:-}

# -i/--install is the directory that holds lua/, bin/, lists/ and presets/, and it
# replaces the compiled-in root outright: this is the one path a caller should have to
# know. ROOT/HOSTROOT still work through the environment for the exported-share case.
if [ -n "$INSTALL_ARG" ]; then
	ROOT=${INSTALL_ARG%/}
	HOSTROOT=$ROOT
fi

# A preset given as a bare name ("Ростелеком", 'universal v5') is looked up in
# <install>/presets. Preset names are typed by hand or copied from Explorer, which shows
# them in its own capitalisation, so a name that differs only in case is accepted too.
# Two files that differ only in case are reported instead of silently picking one.
RESOLVE=""
if [ ! -f "$PRESET" ]; then
	for cand in "$PRESET" "$PRESET.txt"; do
		[ -f "$ROOT/presets/$cand" ] && { PRESET="$ROOT/presets/$cand"; break; }
	done
	if [ ! -f "$PRESET" ] && [ -d "$ROOT/presets" ]; then
		# No non-ASCII text is compared anywhere below: in the C locale gawk reads some
		# UTF-8 bytes as control characters and string comparison then gives wrong
		# answers. So a name is reduced to a list of byte CODES and only those numbers
		# are compared. Case folding is described at fold() below.
		RESOLVE=$(cd "$ROOT/presets" && LC_ALL=C awk -v want="$PRESET" '
		function num(ch) { return idx[ch] + 0 }
		# Fold a name into the given array and return how many codes were stored.
		# Two separate arrays are used for the two forms of the wanted name: sharing one
		# array between them is what made a shorter name look longer before.
		# Cyrillic capitals occupy the D0 row, small letters the D0 and D1 rows, and the
		# step from one to the other is 32 higher for D0 90-AF, but the last of them
		# (D0 A0-AF, the letters A..Ya of the second half) wrap into the D1 row. The
		# ranges below implement exactly that:
		#   D0 90-9F -> D0 B0-BF   trail byte +32
		#   D0 A0-AF -> D1 80-8F   trail byte -32
		#   D0 81 (YO) -> D1 91     the one exception in the 80-8F range
		#   D0 B0-BF, D1 80-BF      already small, kept as is
		function fold(s, D,   i, o, d, t, n, N) {
			N = length(s)
			n = 0
			for (i = 1; i <= N; i++) {
				o = num(substr(s, i, 1))
				if (o >= 65 && o <= 90) o += 32
				if (o == 208 && i < N) {
					d = num(substr(s, i + 1, 1))
					if (d == 129) { D[++n] = 209; D[++n] = 145; i++; continue }
					if (d >= 144 && d <= 159) { D[++n] = 208; D[++n] = d + 32; i++; continue }
					if (d >= 160 && d <= 175) { D[++n] = 209; D[++n] = d - 32; i++; continue }
					D[++n] = 208; D[++n] = d; i++; continue
				}
				D[++n] = o
			}
			return n
		}
		BEGIN {
			for (i = 0; i < 256; i++) idx[sprintf("%c", i)] = i
			wn = fold(want, W)
			for (i = 1; i <= wn; i++) T[i] = W[i]
			wt = wn + 4
			T[wn + 1] = 46
			T[wn + 2] = 116
			T[wn + 3] = 120
			T[wn + 4] = 116
		}
		{
			name = $0
			m = fold(name, C)
			eq = (m == wn)
			if (eq) for (i = 1; i <= m; i++) if (C[i] != W[i]) eq = 0
			if (!eq) {
				# T already holds the whole wanted name with ".txt" appended
				eq = (m == wt)
				if (eq) for (i = 1; i <= m && eq; i++) if (C[i] != T[i]) eq = 0
			}
			if (eq) near[++nn] = name
		}
		END {
			# one match: use it; several: say so instead of guessing
			if (nn == 1) print "=" near[1]
			else for (i = 1; i <= nn; i++) print "?" near[i]
		}
	' < <(ls -1A 2>/dev/null))
		RESOLVE=$(printf '%s\n' "$RESOLVE" | sed '/^$/d')
	fi
	case $RESOLVE in
		"") ;;
		\?*)
			echo "zapret-import-preset: preset name '$PRESET' matches more than one file" >&2
			echo "in $ROOT/presets:" >&2
			printf '%s\n' "${RESOLVE#\?}" | sed 's/^?//' | awk '{ print "  " $0 }' >&2
			echo "  pass the full path instead" >&2
			exit 1 ;;
		*) PRESET="$ROOT/presets/${RESOLVE#=}" ;;
	esac
fi
[ -f "$PRESET" ] || die "preset not found: ${args[0]}
  as given:     ${args[0]}
  looked in:    $ROOT/presets/${args[0]##*/} and $ROOT/presets/${args[0]##*/}.txt
                (exact name, then ignoring case)
  pass the full path, or set the install directory with -i DIR"
[ -f "$TOOL" ] || die "missing $TOOL"
[ -f "$CONVERT" ] || die "missing $CONVERT"
[ -f "$PORTLIST" ] || die "missing $PORTLIST"

# no explicit config: fall back to the default path, but only if it is really there.
# By default that file sits next to the config's directory (/opt/zapret2/config); it is
# NOT taken from the install directory, which holds lua/bin/lists/presets.
if [ -z "$CONFIG" ] && [ -f "$CONFIG_DEFAULT_PATH" ]; then
	CONFIG=$CONFIG_DEFAULT_PATH
fi
if [ -n "$CONFIG" ] && [ ! -f "$CONFIG" ]; then
	die "config not found: $CONFIG (pass the path explicitly, or omit it to only generate files)"
fi
if [ -z "$CONFIG" ] && [ -n "$INSTALL_ARG" ] && [ -f "$ROOT/config" ]; then
	echo "note: $ROOT/config is not used automatically: the config is a separate argument." >&2
	echo "      to install into it:  $0 ${orig[@]+"${orig[@]}"} $ROOT/config" >&2
fi

mkdir -p "$OUT/lf" || die "cannot create $OUT/lf"
name=$(basename "$PRESET")
name=${name%.txt}
name=${name%.TXT}
lf="$OUT/lf/$name.txt"

"$CONVERT" "$PRESET" "$lf" >/dev/null || die "could not normalise line endings of $PRESET"

snapshot="$OUT/$name.snapshot"
active="$OUT/$name.active"
report="$OUT/$name.report"

# stdout = options only, stderr = the report block (ports, lists, warnings).
# Written to temp files first: a refused conversion must not leave a partial block
# behind, because that block would be installed into the config.
tmp_snap="$OUT/.$name.snapshot.tmp"
tmp_act="$OUT/.$name.active.tmp"
tmp_rep="$OUT/.$name.report.tmp"

if [ -n "$WRITABLE_DEFAULT" ]; then
	WRITABLE_OPT=(-w "$WRITABLE_DEFAULT")
else
	WRITABLE_OPT=()
fi
DIR_OPT=()
[ -n "$LUA_DIR_DEFAULT" ] && DIR_OPT+=(-l "$LUA_DIR_DEFAULT")
[ -n "$BIN_DIR_DEFAULT" ] && DIR_OPT+=(-b "$BIN_DIR_DEFAULT")
[ -n "$LISTS_DIR_DEFAULT" ] && DIR_OPT+=(-i "$LISTS_DIR_DEFAULT")

"$TOOL" -e "$HOSTROOT" "${DIR_OPT[@]}" "${WRITABLE_OPT[@]}" "$lf" snapshot > "$tmp_snap" 2> "$tmp_rep" || {
	rm -f "$tmp_snap" "$tmp_act" "$tmp_rep"
	die "snapshot conversion refused (see above); nothing was installed"
}
"$TOOL" -e "$HOSTROOT" "${DIR_OPT[@]}" "${WRITABLE_OPT[@]}" "$lf" active > "$tmp_act" 2> "$tmp_rep" || {
	rm -f "$tmp_snap" "$tmp_act" "$tmp_rep"
	die "active conversion refused (see above); nothing was installed"
}
mv "$tmp_snap" "$snapshot" && mv "$tmp_act" "$active" && mv "$tmp_rep" "$report" \
	|| { rm -f "$tmp_snap" "$tmp_act" "$tmp_rep"; die "cannot write output files into $OUT"; }

# ---- sanity checks on the block that is about to go into NFQWS2_OPT ----
block="$active"
opts=$(grep -c '^--' "$block" || true)
[ "${opts:-0}" -gt 0 ] || die "generated block is empty: $block"

# --name is kept on purpose (the reference conversion keeps it too). Only the form
# "--new=<name>" is refused, because the reference conversion never produces it.
if grep -q -E '^--new=' "$block"; then
	die "internal error: --new must not carry a name"
fi
# every --name after the first must be preceded by --new, otherwise two strategies
# would end up in the same nfqws2 profile
orphan=$(awk '
	/^--name=/ { if (seen && !after_new) { print; bad=1 } seen=1; after_new=0; next }
	/^--new$/  { after_new=1; next }
	/^--/      { after_new=0 }
	END { exit bad ? 1 : 0 }
' "$block") || die "internal error: --name without --new before it:
$orphan"

# A blank inside an option VALUE is only harmless for --name: names are free text and
# the words they spawn are ignored by nfqws2 (the reference config does exactly this).
# For any other option a blank means the value would be cut in half, so refuse.
bad=$(awk '/^--name=/ { next }
           /^--/ { v = (index($0,"=") ? substr($0, index($0,"=")+1) : ""); if (v ~ /[ \t]/) print }' "$block")
if [ -n "$bad" ]; then
	echo "zapret-import-preset: refusing: option values contain blanks (NFQWS2_OPT is word-split):" >&2
	echo "$bad" | head -5 >&2
	exit 1
fi
# shell-level hazards the config keeps inside double quotes
if grep -q -E '\$\(|`' "$block"; then
	echo "zapret-import-preset: refusing: command substitution in the block would run inside NFQWS2_OPT" >&2
	exit 1
fi

echo "preset      : $PRESET"
echo "snapshot    : $snapshot   ($(grep -c '^--' "$snapshot" || true) options)"
echo "active block: $active   ($opts options)"
echo "report      : $report   (ports, lists and warnings for this preset)"
echo "install     : $ROOT   (lua, bin, lists, presets)"
echo "              lua=${LUA_DIR_DEFAULT:-<install>/lua} bin=${BIN_DIR_DEFAULT:-<install>/bin}"
echo "              lists=${LISTS_DIR_DEFAULT:-<install>/lists}"
echo

# A wrong install directory is the most expensive kind of mistake here: the block looks
# fine and nfqws2 fails at start-up with "file not found". Say it now when the
# directories that were used do not exist on this machine. Only if the check can be run
# at all: with a separate HOSTROOT the paths describe another filesystem.
if [ "$HOSTROOT" = "$ROOT" ]; then
	missing=""
	for d in "${LUA_DIR_DEFAULT:-$ROOT/lua}" "${BIN_DIR_DEFAULT:-$ROOT/bin}" "${LISTS_DIR_DEFAULT:-$ROOT/lists}"; do
		[ -d "$d" ] || missing="$missing $d"
	done
	if [ -n "$missing" ]; then
		echo "WARNING: these directories do not exist here:$missing" >&2
		echo "         every path of that kind in the block points there. If it is wrong," >&2
		echo "         re-run with the right directory, e.g. -i /opt/zapret2" >&2
		echo
	fi
fi

# ---- ports the preset needs (taken from the report) --------------------
want_tcp=$(sed -n 's/^# *NFQWS2_PORTS_TCP=\([0-9,-]*\).*/\1/p' "$report" | head -1)
want_udp=$(sed -n 's/^# *NFQWS2_PORTS_UDP=\([0-9,-]*\).*/\1/p' "$report" | head -1)

# current values in the config, if any
cfg_tcp=""
cfg_udp=""
if [ -n "$CONFIG" ]; then
	cfg_tcp=$(sed -n 's/^NFQWS2_PORTS_TCP=\([0-9,-]*\).*/\1/p' "$CONFIG" | head -1)
	cfg_udp=$(sed -n 's/^NFQWS2_PORTS_UDP=\([0-9,-]*\).*/\1/p' "$CONFIG" | head -1)
fi

# decide the final value for one protocol
#   $2 = current, $3 = wanted -> sets RESULT and CHANGE
plan_ports() {
	local cur=$2 want=$3 merged
	RESULT=""
	CHANGE=""
	[ -n "$want" ] || return 0
	case $PORTS in
		keep) return 0 ;;
		replace) RESULT=$want ;;
		merge)
			if [ -z "$cur" ]; then
				RESULT=$want
			else
				merged=$(bash "$PORTLIST" merge "$cur" "$want") || die "port merge failed"
				RESULT=$merged
			fi
			;;
	esac
	[ "$RESULT" = "0" ] && RESULT=0
	[ "$RESULT" != "$cur" ] && CHANGE=1
	return 0
}

plan_ports TCP "$cfg_tcp" "$want_tcp"; new_tcp=$RESULT; chg_tcp=$CHANGE
plan_ports UDP "$cfg_udp" "$want_udp"; new_udp=$RESULT; chg_udp=$CHANGE

echo "Ports (mode: $PORTS):"
if [ "$PORTS" = "keep" ]; then
	printf "  NFQWS2_PORTS_TCP : %s   (kept)\n" "${cfg_tcp:-(unset)}"
	printf "  NFQWS2_PORTS_UDP : %s   (kept)\n" "${cfg_udp:-(unset)}"
elif [ -z "$chg_tcp" ] && [ -z "$chg_udp" ]; then
	printf "  NFQWS2_PORTS_TCP : %s\n" "${cfg_tcp:-(unset)}"
	printf "  NFQWS2_PORTS_UDP : %s\n" "${cfg_udp:-(unset)}"
	echo "  (already sufficient, nothing to change)"
else
	printf "  NFQWS2_PORTS_TCP : %-38s -> %s\n" "${cfg_tcp:-(unset)}" "${new_tcp:-(unset)}"
	printf "  NFQWS2_PORTS_UDP : %-38s -> %s\n" "${cfg_udp:-(unset)}" "${new_udp:-(unset)}"
fi
echo

# ---- install into the config ------------------------------------------
if [ -z "$CONFIG" ]; then
	echo "No config given: files generated only. To install the block by hand, replace the"
	echo "lines between NFQWS2_OPT=\" and the closing quote with the content of:"
	echo "  $active"
	[ -n "$want_tcp$want_udp" ] && echo "and set NFQWS2_PORTS_TCP=$want_tcp NFQWS2_PORTS_UDP=$want_udp"
	exit 0
fi

if [ "$DRYRUN" = 1 ]; then
	echo "Dry run: the config is NOT modified and zapret2 is NOT restarted."
	exit 0
fi

# installing the block and the ports needs write access to the config
run_priv() {
	if [ -n "$SUDO" ]; then
		$SUDO "$@"
	else
		"$@"
	fi
}

if [ -n "$SUDO" ] && [ "$(id -u)" != 0 ] && ! command -v "$SUDO" >/dev/null 2>&1; then
	die "'$SUDO' not found; run as root or set SUDO="
fi

backup="$CONFIG.bak.$(date +%Y%m%d-%H%M%S)"
run_priv cp -p "$CONFIG" "$backup" || die "cannot back up $CONFIG"
tmp=$(mktemp "${CONFIG}.XXXXXX") || die "cannot create a temp file next to $CONFIG"

# rewrite NFQWS2_OPT=" ... " and the two port lines, keeping every other line untouched.
# The *_KEEPALIVE lines are deliberately not matched (different variable names).
awk -v blockfile="$block" -v tcp="$new_tcp" -v udp="$new_udp" \
    -v chgtcp="${chg_tcp:-0}" -v chgudp="${chg_udp:-0}" '
	BEGIN { inblock = 0; replaced = 0; sawtcp = 0; sawudp = 0 }
	/^NFQWS2_OPT="/ { inblock = 1; replaced = 1; print "NFQWS2_OPT=\""; while ((getline l < blockfile) > 0) print l; close(blockfile); next }
	inblock && /^"$/ { inblock = 0; print; next }
	inblock { next }
	!inblock && chgtcp == 1 && /^NFQWS2_PORTS_TCP=/ { print "NFQWS2_PORTS_TCP=" tcp; sawtcp = 1; next }
	!inblock && chgudp == 1 && /^NFQWS2_PORTS_UDP=/ { print "NFQWS2_PORTS_UDP=" udp; sawudp = 1; next }
	{ print }
	END {
		if (!replaced) { print "NFQWS2_OPT=\""; while ((getline l < blockfile) > 0) print l; close(blockfile); print "\"" }
		if (chgtcp == 1 && !sawtcp) print "NFQWS2_PORTS_TCP=" tcp
		if (chgudp == 1 && !sawudp) print "NFQWS2_PORTS_UDP=" udp
	}
' "$CONFIG" > "$tmp" || { rm -f "$tmp"; run_priv rm -f "$backup"; die "rewriting failed (config untouched)"; }

# the rewritten config must still be valid shell before it replaces the original
if ! bash -n "$tmp"; then
	rm -f "$tmp"
	run_priv rm -f "$backup"
	die "rewritten config is not valid shell (config untouched, backup removed)"
fi

run_priv mv "$tmp" "$CONFIG" || die "cannot write $CONFIG (backup kept at $backup)"
echo "installed into: $CONFIG"
echo "backup        : $backup"
echo "Ports now     : TCP=${new_tcp:-$cfg_tcp}  UDP=${new_udp:-$cfg_udp}"
echo

# ---- restart through zapret2's own init script ------------------------
if [ "$RESTART" != 1 ]; then
	echo "zapret2 was NOT restarted. To apply:"
	echo "  ${SUDO_HINT}$INIT_SCRIPT restart"
	exit 0
fi

[ -x "$INIT_SCRIPT" ] || die "restart requested but $INIT_SCRIPT is missing or not executable"
echo "Restarting zapret2: $INIT_SCRIPT restart"
run_priv "$INIT_SCRIPT" restart
rc=$?

if [ "$rc" -ne 0 ]; then
	echo
	echo "zapret-import-preset: the init script returned $rc." >&2
	echo "The config is installed and valid; the running state may be broken." >&2
	echo "Check, and roll back if needed:" >&2
	echo "  ${SUDO_HINT}$INIT_SCRIPT start" >&2
	echo "  ${SUDO_HINT}cp -p $backup $CONFIG && ${SUDO_HINT}$INIT_SCRIPT restart" >&2
	exit "$rc"
fi

# the init script can report success while the daemon died; say what really runs.
# Match the executable itself, never the shell command line: "pgrep -f <path>" would
# also match this script's own arguments and always look like a success.
running=0
if command -v pgrep >/dev/null 2>&1; then
	if pgrep -x nfqws2 >/dev/null 2>&1; then
		running=1
	fi
fi
if [ "$running" = 1 ]; then
	echo "nfqws2 is running"
else
	echo
	echo "zapret-import-preset: warning: no nfqws2 process found after the restart." >&2
	echo "Look at the daemon log:" >&2
	echo "  ${SUDO_HINT}journalctl -u zapret2 -n 40 --no-pager" >&2
	echo "Roll back with:" >&2
	echo "  ${SUDO_HINT}cp -p $backup $CONFIG && ${SUDO_HINT}$INIT_SCRIPT restart" >&2
	exit 4
fi
exit 0
