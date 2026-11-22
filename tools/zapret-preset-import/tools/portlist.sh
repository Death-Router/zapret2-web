#!/bin/bash
# Thin shell front-end for lib/portlist.awk
#
#   portlist.sh merge     <old> <new>   union, normalised
#   portlist.sh normalize <list>        sort + merge
#   portlist.sh contains  <list> <spec> exit 0 when <spec> fully covered by <list>
set -u
SELF_DIR=$(cd "$(dirname "$0")" && pwd)
AWK_FILE="$SELF_DIR/../lib/portlist.awk"
[ -f "$AWK_FILE" ] || { echo "portlist: missing $AWK_FILE" >&2; exit 2; }

cmd=${1:-}
case $cmd in
	merge)
		[ $# -eq 3 ] || { echo "usage: portlist.sh merge <old> <new>" >&2; exit 2; }
		printf 'merge\t%s\t%s\n' "$2" "$3" | LC_ALL=C awk -f "$AWK_FILE"
		;;
	normalize)
		[ $# -eq 2 ] || { echo "usage: portlist.sh normalize <list>" >&2; exit 2; }
		printf 'normalize\t%s\n' "$2" | LC_ALL=C awk -f "$AWK_FILE"
		;;
	contains)
		[ $# -eq 3 ] || { echo "usage: portlist.sh contains <list> <spec>" >&2; exit 2; }
		printf 'contains\t%s\t%s\n' "$2" "$3" | LC_ALL=C awk -f "$AWK_FILE"
		;;
	*)
		echo "usage: portlist.sh {merge <old> <new>|normalize <list>|contains <list> <spec>}" >&2
		exit 2
		;;
esac