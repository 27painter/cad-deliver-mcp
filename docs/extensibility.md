# Extensibility: External Rules, Delivery Specs & Attestations

Added in `1.6.0`, these three mechanisms let teams extend `cad-deliver-mcp` without forking it.

---

## 1. External Rules (Plugins)

External rules subclass `BaseStandardRule`, operate strictly on `ParsedDrawing`, and cannot import `ezdxf`, `pymupdf` / `fitz`, or `cad_deliver.parsers`. The static import scan is a lint guard, **not** an OS/process security sandbox — only load plugins you trust.

### Rules

- Every external `rule_id` must carry a namespace prefix (for example `co.title_code`).
- Duplicate `rule_id` values fail closed with `RulePluginError`.
- Custom profiles referencing an unknown `rule_id` fail closed at startup (exit code `2`).
- `cad-deliver rules [--json]` labels every rule with `source: "builtin"` or `source: "external"`.

### Loading via Entry Points

Third-party packages can advertise rules in their `pyproject.toml`:

```toml
[project.entry-points."cad_deliver.rules"]
co_title_code = "my_pkg.rules:CompanyTitleCodeRule"
```

Entry points are discovered automatically unless `--isolated` is passed.

### Loading via `--rules-dir` or Config

```toml
# cad-deliver.toml
rules_dir = ["./company_rules"]
profile = "COMPANY_TIER1"

[profiles]
COMPANY_TIER1 = ["gb.sheet_size", "co.title_code"]
```

Or on the CLI:

```bash
cad-deliver rules list --rules-dir ./company_rules
cad-deliver path/to/drawings --rules-dir ./company_rules --config cad-deliver.toml
```

---

## 2. Declarative Delivery Specifications (`--spec`)

Inspired by buildingSMART IDS, `--spec` describes delivery requirements as a hashable TOML or JSON file:

```toml
# delivery-spec.toml
profile = "GB_T_TIER1"
require = [
  { kind = "dxf", rules = ["gb.title_block", "gb.sheet_size"] },
  { kind = "pdf" },
]
waivers = ".cad-deliver-waivers.toml"

[values]
material = true
ra = true
```

Three-state semantics stay intact:

- Missing required artefact kind or mandated value → **`FAIL`** (exit `1`).
- Required rule missing or not applicable (`applicable = false`) → **`UNKNOWN`** (exit `2`, never downgraded to `PASS`).
- Invalid or unreadable spec → `spec.config` `BLOCKED` (`UNKNOWN`, exit `2`).
- `--require` remains supported and merges with `spec.require`.

On MCP, `deliver_stage(paths, profile=..., waivers=..., spec=...)` accepts either a file path or inline JSON string/object, pins its SHA-256 on `StagingRecord`, re-hashes file-backed specs before verify and commit (`E_HASH_CHANGED` on tampering), and exposes `spec_sha256` via `deliver://audit/{staging_id}`.

---

## 3. Verifiable Attestations (in-toto Statement v1)

```bash
cad-deliver path/to/drawings --profile GB_T_TIER1 --attestation statement.json
```

Outputs an [in-toto Statement v1](https://in-toto.io/Statement/v1) JSON document:

- `subject[]`: `{ name, digest: { sha256 } }` for every checked file.
- `predicateType`: `"https://cad-deliver.dev/verdict/v1"`.
- `predicate`: `verdict`, `profile`, `rule_profile`, `tool_version`, `ruleset_digest`, `generated`, `counts`, `findings`, `waived`, `baselined`, and optional `spec`.

**Unsigned by default:** Without `--sign`, statements are emitted unsigned with no embedded `signature` field. No signing library is added to core dependencies. Passing `--sign` (with optional `--sign-key <path>`) invokes external `cosign sign-blob` to emit a detached `<statement>.sig.bundle` (verify with `cosign verify-blob --bundle <statement>.sig.bundle <statement>`). Programmatic callers who need DSSE envelopes can use `wrap_dsse()` / `unwrap_dsse()` directly.

When `--redact` is passed together with `--attestation`, subject names in the emitted statement are redacted as well (`redacted://<hash12>/<name>`).

MCP `deliver://audit/{staging_id}` attaches the same in-toto Statement v1 under the `"attestation"` key after verification.
