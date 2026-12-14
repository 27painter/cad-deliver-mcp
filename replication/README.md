# Open Science Replication Guide (`cad-deliver-mcp` v1.1.1)

This guide provides step-by-step instructions to reproduce every quantitative table, figure, ablation, parameter sweep, and test claim in:

> **Abstention Is Not a Pass: A Three-State Pre-Delivery Verification Gate for LLM-Generated CAD Drawings**
> Aochen Wang (School of Mechanical Engineering, Liuzhou Institute of Technology)
> Submitted to *Journal of Systems and Software* (Elsevier)

Archival snapshot for this release (`v1.1.1`): **Zenodo DOI [10.5281/zenodo.24939174](https://doi.org/10.5281/zenodo.24939174)** (MIT License).

---

## 1. Environment Requirements and Setup

- **Python**: `3.12` (tested on `3.12.10`)
- **Core offline dependencies** (zero commercial CAD runtime needed):
  - `ezdxf >= 1.3` (tested on `1.4.5`)
  - `pymupdf >= 1.24`
  - `pytest` (for unit/integration verification)
  - Optional for MCP server & VLM image rendering/eval: `mcp >= 1.20, < 2`, `matplotlib` (for `scripts/render_dxf_png.py`), `openai` + DashScope key (only if re-querying live external `qwen3-vl-plus` API)

```bash
git clone https://github.com/27painter/cad-deliver-mcp.git
cd cad-deliver-mcp
git checkout v1.1.1

python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1

pip install -e ".[dev,mcp]"
```

Verify the offline test suite and repository code-size metrics reported in Section 3.1 and Section 7.1:

```bash
python -m pytest -q
# Expected: 96 passed

# POSIX line counts reported in paper (via wc -l; see Section 3.1):
find src -name "*.py" | xargs wc -l      # 4,993 core LOC
find tests -name "*.py" | xargs wc -l    # 2,814 test LOC
```

---

## 2. What Is Committed vs. Regenerated

| Path | Role | Offline Reproducibility |
|---|---|---|
| `benchmarks/fixtures/real/` | 15 native AutoCAD 2025 exports (`PART-001`--`PART-015`) | Committed immutable raw exports (zero post-processing) |
| `benchmarks/fixtures/real_sw/` | 15 native SolidWorks 2025 exports (`part-001`--`part-015`) | Committed immutable raw exports (zero post-processing) |
| `benchmarks/fixtures/gen/` | 15 programmatic compliant DXFs (`gen_01`--`gen_15`) | Deterministic generation via `benchmarks/generate_fixtures.py` |
| `benchmarks/fixtures/mutated/` | 20 single-defect DXFs (`mut_01`--`mut_20`) | Deterministic generation via `benchmarks/mutate.py` |
| `benchmarks/agent/complex_fixtures/` | 6 complex 516-entity DXFs + `repair_all.json` | Deterministic generation via `benchmarks/agent/complex_fixtures.py` + logged traces |
| `benchmarks/results/` | All frozen benchmark CSVs cited in Tables 3--9 | Regenerated or verified with `--out-dir` without modifying snapshots |

---

## 3. Step-by-Step Offline Reproduction

### Step 3.1: Rebuild Programmatic and Mutated Fixtures

If `benchmarks/fixtures/gen/` and `benchmarks/fixtures/mutated/` are not present (they are `.gitignore`d in fresh clones):

```bash
python benchmarks/generate_fixtures.py   # 15 compliant DXFs (gen_01..gen_15)
python benchmarks/mutate.py              # 20 pure-mutation DXFs (mut_01..mut_20)
python benchmarks/validate_real.py       # verifies all 15 AutoCAD exports PASS GB_T_TIER1
```

### Step 3.2: Core 50-Drawing Benchmark, LOO Ablation, Latency, and Cross-Ecosystem CSVs

`benchmarks/run_eval.py` evaluates all five arms (`G1`, `G2`, `G2.5`, `LEGACY_COMPAT`, `G3`), Clopper--Pearson 95% exact binomial bounds, leave-one-out rule ablation, latency (`p50`/`p95`), and the 15-part AutoCAD 2025 vs. SolidWorks 2025 comparison.

Use `--out-dir` to write to a temporary directory and diff against the committed `benchmarks/results/` snapshots (latency in ms is machine-dependent; all verdict, recall, exact-code, FP, and LOO counts are deterministic):

```bash
python benchmarks/run_eval.py --out-dir /tmp/cad_repro_check
```

Outputs produced:
- `recall_by_defect.csv` (Table 3 Panels A & B, Fig. 2a)
- `false_positives.csv` (Table 3 Panel A, Fig. 2a)
- `latency.csv` (Table 3 Panel A, Section 5.2)
- `ablation_loo.csv` (Section 5.3)
- `cross_ecosystem.csv` (Table 4, Fig. 2c)

### Step 3.3: Three-State vs. Binary-Gate Ablation (Proposition 2, Table 5)

```bash
python benchmarks/ablate_binary_gate.py
```

Reads `benchmarks/fixtures/real/` (15) and `benchmarks/fixtures/real_sw/` (15) under `GB_T_TIER1` and writes `benchmarks/results/binary_gate_ablation.csv` (30 per-part rows; AutoCAD 15/15 `PASS`; SolidWorks binary 13/15 `PASS` + 2 `FAIL` = 86.7% false passes vs. three-state 0 `PASS` / 2 `FAIL` / 13 `UNKNOWN`).

### Step 3.4: Parameter Threshold Sensitivity Sweep (Table 6)

```bash
python benchmarks/sweep_thresholds.py
```

Sweeps `SHEET_TOLERANCE_MM` (8 values), `DIM_RELATIVE_TOLERANCE` (7 values), and `JOIN_TOLERANCE_MM` (8 values) in memory (23 operating points, zero edits to `src/`) and writes `benchmarks/results/threshold_sensitivity.csv`.

### Step 3.5: Cross-Standard `ISO_216_TIER1` Profile Evaluation (Table 7)

```bash
python benchmarks/eval_iso_profile.py
```

Evaluates all 65 drawings (`real` 15, `gen` 15, `mutated` 20, `real_sw` 15) under the declarative `ISO_216_TIER1` profile and writes `benchmarks/results/iso216_profile.csv`.

### Step 3.6: AutoCAD `.dws` Instrument Reach & Scored VLM Audit (Table 3, Fig. 2a--b)

```bash
# Offline .dws named-table union comparison across 30 compliant vs. 20 mutated DXFs:
python scripts/eval_autocad_dws.py        # writes benchmarks/results/baseline_dws.csv (0/20 reach)

# Re-score the committed VLM JSON/CSV responses (requires no API key):
python benchmarks/score_vlm.py            # writes benchmarks/results/baseline_vlm_scored.csv (11/20 rationale, 17/30 FP)
```

Note: Re-rendering 150-DPI PNGs (`scripts/render_dxf_png.py`) requires `matplotlib`, and re-invoking live `qwen3-vl-plus` (`benchmarks/eval_vlm.py`) requires an external DashScope API key. All raw responses are archived in `benchmarks/results/baseline_vlm.csv`.

### Step 3.7: Closed-Loop Repair Summary & `L0`--`L4` Reversal (Tables 8--9, Fig. 3b, Table S4)

```bash
python benchmarks/agent/collect.py          # aggregates repair_all.csv & complex_repair_results.csv
python benchmarks/agent/analyse_levels.py   # computes L0/L1/L2 paired call deltas & +56-pp L2 reversal
```

### Step 3.8: Pixel Chroma Proof Verification (Section 2.3 & Section 5.6)

The chromatic pixel statistics comparing `mut_19_contour_on_zero.png` (1,098/18,919 = 5.8%) and `PART-002.png` (1,150/22,159 = 5.2%) under `max(R,G,B) - min(R,G,B) > 30/255` can be verified directly against the committed renders in `benchmarks/renders/mutated/mut_19_contour_on_zero.png` and `benchmarks/renders/real/PART-002.png` using `PIL`/`numpy` or `pymupdf`.

---

## 4. Paper Claim Traceability Matrix

| Paper Location | Claim / Metric | Source Script | Data Artifact |
|---|---|---|---|
| Table 3, Fig. 2a | 5-arm recall (`G3` 20/20, CP LB 86.1%), FP (`0/30`), latency (`12.37`/`50.75` ms) | `benchmarks/run_eval.py` | `recall_by_defect.csv`, `false_positives.csv`, `latency.csv` |
| Table 3 | AutoCAD `.dws` instrument reach (`0/20`) | `scripts/eval_autocad_dws.py` | `benchmarks/results/baseline_dws.csv` |
| Table 3, Fig. 2a--b | VLM refusal (`19/20`), rationale (`11/20`: `11/12` vs. `0/8`), FP (`17/30`) | `benchmarks/score_vlm.py` | `benchmarks/results/baseline_vlm_scored.csv` |
| Section 5.3 | Leave-one-out rule ablation (`-4` across 5 rules, `0` on `gb.dim_text`) | `benchmarks/run_eval.py` | `benchmarks/results/ablation_loo.csv` |
| Table 4, Fig. 2c | Cross-ecosystem (AutoCAD `15/15 PASS` vs. SolidWorks `0/2/13`) | `benchmarks/run_eval.py` | `benchmarks/results/cross_ecosystem.csv` |
| Table 5 | Binary-gate ablation (`13/15 = 86.7%` false passes) | `benchmarks/ablate_binary_gate.py` | `benchmarks/results/binary_gate_ablation.csv` |
| Table 6 | 23-point parameter sensitivity plateaus | `benchmarks/sweep_thresholds.py` | `benchmarks/results/threshold_sensitivity.csv` |
| Table 7 | `ISO_216_TIER1` generalization across 65 drawings | `benchmarks/eval_iso_profile.py` | `benchmarks/results/iso216_profile.csv` |
| Tables 8--9, Fig. 3b, Table S4 | 24 repair runs (`Pass@1`/`Pass@3`) and `+56`-pp `L2` reversal | `benchmarks/agent/collect.py`, `analyse_levels.py` | `benchmarks/agent/repair_all.csv`, `complex_repair_results.csv` |
| Section 3.1, 7.1 | 96 passing tests, 4,993 core LOC, 2,814 test LOC | `pytest -q`, `wc -l` | `src/**/*.py`, `tests/**/*.py` |

---

## 5. Offline vs. Commercial CAD Runtime Boundaries

All verification rules, benchmark evaluations, ablations, and tests run **100% offline** with zero commercial CAD installation required. Only regenerating the raw exports in `benchmarks/fixtures/real/` (`scripts/gen_acad_fixtures.py`) and `benchmarks/fixtures/real_sw/` (`scripts/batch_export_sw.py`) requires live Windows installations of AutoCAD 2025 and SolidWorks 2025 COM APIs; those exact unmodified exports are therefore committed directly in the repository and archived on Zenodo.
