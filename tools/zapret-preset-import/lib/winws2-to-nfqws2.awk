# winws2 scan table  ->  zapret2 nfqws2 options
#
# Input : output of winws2-scan.awk for ONE preset
# Output: a snapshot (every option in preset order, including every --lua-init) or an
#         active block (the same minus the one zapret-lib.lua line the init script
#         supplies itself), each closed by a commented declaration block listing what
#         the Linux side must let through to nfqws2.
#
# Invariants kept by this converter:
#   * nothing is reordered inside a strategy: --payload / --in-range / --out-range are
#     positional in winws2 (each applies to every --lua-desync after it until the next
#     filter of the same kind), so their position is preserved;
#   * --lua-init / --blob are a prelude in winws2, so emitting them first in a frame
#     does not change what the strategy does;
#   * --name is kept and --new is emitted between profiles only: nfqws2 numbers profiles
#     in creation order and several lua strategies refer to that number, so the exact
#     layout of the reference config is reproduced. A name with spaces is harmless (the
#     init script word-splits the option list, getopt ignores the stray words); the very
#     first profile gets no --new, which keeps the numbering right.
#
# Containment (the part Windows takes for granted and Linux does not):
#   * Linux has no windivert payload filter. What reaches nfqws2 is decided in the
#     kernel by port (NFQWS2_PORTS_TCP / NFQWS2_PORTS_UDP), so every UDP port that some
#     strategy wants is collected and reported, otherwise the strategy is dead code;
#   * every ipset/hostlist file is listed, so the user can check it exists and is
#     non-empty: a missing file makes nfqws2 refuse to start, an empty one makes the
#     strategy match nothing;
#   * a value that would mean "match nothing" is never turned into "match everything".

BEGIN {
	FS = "\t"
	split("hostlist hostlist-exclude hostlist-domains hostlist-exclude-domains hostlist-auto", HL, " ")
	for (i in HL) hlmap[HL[i]] = i
	split("ipset ipset-exclude ipset-ip ipset-exclude-ip", IP, " ")
	for (i in IP) ipmap[IP[i]] = i
	split("lua-init blob hostlist hostlist-exclude ipset ipset-exclude hostlist-auto", POPT, " ")
	for (i in POPT) pathopt[POPT[i]] = 1
	# NOT in pathopt on purpose: hostlist-domains / hostlist-exclude-domains and
	# *-ip carry the data itself (a comma separated domain or subnet list), not a file
	# name. Prefixing them with the install root used to turn
	#   --hostlist-domains=7tv.app,7tv.io
	# into --hostlist-domains=/share/zapret2/7tv.app,... which nfqws2 reads as a FILE,
	# fails to open it and aborts the whole start-up ("failed to register ...").
	# every nfqws2 option this converter may emit (see docs/manual.md of zapret2).
	# A preset option outside this list is refused instead of being passed through.
	split("name filter-l3 filter-tcp filter-udp filter-icmp filter-ipp filter-l7" \
	      " ipset ipset-ip ipset-exclude ipset-exclude-ip" \
	      " hostlist hostlist-domains hostlist-exclude hostlist-exclude-domains" \
	      " hostlist-auto hostlist-auto-fail-threshold hostlist-auto-fail-time" \
	      " hostlist-auto-retrans-threshold hostlist-auto-retrans-reset" \
	      " hostlist-auto-retrans-maxseq hostlist-auto-incoming-maxseq" \
	      " hostlist-auto-udp-in hostlist-auto-udp-out hostlist-auto-debug" \
	      " payload out-range in-range lua-desync" \
	      " lua-init lua-gc blob ctrack-disable ctrack-timeouts ipcache-lifetime" \
	      " ipcache-hostname server filter-mark payload-disable reasm-disable writable", KN, " ")
	for (i in KN) if (KN[i] != "") KNOWN[KN[i]] = 1
	# blobs nfqws2 creates on its own (ApplyDefaultBlobs + the fake_default_udp used
	# inside the shipped presets), plus the names the preset's own lua modules build
	# (custom_funcs.lua: fake_zero64, fake_unknown_256)
	split("fake_default_tls fake_default_http fake_default_quic fake_default_udp" \
	      " fake_zero64 fake_unknown_256", BB, " ")
	for (i in BB) builtin_blob[BB[i]] = 1
	cur = ""
	nframe = 0
	nstrat = 0
	# separator that keeps "udp"/"tcp" apart from the token inside pord[]
	TOKS = "/"
}

# ------------------------------------------------------------------ helpers
function trimslash(s) { sub(/^\/+/, "", s); return s }

# Directory each kind of file is taken from. They are separate variables so a layout
# where lua, blobs and lists live in different places can be expressed, e.g.
#   --lua-init=@/opt/zapret2/lua/x.lua  --blob=n:@/share/zapret2/bin/x.bin
# Each defaults to <root>/<subdir> (set by the caller when it is not given), so the
# common case still needs only one path. <subdir> is also kept in dir_root: an absolute
# path in the preset is recognised as "this kind of file" by it (see place()).
function dir_for(o,   d) {
	dir_root = root "/" (o == "lua-init" ? "lua" : (o == "blob" ? "bin" : "lists"))
	if (o == "lua-init") d = dir_lua
	else if (o == "blob") d = dir_bin
	else d = dir_lists
	return (d == "" ? dir_root : d)
}

# --lua-init=@lua/x.lua , --blob=n:@bin/x.bin , --hostlist=lists/x.txt -> <dir>/<file>
# Inline lua (no leading @), inline hex blobs, free text and foreign absolute paths
# are left as they are. A path that is ALREADY absolute (the preset weaved in the
# target layout itself, e.g. prepared by the Excel workbook with /share/zapret2/...)
# is kept verbatim: re-rooting it would move files the author already placed.
function rewrite(o, v,   i, p, d) {
	if (v == "" || !(o in pathopt)) return v
	if (o == "lua-init" && substr(v, 1, 1) != "@") return v
	d = dir_for(o)

	# --blob=NAME:VALUE -- only the "@file" form carries a path. VALUE can also be an
	# inline hex blob (--blob=fake_default_udp:0x0000...), and prefixing the NAME with
	# the install root produces "bad identifier '/share/zapret2/fake_default_udp'".
	if (o == "blob") {
		i = index(v, ":")
		if (i == 0) return v
		if (substr(v, i + 1, 1) != "@") return v          # inline data: leave untouched
		p = substr(v, i + 2)
		# keep "NAME:" and supply the "@" ourselves through place()
		return substr(v, 1, i) place("@", p, d)
	}

	i = index(v, ":@")
	if (i > 0) {
		p = substr(v, i + 2)
		return substr(v, 1, i) place("@", p, d)
	}
	if (substr(v, 1, 1) == "@") {
		p = substr(v, 2)
		return place("@", p, d)
	}
	if (v ~ /^0x/) return v
	if (v ~ /^[A-Za-z]:[\/\\]/) return v
	p = v
	return place("", p, d)
}

# final path for a file reference: absolute ones are trusted, relative ones are
# resolved against <dir>. The preset spells them relative to the install root
# ("lua/x.lua", "bin/y.bin", "lists/z.txt"), so that leading component is dropped
# before the directory is prepended -- otherwise <dir> would end up doubled.
# $1 is an optional prefix ("@" for the @file forms).
# Absolute paths are normally kept verbatim, so a preset that already names the files
# exactly as they are on this machine is never second-guessed. They are rewritten only
# when they start with one of the directories this kind of file could be taken from --
# the given one (-l/-b/-i) or <root>/<subdir>. That is what makes one variable enough to
# move a whole preset to another install root, and it also repairs paths prefixed by an
# earlier conversion (dir "x/lists" with a preset path "x/lists/y.txt").
function place(pre, p, d,   base, abs, alt) {
	# remember whether it was absolute BEFORE the leading slashes are stripped
	abs = (substr(p, 1, 1) == "/")
	p = trimslash(p)
	base = d
	sub(/.*\//, "", base)
	if (abs) {
		if (d != "" && index(p, trimslash(d) "/") == 1) {
			p = substr(p, length(trimslash(d)) + 2)
		} else {
			# only the root-derived directory counts here; a longer but unrelated path
			# that merely shares the prefix (e.g. .../lua-extra) is not touched
			alt = trimslash(dir_root)
			if (index(p, alt "/") == 1) p = substr(p, length(alt) + 2)
			else return pre "/" p
		}
	}
	if (index(p, base "/") == 1) p = substr(p, length(base) + 2)
	return pre d "/" p
}
function optline(o, v) { return (v == "" ? "--" o : "--" o "=" v) }

# ------------------------------------------------------------------ frames
# The options of one frame are buffered; windivert-derived directives may be prepended
# to that frame once the profile it belongs to is known.
function push(line) {
	# nfqws2 receives NFQWS2_OPT through unquoted shell expansion, so a space or tab
	# inside any value except --name would split it into a separate argument.
	if (line ~ /[ \t]/ && line !~ /^--name=/) {
		badspace_n++
		badspace = badspace "\n#   " line
	}
	nframe++; frame[nframe] = line; frame_seen = 1
}

function flush_frame(   i) {
	if (nframe == 0) return
	selfcheck_frame()
	for (i = 1; i <= wfpre; i++) printf "%s\n", wfpreline[i]
	if (wfpre_payload != "") printf "%s\n", "--payload=" wfpre_payload
	for (i = 1; i <= nframe; i++) printf "%s\n", frame[i]
	nframe = 0; wfpre = 0; wfpre_payload = ""
}

# directives translated from --wf-raw-part, still waiting for their profile
#   wfonce[]  originals for exactly one profile (payload sniffers)
#   wfexpr[]  transport expression each of them was selecting ("udp", "tcp", ...)
function consider_wf(   i, d, k, val, expr) {
	if (wfonce_n == 0) return
	expr = ""
	if (pf_tcp != "") expr = "tcp"
	if (pf_udp != "") expr = (expr == "" ? "udp" : expr "+udp")

	for (i = 1; i <= wfonce_n; i++) {
		d = wfonce[i]
		k = dirkind(d); val = dirval(d)
		# ranges are harmless on every profile: they only cut packets earlier
		if (k == "O" || k == "I") {
			wfpre++
			wfpreline[wfpre] = (k == "O" ? "--out-range=" : "--in-range=") val
		} else if (k == "P") {
			# payload filters belong to the transport they were sniffing, and must not
			# overwrite a --payload the profile sets itself (the last one wins in nfqws2)
			if (wfexpr[i] == "E:" expr && pf_payload == "")
				wfpre_payload = val
		}
	}
	wfonce_n = 0
}

# ------------------------------------------------------------------ strategies
# Layout of the reference conversion (the Excel workbook that produces a config known
# to work):
#
#   --name=<first strategy>     first profile starts WITHOUT --new
#   <its options>
#   --new
#   --name=<second strategy>
#   ...
#
# Keeping --name matters: nfqws2 numbers profiles in the order they are created, and
# several lua strategies refer to that number (circular/strategy=, white_sni state).
# An extra --new before the first profile would shift every number by one and make
# those strategies pick the wrong instance. --name itself is harmless: the init script
# word-splits the option list, the extra words are simply ignored by getopt.
function begin_container(id) {
	if (cur == "") {
		# very first container: nothing to close
		wfonce_n = 0
	} else if (cur != "H") {
		# a profile follows a profile: --new opens the next one
		flush_frame()
		printf "%s\n", "--new"
	} else {
		# the global block (H) precedes the first profile: no --new there, exactly as
		# in the reference config
		flush_frame()
		nprof_open = 1
	}
	cur = id
	pf_tcp = ""
	pf_udp = ""
	pf_payload = ""
	if (id != "H") nstrat++
}

# --lua-init / --blob stay in every mode; "active" makes the one exception that the
# reference conversion also makes (it went into a config started by that init script):
# the FIRST --lua-init (zapret-lib.lua) is dropped, because the init script already
# passes its own zapret-lib before anything else:
#   NFQWS2_OPT_BASE="$USEROPT --fwmark=... --lua-init=@$ZAPRET_BASE/lua/zapret-lib.lua ..."
# Dropping it avoids loading two different lib versions into one state, which is what
# silently breaks custom_funcs.lua and the other preset modules.
# Everything else stays (antidpi, auto, custom_*, blobs): the reference keeps them and
# that config is known to work -- re-loading antidpi/auto only redefines those tables
# with the same code, which the original zapret2 config does as well.
# The snapshot keeps every lua-init: it is the full picture of the preset.
# $3 = 1 to drop zapret-lib, 0 to keep everything (snapshot)
function prelude(o, v, drop,   base) {
	if (drop && o == "lua-init" && substr(v, 1, 1) == "@") {
		base = v
		sub(/.*[\/\\]/, "", base)
		if (base == "zapret-lib.lua" && !lib_dropped) {
			lib_dropped = 1
			n_drop_lua++
			return 0
		}
	}
	push(optline(o, rewrite(o, v)))
	return 1
}

# a port filter is "numbers/port-ranges only"; anything else (a keyword such as "*",
# a negation with "~", a label) is not a port list and must not be copied verbatim
function isportlist(v) { return (v ~ /^[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*$/) }

function body(o, v) {
	# --writable=<dir> : winws2 needs it because Windows may only write into a granted
	# directory; it tells Lua where to keep per-strategy state ("state=" arguments, read
	# back through the WRITABLE environment variable).
	# On Linux the value is a Windows-relative path (user/winws2). nfqws2 resolves a
	# relative value against the process cwd and calls make_writable_dir(), whose failure
	# is FATAL (the daemon exits), so guessing a path would break the whole setup. It is
	# therefore dropped unless the user names a directory that really works. Strategies
	# still run without it; they only lose their saved memory across restarts.
	if (o == "writable") {
		if (writable_dir != "")
			push(optline(o, writable_dir))
		else {
			writable_n++
			writable_orig = v
		}
		return
	}

	# remember what the strategies ask for; the kernel filter has to cover it
	if (o == "filter-udp" && isportlist(v)) addports(v, 1)
	if (o == "filter-tcp" && isportlist(v)) addports(v, 0)
	# --filter-udp=* / --filter-tcp=* : no port restriction inside nfqws2, but the
	# kernel still has to send the traffic, so warn instead of inventing ranges
	if ((o == "filter-udp" || o == "filter-tcp") && v == "*")
		anystar = anystar " " o

	# profile filters decide which strategy layer a windivert directive belongs to
	if (o == "filter-tcp") pf_tcp = v
	if (o == "filter-udp") pf_udp = v
	if (o == "payload") pf_payload = v

	if (ishl(o)) {
		# store the path as it appears in the block (already resolved against dir_lists);
		# the report prints it verbatim, so no root is prepended twice
		if (v != "") seen_hl[rewrite(o, v)] = 1
		if (o == "hostlist-auto") auto_list_seen = 1
	} else if (isip(o)) {
		if (v != "") seen_ip[rewrite(o, v)] = 1
	}

	# a profile's first option decides whether the pending windivert directives fit it
	if (frame_seen == 0) {
		frame_seen = 1
		consider_wf()
	}
	push(optline(o, rewrite(o, v)))
}
function ishl(o) { return (o in hlmap) }
function isip(o) { return (o in ipmap) }

# nfqws2 rejects a blob whose name is not a plain identifier: "bad identifier '...'".
# Catch that here, before the block can reach a config.
function check_blob_name(v,   nm) {
	nm = substr(v, 1, index(v, ":") - 1)
	if (nm == "" || nm !~ /^[A-Za-z_][A-Za-z0-9_.]*$/) {
		badblob = badblob "\n#   --blob=" v
		badblob_n++
	}
}

# joins a comma list into the accumulator of distinct tokens (file-level state,
# because awk cannot pass arrays by reference).
# The registry keeps "<kind>/<token>": kind is "u" or "udp" by transport, token is the
# port or port range. A parallel map read back in the same run is unreliable in gawk.
function addports(spec, udp,   n, i, parts, tok) {
	n = split(spec, parts, ",")
	for (i = 1; i <= n; i++) {
		tok = parts[i]
		gsub(/[ \t]/, "", tok)
		if (tok == "") continue
		if (udp) {
			if (!(("u:" tok) in udp_set)) { udp_set["u:" tok] = 1; NPORT++; pord[NPORT] = "u/" tok }
		} else {
			if (!(("t:" tok) in tcp_set)) { tcp_set["t:" tok] = 1; NPORT++; pord[NPORT] = "t/" tok }
		}
	}
}

# ------------------------------------------------------------------ input
{
	kind = substr($0, 1, 1)

	if (kind == "M") {
		if ($2 == "title") title = $3
		else if ($2 == "template") tpl_used = $3 + 0
		else if ($2 == "skip") skip_used = $3 + 0
		else if ($2 == "lua_init_code") inline_lua = $3 + 0
		else if ($2 == "containers") cont_total = $3 + 0
		next
	}
	if (kind == "E") { parse_err++; printf "winws2-to-nfqws2: %s\n", $0 > "/dev/stderr"; next }

	if (kind != "H" && kind != "P") next

	id = $1
	o = $2
	v = $3
	if (id != cur) begin_container(id)

	# --name is emitted: it documents the profile in debug logs and does not disturb
	# the option list (see begin_container). A name containing blanks is fine here
	# because nfqws2 ignores the extra words it produces.
	if (o == "name") { names[cur] = v; push(optline(o, v)); next }
	if (o == "note" || o == "description" || o == "template" || o == "skip" || o == "chdir") next
	if (o == "hostlist-auto-debug" && v !~ /^\//) {
		autodebug_n++
		autodebug_list = autodebug_list "\n#   --hostlist-auto-debug=" v
	}
	if (o == "wf-raw-part") {
		d = wfraw(v)
		if (d == "") {
			wf_dropped = wf_dropped "\n#   " (v ~ /^@/ ? v : "inline filter")
			wf_n++
			next
		}
		# split the directive list; ports and notes are global, filters are per profile
		nn = split(d, dd, "|")
		expr = ""
		for (i = 1; i <= nn; i++) {
			if (dd[i] == "") continue
			k = dirkind(dd[i]); val = dirval(dd[i])
			if (k == "UDR") addports(val, 1)
			else if (k == "TDR") addports(val, 0)
			else if (k == "MSG") wf_msgs = wf_msgs "\n#   " val
			else if (k == "E") expr = dd[i]
			else { wfonce_n++; wfonce[wfonce_n] = dd[i]; wfexpr[wfonce_n] = expr }
		}
		next
	}
	if (o == "wf-raw-filter" || o == "wf-raw") { wf_global_dropped++; next }

	# Every other --wf-* option belongs to winws2 (windivert capture) and does not
	# exist in nfqws2 on Linux. Passing one through makes nfqws2 die at start-up with
	# "unrecognized option", so they are dropped and counted, never emitted.
	# The capture they described is replaced by NFQWS2_PORTS_TCP / NFQWS2_PORTS_UDP.
	if (o ~ /^wf-/) {
		wf_ports_dropped++
		wf_ports_list = wf_ports_list "\n#   --" o (v == "" ? "" : "=" v)
		# the ports themselves are still what the kernel has to queue
		if ((o == "wf-tcp-out" || o == "wf-tcp-in") && isportlist(v)) addports(v, 0)
		if ((o == "wf-udp-out" || o == "wf-udp-in") && isportlist(v)) addports(v, 1)
		next
	}

	if (o == "lua-init" || o == "blob") {
		if (o == "blob") { note_blob(v); check_blob_name(v) }
		# "active" also mirrors NFQWS2_OPT_BASE of the zaptret2 init script, which loads
		# zapret-lib/antidpi/auto by itself; snapshot keeps everything the preset has.
		prelude(o, v, mode == "active")
		next
	}
	# anything not on the allow-list is refused loudly rather than handed to nfqws2,
	# which would die at start-up with "unrecognized option"
	if (!(o in KNOWN)) {
		unknown = unknown "\n#   --" o (v == "" ? "" : "=" v)
		unknown_n++
	}
	body(o, v)
}

# ------------------------------------------------------------------ blob self-check
# A strategy names blobs it expects to exist. nfqws2 aborts at start-up when a blob
# is unknown, so the output is checked before it can reach a config: every blob used
# by --lua-desync must be defined by a --blob= line (hex blobs included), or be one
# nfqws2 builds in by itself (ApplyDefaultBlobs in nfqws.c), or belong to a name the
# preset's own lua modules define (custom_funcs.lua sets fake_zero64 and friends).
#
# Called once on the frame buffer; reports names it cannot account for.
function selfcheck_frame(   i, n, parts, used, j, nm, defined, ok) {
	# collect blobs defined in the whole file so far (--blob also appears as a prelude)
	split("", used)
	n = 0
	for (i = 1; i <= nframe; i++) {
		if (frame[i] !~ /^--lua-desync=/) continue
		# blob=NAME inside a lua-desync call
		s = frame[i]
		while (match(s, /blob=[A-Za-z0-9_.]+/)) {
			nm = substr(s, RSTART + 5, RLENGTH - 5)
			if (nm !~ /^0x/) { n++; used[n] = nm }
			s = substr(s, RSTART + RLENGTH)
		}
		# the same option can also be spelled blob=NAME inside a range/send call
	}
	for (j = 1; j <= n; j++) {
		if (used[j] in builtin_blob || (used[j] in blob_defined)) continue
		if (!(used[j] in unknown_blob)) {
			unknown_blob[used[j]] = 1
			unknown_blob_list = unknown_blob_list " " used[j]
			unknown_blob_n++
		}
	}
}

# records the blobs the preset defines, called as --blob lines are met
function note_blob(v,   nm) {
	if (v ~ /:/) {
		nm = substr(v, 1, index(v, ":") - 1)
		if (nm != "") blob_defined[nm] = 1
	}
}
# Ports are kept as [lo,hi] intervals per kind ("t" tcp, "u" udp, "o" udp-only), then
# merged and printed as a canonical list: overlapping or touching ranges collapse into
# one, so 80 + 443-65535 stays "80,443-65535" instead of growing with duplicates.
# the element of a "kind/token" registry entry
function token_of(entry) { return substr(entry, index(entry, "/") + 1) }

function addport_token(kind, spec,   n, i, parts, a) {
	n = split(spec, parts, ",")
	for (i = 1; i <= n; i++) {
		if (parts[i] ~ /^[0-9]+-[0-9]+$/) {
			split(parts[i], a, "-")
			add_interval(kind, a[1] + 0, a[2] + 0)
		} else if (parts[i] ~ /^[0-9]+$/) {
			add_interval(kind, parts[i] + 0, parts[i] + 0)
		}
	}
}

function add_interval(kind, lo, hi) {
	if (lo > hi) return
	PR_N++
	PR_LO[PR_N] = lo
	PR_HI[PR_N] = hi
	PR_K[PR_N] = kind
}
# sorts and merges the intervals of one kind, returns the canonical spec
function ports_to_spec(kind,   i, j, n, cl, ch, out, t, t2) {
	n = 0
	for (i = 1; i <= PR_N; i++) {
		if (PR_K[i] != kind) continue
		n++
		lo[n] = PR_LO[i] >= 1 ? (PR_LO[i] <= 65535 ? PR_LO[i] : 65535) : 1
		hi[n] = PR_HI[i] >= 1 ? (PR_HI[i] <= 65535 ? PR_HI[i] : 65535) : 1
	}
	if (n == 0) return ""
	# insertion sort by lower bound: these lists stay short (a few dozen entries)
	for (i = 2; i <= n; i++) {
		t = lo[i]; t2 = hi[i]; j = i - 1
		while (j >= 1 && lo[j] > t) { lo[j + 1] = lo[j]; hi[j + 1] = hi[j]; j-- }
		lo[j + 1] = t; hi[j + 1] = t2
	}
	out = ""
	cl = lo[1]; ch = hi[1]
	for (i = 2; i <= n; i++) {
		if (lo[i] <= ch + 1) {
			# overlapping or adjacent: keep one interval
			if (hi[i] > ch) ch = hi[i]
		} else {
			out = (out == "" ? "" : out ",") (cl == ch ? cl "" : cl "-" ch)
			cl = lo[i]; ch = hi[i]
		}
	}
	out = (out == "" ? "" : out ",") (cl == ch ? cl "" : cl "-" ch)
	return out
}

END {
	flush_frame()

	# ---- report what the Linux side has to provide -------------------------
	# The registry holds one interval sample per declared port; the strategies' own
	# filter-udp/filter-tcp values were added to it while parsing, so the report
	# already reflects everything the preset asks nfqws2 to handle.
	ntcp = 0; nudp = 0; udp_only = ""
	rep = repfile
	for (i = 1; i <= NPORT; i++) {
		if (i in pord)
			if (substr(pord[i], 1, 1) == "t") addport_token("t", token_of(pord[i]))
	}
	for (i = 1; i <= NPORT; i++) {
		if (i in pord)
			if (substr(pord[i], 1, 1) == "u") addport_token("u", token_of(pord[i]))
	}
	# a UDP port that no TCP rule queues is worth declaring on its own
	for (i = 1; i <= NPORT; i++) {
		if (i in pord)
			if (substr(pord[i], 1, 1) == "u" && !(("t:" token_of(pord[i])) in tcp_set))
				addport_token("o", token_of(pord[i]))
	}
	tcpspec = ports_to_spec("t")
	udpspec = ports_to_spec("u")
	udp_only = ports_to_spec("o")
	# "did the preset ask for UDP at all" is exactly "is its UDP set non-empty"
	nudp = (udpspec == "" ? 0 : 1)

	# Everything below goes to the report file (never to stdout: stdout is the option
# list and must be pasteable between the quotes of NFQWS2_OPT as it is).
	printf "%s\n", "# --------------------------------------------------------------------------" > rep
	printf "# %s\n", title > rep
	printf "# %d strategies converted from %d in the preset.\n", nstrat, cont_total > rep
	printf "%s\n", "#" > rep
	printf "%s\n", "# Kernel redirect: nfqws2 only sees the ports the firewall queues to it." > rep
	printf "%s\n", "# Windows captured the rest through windivert payload filters; Linux cannot." > rep
	if (tcpspec != "")
		printf "# NFQWS2_PORTS_TCP=%s\n", tcpspec > rep
	else
		printf "%s\n", "# NFQWS2_PORTS_TCP=80,443   (preset has no TCP strategy)" > rep
	if (udp_only != "")
		printf "# NFQWS2_PORTS_UDP=443,%s\n", udp_only > rep
	else if (nudp > 0)
		printf "%s\n", "# NFQWS2_PORTS_UDP=443" > rep
	else
		printf "%s\n", "# NFQWS2_PORTS_UDP=443      (preset has no UDP strategy)" > rep
	printf "%s\n", "#" > rep
	printf "%s\n", "# Lists to check (must exist and be non-empty, else the strategy is inert):" > rep
	for (f in seen_ip) printf "#   ipset    %s\n", f > rep
	for (f in seen_hl) printf "#   hostlist %s\n", f > rep
	if (auto_list_seen) {
		print "#" > rep
		print "# --hostlist-auto files are created/updated by nfqws2; the lists directory must be writable." > rep
	}
	if (anystar != "") {
		print "#" > rep
		print "# WARNING: a strategy uses a '*' port filter (all ports of that protocol). Windows" > rep
		print "# watched those through windivert; Linux would have to queue all of that traffic to" > rep
		print "# nfqws2, which is far too expensive. Widen NFQWS2_PORTS_* by hand if you accept it." > rep
	}
	if (wf_n > 0) {
		print "#" > rep
		printf "# windivert filters that could not be translated (%d):%s\n", wf_n, wf_dropped > rep
		print "# Those were payload/address selectors with no nfqws2 equivalent. The strategies" > rep
		print "# still work, but they now match by port instead of by payload type." > rep
	}
	if (wf_msgs != "") {
		print "#" > rep
		printf "# windivert filters translated approximately:%s\n", wf_msgs > rep
	}
	if (wf_global_dropped)
		printf "# %d global --wf-raw/--wf-raw-filter directive(s) dropped (windivert only).\n", wf_global_dropped > rep
	if (wf_ports_dropped > 0) {
		print "#" > rep
		printf "# %d winws2 capture option(s) dropped, they do not exist in nfqws2:\n", wf_ports_dropped > rep
		printf "%s\n", wf_ports_list > rep
		print "# What they captured is now the job of NFQWS2_PORTS_TCP / NFQWS2_PORTS_UDP above," > rep
		print "# read by the init script and applied as nftables rules." > rep
	}
	if (writable_n > 0) {
		print "#" > rep
		printf "# --writable=%s dropped: it is a Windows-only relative directory. Strategies\n", writable_orig > rep
		print "# keeping their memory in a file (state=...) will not persist it across restarts." > rep
		print "# To keep that memory, pass an EXISTING directory writable by the daemon user:" > rep
		print "#   winws2-to-nfqws2.sh -w /var/lib/zapret2/lua <preset> active" > rep
		print "# (nfqws2 exits if it cannot use that directory, so it must really work)" > rep
	}
	if (autodebug_n > 0) {
		print "#" > rep
		printf "# %d relative --hostlist-auto-debug path(s) left as-is; nfqws2\n", autodebug_n > rep
		print "# resolves them against its working directory. Use an absolute path:" > rep
		printf "%s\n", autodebug_list > rep
	}
	if (mode == "active") {
		print "#" > rep
		printf "# active mode: %d lua-init dropped (zapret-lib.lua: the init script passes\n", n_drop_lua > rep
		print "# its own copy of the lib first, and two libs in one state break custom modules)." > rep
		print "# Every other lua-init and every blob is kept on purpose: strategies call those" > rep
		print "# modules and blobs by name, and a missing one makes nfqws2 refuse to start" > rep
		print "# instead of merely skipping a trick." > rep
	}
	if (inline_lua) print "# NOTE: preset carries inline Lua (--lua-init without @); it is DROPPED, because NFQWS2_OPT cannot carry multi-line Lua safely." > rep
	if (tpl_used) print "# NOTE: preset uses --template/--import; templates are expanded by winws2 itself, not here." > rep
	if (skip_used) print "# NOTE: preset marks strategies with --skip; they are converted as they would run on Windows." > rep
	print "# --------------------------------------------------------------------------" > rep
	close(rep)

	if (parse_err > 0) {
		printf "winws2-to-nfqws2: refusing: %d parse error(s) in preset\n", parse_err > "/dev/stderr"
		print "winws2-to-nfqws2:   fix the malformed line(s) above; nothing was emitted for them" > "/dev/stderr"
		exit 1
	}
	if (badspace_n > 0) {
		printf "winws2-to-nfqws2: refusing: option value contains spaces/tabs:%s\n", badspace > "/dev/stderr"
		print "winws2-to-nfqws2:   nfqws2 word-splits NFQWS2_OPT; rename the file or remove spaces" > "/dev/stderr"
		exit 1
	}

	# an undefined blob makes nfqws2 abort with "blob not found" at start-up
	if (badblob_n > 0) {
		printf "winws2-to-nfqws2: refusing: invalid blob name(s)%s\n", badblob > "/dev/stderr"
		print "winws2-to-nfqws2:   (nfqws2 answers \"bad identifier\" for these)" > "/dev/stderr"
		exit 1
	}
	if (unknown_blob_n > 0) {
		printf "winws2-to-nfqws2: refusing: blob(s) used but never defined:%s\n", unknown_blob_list > "/dev/stderr"
		print "winws2-to-nfqws2:   (a strategy calls blob=NAME, but no --blob=NAME: line exists)" > "/dev/stderr"
		exit 1
	}
	# an option nfqws2 does not know would abort the daemon; make the caller fail
	if (unknown_n > 0) {
		printf "winws2-to-nfqws2: refusing: unknown nfqws2 option(s):%s\n", unknown > "/dev/stderr"
		exit 1
	}
	exit 0
}