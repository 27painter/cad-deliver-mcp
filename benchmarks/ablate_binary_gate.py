"""Binary-gate vs. three-state gate ablation over the cross-ecosystem suite.

Maps ``UNKNOWN`` to ``PASS`` (removing ``CRITICAL_RULES`` and ``BLOCKED``-to-``UNKNOWN``
escalation while keeping explicit ``FAIL`` errors) across all 15 AutoCAD 2025 exports
(``fixtures/real/``) and 15 SolidWorks 2025 exports (``fixtures/real_sw/``) under
``GB_T_TIER1``.

Writes exclusively to ``benchmarks/results/binary_gate_ablation.csv``.
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FIXTURES = ROOT / "fixtures"
OUT_CSV = ROOT / "results" / "binary_gate_ablation.csv"

sys.path.insert(0, str(ROOT.parent / "src"))

from cad_deliver.pipeline import CRITICAL_RULES, verify_file  # noqa: E402


def _dxf_files(sub: str) -> list[Path]:
    folder = FIXTURES / sub
    return sorted(p for p in folder.iterdir() if p.suffix.lower() == ".dxf")


def main() -> None:
    rows: list[dict[str, str | int]] = []
    groups = [
        ("AutoCAD_2025", "fixtures/real", _dxf_files("real")),
        ("SolidWorks_2025", "fixtures/real_sw", _dxf_files("real_sw")),
    ]

    for cad_system, source_dir, paths in groups:
        for path in paths:
            fv = verify_file(str(path), profile="GB_T_TIER1")
            three_state = fv.verdict.value.upper()
            binary = "FAIL" if (fv.crashed or fv.errors) else "PASS"

            abstained = [r.rule_id for r in fv.rules if not r.applicable]
            critical_abs = [rid for rid in abstained if rid in CRITICAL_RULES]
            error_codes = [
                *(c.ident for c in fv.errors if hasattr(c, "ident")),
                *(r.code for r in fv.errors if hasattr(r, "code")),
            ]
            false_pass = int(three_state == "UNKNOWN" and binary == "PASS")

            rows.append(
                {
                    "cad_system": cad_system,
                    "source_dir": source_dir,
                    "sample_id": path.name,
                    "three_state_verdict": three_state,
                    "binary_verdict": binary,
                    "false_pass_under_binary": false_pass,
                    "abstained_count": len(abstained),
                    "critical_abstained_count": len(critical_abs),
                    "abstained_rules": ";".join(abstained),
                    "critical_abstained": ";".join(critical_abs),
                    "error_codes": ";".join(error_codes),
                }
            )

    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "cad_system",
        "source_dir",
        "sample_id",
        "three_state_verdict",
        "binary_verdict",
        "false_pass_under_binary",
        "abstained_count",
        "critical_abstained_count",
        "abstained_rules",
        "critical_abstained",
        "error_codes",
    ]
    with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"Wrote {len(rows)} rows to {OUT_CSV}")
    for cad_system, _, _ in groups:
        sub = [r for r in rows if r["cad_system"] == cad_system]
        n = len(sub)
        ts_counts = {
            k: sum(1 for r in sub if r["three_state_verdict"] == k)
            for k in ("PASS", "FAIL", "UNKNOWN")
        }
        bin_counts = {
            k: sum(1 for r in sub if r["binary_verdict"] == k)
            for k in ("PASS", "FAIL")
        }
        fp = sum(int(r["false_pass_under_binary"]) for r in sub)
        print(
            f"{cad_system} (n={n}): three_state={ts_counts}, "
            f"binary={bin_counts}, false_passes_under_binary={fp} ({fp/n:.1%})"
        )


if __name__ == "__main__":
    main()
