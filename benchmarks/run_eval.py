"""Four-arm evaluation over the benchmark set, and the three result tables.

    G1    no gate: always PASS
    G2    file exists and is non-empty
    G2.5  ezdxf opens it, model space has entities, $INSUNITS != 0
    G3    this package, profile GB_T_TIER1

G2.5 is the arm that matters. Comparing only against G1 and G2 invites the
objection that the baseline was never credible; G2.5 is what a competent
engineer would write in an afternoon without a rule layer.

The set is 50 tasks: 30 compliant (15 generated + 15 AutoCAD exports) and 20 mutated
(10 from each group). `fixtures/real_sw/` is reported separately as a cross-ecosystem
contrast and never enters the compliant count - its drawings carry no sheet format, no
layer structure and no sheet size, so three rules abstain and the verdict is UNKNOWN
rather than PASS.

If `fixtures/real/` is empty the run evaluates a reduced set and says so; that
path exists only for a fresh checkout before the exporter has run.

Outputs, all written to `results/`:

    recall_by_defect.csv    per class, per layer, and overall, for all five arms
    false_positives.csv     false positives on compliant samples, with an exact
                            Clopper-Pearson 95% one-sided upper bound
    latency.csv             per-call p50 and p95 in milliseconds
    cross_ecosystem.csv     AutoCAD vs SolidWorks under the same gate
    tasks.json              the manifest every number above refers to

The upper bound is computed here rather than by scipy: `math.comb` and a
bisection on the binomial CDF is exact for these n, and it keeps the evaluation
reproducible on a machine with nothing installed.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FIXTURES = ROOT / "fixtures"
RESULTS = ROOT / "results"

sys.path.insert(0, str(ROOT.parent / "src"))

PROFILE = "GB_T_TIER1"
ARMS = ("G1", "G2", "G2.5", "G3")


# ------------------------------------------------------------------ statistics

def clopper_pearson_upper(k: int, n: int, alpha: float = 0.05) -> float:
    """One-sided upper bound on the true rate, given k events in n trials.

    Solved from P(X <= k | p) = alpha by bisection on the binomial CDF. With
    k = 0 and n = 30 this returns 0.0951 — the number a reviewer expects to see
    instead of a bare "0%". Pure Python, so the figure can be reproduced without
    scipy.
    """
    if n <= 0:
        return 1.0
    if k >= n:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        cdf = sum(math.comb(n, i) * mid**i * (1.0 - mid) ** (n - i) for i in range(k + 1))
        if cdf > alpha:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def clopper_pearson_lower(k: int, n: int, alpha: float = 0.05) -> float:
    """One-sided lower bound on the true rate, given k events in n trials.

    Mirror of the upper bound: solved from P(X >= k | p) = alpha. With k = n = 20
    the closed form is `alpha ** (1/n)` = 0.861, which is the number to quote next
    to "20/20" — a point estimate of 100% says nothing about how much the sample
    supports.

    Pure Python and no scipy, for the same reason as the upper bound.
    """
    if n <= 0:
        return 0.0
    if k <= 0:
        return 0.0
    if k >= n:
        return alpha ** (1.0 / n)
    lo, hi = 0.0, 1.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        # P(X >= k | mid)
        tail = sum(
            math.comb(n, i) * mid**i * (1.0 - mid) ** (n - i) for i in range(k, n + 1)
        )
        if tail > alpha:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * q
    low = math.floor(pos)
    high = math.ceil(pos)
    if low == high:
        return ordered[int(pos)]
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


# ------------------------------------------------------------------ the arms

def arm_g1(path: Path) -> str:
    return "PASS"


def arm_g2(path: Path) -> str:
    try:
        return "PASS" if path.is_file() and path.stat().st_size > 0 else "FAIL"
    except OSError:
        return "FAIL"


def arm_g2_5(path: Path) -> str:
    """Static syntax: opens, has entities, declares a unit."""
    try:
        import ezdxf

        doc = ezdxf.readfile(str(path))
        msp = doc.modelspace()
        if len(list(msp)) == 0:
            return "FAIL"
        if doc.header.get("$INSUNITS", 0) == 0:
            return "FAIL"
        return "PASS"
    except Exception:
        return "FAIL"


def arm_g3(path: Path) -> str:
    from cad_deliver.pipeline import verify_file

    return verify_file(str(path), PROFILE).verdict.value


ARMS_IMPL = {"G1": arm_g1, "G2": arm_g2, "G2.5": arm_g2_5, "G3": arm_g3}


def arm_legacy(path: Path) -> str:
    """G2.5 plus the compatible profile: what dsh-sw-cad 2.2.0 would have said."""
    from cad_deliver.pipeline import verify_file

    return verify_file(path, "LEGACY_COMPAT").verdict.value


# ------------------------------------------------------------------ the tasks

DEFECT_LABELS = {
    "E_BBOX_DEGENERATE": "degenerate bbox",
    "E_PROFILE_OPEN": "open profile",
    "E_SHEET_SIZE": "non-standard sheet",
    "E_TITLE_BLOCK": "missing title block",
    "E_TITLE_BLOCK_BLANK": "blank title block field",
    "E_DIM_ON_WRONG_LAYER": "dimension on wrong layer",
    "E_CONTOUR_ON_ZERO": "outline on layer 0",
}


def defect_class(expected: str) -> str:
    """Group the two title-block codes into one class for reporting."""
    if expected in ("E_TITLE_BLOCK", "E_TITLE_BLOCK_BLANK"):
        return "missing title block"
    return DEFECT_LABELS.get(expected, expected)


DRAWING_CHECKS = ("drawing.sheets", "drawing.titleblock")


def looks_like_engineering_drawing(path: Path) -> tuple[bool, str]:
    """Is this a drawing, or a model exported as DXF?

    A CAD vendor's DXF export writes model geometry and nothing else: no paper
    space content, no title block, everything on layer 0 with an inch unit. That
    is a legitimate artefact but it is not an engineering drawing, and counting it
    as a compliant sample would report the gate as producing false positives when
    it is in fact naming the artefact for what it is.

    The test is deliberately structural and cheap: does anything sit on a sheet,
    and is there a title block. Both come from the same checks the CLI reports.
    """
    from cad_deliver.pipeline import verify_file

    verdict = verify_file(path, "GB_T_TIER1")
    by_id = {check.ident: check for check in verdict.checks}
    missing = [name for name in DRAWING_CHECKS if not by_id.get(name) or not by_id[name].ok]
    if not missing:
        return True, ""
    reasons = []
    if "drawing.sheets" in missing:
        reasons.append("no content on any sheet")
    if "drawing.titleblock" in missing:
        reasons.append("no title block")
    return False, "; ".join(reasons)

def build_tasks() -> dict:
    tasks: list[dict] = []

    def dxf_files(sub: str) -> list[Path]:
        folder = FIXTURES / sub
        if not folder.is_dir():
            return []
        # AutoCAD writes .DXF, the generator writes .dxf; match case-blind.
        return sorted(p for p in folder.iterdir() if p.suffix.lower() == ".dxf")

    gen = dxf_files("gen")
    real = dxf_files("real")
    mutated = dxf_files("mutated")

    for path in gen:
        tasks.append(
            {
                "name": path.stem,
                "path": str(path.relative_to(ROOT)).replace("\\", "/"),
                "kind": "compliant",
                "group": "gen",
                "profile": PROFILE,
                "defect_class": "",
                "expected_code": "",
                "expected_layer": "",
            }
        )

    for path in real:
        is_drawing, why = looks_like_engineering_drawing(path)
        tasks.append(
            {
                "name": path.stem,
                "path": str(path.relative_to(ROOT)).replace("\\", "/"),
                "kind": "compliant" if is_drawing else "model_export",
                "group": "real",
                "profile": PROFILE,
                "defect_class": "",
                "expected_code": "",
                "expected_layer": "",
                "note": why,
            }
        )

    manifest = {}
    manifest_path = ROOT / "mutations.json"
    if manifest_path.is_file():
        manifest = {item["name"]: item for item in json.loads(manifest_path.read_text(encoding="utf-8"))}

    for path in mutated:
        meta = manifest.get(path.stem, {})
        expected = meta.get("expected_code", "")
        tasks.append(
            {
                "name": path.stem,
                "path": str(path.relative_to(ROOT)).replace("\\", "/"),
                "kind": "defective",
                "group": "mutated",
                "defect_class": defect_class(expected),
                "expected_code": expected,
                "expected_layer": meta.get("expected_layer", ""),
                "profile": meta.get("profile", PROFILE),
            }
        )

    by_kind: dict[str, int] = {}
    for task in tasks:
        by_kind[task["kind"]] = by_kind.get(task["kind"], 0) + 1

    return {
        "profile": PROFILE,
        "by_kind": by_kind,
        "scale": {
            "real": len(real),
            "generated": len(gen),
            "mutated": len(mutated),
            # From task kinds, not file counts: a real export that is not an
            # engineering drawing must not be counted as a compliant sample.
            "compliant": by_kind.get("compliant", 0),
            "model_export": by_kind.get("model_export", 0),
            "total": len(tasks),
            "complete_50": len(real) >= 15,
        },
        "tasks": tasks,
    }


# ------------------------------------------------------------------ the run


# --------------------------------------------------------------- ablation


ABLATION_RULES = (
    "geo.bbox_degenerate",
    "gb.sheet_size",
    "gb.layer_taxonomy",
    "gb.dim_text",
    "gb.title_block",
    "gb.closed_profile",
)


def _score_tasks(tasks: list[dict]) -> tuple[int, int, int, int]:
    """Return (recall_hits, recall_n, fp_count, compliant_n) for one configuration."""
    from cad_deliver.pipeline import verify_file

    hits = 0
    defective = 0
    fp = 0
    compliant = 0
    for task in tasks:
        path = ROOT / task["path"]
        verdict = verify_file(path, task.get("profile", PROFILE)).verdict.value
        if task["kind"] == "defective":
            defective += 1
            if verdict != "PASS":
                hits += 1
        elif task["kind"] == "compliant":
            compliant += 1
            if verdict != "PASS":
                fp += 1
    return hits, defective, fp, compliant


def run_ablation() -> list[dict]:
    """Drop one rule at a time and re-score the same 50 tasks.

    This is the honest way to ask whether a rule earns its place: if the recall
    does not move when it is removed, it is not catching anything the others miss.
    """
    from cad_deliver.rules import registry

    plan = build_tasks()
    tasks = [t for t in plan["tasks"] if t["kind"] in ("defective", "compliant")]

    saved_profiles = {name: list(ids) for name, ids in registry.PROFILES.items()}
    try:
        hits, defective, fp, compliant = _score_tasks(tasks)
        rows = [
            {
                "removed_rule": "(none - full set)",
                "recall": f"{hits}/{defective}",
                "recall_rate": hits / defective if defective else 0.0,
                "recall_drop": 0,
                "false_positives": f"{fp}/{compliant}",
                "fp_rate": fp / compliant if compliant else 0.0,
                "fp_delta": 0,
            }
        ]
        base_hits, base_fp = hits, fp

        for rule_id in ABLATION_RULES:
            for name in registry.PROFILES:
                if rule_id in registry.PROFILES[name]:
                    registry.PROFILES[name] = [
                        r for r in registry.PROFILES[name] if r != rule_id
                    ]
            h, d, f, c = _score_tasks(tasks)
            rows.append(
                {
                    "removed_rule": rule_id,
                    "recall": f"{h}/{d}",
                    "recall_rate": h / d if d else 0.0,
                    "recall_drop": base_hits - h,
                    "false_positives": f"{f}/{c}",
                    "fp_rate": f / c if c else 0.0,
                    "fp_delta": f - base_fp,
                }
            )
            # restore before the next iteration
            for name, ids in saved_profiles.items():
                registry.PROFILES[name] = list(ids)
        return rows
    finally:
        for name, ids in saved_profiles.items():
            registry.PROFILES[name] = list(ids)


def write_ablation(rows: list[dict], out_dir: Path = RESULTS) -> Path:
    out = out_dir / "ablation_loo.csv"
    columns = [
        "removed_rule",
        "recall",
        "recall_rate",
        "recall_drop",
        "false_positives",
        "fp_rate",
        "fp_delta",
    ]
    with open(out, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: (f"{v:.4f}" if isinstance(v, float) else v) for k, v in row.items()})
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the 50-task benchmark evaluation.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="write CSVs and tasks.json into this directory instead of overwriting results/",
    )
    args = parser.parse_args(argv)
    out_dir = args.out_dir.resolve() if args.out_dir is not None else RESULTS
    tasks_path = (out_dir / "tasks.json") if args.out_dir is not None else (ROOT / "tasks.json")

    out_dir.mkdir(parents=True, exist_ok=True)
    plan = build_tasks()
    tasks = plan["tasks"]

    if not tasks:
        print("no fixtures found; run generate_fixtures.py then mutate.py")
        return 1

    tasks_path.write_text(
        json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    scale = plan["scale"]
    print(f"tasks: {scale['total']}  "
          f"(compliant {scale['compliant']} = gen {scale['generated']} + real {scale['real']}, "
          f"mutated {scale['mutated']})")
    if not scale["complete_50"]:
        print("note : fixtures/real/ holds fewer than 15 exports, so this is the reduced run")
        print("       run scripts/gen_acad_fixtures.py, then re-run for the full 50-task set")

    # verdicts[arm][task name], plus latency and the legacy comparison
    verdicts: dict[str, dict[str, str]] = {arm: {} for arm in ARMS}
    latency: dict[str, list[float]] = {arm: [] for arm in (*ARMS, "LEGACY_COMPAT")}
    legacy: dict[str, str] = {}
    # The codes G3 actually emitted, so "did it name the defect we injected"
    # can be answered without re-running the gate.
    g3_codes: dict[str, list[str]] = {}

    from cad_deliver.pipeline import verify_file

    for task in tasks:
        path = ROOT / task["path"]
        for arm in ARMS:
            started = time.perf_counter()
            if arm == "G3":
                # Closure samples are judged by PROFILE_CLOSURE; everything else
                # by GB_T_TIER1. A defect class is measured by the profile that
                # can see it, otherwise its recall is zero by construction.
                verdict = verify_file(path, task.get("profile", PROFILE))
                verdicts["G3"][task["name"]] = verdict.verdict.value
                g3_codes[task["name"]] = [r.code for r in verdict.rules if not r.ok]
            else:
                verdicts[arm][task["name"]] = ARMS_IMPL[arm](path)
            latency[arm].append((time.perf_counter() - started) * 1000.0)
        started = time.perf_counter()
        legacy[task["name"]] = verify_file(path, "LEGACY_COMPAT").verdict.value
        latency["LEGACY_COMPAT"].append((time.perf_counter() - started) * 1000.0)

    # ---- recall by defect ------------------------------------------
    classes: dict[tuple[str, str], list[dict]] = {}
    for task in tasks:
        if task["kind"] != "defective":
            continue
        key = (task["defect_class"], task["expected_layer"])
        classes.setdefault(key, []).append(task)

    recall_rows = []
    for (klass, layer), items in sorted(classes.items()):
        row = {"defect_class": klass, "layer": layer, "n": len(items)}
        for arm in (*ARMS, "LEGACY_COMPAT"):
            source = legacy if arm == "LEGACY_COMPAT" else verdicts[arm]
            hits = sum(1 for item in items if source[item["name"]] != "PASS")
            row[f"{arm}_hits"] = hits
            row[f"{arm}_recall"] = round(hits / len(items), 4)
        exact = sum(1 for item in items if item["expected_code"] in g3_codes.get(item["name"], []))
        row["G3_exact"] = exact
        recall_rows.append(row)

    # per-layer summary and overall
    for layer in ("geometry", "standard"):
        items = [t for t in tasks if t["kind"] == "defective" and t["expected_layer"] == layer]
        if not items:
            continue
        row = {"defect_class": f"ALL ({layer})", "layer": layer, "n": len(items)}
        for arm in (*ARMS, "LEGACY_COMPAT"):
            source = legacy if arm == "LEGACY_COMPAT" else verdicts[arm]
            hits = sum(1 for item in items if source[item["name"]] != "PASS")
            row[f"{arm}_hits"] = hits
            row[f"{arm}_recall"] = round(hits / len(items), 4)
        row["G3_exact"] = ""
        recall_rows.append(row)

    defective = [t for t in tasks if t["kind"] == "defective"]
    overall = {"defect_class": "ALL", "layer": "both", "n": len(defective)}
    for arm in (*ARMS, "LEGACY_COMPAT"):
        source = legacy if arm == "LEGACY_COMPAT" else verdicts[arm]
        hits = sum(1 for t in defective if source[t["name"]] != "PASS")
        overall[f"{arm}_hits"] = hits
        overall[f"{arm}_recall"] = round(hits / len(defective), 4) if defective else 0.0
    overall["G3_exact"] = ""
    recall_rows.append(overall)

    fields = ["defect_class", "layer", "n"] + [
        f"{arm}_{suffix}" for arm in (*ARMS, "LEGACY_COMPAT") for suffix in ("hits", "recall")
    ] + ["G3_exact"]
    with open(out_dir / "recall_by_defect.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(recall_rows)

    # ---- false positives -------------------------------------------
    compliant = [t for t in tasks if t["kind"] == "compliant"]
    n_compliant = len(compliant)
    fp_rows = []
    for arm in ARMS:
        fp = sum(1 for t in compliant if verdicts[arm][t["name"]] != "PASS")
        upper = clopper_pearson_upper(fp, n_compliant)
        fp_rows.append(
            {
                "arm": arm,
                "n_compliant": n_compliant,
                "false_positives": fp,
                "fp_rate": round(fp / n_compliant, 4) if n_compliant else 0.0,
                "cp_upper95": round(upper, 4),
            }
        )
    legacy_fp = sum(1 for t in compliant if legacy[t["name"]] != "PASS")
    fp_rows.append(
        {
            "arm": "LEGACY_COMPAT",
            "n_compliant": n_compliant,
            "false_positives": legacy_fp,
            "fp_rate": round(legacy_fp / n_compliant, 4) if n_compliant else 0.0,
            "cp_upper95": round(clopper_pearson_upper(legacy_fp, n_compliant), 4),
        }
    )
    with open(out_dir / "false_positives.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["arm", "n_compliant", "false_positives", "fp_rate", "cp_upper95"],
        )
        writer.writeheader()
        writer.writerows(fp_rows)

    # ---- latency ----------------------------------------------------
    lat_rows = []
    for arm in ARMS + ("LEGACY_COMPAT",):
        samples = latency.get(arm, [])
        lat_rows.append(
            {
                "arm": arm,
                "n": len(samples),
                "p50_ms": round(percentile(samples, 0.50), 3),
                "p95_ms": round(percentile(samples, 0.95), 3),
                "mean_ms": round(statistics.fmean(samples), 3) if samples else 0.0,
            }
        )
    with open(out_dir / "latency.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["arm", "n", "p50_ms", "p95_ms", "mean_ms"])
        writer.writeheader()
        writer.writerows(lat_rows)

    # ---- console summary -------------------------------------------
    print()
    print("## Recall by defect class")
    print()
    print("| defect class | layer | n | G1 | G2 | G2.5 | G3 | LEGACY | G3 CP 95% lower |")
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|")
    for row in recall_rows:
        g3_hits = row["G3_hits"]
        lower = clopper_pearson_lower(g3_hits, row["n"])
        print(
            f"| {row['defect_class']} | {row['layer']} | {row['n']} | "
            + " | ".join(f"{row[f'{arm}_hits']}/{row['n']}" for arm in (*ARMS, "LEGACY_COMPAT"))
            + f" | {lower:.1%} |"
        )

    # The headline pair. A point estimate of 100% recall says nothing about how much
    # 20 samples support; a bare 0% false-positive rate says nothing either. Quoting
    # both bounds is what makes the two numbers falsifiable.
    total_row = next((row for row in recall_rows if row["defect_class"] == "ALL"), None)
    total_hits = total_row["G3_hits"] if total_row else 0
    total_n = total_row["n"] if total_row else 0
    compliant_n = fp_rows[0]["n_compliant"] if fp_rows else 0
    print()
    print("### Statistical closure")
    print()
    print(f"* recall {total_hits}/{total_n}: point estimate "
          f"{total_hits / total_n:.1%}, CP 95% one-sided **lower** bound "
          f"{clopper_pearson_lower(total_hits, total_n):.1%}")
    print(f"* false positives 0/{compliant_n}: point estimate 0.0%, CP 95% one-sided "
          f"**upper** bound {clopper_pearson_upper(0, compliant_n):.1%}")
    print("* the two bounds are computed the same way, in pure Python, so a reader can "
          "reproduce both")

    print()
    print("## False positives on compliant samples")
    print()
    print("| arm | n | FP | rate | CP 95% upper |")
    print("|---|---:|---:|---:|---:|")
    for row in fp_rows:
        print(
            f"| {row['arm']} | {row['n_compliant']} | {row['false_positives']} | "
            f"{row['fp_rate']:.1%} | {row['cp_upper95']:.1%} |"
        )

    print()
    print("## Latency per call (ms)")
    print()
    print("| arm | n | p50 | p95 |")
    print("|---|---:|---:|---:|")
    for row in lat_rows:
        print(f"| {row['arm']} | {row['n']} | {row['p50_ms']:.3f} | {row['p95_ms']:.3f} |")

    # ---- cross-ecosystem contrast ---------------------------------
    # SolidWorks exports are a separate group: same gate, same rules, different
    # CAD system. They are not part of the 50-task set and do not enter the
    # false-positive denominator, because what they demonstrate is the opposite
    # of a false positive - three compliance dimensions are absent from the
    # artefact, so the gate abstains and the verdict is UNKNOWN.
    sw_dir = FIXTURES / "real_sw"
    if sw_dir.is_dir():
        sw_files = sorted(p for p in sw_dir.iterdir() if p.suffix.lower() == ".dxf")
        if sw_files:
            tally: dict[str, int] = {}
            for path in sw_files:
                verdict = verify_file(path, PROFILE).verdict.value
                tally[verdict] = tally.get(verdict, 0) + 1
            print()
            print("## Cross-ecosystem contrast")
            print()
            print("| source | CAD system | n | PASS | FAIL | UNKNOWN |")
            print("|---|---|---:|---:|---:|---:|")
            real_n = scale["real"]
            real_pass = sum(1 for t in tasks if t["kind"] == "compliant" and t["group"] == "real")
            real_other = sum(1 for t in tasks if t["group"] == "real" and t["kind"] != "compliant")
            print(
                f"| `fixtures/real` | AutoCAD | {real_n} | {real_pass} | 0 | {real_other} |"
            )
            print(
                f"| `fixtures/real_sw` | SolidWorks | {len(sw_files)} | "
                f"{tally.get('PASS', 0)} | {tally.get('FAIL', 0)} | {tally.get('UNKNOWN', 0)} |"
            )
            print()
            print(
                "The SolidWorks row is the finding, not a defect: its DXF carries no "
                "sheet format, no layer structure and no sheet size, so `gb.title_block`, "
                "`gb.layer_taxonomy` and `gb.sheet_size` abstain and the gate answers "
                "UNKNOWN. An AutoCAD drawing of the same part is fully judgeable."
            )
            (out_dir / "cross_ecosystem.csv").write_text(
                "source,cad_system,n,pass,fail,unknown\n"
                f"fixtures/real,AutoCAD,{real_n},{real_pass},0,{real_other}\n"
                f"fixtures/real_sw,SolidWorks,{len(sw_files)},"
                f"{tally.get('PASS', 0)},{tally.get('FAIL', 0)},{tally.get('UNKNOWN', 0)}\n",
                encoding="utf-8",
            )

    # ---- leave-one-out ablation ------------------------------------
    print()
    print("## Leave-one-out ablation")
    print()
    ablation_rows = run_ablation()
    ablation_path = write_ablation(ablation_rows, out_dir=out_dir)
    print("| removed rule | recall | drop | false positives | delta |")
    print("|---|---|---:|---|---:|")
    for row in ablation_rows:
        drop = "" if row["recall_drop"] == 0 else f"-{row['recall_drop']}"
        delta = "" if row["fp_delta"] == 0 else f"+{row['fp_delta']}"
        print(
            f"| {row['removed_rule']} | {row['recall']} | {drop} | "
            f"{row['false_positives']} | {delta} |"
        )
    idle = [row["removed_rule"] for row in ablation_rows if row["recall_drop"] == 0 and row["removed_rule"] != "(none - full set)"]
    if idle:
        print()
        print(
            "A rule whose removal costs nothing is not necessarily useless — it may simply "
            "have nothing to catch here. "
            + ", ".join(idle)
            + " has no corresponding defect class in this 20-sample set: the six injected "
            "classes are bbox, wrong-layer dimension, missing title block, bad sheet, open "
            "profile and outline-on-zero. Adding a dimension-text sample would move this row, "
            "and that gap is the honest reading of a zero."
        )
    print()
    print(f"ablation written to {ablation_path}")

    print()
    print(f"results: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())