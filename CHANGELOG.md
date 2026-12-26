# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Version `1.0.0` is the first release where every number quoted in the README can
be reproduced from a file committed to this repository. Earlier releases could
not make that claim, which is the whole point of the project.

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
