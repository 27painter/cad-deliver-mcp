"""Cross-standard generalization check under ``ISO_216_TIER1`` across all 65 drawings.

Runs the unchanged ``gb.sheet_size`` rule via the declarative ``ISO_216_TIER1``
profile over:
- 15 AutoCAD 2025 compliant drawings (``fixtures/real/``)
- 15 programmatic compliant drawings (``fixtures/gen/``)
- 20 single-defect mutated drawings (``fixtures/mutated/``, separating 4 ``E_SHEET_SIZE`` vs. 16 non-sheet defects)
- 15 SolidWorks 2025 cross-ecosystem exports (``fixtures/real_sw/``)

Writes exclusively to ``benchmarks/results/iso216_profile.csv``.
"""

from __future__ import annotations

import csv
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FIXTURES = ROOT / "fixtures"
OUT_CSV = ROOT / "results" / "iso216_profile.csv"

sys.path.insert(0, str(ROOT.parent / "src"))

from cad_deliver.pipeline import verify_file  # noqa: E402


def _dxf_files(sub: str) -> list[Path]:
    folder = FIXTURES / sub
    return sorted(p for p in folder.iterdir() if p.suffix.lower() == ".dxf")


def main() -> None:
    tasks = json.loads((ROOT / "tasks.json").read_text(encoding="utf-8"))["tasks"]
    expected_by_name = {t["name"]: t.get("expected_code", "") for t in tasks}

    groups = [
        ("real_autocad", _dxf_files("real")),
        ("gen_compliant", _dxf_files("gen")),
        ("mutated", _dxf_files("mutated")),
        ("real_sw", _dxf_files("real_sw")),
    ]

    rows: list[dict[str, str]] = []
    for group_name, paths in groups:
        for path in paths:
            fv = verify_file(str(path), profile="ISO_216_TIER1")
            exp = expected_by_name.get(path.stem, "")
            subgroup = group_name
            if group_name == "mutated":
                subgroup = "mutated_sheet_size" if exp == "E_SHEET_SIZE" else "mutated_other_defect"

            codes = [r.code for r in fv.rules if not r.ok and r.applicable]
            abstained = [r.rule_id for r in fv.rules if not r.applicable]

            rows.append(
                {
                    "group": group_name,
                    "subgroup": subgroup,
                    "sample_id": path.name,
                    "expected_main_code": exp,
                    "verdict": fv.verdict.value.upper(),
                    "triggered_codes": ";".join(codes),
                    "abstained_rules": ";".join(abstained),
                }
            )

    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "group",
        "subgroup",
        "sample_id",
        "expected_main_code",
        "verdict",
        "triggered_codes",
        "abstained_rules",
    ]
    with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"Wrote {len(rows)} rows to {OUT_CSV}")
    for sg in (
        "real_autocad",
        "gen_compliant",
        "mutated_sheet_size",
        "mutated_other_defect",
        "real_sw",
    ):
        sub = [r for r in rows if r["subgroup"] == sg]
        cnt = Counter(r["verdict"] for r in sub)
        print(f"  {sg:22s} (n={len(sub):2d}): {dict(cnt)}")


if __name__ == "__main__":
    main()
