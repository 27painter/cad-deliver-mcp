"""Read-only threshold sensitivity sweeps across three calibrated rule parameters.

Sweeps in memory (without modifying ``src/`` files or existing benchmark outputs):
1. ``gb.sheet_size``: ``SHEET_TOLERANCE_MM`` (nominal 2.0 mm) over [0.5 .. 20.0] mm
2. ``gb.dim_text``: ``DIM_RELATIVE_TOLERANCE`` (nominal 0.002 = 0.2%) over [0.0005 .. 0.05]
3. ``gb.closed_profile``: ``JOIN_TOLERANCE_MM`` (nominal 0.01 mm) over [0.001 .. 1.0] mm

Writes exclusively to ``benchmarks/results/threshold_sensitivity.csv``.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FIXTURES = ROOT / "fixtures"
COMPLEX_FIXTURES = ROOT / "agent" / "complex_fixtures"
OUT_CSV = ROOT / "results" / "threshold_sensitivity.csv"

sys.path.insert(0, str(ROOT.parent / "src"))

import cad_deliver.core as core_mod  # noqa: E402
import cad_deliver.geometry.dxf_checks as dxf_checks_mod  # noqa: E402
import cad_deliver.geometry.topology as topology_mod  # noqa: E402
import cad_deliver.models as models_mod  # noqa: E402
import cad_deliver.parsers.dxf as dxf_parser_mod  # noqa: E402
import cad_deliver.rules.gb.dim_text as dim_text_mod  # noqa: E402
import cad_deliver.rules.gb.sheet_size as sheet_size_mod  # noqa: E402
from cad_deliver.models import Verdict  # noqa: E402
from cad_deliver.pipeline import verify_file  # noqa: E402


def _dxf_files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.suffix.lower() == ".dxf")


def _rule_codes(fv) -> set[str]:
    return {r.code for r in fv.rules if not r.ok and r.applicable}


def sweep_sheet_tolerance(compliant: list[Path], sheet_muts: list[Path]) -> list[dict]:
    orig_core = core_mod.SHEET_TOLERANCE_MM
    orig_rule = sheet_size_mod.SHEET_TOLERANCE_MM
    orig_dxf = dxf_checks_mod.SHEET_TOLERANCE_MM
    values = [0.5, 1.0, 1.5, 2.0, 3.0, 5.0, 10.0, 20.0]
    rows: list[dict] = []
    try:
        for val in values:
            core_mod.SHEET_TOLERANCE_MM = val
            sheet_size_mod.SHEET_TOLERANCE_MM = val
            dxf_checks_mod.SHEET_TOLERANCE_MM = val

            rule_det = 0
            for p in sheet_muts:
                fv = verify_file(str(p), "GB_T_TIER1")
                if "E_SHEET_SIZE" in _rule_codes(fv):
                    rule_det += 1

            rule_fp = 0
            overall_fp = 0
            for p in compliant:
                fv = verify_file(str(p), "GB_T_TIER1")
                if _rule_codes(fv):
                    rule_fp += 1
                if fv.verdict is not Verdict.PASS:
                    overall_fp += 1

            rows.append(
                {
                    "rule_id": "gb.sheet_size",
                    "parameter": "SHEET_TOLERANCE_MM",
                    "unit": "mm",
                    "value": f"{val:g}",
                    "is_nominal": int(abs(val - 2.0) < 1e-12),
                    "eval_set": "main_30_compliant_vs_4_mut_sheet",
                    "target_defects_n": len(sheet_muts),
                    "target_detected": rule_det,
                    "target_recall_pct": f"{100.0 * rule_det / len(sheet_muts):.1f}",
                    "non_target_or_compliant_n": len(compliant),
                    "false_positives": rule_fp,
                    "false_positive_pct": f"{100.0 * rule_fp / len(compliant):.1f}",
                    "overall_non_pass": overall_fp,
                    "notes": "400x280 mm defects vs. 30 compliant (incl. gen_11/12/14 at +/-1.5 mm)",
                }
            )
    finally:
        core_mod.SHEET_TOLERANCE_MM = orig_core
        sheet_size_mod.SHEET_TOLERANCE_MM = orig_rule
        dxf_checks_mod.SHEET_TOLERANCE_MM = orig_dxf
    return rows


def sweep_dim_text_tolerance(
    compliant: list[Path],
    real_sw: list[Path],
    complex_dim_def: list[Path],
    complex_dim_ok: list[Path],
) -> list[dict]:
    orig_models = models_mod.DIM_RELATIVE_TOLERANCE
    orig_rule = dim_text_mod.RELATIVE_TOLERANCE
    values = [0.0005, 0.001, 0.002, 0.003, 0.005, 0.01, 0.05]
    rows: list[dict] = []
    try:
        for val in values:
            models_mod.DIM_RELATIVE_TOLERANCE = val
            dim_text_mod.RELATIVE_TOLERANCE = val

            comp_fp = 0
            for p in compliant:
                fv = verify_file(str(p), "GB_T_TIER1")
                if "E_DIM_TEXT_MISMATCH" in _rule_codes(fv):
                    comp_fp += 1

            c_det = 0
            for p in complex_dim_def:
                fv = verify_file(str(p), "GB_T_TIER1")
                if "E_DIM_TEXT_MISMATCH" in _rule_codes(fv):
                    c_det += 1

            c_fp = 0
            for p in complex_dim_ok:
                fv = verify_file(str(p), "GB_T_TIER1")
                if "E_DIM_TEXT_MISMATCH" in _rule_codes(fv):
                    c_fp += 1

            sw_det = 0
            sw_names = []
            for p in real_sw:
                fv = verify_file(str(p), "GB_T_TIER1")
                if "E_DIM_TEXT_MISMATCH" in _rule_codes(fv):
                    sw_det += 1
                    sw_names.append(p.stem)

            rows.append(
                {
                    "rule_id": "gb.dim_text",
                    "parameter": "DIM_RELATIVE_TOLERANCE",
                    "unit": "ratio",
                    "value": f"{val:g}",
                    "is_nominal": int(abs(val - 0.002) < 1e-12),
                    "eval_set": "main_30_compliant_plus_6_complex_plus_15_sw",
                    "target_defects_n": len(complex_dim_def),
                    "target_detected": c_det,
                    "target_recall_pct": f"{100.0 * c_det / len(complex_dim_def):.1f}",
                    "non_target_or_compliant_n": len(compliant) + len(complex_dim_ok),
                    "false_positives": comp_fp + c_fp,
                    "false_positive_pct": f"{100.0 * (comp_fp + c_fp) / (len(compliant) + len(complex_dim_ok)):.1f}",
                    "overall_non_pass": sw_det,
                    "notes": (
                        f"complex +0.3% dim_text det={c_det}/{len(complex_dim_def)}, "
                        f"compliant FP={comp_fp}/{len(compliant)}, complex_non_dim FP={c_fp}/{len(complex_dim_ok)}, "
                        f"real_sw E_DIM_TEXT_MISMATCH={sw_det}/{len(real_sw)} ({'+'.join(sw_names) or 'none'})"
                    ),
                }
            )
    finally:
        models_mod.DIM_RELATIVE_TOLERANCE = orig_models
        dim_text_mod.RELATIVE_TOLERANCE = orig_rule
    return rows


def sweep_join_tolerance(
    gen_compliant: list[Path],
    profile_muts: list[Path],
    complex_open: list[Path],
    complex_closed: list[Path],
) -> list[dict]:
    orig_topo_const = topology_mod.JOIN_TOLERANCE_MM
    orig_topo_defaults = topology_mod.analyse.__defaults__
    orig_dxf_const = dxf_parser_mod.JOIN_TOLERANCE_MM
    orig_dxf_defaults = dxf_parser_mod._close.__defaults__
    values = [0.001, 0.005, 0.01, 0.015, 0.02, 0.05, 0.1, 1.0]
    rows: list[dict] = []
    try:
        for val in values:
            topology_mod.JOIN_TOLERANCE_MM = val
            topology_mod.analyse.__defaults__ = (val,)
            dxf_parser_mod.JOIN_TOLERANCE_MM = val
            dxf_parser_mod._close.__defaults__ = (val,)

            mut_det = 0
            for p in profile_muts:
                fv = verify_file(str(p), "PROFILE_CLOSURE")
                if "E_PROFILE_OPEN" in _rule_codes(fv):
                    mut_det += 1

            gen_fp = 0
            for p in gen_compliant:
                fv = verify_file(str(p), "PROFILE_CLOSURE")
                if "E_PROFILE_OPEN" in _rule_codes(fv) or fv.verdict is Verdict.UNKNOWN:
                    gen_fp += 1

            c_open_det = 0
            for p in complex_open:
                fv = verify_file(str(p), "PROFILE_CLOSURE")
                if "E_PROFILE_OPEN" in _rule_codes(fv):
                    c_open_det += 1

            c_closed_fp = 0
            for p in complex_closed:
                fv = verify_file(str(p), "PROFILE_CLOSURE")
                if "E_PROFILE_OPEN" in _rule_codes(fv) or fv.verdict is Verdict.UNKNOWN:
                    c_closed_fp += 1

            total_def_n = len(profile_muts) + len(complex_open)
            total_def_det = mut_det + c_open_det
            total_ok_n = len(gen_compliant) + len(complex_closed)
            total_ok_fp = gen_fp + c_closed_fp

            rows.append(
                {
                    "rule_id": "gb.closed_profile",
                    "parameter": "JOIN_TOLERANCE_MM",
                    "unit": "mm",
                    "value": f"{val:g}",
                    "is_nominal": int(abs(val - 0.01) < 1e-12),
                    "eval_set": "15_gen_plus_4_mut_open_plus_6_complex",
                    "target_defects_n": total_def_n,
                    "target_detected": total_def_det,
                    "target_recall_pct": f"{100.0 * total_def_det / total_def_n:.1f}",
                    "non_target_or_compliant_n": total_ok_n,
                    "false_positives": total_ok_fp,
                    "false_positive_pct": f"{100.0 * total_ok_fp / total_ok_n:.1f}",
                    "overall_non_pass": total_ok_fp,
                    "notes": (
                        f"mut_05-08 det={mut_det}/{len(profile_muts)}, "
                        f"complex_open (0.02mm gap) det={c_open_det}/{len(complex_open)}, "
                        f"gen_FP={gen_fp}/{len(gen_compliant)}, "
                        f"complex_closed_FP={c_closed_fp}/{len(complex_closed)}"
                    ),
                }
            )
    finally:
        topology_mod.JOIN_TOLERANCE_MM = orig_topo_const
        topology_mod.analyse.__defaults__ = orig_topo_defaults
        dxf_parser_mod.JOIN_TOLERANCE_MM = orig_dxf_const
        dxf_parser_mod._close.__defaults__ = orig_dxf_defaults
    return rows


def main() -> None:
    real = _dxf_files(FIXTURES / "real")
    gen = _dxf_files(FIXTURES / "gen")
    compliant = real + gen
    real_sw = _dxf_files(FIXTURES / "real_sw")

    tasks = json.loads((ROOT / "tasks.json").read_text(encoding="utf-8"))["tasks"]
    sheet_muts = [
        ROOT / t["path"] for t in tasks if t.get("expected_code") == "E_SHEET_SIZE"
    ]
    profile_muts = [
        ROOT / t["path"] for t in tasks if t.get("expected_code") == "E_PROFILE_OPEN"
    ]

    complex_all = _dxf_files(COMPLEX_FIXTURES)
    complex_dim_def = [
        p for p in complex_all if p.stem in ("complex_03_dim_text", "complex_06_all_four")
    ]
    complex_dim_ok = [p for p in complex_all if p not in complex_dim_def]

    complex_open = [
        p
        for p in complex_all
        if p.stem in ("complex_01_profile_open", "complex_05_two_defects", "complex_06_all_four")
    ]
    complex_closed = [p for p in complex_all if p not in complex_open]

    rows: list[dict] = []
    rows.extend(sweep_sheet_tolerance(compliant, sheet_muts))
    rows.extend(sweep_dim_text_tolerance(compliant, real_sw, complex_dim_def, complex_dim_ok))
    rows.extend(sweep_join_tolerance(gen, profile_muts, complex_open, complex_closed))

    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "rule_id",
        "parameter",
        "unit",
        "value",
        "is_nominal",
        "eval_set",
        "target_defects_n",
        "target_detected",
        "target_recall_pct",
        "non_target_or_compliant_n",
        "false_positives",
        "false_positive_pct",
        "overall_non_pass",
        "notes",
    ]
    with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"Wrote {len(rows)} rows to {OUT_CSV}")
    for r in rows:
        nom = "*" if r["is_nominal"] else " "
        print(
            f"{nom} {r['rule_id']:18s} {r['parameter']:24s} = {r['value']:>6s} {r['unit']:5s} | "
            f"det={r['target_detected']}/{r['target_defects_n']} ({r['target_recall_pct']}%) | "
            f"FP={r['false_positives']}/{r['non_target_or_compliant_n']} ({r['false_positive_pct']}%) | {r['notes']}"
        )


if __name__ == "__main__":
    main()
