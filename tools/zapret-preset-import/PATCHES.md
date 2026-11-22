# Local patches

This directory is a vendored copy of
`Death-Router/ppe-tracker` → `zapret-preset-import`.
The following local fixes are applied on top of the upstream snapshot
(2026-11-22). They are intentionally small and covered by
`scripts/test-preset-converter.sh`.

## winws2-scan.awk

- A non-option token before an option is now a hard parse error (`E` record).
  Previously it was silently skipped, so `hello --filter-tcp=80` produced a
  valid-looking strategy without the `hello` part.
- `--name`/`--description` free-text handling is unchanged: names may contain
  spaces.

## winws2-to-nfqws2.awk

- `E` records are fatal: the converter exits `1` instead of emitting a partial
  option block.
- `--description` is ignored (the scanner already recognised it, but the
  converter used to reject it as unknown).
- Option values containing spaces or tabs are rejected instead of silently
  truncating paths. `--name` is the only exception: nfqws2 tolerates extra
  words there.
- `--hostlist-auto` is re-rooted like `hostlist`/`ipset`; it is treated as
  optional in the app because nfqws2 may create/update it. A relative
  `--hostlist-auto-debug` path is reported, but left as-is because it is an
  output log, not an asset.
- `--lua-init=<inline code>` is reported as **DROPPED** (it is dropped in both
  `snapshot` and `active`; the old message incorrectly said it was kept in the
  snapshot).
- Option lists no longer use magic loop limits (`60`, `6`, `4`); they iterate
  the actual arrays.
- Dead `p_hl`/`p_ip` state was removed.

## winws2-to-nfqws2.sh

- One temporary directory plus a trap instead of two separate `mktemp` files;
  a failure while creating the second file can no longer leak the first.
- CRLF input is still rejected here; the web app and the top-level wrapper
  normalise line endings before calling the converter.

## portlist.awk

- `contains` now checks coverage by the union of the source intervals, so
  adjacent ranges such as `1-50,50-100` correctly cover `1-100`.

## app/presets.py

- Asset extraction recognises quoted paths with spaces.
- Only real file-taking list options are treated as assets:
  `hostlist`, `hostlist-exclude`, `hostlist-auto`, `ipset`, `ipset-exclude`.
  Numeric `hostlist-auto-*` parameters and `hostlist-auto-debug` logs are no
  longer misclassified.
- Missing `hostlist-auto` files do not block import/preview: nfqws2 may create
  them, so they are marked optional.

Quoted paths with spaces are imported correctly, but the converter rejects
them at conversion time. `NFQWS2_OPT` is word-split by the init script, so a
space cannot be represented safely without a larger config-format change.
Rename such assets to remove spaces.
