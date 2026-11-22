# Port list arithmetic for NFQWS2_PORTS_TCP / NFQWS2_PORTS_UDP
#
# zapret2 reads these as plain comma lists of N or N-M. The import must widen them to
# what the preset needs WITHOUT throwing away ports the user already had (they may
# serve other profiles, other presets, or the user's own rules).
#
# subcommands
#   merge  <old> <new>     union of both lists, normalised      -> stdout
#   contains <list> <spec> exit 0 if every port of <spec> is in <list>
#   normalize <list>       sort + merge, drop duplicates        -> stdout
#
# "0" means "no ports". An empty result means the caller should leave the line alone.
BEGIN { FS = "\t" }

function warn(m) { printf "portlist: %s\n", m > "/dev/stderr" }

# parse "a,b-c,d" into the global interval arrays for one side
function load(spec, side,   n, i, parts, a, lo, hi, tmp) {
	n = split(spec, parts, ",")
	for (i = 1; i <= n; i++) {
		if (parts[i] ~ /^[0-9]+-[0-9]+$/) {
			split(parts[i], a, "-")
			lo = a[1] + 0; hi = a[2] + 0
		} else if (parts[i] ~ /^[0-9]+$/) {
			lo = hi = parts[i] + 0
		} else {
			continue
		}
		if (lo > hi) { tmp = lo; lo = hi; hi = tmp }
		if (lo < 1) lo = 1
		if (hi > 65535) hi = 65535
		if (lo > hi) continue
		IV_LO[side, ++IV_N[side]] = lo
		IV_HI[side, IV_N[side]] = hi
	}
}

# insertion sort (lists are small) then merge, returns the canonical string
function render(side,   i, j, n, t1, t2, out, cl, ch) {
	n = IV_N[side]
	for (i = 2; i <= n; i++) {
		t1 = IV_LO[side, i]; t2 = IV_HI[side, i]; j = i - 1
		while (j >= 1 && IV_LO[side, j] > t1) {
			IV_LO[side, j + 1] = IV_LO[side, j]
			IV_HI[side, j + 1] = IV_HI[side, j]
			j--
		}
		IV_LO[side, j + 1] = t1
		IV_HI[side, j + 1] = t2
	}
	if (n == 0) return ""
	out = ""
	cl = IV_LO[side, 1]; ch = IV_HI[side, 1]
	for (i = 2; i <= n; i++) {
		if (IV_LO[side, i] <= ch + 1) {
			if (IV_HI[side, i] > ch) ch = IV_HI[side, i]
		} else {
			out = (out == "" ? "" : out ",") (cl == ch ? cl "" : cl "-" ch)
			cl = IV_LO[side, i]; ch = IV_HI[side, i]
		}
	}
	out = (out == "" ? "" : out ",") (cl == ch ? cl "" : cl "-" ch)
	return out
}

{
	if ($1 == "merge") {
		load($2, 1)
		load($3, 2)
		# fold side 2 into side 1
		for (i = 1; i <= IV_N[2]; i++) {
			IV_LO[1, ++IV_N[1]] = IV_LO[2, i]
			IV_HI[1, IV_N[1]] = IV_HI[2, i]
		}
		print render(1)
	} else if ($1 == "normalize") {
		load($2, 1)
		print render(1)
	} else if ($1 == "contains") {
		# every interval of $3 must be covered by the UNION of $2's intervals
		load($2, 1)
		load($3, 2)
		covered = 1
		for (i = 1; i <= IV_N[2] && covered; i++) {
			l = IV_LO[2, i]; h = IV_HI[2, i]; cur = l
			while (cur <= h) {
				nextcur = cur - 1
				for (j = 1; j <= IV_N[1]; j++)
					if (IV_LO[1, j] <= cur && IV_HI[1, j] >= cur \
					    && IV_HI[1, j] > nextcur)
						nextcur = IV_HI[1, j]
				if (nextcur < cur) { covered = 0; break }
				cur = nextcur + 1
			}
		}
		exit covered ? 0 : 1
	} else {
		warn("unknown subcommand " $1)
		exit 2
	}
}