# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Version `1.0.0` is the first release where every number quoted in the README can
be reproduced from a file committed to this repository. Earlier releases could
not make that claim, which is the whole point of the project.

## [1.7.1] — 2027-01-01

### Fixed

- **Duplicate basenames across subdirectories (`cad_deliver/cli.py`, `cad_deliver/report_formats.py`, `cad_deliver/baseline.py`, `cad_deliver/parsers/dxf_fixer.py`):** Added full `"path"` to `report["rules"]` entries and matched by full path first in `report_formats._extract_findings()`; added `relpath` to `BaselineEntry` and switched `baseline_match_key()` to normalized relative paths (falling back to basename for legacy v1 baselines without `relpath`); updated `dxf_fixer.apply_fix_plan_to_copy()` to accept `rel_path` (preserving subdirectories, rejecting traversal) and refuse overwriting existing copies unless `overwrite=True`.
- **Safe `--apply-fixes` semantics (`cad_deliver/rules/gb/title_block.py`, `cad_deliver/cli.py`):** Removed fabricated `"TBD"` `set_attrib` ops from `gb.title_block` `fix_plan`; kept the top-level report, verdict, and exit code bound to the original targets and reported re-verified fixed copies under `fix_applied.{before_verdict, after_verdict, after_counts, files}`.
- **Crashed files visible across all outputs (`cad_deliver/pipeline.py`, `cad_deliver/cli.py`, `cad_deliver/report_formats.py`):** Counted `crashed` files in `counts.failures`, included `"crashed"` on `report["files"]`, emitted `E_FILE_CRASHED` across SARIF/GitHub/JUnit, and marked crashed entries as `FAIL` in tty output.
- **Empty `--new-from-rev` diff visibility (`cad_deliver/cli.py`):** Recorded `diff_filter: {rev, changed_files}`, appended `"no files changed since <rev>; nothing was verified"` to `not_checked`, and printed a `note:` line in tty output when zero files changed.
- **Expired waiver double-count (`cad_deliver/pipeline.py`):** Stopped adding `E_WAIVER_EXPIRED` into `counts.failures` since the underlying restored finding is already counted.
- **Tool codes catalog & `explain` (`cad_deliver/rules/registry.py`, `cad_deliver/rules/__init__.py`):** Added `TOOL_CODES` covering `NOT_APPLICABLE`, `E_RULE_CRASHED`, `E_FILE_CRASHED`, `E_WAIVER_CONFIG`, `waiver.config`, `E_WAIVER_EXPIRED`, `W_WAIVER_STALE`, `E_BASELINE_CONFIG`, `baseline.config`, `W_BASELINE_STALE`, `E_SPEC_CONFIG`, `spec.config`, `delivery.missing`, and `delivery.empty`; wired into `rules_catalog()`, `explain_identifier()`, `suggest_identifiers()`, and regenerated `docs/rules.md`.
- **Attestation clarity (`cad_deliver/attestation.py`):** Removed unused `"signature": None` from statement `predicate`, preserved `redacted://` URIs in subject names when `--redact` is active, and clarified `cosign sign-blob`/`verify-blob` detached bundle vs. programmatic `wrap_dsse()`.
- **MCP config fallback & waiver opt-in (`cad_deliver/server.py`):** Wired trusted user config (`~/.config/cad-deliver/config.toml` / `CAD_DELIVER_USER_CONFIG`) as fallback for `staging_dir` and `allowed_targets` when env vars are unset (never reading project configs from target directories), and defaulted `deliver_stage(..., auto_waivers=False)`.
- **External rule cache invalidation (`cad_deliver/rules/registry.py`):** Hashed external rule source bytes into `ruleset_digest()` so `--cache-dir` invalidates when plugin code changes.
- **JUnit mixed FAIL+UNKNOWN & abstained rule IDs (`cad_deliver/report_formats.py`):** Emitted `<system-err>` with UNKNOWN details alongside `<failure>` when a file has both; used the specific abstained `rule_id` (e.g. `gb.title_block`) instead of generic `NOT_APPLICABLE` as `ruleId`/`title` with `level: "error"` and `"UNKNOWN is not a pass."`.
- **Collection & tty polish (`cad_deliver/cli.py`, `cad_deliver/server.py`):** Skipped `cad-deliver-fixed/` directories during artefact collection and displayed `waiv` / `base` markers instead of `FAIL` / `ERROR` in tty output.
- **Docs (`docs/waivers.md`, `docs/baseline.md`, `docs/extensibility.md`, `docs/rules.md`, `README.md`, `README.zh.md`):** Fixed stale Batch D link, documented `fnmatch` glob behavior, CLI vs. MCP config/waiver scope, lint-only import scan disclaimer, `cosign` bundle verification, `--redact` on attestations, and empty `--new-from-rev` exception.

## [1.7.0] — 2027-01-01

### Added

- **Structured fix plans & safe copy-only fixer (`cad_deliver/models.py`, `cad_deliver/rules/base.py`, `cad_deliver/parsers/dxf_fixer.py`):** Added `fix_plan` (`set_var`, `move_entity`, `set_attrib`) to `drawing.units`, `E_DIM_ON_WRONG_LAYER`, and `E_TITLE_BLOCK_BLANK`. Added `collect_fix_plans()`, `--fix-dry-run` (JSON plan output without touching files), and `--apply-fixes` / `--fix-out-dir` (edits **copies only**, never geometry, and automatically re-verifies).
- **Confidence dimension (`cad_deliver/rules/base.py`, `cad_deliver/rules/gb/dim_text.py`):** Added `confidence: "measured" | "inferred"` on `RuleResult` and a `confidence: {measured, inferred}` breakdown in `delivery.json`. Scaled-sheet inferences in `gb.dim_text` are marked `"inferred"` without changing verdict semantics.
- **Report redaction (`--redact`):** Redacts absolute host paths, home directories, and usernames across `delivery.json` and stdout output (`redacted://<hash12>/<name>`, `<HOME>`, `<USER>`) for safe issue sharing.
- **Git diff scoping & SHA-256 cache (`--new-from-rev`, `--cache-dir`):** Added `--new-from-rev <REV>` to inspect only changed/added/untracked files inside a git repository, and optional `--cache-dir <dir>` to cache single-file verdicts keyed by file SHA-256, profile, `ruleset_digest`, and package version.
- **Tests (`tests/test_f_batch.py`):** Added 6 tests covering `--fix-dry-run`, `--apply-fixes` copy-only re-verification, `confidence: "inferred"`, `--redact`, `--new-from-rev`, and `--cache-dir`.

## [1.6.0] — 2027-01-01

### Added

- **External rule plugins & custom profiles (`cad_deliver/rules/base.py`, `cad_deliver/rules/registry.py`, `cad_deliver/config.py`):** Added `[project.entry-points."cad_deliver.rules"]` auto-discovery (`load_entry_point_rules`), `--rules-dir <dir>` loading (`load_rules_from_dir`), and config-defined `[profiles]` / `rules_dir`. External rules must subclass `BaseStandardRule`, carry a namespace prefix (e.g. `co.title_code`), avoid duplicates, and must not import `ezdxf`, `pymupdf`/`fitz`, or `cad_deliver.parsers`. Unknown rule IDs in custom profiles fail closed (exit `2`); `cad-deliver rules [list] [--json]` labels rules with `source: builtin|external`.
- **Declarative delivery specifications (`cad_deliver/spec.py`):** Added `--spec <file.toml|.json>` and MCP `deliver_stage(..., spec=...)` (supporting file paths and inline JSON). Validates `profile`, `require` (`[{kind, rules}]`), `values` (`material`, `ra`, `fit`, `heat_treatment`, `surface_treatment`, `general_tolerance`), and `waivers`. Missing kinds/values yield `FAIL`; abstained or absent required rules yield `UNKNOWN`; invalid specs report `spec.config` `BLOCKED` (`UNKNOWN`, exit `2`). Spec SHA-256 is recorded in `delivery.json` and pinned on `StagingRecord` (`E_HASH_CHANGED` on tampering).
- **in-toto Statement v1 attestations (`cad_deliver/attestation.py`):** Added `--attestation <path>` (plus optional external `cosign` via `--sign` / `--sign-key`), `verify_statement()`, DSSE PAE envelope helpers (`dsse_pae`, `wrap_dsse`, `unwrap_dsse`), and attached `attestation` to the MCP `deliver://audit/{staging_id}` resource after verification. Unsigned by default (`predicate.signature = null`).
- **Tests & docs (`docs/extensibility.md`, `tests/fixtures/ext_rule/`, `tests/test_external_rules.py`, `tests/test_spec.py`, `tests/test_attestation.py`):** Added 9 new tests plus layering assertions for `spec.py` and `attestation.py` in `tests/test_layering.py`.

## [1.5.0] — 2027-01-01

### Added

- **Configuration files & upward discovery (`cad_deliver/config.py`, `docs/baseline.md`):** Added TOML config support for `cad-deliver.toml`, `pyproject.toml [tool.cad-deliver]`, user config (`~/.config/cad-deliver/config.toml` / `CAD_DELIVER_USER_CONFIG`), and ruff-style inline overrides (`--config "key = value"`). Supports `profile`, `require`, `waivers`, `baseline`, `severity`, `allowed_targets`, `staging_dir`, `format`, `strict_waivers`, and `show_suppressed` with precedence `CLI > inline --config > explicit --config file > upward project config > user config > defaults`. Unknown keys warn on `stderr`; invalid TOML or values exit `2`. Added `--isolated` to disable all config discovery and automatic `.cad-deliver-waivers.toml` discovery.
- **Baseline generation & `--baseline` (`cad_deliver/baseline.py`, `cad_deliver/cli.py`):** Added `cad-deliver baseline <targets>... --out .cad-deliver-baseline.json` and `--baseline` / `--show-baselined`. Fingerprints match on `(basename, code, handle/location/measured/detail)` **without** file SHA-256 (file digests are recorded in the header as an audit snapshot only), so editing a file never turns legacy debt into new failures. Baselines suppress judged `ERROR` findings only (never `BLOCKED`/`UNKNOWN`); profile or `ruleset_digest` drift emits `W_BASELINE_STALE`, and invalid/missing baseline files report `baseline.config` as `BLOCKED` (`UNKNOWN`, exit `2`).
- **Rule-set digest & severity overrides (`cad_deliver/rules/registry.py`, `cad_deliver/pipeline.py`):** Added `ruleset_digest(profile, severity_overrides)` and threaded `severity_overrides` through `verify_file()`, `run_profile()`, `context_for()`, and `summarize()` (never downgrading `BLOCKED`).
- **Tests (`tests/test_config.py`, `tests/test_baseline.py`):** Added 6 config tests, 6 baseline tests, and layering assertions for `config.py` and `baseline.py` in `tests/test_layering.py`.

### Changed

- **Artefact collection & formatters (`cad_deliver/cli.py`, `cad_deliver/server.py`, `cad_deliver/report_formats.py`):** Skipped `cad-deliver.toml` and `.cad-deliver-baseline.json` alongside `.cad-deliver-waivers.toml` when walking directories; added `baselined[]`, `baseline_issues[]`, and `counts.baselined` to `delivery.json`; excluded baselined errors and emitted `baseline.config` / `W_BASELINE_STALE` across SARIF 2.1.0, GitHub annotations, and JUnit XML.

## [1.4.1] — 2027-01-01

### Added

- **Rule documentation metadata on `BaseStandardRule`:** Added `codes`, `summary`, `why`, `precondition_summary`, `thresholds`, `evidence_fields`, `fix_hint`, `code_docs`, `example_bad`, `example_good`, `version_added`, and `source` across all 6 built-in rules covering all 15 `Code` enum values as a single source of truth.
- **Catalog, `explain`, and doc generation (`cad_deliver/rules/registry.py`):** Enriched `registry_snapshot()` and added `rules_catalog()`, `explain_identifier()`, `suggest_identifiers()`, and `render_rules_markdown()`.
- **CLI subcommands (`cad_deliver/cli.py`):** Added `cad-deliver rules [--json]` and `cad-deliver explain <CODE|rule_id> [--json]` (unknown IDs exit `1` with close-match suggestions on stderr).
- **MCP resource (`cad_deliver/server.py`):** Added read-only `deliver://rules` resource exposing `rules_catalog()`.
- **Generated docs & drift test (`scripts/gen_rules_doc.py`, `docs/rules.md`, `tests/test_rules_doc.py`):** Added generator script with `--check` mode, generated `docs/rules.md`, and added tests asserting doc/registry sync, explainability of every `Code` / rule / `FIX_HINTS` entry, fixture example existence, CLI stability, unknown-ID suggestions, and `deliver://rules` parity. Also added `test_all_codes_covered_by_registered_rules()` in `tests/test_rules.py`.

## [1.4.0] — 2027-01-01

### Added

- **Waivers (`cad_deliver/waivers.py`, `docs/waivers.md`):** Added TOML waiver loading, validation, auto-discovery (`.cad-deliver-waivers.toml`), and finding matching by `code` / `rule`, file glob, and optional `match.handle`. Waivers require a non-blank `reason`, a valid ISO `expires` date, and known `code` / `rule` identifiers; they suppress judged `ERROR`-level failures only (moving them to `waived[]` with evidence, fix, reason, owner, and expiry preserved) and can never waive `BLOCKED` checks or critical rule abstentions (`UNKNOWN`).
- **Waiver CLI options (`cad_deliver/cli.py`):** Added `--waivers <file>`, `--strict-waivers` (upgrades `W_WAIVER_STALE` to `error`), and `--show-suppressed` (prints waived entries in `tty` output). Auto-discovered `.cad-deliver-waivers.toml` files are skipped during artefact collection.
- **MCP two-phase waiver pinning (`cad_deliver/state_machine.py`, `cad_deliver/server.py`):** `deliver_stage()` pins `waivers_path` and `waivers_sha256` (explicit or auto-discovered), `deliver_verify()` accepts `strict_waivers`, and `store.verify_hashes()` re-hashes the waiver file before both verify and commit (`E_HASH_CHANGED` on tampering). `deliver://audit/{id}` exposes `waivers_path`, `waivers_sha256`, `waived`, `waiver_issues`, and `counts.waived`.
- **Tests (`tests/test_waivers.py`):** Added 7 CLI/MCP parity tests covering active hit + handle match + evidence preservation, `E_WAIVER_EXPIRED`, unknown `code`/`rule` (`waiver.config` → `UNKNOWN`), `W_WAIVER_STALE` warning & `--strict-waivers`, blank `reason` / bad date, refusal to waive `BLOCKED`/`UNKNOWN`, auto-discovery, and post-verify waiver tamper detection. Added `waivers.py` layering assertion to `tests/test_layering.py`.

### Changed

- **Single verdict aggregation (`pipeline.summarize`):** Unified CLI (`cli.build_report`) and MCP (`server.deliver_verify`) aggregation into a single `pipeline.summarize() -> Summary` kernel returning `{verdict, counts, missing, blocked, waived, waiver_issues, abstained}`. `delivery.json` adds `waived[]`, `waiver_issues[]`, and `counts.waived` (all existing keys unchanged).
- **Machine-readable waiver reporting (`cad_deliver/report_formats.py`):** Waived `ERROR` findings are excluded from active failures across SARIF 2.1.0, GitHub annotations, and JUnit XML, while `waiver.config` (`BLOCKED`/`UNKNOWN`), `E_WAIVER_EXPIRED`, and `W_WAIVER_STALE` are emitted across all formats.

## [1.3.0] — 2027-01-01

### Added

- **Multi-format stdout renderers (`cad_deliver/report_formats.py`):** Added pure functions `to_sarif(report)`, `to_github(report)`, and `to_junit(report)` that consume `cli.build_report()` dicts without importing CAD libraries, `parsers/`, or `pipeline`.
- **`--format` CLI option (`cad_deliver/cli.py`):** Added `--format tty|json|sarif|junit|github` (default `tty`). `delivery.json` is still always written to `--out` with its unchanged contract; `--format` controls stdout rendering only. `--json` is preserved as an alias for `--format json` (and rejected when combined with a conflicting `--format`), and `--quiet` only suppresses verbose `tty` output.
- **Three-state semantics across machine formats:** `BLOCKED` checks and critical rule abstentions (`NOT_APPLICABLE`) map to `level: "error"` with `properties: {verdict: "UNKNOWN", blocked: true}` in SARIF 2.1.0 (never `"note"`), `::error` with an `UNKNOWN:` prefix in GitHub Actions annotations (omitting `line=` rather than fabricating line numbers), and `<error type="UNKNOWN">` in JUnit XML (never `<skipped>`).
- **SARIF 2.1.0 schema validation tests (`tests/test_report_formats.py`):** Vendored the OASIS SARIF 2.1.0 schema under `tests/schemas/sarif-schema-2.1.0.json` and added tests verifying format consistency across `benchmarks/fixtures/real` and `real_sw`, `logicalLocations` mapping (e.g. handle `D4`), `UNKNOWN`/`BLOCKED` semantics, `--json` alias / `--quiet` / conflict handling, and `delivery.empty` / `delivery.missing` cases. Added `jsonschema>=4` to the `dev` extra.

### Changed

- **Shared constants in `core.py`:** Moved `FIX_HINTS` and `CRITICAL_RULES` from `pipeline.py` to `core.py` (re-exported by `pipeline.py`) so `report_formats.py` stays decoupled from `parsers/` and CAD libraries; added a layering assertion in `tests/test_layering.py`.
- **Direct `sys.stdout` writes in `cli.py`:** Routed CLI stdout output directly through `sys.stdout.write` so importing `cad_deliver.server` (which redirects `builtins.print` to `stderr` for MCP stdio isolation) cannot misdirect CLI output.

## [1.2.0] — 2026-12-26

> **Note:** `v1.1.1` is the archived paper evaluation snapshot (Zenodo `10.5281/zenodo.24939174`, `4,993` core LOC / `96` tests / `2,814` test LOC). Starting from `1.2.0`, `half`-mode value checks use field extraction instead of full-text regex, `not_checked` is populated for both `normal` and `half`, and three optional-declaration checks (`heat_treatment`, `surface_treatment`, `general_tolerance`) plus single-tolerance fit checks (`φ40H7`) are enabled.

### Changed

- **Field-based material matching (`cad_deliver/standards.py`):** Replaced full-text grade scanning with `材料` / `MATERIAL` field extraction (with suffix normalization such as `45钢` → `45` and a bounded ±20-char fallback window only around explicit `材料` labels). Short grades (`45`, `20`, etc.) no longer match incidental numbers like `比例 1:45` or `总长45 宽20`, and `standards.material_table` now always flags out-of-table field values (e.g. `材料：Q345` alongside `数量 20 件`). Check details include clipped source snippets.
- **Uniform optional-declaration semantics (`cad_deliver/standards.py`):** Added `standards.heat_treatment`, `standards.surface_treatment`, and `standards.general_tolerance` (reusing existing tables in `cad_deliver/standards.json`), plus diameter-prefixed single-tolerance matching for `standards.fit` (e.g. `φ40H7`; slash fits are stripped first and `M10` is ignored). Mandatory items (`material`, `roughness`) fail when absent; optional declarations warn when absent and fail when present outside the table.
- **`not_checked` in both modes (`cad_deliver/cli.py`):** Populated `not_checked` for both `normal` and `half` modes (including an explicit note in `half` that engineering suitability of selected values is not checked). Updated stale `lib/standards.json` references in check/CLI messages to `cad_deliver/standards.json`.
- **Tests (`tests/test_geometry.py`):** Added unit tests for material field extraction / false-hit regression, optional declarations (`heat_treatment`, `surface_treatment`, `general_tolerance`), single-tolerance fits, and `not_checked` on both `normal` and `half`.

## [1.1.1] — 2026-12-07

### Added

- **Read-only revision evaluations (`benchmarks/`):** Added `benchmarks/ablate_binary_gate.py` → `benchmarks/results/binary_gate_ablation.csv` (`13/15 = 86.7%` false passes under degraded binary gating vs. `0/15` under three-state gating), `benchmarks/sweep_thresholds.py` → `benchmarks/results/threshold_sensitivity.csv` (23 operating points across sheet, dimension-text, and closure tolerances), and `benchmarks/eval_iso_profile.py` → `benchmarks/results/iso216_profile.csv` (`ISO_216_TIER1` generalization across all 65 drawings) without modifying any existing fixtures or frozen result CSVs.

### Changed

- **Manuscript synchronization (`paper/main.tex`, `paper/references.bib`):** Synchronized with the revised paper draft (formalized three-state verdict partial order and Propositions 1–2, software-engineering related work, binary-gate ablation, threshold sensitivity, `ISO_216_TIER1` generalization, POSIX `wc -l` counts `4,993` core / `2,814` test LOC across 96 tests, and explicit human-drafter claim scoping).
- **Archival DOI references (`README.md`, `README.zh.md`, `CITATION.cff`):** Updated archival references to `10.5281/zenodo.24886842` (`v1.1.0` published record; Zenodo auto-archives `v1.1.1` upon release).

## [1.1.0] — 2026-12-06

### Added

- **Staging management tools:** `deliver_list` and `deliver_abort` MCP tools
  (`state_machine.list_records`, `state_machine.abort`) to inspect active
  staging records or cancel uncommitted deliveries and clean up staged files.
- **Commit target allowlist:** `CAD_DELIVER_ALLOWED_TARGETS` (`;` separated)
  restricts `deliver_commit` destinations, returning `E_TARGET_NOT_ALLOWED`
  without writing any file when out of bounds.
- **Double-encoded layer warning (`dxf.encoding`):** `parsers/dxf.py` detects
  UTF-8 layer names misdecoded under GBK (`$DWGCODEPAGE = ANSI_936`, e.g.
  `鏍囨敞→标注`), emitting a warning check and recording the recovered names in
  `notes` without mutating layer names (15/15 SolidWorks exports flagged, 0/15
  AutoCAD exports flagged).
- **CI real-fixture gate & `1.1.0` benchmark snapshot:** `.github/workflows/verify.yml`
  asserts `real_sw/part-001.dxf` (`UNKNOWN`) and `real/PART-001.DXF` (`PASS`)
  on every push/PR; `benchmarks/results/1.1.0/` freezes the post-deduplication
  benchmark tables alongside `tests/test_cr_batches.py`.

### Changed

- **Single shared dimension-text analysis (`models.analyse_dim_texts`):**
  Deduplicated the overridden-dimension text comparison shared by
  `geometry/dxf_checks.py` and `rules/gb/dim_text.py`. Under profiles that
  include `gb.dim_text` (`GB_T_TIER1`), the rule is the sole error emitter
  (`counts.errors` drops from 2 to 1 on mismatch samples, and single
  standard-scale views no longer contradict across layers), while
  `LEGACY_COMPAT` and `GEOMETRY_ONLY` keep full `drawing.dim_values` error
  gating.
- **Explicit `delivery_mode` threading:** Replaced mutable global
  `standards.PROFILE` assignment in `cli.py` with an explicit `delivery_mode`
  parameter on `pipeline.verify_file()`, `pipeline.verify_paths()`, and
  `dxf_checks.check_drawing()`.
- **Single-pass STEP inspection:** Combined `geometry/step_checks.py` into a
  single file read (3 disk opens → 1) and renamed local `size` to `extent`.
- **Multi-page PDF inspection:** `geometry/pdf_checks.py` inspects all layouts
  for ISO 216 sheet sizes and extractable vector text rather than only page 1.
- **Visible abstention on missing bbox:** `geo.bbox_degenerate` returns an
  explicit `NOT_APPLICABLE` (`applicable=False`) result when `extents is None`
  instead of returning `[]`.
- **Meaningful `drawing.layers` check:** Checks that at least one layer is
  occupied by model-space entities (`entity_count > 0`) rather than testing a
  non-empty layer table.
- **Quiet `ezdxf` logging:** Suppresses `ezdxf` `INFO` noise on stderr by
  default (`WARNING`, or `DEBUG` when `CAD_DELIVER_LOG_LEVEL=DEBUG`).

### Fixed

- **Unreadable PDF severity:** Corrupt or unreadable PDFs now emit
  `pdf.parsed` with `severity="blocked"` (`UNKNOWN`, exit `2`), matching DXF and
  README semantics instead of reporting `FAIL` / exit `1`.
- **Multi-path `deliver_stage`:** Accepts `str | list[str]`, splits comma- and
  semicolon-delimited strings, and excludes `store.root` via
  `Path.resolve().is_relative_to(...)`.
- **`verify_file` crash safety:** Moved `os.path.getsize` and `sha256` inside
  `try:` so missing or unreadable paths never raise, and added crash-recovery
  hints to `FileVerdict.fixes()`.
- **Staging TTL & payload cleanup:** Wired `store.expire_old()` into server
  startup (`create_server`), filtered unknown keys in `StagingStore.load()`, and
  purged staged `files/` payloads on expiration, abort, or successful commit
  while retaining `state.json` for `deliver://audit/{staging_id}`.
- **Legacy DWG headers:** Added `AC1009` (R11/12), `AC1012` (R13), and `AC1014`
  (R14) to `core.DWG_VERSIONS`.
- **Unicode dash folding:** Replaced the no-op `replace("-", "-")` in
  `taxonomy.normalise()` so full-width and Unicode dashes (`－`, `—`, `–`,
  `−`) fold to `-`.

## [1.0.2] — 2026-12-05

### Fixed

- **Rule abstention (`UNKNOWN`) now propagates to the overall verdict on both CLI
  and MCP.** Previously, `cli.build_report()` and `server.deliver_verify()`
  recomputed the overall verdict solely from error and blocked counts, dropping
  `CRITICAL_RULES` abstentions and turning `UNKNOWN` into `PASS` — letting 13/15
  SolidWorks exports pass (`EXIT=0` on CLI, `VERIFIED` and committable on MCP)
  despite the paper and README reporting them as `UNKNOWN`. Both entry points and
  `pipeline.verify_paths()` now propagate per-file `UNKNOWN` (`EXIT=2` on CLI;
  `verdict="UNKNOWN"`, `state="FAILED"`, `ok=False`, `code="E_NOT_JUDGED"` on
  MCP, with `deliver_commit()` refusing with `E_NOT_VERIFIED`). Removed dead
  `pipeline.verdict_from()`, and added `"abstained"` rule IDs to
  `FileVerdict.as_dict()`.
- **Unsupported file types (`kind == "other"`, e.g. `.txt`) no longer pass with
  zero checks.** `verify_file()` now emits a blocked `file.kind` check
  (`UNKNOWN`). On MCP, `deliver_stage()` separates `unsupported` files (mixed
  directories stage and judge supported CAD artefacts only; unsupported-only
  inputs verify as `UNKNOWN` / `FAILED` and cannot commit). On CLI,
  unsupported-only inputs exit `2` (`unknown`) unless `--require` is unsatisfied
  (`fail` / `1`), truly empty directories remain `fail` / `1`, and mixed
  directories preserve `LEGACY_COMPAT` behavior.
- **Duplicate basenames from different subdirectories can no longer overwrite
  each other silently in staging or commit.** `StagingStore.create()` now raises
  `DuplicateNameError` before creating any staging directory, and both
  `deliver_stage()` and `deliver_commit()` refuse with `E_DUPLICATE_NAME`.

### Added

- Regression suite `tests/test_verdict_aggregation.py` covering abstention
  propagation (CLI + MCP), unsupported file handling (standalone and mixed
  directories), and duplicate-filename refusal.

## [1.0.1] — 2026-11-28

### Fixed

- The package reported version `1.0.0` while the archival tag and the Zenodo
  record said `v1.0.1`. A citation naming a version that `pip install` cannot
  produce is a small lie with a long tail, so the three now agree.
- The manuscript named no affiliation while the repository named one. The author
  block now carries the School of Mechanical Engineering, Liuzhou Institute of
  Technology, and the paper gained a Data and Code Availability statement citing
  the Zenodo DOI.
- The DOI badge and the archival section existed only in the English README; a
  reader arriving at the translation saw a different project. Both languages now
  carry them.
- The license badge linked to `LICENSE`, which resolves on GitHub and breaks on
  PyPI, where the rendered description has no repository to resolve it against.

## [1.0.0] — 2026-11-28

### Added

- **Three-state verdict semantics.** `PASS` only when every required dimension
  actually ran, its preconditions held, and no blocking violation occurred.
  A dimension that could not be inspected yields `UNKNOWN` (exit code `2`),
  never a silent pass. `CRITICAL_RULES` turns an abstention on title block,
  sheet size, layer taxonomy or closure into `UNKNOWN` rather than `PASS`.
- **Rule pool / profile manifest / severity override separation.** A rule is a
  pure function of `ParsedDrawing`; the profile alone decides which rules run
  and how their findings are weighted.
- **Structured evidence and executable fixes.** Every finding carries the six
  auditable fields (`measured`, `expected`, `location`, `handle`, `count`,
  `name`) plus a concrete repair directive — `actionability` is 100% on the
  benchmark.
- **Two-phase commit MCP state machine** (`STAGED` → `VERIFIED` → `COMMITTED`)
  with SHA-256 re-verification at commit time, collision refusal, atomic
  `os.replace` promotion, and a `deliver://audit/{id}` resource.
- **50-task benchmark** (`benchmarks/`): 15 native AutoCAD 2025 exports,
  15 generated compliant drawings, 20 injected defects; five gating arms
  (G1, G2, G2.5, `LEGACY_COMPAT`, G3) with two-sided Clopper–Pearson bounds.
- **Leave-one-out rule ablation**, a measured AutoCAD `.dws` baseline, a
  vision-language baseline scored on rationale rather than refusal, and a
  cross-ecosystem study of the same 15 parts exported from SolidWorks 2025.
- **Query-level taxonomy** (`L0`–`L4`) and the scale-by-level interaction
  analysis over 24 closed-loop repair runs.
- `CHANGELOG.md`, `SECURITY.md`, `CITATION.cff`, `.gitattributes`, and CI
  (`verify.yml`) — the repository previously had none of these.

### Fixed

- The `[mcp]` extra resolved to `mcp` 2.x, where `mcp.server.fastmcp` no longer
  exists, so a fresh install failed 8 of 74 tests. The extra is now pinned to
  `mcp>=1.20,<2`; `benchmarks/results/pytest_repro.txt` records the exact
  environment and the `74 passed` run.
- README quoted latency figures (`G3 12.69 / 54.18`) that no committed file
  contained. It now reports the frozen snapshot from `latency.csv`
  (`12.37 / 50.75`, with `G2.5 10.30 / 43.88`).
- README described `tests/test_rules.py` as 22 unit tests; it has 28.
- Renderer defects found by reading its own output: omitted paperspace stripping
  borders, modelspace and paperspace plotted twice, and blank sheets on
  viewport-free layouts.
- `gb.dim_text` no longer blames a uniformly scaled sheet for a wrong dimension
  text: a consistent multiplier is recognised as scale, an isolated mismatch is
  reported.

### Changed

- Version `1.0.0`; PyPI classifier moved from `Development Status :: 3 - Alpha`
  to `5 - Production/Stable`.
- The 50-task benchmark roadmap item is complete, and the README says so.

## [0.2.0] — 2026-11-25

### Added

- First public release: `cad-deliver` CLI and `cad-deliver-mcp` MCP server,
  `GB_T_TIER1` / `LEGACY_COMPAT` / `GEOMETRY_ONLY` / `PROFILE_CLOSURE` /
  `ISO_216_TIER1` profiles, and the `dsh-sw-cad` compatibility entry point.
- Offline parsers for `.dxf`, `.dwg`, `.pdf`, `.step`, `.sldprt`/`.sldasm`, and
  `*_review_report.json`.
- Enforced orthogonal layering: `parsers/` is the only layer allowed to import a
  CAD library, checked by import scan and by the absence of a live-document
  field on `ParsedDrawing`.
