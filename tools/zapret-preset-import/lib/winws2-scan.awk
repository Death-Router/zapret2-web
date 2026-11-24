# winws2 preset scanner: extracts option tokens and groups them into strategies
#
# Input : one preset file (UTF-8, LF expected; CRLF is tolerated here too)
# Output: TSV records
#   M<TAB>key<TAB>value        header metadata (# Key: value) and end-of-file counts
#   H<TAB>option<TAB>value      global option (appears before the first strategy)
#   P<n><TAB>option<TAB>value   option of strategy #n
#
# Strategies are delimited exactly like winws2 does it: "--new" opens the next
# strategy, and a "--name" that arrives while the current strategy already holds a
# name opens yet another one. Options that precede the first --new go to the global
# block (H rows) and winws2 applies them to every strategy.
#
# Tokenisation mirrors wordexp+getopt of winws2:
#   * a line is consumed option by option, every token running to the next blank;
#   * a quoted region is always one token and may contain blanks: when the first word
#     of a token opens a quote that is not closed inside that word, the token keeps
#     absorbing words up to the closing quote;
#   * wrapping quotes are removed and \" is unescaped;
#   * --name/--new/--description take the whole rest of the line as free text, because
#     names legitimately contain spaces ("--name=YouTube · превью роликов").
#
# --new, --name, --template, --skip are bookkeeping only, never emitted as options.
# --lua-init=@file is an option; --lua-init=<lua code> is counted only (it is a prelude
# that Windows runs, and that inline code would not survive the Linux config quoting).

function emit(kind, opt, val)
{
    printf "%s\t%s\t%s\n", kind, opt, val
}

# odd number of quotes -> the token is still inside a quoted region
function balance(s,   t, n)
{
    t = s
    n = gsub(/"/, "", t)
    return n % 2
}

# keeps pulling blank-separated words into tok until the quote closes;
# the remainder still to parse is returned in the global REST
function absorb(text, tok,   r)
{
    REST = text
    while (balance(tok) > 0 && REST != "")
    {
        r = match(REST, /[ \t\n]+/)
        if (!r)
        {
            tok = tok " " REST
            REST = ""
        }
        else
        {
            tok = tok " " substr(REST, 1, r - 1)
            REST = substr(REST, r + RLENGTH)
        }
    }
    return tok
}

BEGIN {
    cur = 0          # strategy the options below belong to (0 = global block)
    nn = 0           # number of --name seen
    np = 0           # number of --new seen
    tmpl = 0; skip = 0; lic = 0; named = 0; blockstarted = 0
    split("preset builtinversion iconcolor description", w, " ")
    for (i in w) wanted[w[i]] = 1
    split("filter-l3 filter-tcp filter-udp filter-icmp filter-ipp filter-l7 filter-mark" \
          " ipset ipset-ip ipset-exclude ipset-exclude-ip" \
          " hostlist hostlist-domains hostlist-exclude hostlist-exclude-domains hostlist-auto" \
          " payload out-range in-range lua-desync", p, " ")
    for (i in p) if (p[i] != "") profopt[p[i]] = 1
}

# A UTF-8 BOM before the first option is not preset text.
NR == 1 {
    if (substr($0, 1, 3) == sprintf("%c%c%c", 239, 187, 191))
        $0 = substr($0, 4)
}

# blank and comment lines never open a strategy: remember whether a comment was seen
/^[ \t]*$/ { next }
/^[ \t]*#/ {
    hk = $0
    sub(/^[ \t]*#[ \t]*/, "", hk)
    if (match(hk, /:[ \t]*/))
    {
        key = tolower(substr(hk, 1, RSTART - 1))
        sub(/[ \t]+$/, "", key)
        if (key in wanted) printf "M\t%s\t%s\n", key, substr(hk, RSTART + RLENGTH)
    }
    next
}

{
    s = $0
    sub(/\r$/, "", s)
    text = s

    # free text option: the rest of the line is its value
    fp = match(text, /--(name|new|description)(=|$)/)
    if (fp)
    {
        fopt = substr(text, RSTART + 2)
        if (substr(text, RSTART + RLENGTH - 1, 1) == "=")
        {
            sub(/=.*$/, "", fopt)
            fval = substr(text, RSTART + RLENGTH)
        }
        else
        {
            fval = ""
        }
        text = substr(text, 1, RSTART - 1)
    }

    while (text != "")
    {
        sub(/^[ \t]+/, "", text)
        if (text == "")
            break
        if (substr(text, 1, 2) != "--")
        {
            printf "E\tline %d: stray text before an option | %s\n", NR, s
            break
        }
        text = substr(text, 3)

        r = match(text, /[ \t\n]+/)
        if (!r)
        {
            tok = text
            text = ""
        }
        else
        {
            tok = substr(text, 1, r - 1)
            text = substr(text, r + RLENGTH)
        }
        tok = absorb(text, tok)
        text = REST

        q = index(tok, "\"")
        if (q > 0)
            tok = substr(tok, 1, q - 1) substr(tok, q + 1, length(tok) - q - 1)
        gsub(/\\"/, "\"", tok)
        dispatch(tok, s)
    }

    if (fp)
    {
        # --name="a b" : winws2 keeps the value verbatim, so do we
        if (fopt == "name" && fval ~ /^"/)
        {
            q = index(substr(fval, 2), "\"")
            fval = (q > 0 ? substr(fval, 2, q - 1) : substr(fval, 2))
        }
        dispatch(fopt "=" fval, s)
    }
}

function dispatch(tok, src,   opt, val, i)
{
    i = index(tok, "=")
    if (i)
    {
        opt = substr(tok, 1, i - 1)
        val = substr(tok, i + 1)
    }
    else
    {
        opt = tok
        val = ""
    }

    if (opt == "new")
    {
        np++; cur++; named = 0
        if (val != "") { emit("P" cur, "name", val); named = 1 }
        return
    }
    if (opt == "name")
    {
        # "--name" opens a strategy only if the current one already has a name
        if (cur == 0) { cur = 1; np++ }
        else if (named) { cur++; np++ }
        named = 1
        emit("P" cur, "name", val)
        return
    }
    if (opt == "template") { tmpl++;  emit((cur > 0 ? "P" cur : "H"), opt, (val != "" ? val : "1")); return }
    if (opt == "skip")     { skip++;  emit((cur > 0 ? "P" cur : "H"), opt, "1"); return }
    if (opt == "lua-init")
    {
        if (substr(val, 1, 1) == "@") emit((cur > 0 ? "P" cur : "H"), opt, val)
        else lic++
        return
    }

    if (cur == 0 && (opt in profopt))
    {
        cur = 1; np++
    }
    emit((cur > 0 ? "P" cur : "H"), opt, val)
}

END {
    printf "M\ttitle\t%s\n", fname
    printf "M\tcontainers\t%d\n", cur
    printf "M\tprofile_new\t%d\n", np
    printf "M\ttemplate\t%d\n", tmpl
    printf "M\tskip\t%d\n", skip
    printf "M\tlua_init_code\t%d\n", lic
}