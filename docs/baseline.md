# Configuration & Baseline

This guide documents two complementary mechanisms added in `1.5.0`:

- **Configuration files** (`cad-deliver.toml` or `pyproject.toml [tool.cad-deliver]`) so directories do not need repeated CLI flags.
- **Baselines** (`.cad-deliver-baseline.json`) so legacy drawing sets do not block new changes.

---

## Configuration Discovery & Precedence

`cad-deliver` searches for configuration automatically (unless `--isolated` is passed):

1. Explicit `--config <file>` (or multiple `--config` entries, applied in order).
2. If no explicit config file is given, walk **upward** from the first target's directory to the filesystem root:
   - `cad-deliver.toml` (takes priority over `pyproject.toml` in the same directory)
   - `pyproject.toml` containing `[tool.cad-deliver]`
3. User-level config: `~/.config/cad-deliver/config.toml` (override path with `CAD_DELIVER_USER_CONFIG`).
4. Built-in defaults (`profile = "LEGACY_COMPAT"`, `format = "tty"`).

### Precedence (highest wins)

```text
CLI flags  >  inline --config "key = value"  >  explicit --config file  >  upward project config  >  user config  >  defaults
```

### Supported Keys

| Key | Type | Notes |
| :--- | :--- | :--- |
| `profile` | string | `LEGACY_COMPAT`, `GB_T_TIER1`, `GEOMETRY_ONLY`, `ISO_216_TIER1`, `PROFILE_CLOSURE`, `normal`, or `half` |
| `require` | list / comma string | Required artefact kinds (e.g. `["drawing", "pdf"]`) |
| `waivers` | string | Path to waivers TOML (relative to the config file) |
| `baseline` | string | Path to baseline JSON (relative to the config file) |
| `severity` | table | Per-code/check severity overrides (`"error"` or `"warning"`; never downgrades `BLOCKED`) |
| `allowed_targets` | list / `;` string | Target allowlist roots (MCP reads user config only when `CAD_DELIVER_ALLOWED_TARGETS` is unset) |
| `staging_dir` | string | Default staging directory (MCP reads user config only when `CAD_DELIVER_STAGING` is unset) |
| `format` | string | `tty`, `json`, `sarif`, `junit`, or `github` |
| `strict_waivers` | bool | Upgrade `W_WAIVER_STALE` to `error` |
| `show_suppressed` | bool | Show waived entries in `tty` output |

Unknown keys emit a warning on `stderr` without silently disappearing; malformed TOML or invalid values fail loudly with exit code `2`.

### Isolation (`--isolated`)

Passing `--isolated` disables **all** config-file discovery (project and user) as well as automatic `.cad-deliver-waivers.toml` discovery, matching `ruff --isolated`.

> **CLI vs. MCP config scope:** Project configs (`cad-deliver.toml`, `pyproject.toml`) are discovered by the CLI only. The MCP server reads **only** the trusted user-level config (`~/.config/cad-deliver/config.toml` / `CAD_DELIVER_USER_CONFIG`) as a fallback for `staging_dir` and `allowed_targets` when `CAD_DELIVER_STAGING` / `CAD_DELIVER_ALLOWED_TARGETS` are unset, never from an untrusted target directory.

```toml
# cad-deliver.toml
profile = "GB_T_TIER1"
require = ["drawing", "pdf"]
format = "sarif"
strict_waivers = true

[severity]
W_LAYER_UNCLASSIFIED = "error"
```

---

## Baseline vs. Waivers

| Mechanism | Purpose | Metadata |
| :--- | :--- | :--- |
| **Waiver** ([docs/waivers.md](waivers.md)) | Explicitly accept a specific risk for a finite period | `reason` (required), `owner`, `expires` (required), stale detection |
| **Baseline** (this document) | Freeze legacy debt so only newly introduced defects fail | Content fingerprint only (no risk-acceptance reason, no expiry) |

---

## Generating & Using a Baseline

```bash
# 1. Capture current ERROR-level failures as legacy debt
cad-deliver baseline path/to/drawings --profile GB_T_TIER1 --out .cad-deliver-baseline.json

# 2. Enforce only new failures on subsequent runs
cad-deliver path/to/drawings --profile GB_T_TIER1 --baseline .cad-deliver-baseline.json [--show-baselined]
```

### Fingerprint Design (No File SHA-256)

Baseline matching keys use `(relpath, code, fingerprint)` (falling back to `(basename, code, fingerprint)` for legacy v1 entries without `relpath`) where `fingerprint` is computed from:

1. `handle` / `location` evidence (when present), else
2. `name` / `measured` evidence (when present), else
3. trimmed finding `detail`.

**File SHA-256 is intentionally excluded from matching** so editing a file does not turn unrelated legacy debt into new failures. Per-file SHA-256 digests are stored in the baseline's `files` header strictly as an audit snapshot.

### Three-State Semantics & Staleness

- Baselines record and suppress **judged `ERROR`-level failures only** — never `BLOCKED` checks or critical rule abstentions (`UNKNOWN`).
- If the baseline's `rule_profile` or `ruleset_digest` differs from the active run (including `severity` overrides), `baseline_issues` emits `W_BASELINE_STALE` (warning) recommending regeneration.
- A missing or invalid baseline JSON file records `baseline.config` as `BLOCKED` (`UNKNOWN`, exit code `2`).
- Both `cad-deliver.toml` and `.cad-deliver-baseline.json` (like `.cad-deliver-waivers.toml`) are ignored during artefact collection on CLI and MCP.
