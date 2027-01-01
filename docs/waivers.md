# Waivers (`.cad-deliver-waivers.toml`)

Waivers let a team explicitly accept a **specific, judged `ERROR`-level failure** with an auditable trail: why it is accepted, who owns it, and when it expires.

> **Core three-state rule:** Waivers apply **only** to judged `ERROR` findings (`ok is False`, `severity == "error"`, and for rules `applicable is True`). They can **never** suppress a `BLOCKED` check or a critical rule abstention (`UNKNOWN`) into `PASS`. What could not be judged cannot be waived into a pass.

---

## Waivers vs. Baseline

| Mechanism | Purpose | Metadata |
| :--- | :--- | :--- |
| **Waiver** (this document) | Accept a specific risk for a finite period | `reason` (required), `owner`, `expires` (required), stale detection |
| **Baseline** ([docs/baseline.md](baseline.md)) | Freeze legacy debt so only new defects block | Fingerprint only; no risk-acceptance reason |

---

## File Format & Auto-Discovery

Put waivers in `.cad-deliver-waivers.toml` next to the target drawings (auto-discovered when `--waivers` is omitted on CLI unless `--isolated` is passed; **disabled by default on MCP**, where callers must pass `waivers="<path>"` or opt in with `auto_waivers=True`), or pass an explicit TOML file via `--waivers <path>` / `deliver_stage(..., waivers="<path>")`.

The file may use top-level `[[waiver]]` tables, or `[[tool.cad-deliver.waiver]]` / `[[tool.cad-deliver.waivers]]` inside a `pyproject.toml`-style file:

```toml
[[waiver]]
code = "E_TITLE_BLOCK_BLANK"        # optional if `rule` is set; validated against known codes/check IDs
rule = "gb.title_block"             # optional if `code` is set; validated against rule registry
file = "parts/*.dxf"                # required glob (case-insensitive, POSIX separators)
match = { handle = "D4" }           # optional: restrict to entity handle / location token
reason = "Customer template omits 图名, confirmed 2026-12-20"   # required, non-blank
owner = "design@example.com"        # optional
expires = "2027-06-30"              # required ISO date (YYYY-MM-DD)
```

Auto-discovered `.cad-deliver-waivers.toml` files are ignored when collecting CAD artefacts on both CLI and MCP (they never count as `files` or `unsupported`).

---

## Field Reference

| Field | Required | Validation |
| :--- | :---: | :--- |
| `code` | one of `code`/`rule` | Must exist in `rules.codes.ALL_CODES` or `waivers.KNOWN_CHECK_IDS` |
| `rule` | one of `code`/`rule` | Must exist in `rules.all_rules()` |
| `file` | yes | Non-empty glob matched against basename, relative path, and full POSIX path (`fnmatch` `*` crosses `/`, and bare basenames match across subdirectories; use subdir-qualified globs such as `a/part.dxf` to target one folder) |
| `match.handle` / `handle` | no | Non-empty string matched against `handle` / `location` evidence tokens |
| `reason` | yes | Non-empty, non-whitespace explanation |
| `owner` | no | String (defaults to `""`) |
| `expires` | yes | ISO calendar date `YYYY-MM-DD` (or TOML native date, not datetime) |

---

## Five Outcome States

| State | Trigger | Verdict / CLI Exit | MCP Behaviour |
| :--- | :--- | :--- | :--- |
| **Matched (active)** | Finding is an `ERROR`, matches waiver, `expires >= today` | Moved from errors to `waived[]`; `counts.waived += 1`; evidence & fix retained. Can yield `PASS` / exit `0` | Recorded on `StagingRecord.waived`; eligible for `VERIFIED` & `deliver_commit` |
| **Expired** | Matches waiver, `expires < today` | Finding restored to errors + `E_WAIVER_EXPIRED` (`error`, not double-counted in `counts.failures`); `FAIL` / exit `1` | `FAILED`; commit refused (`E_NOT_VERIFIED`) |
| **Stale** | Waiver matched no finding during the run | `W_WAIVER_STALE` (`warning`); under `--strict-waivers` upgraded to `error` (`FAIL` / exit `1`) | `strict_waivers=True` upgrades to `FAIL` |
| **Invalid config** | Unknown `code`/`rule`, blank `reason`, bad/missing `expires`, empty `file`, unreadable/bad TOML | `waiver.config` recorded as `BLOCKED` → `UNKNOWN` / exit `2` | `UNKNOWN` / `E_NOT_JUDGED`; commit refused |
| **Target is `UNKNOWN`** | Waiver targets a `BLOCKED` check (`dxf.parsed`, `file.kind`, etc.) or abstained critical rule | Ignored for suppression; `counts.waived == 0`; remains `UNKNOWN` / exit `2` | `UNKNOWN` / `E_NOT_JUDGED`; commit refused |

---

## CLI Usage

```bash
cad-deliver <dir|file>... --profile GB_T_TIER1 \
                           [--waivers path/to/waivers.toml] \
                           [--strict-waivers] \
                           [--show-suppressed]
```

- `delivery.json` includes `waived[]`, `waiver_issues[]`, and `counts.waived`.
- `--show-suppressed` prints waived entries in `tty` output.
- Waived findings are omitted from active failure lists in SARIF 2.1.0, GitHub annotations, and JUnit XML; `waiver_issues` are emitted so expired, stale, and invalid-config problems stay visible across every format.

---

## MCP Two-Phase Commit Semantics

- `deliver_stage(paths, profile, waivers=None, auto_waivers=False)` pins the waiver file path and SHA-256 on `StagingRecord`. Auto-discovery is off by default so an inspected directory cannot silently supply its own waivers; pass `auto_waivers=True` to opt in.
- `deliver_verify(staging_id, strict_waivers=False)` re-hashes both staged files and the pinned waiver file before calling `pipeline.summarize()`.
- `deliver_commit(staging_id, target_dir)` re-hashes both again. Modifying or deleting the waiver file between staging, verification, and commit fails with `E_HASH_CHANGED`.
- `deliver://audit/{staging_id}` exposes `waivers_path`, `waivers_sha256`, `waived`, `waiver_issues`, and `counts.waived`.
