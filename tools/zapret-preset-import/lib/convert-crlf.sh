#!/bin/bash
# Converts CRLF -> LF for a preset file (or a directory of *.txt presets).
# Usage: convert-crlf.sh <src> [<dst>]
#   <src>  preset file, or a directory holding *.txt presets
#   <dst>  output file (file mode) or output directory (directory mode)
#
# Without <dst> the converter works in place-safe mode inside the input directory:
#   <name>.txt -> <name>.lf.txt   (originals are never touched)
set -u

src=${1:-}
dst=${2:-}
[ -n "$src" ] || { echo "usage: convert-crlf.sh <src> [<dst>]" >&2; exit 2; }
[ -f "$src" ] || [ -d "$src" ] || { echo "convert-crlf: not found: $src" >&2; exit 1; }

# strips the trailing \r from every line; leaves a missing final newline missing
convert_one()
{
	local in=$1 out=$2
	tr -d '\r' < "$in" > "$out"
}

if [ -f "$src" ]; then
	if [ -z "$dst" ]; then
		dst="${src%.txt}.lf.txt"
		[ "$dst" = "$src" ] && dst="$src.lf.txt"
	fi
	mkdir -p "$(dirname "$dst")" 2>/dev/null
	convert_one "$src" "$dst" || { echo "convert-crlf: failed on $src" >&2; exit 1; }
	echo "convert-crlf: $src -> $dst"
else
	[ -n "$dst" ] || dst="$src"
	mkdir -p "$dst" || { echo "convert-crlf: cannot create $dst" >&2; exit 1; }
	n=0
	for f in "$src"/*.txt "$src"/*.TXT; do
		[ -f "$f" ] || continue
		base=$(basename "$f")
		if [ "$src" = "$dst" ]; then
			case $base in
				*.lf.txt) continue ;;
				*) out="$dst/${base%.txt}.lf.txt" ;;
			esac
		else
			out="$dst/$base"
		fi
		convert_one "$f" "$out" || { echo "convert-crlf: failed on $f" >&2; exit 1; }
		n=$((n + 1))
	done
	echo "convert-crlf: $n preset(s) converted into $dst"
fi