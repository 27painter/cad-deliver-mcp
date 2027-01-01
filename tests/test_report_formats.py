"""Tests for multi-format stdout rendering (SARIF 2.1.0, GitHub annotations, JUnit, JSON)."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import jsonschema

from cad_deliver import cli, pipeline, report_formats

SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "sarif-schema-2.1.0.json"
SARIF_SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _run_cli_capture(argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli.main(argv)
    return code, buf.getvalue()


def _expected_finding_counts(report: dict) -> tuple[int, int, int]:
    """Count (fail, warning, unknown) findings directly from a report dict."""
    files = report.get("files", [])
    has_checked = any(f.get("kind") != "other" for f in files)
    active_files = [
        f
        for f in files
        if not (f.get("kind") == "other" and has_checked and not f.get("checks"))
    ]
    by_base: dict[str, str] = {}
    for f in active_files:
        by_base.setdefault(Path(f["path"]).name, f["path"])
    for f in files:
        by_base.setdefault(Path(f["path"]).name, f["path"])

    rules_by_path: dict[str, list[dict]] = {}
    for r in report.get("rules", []):
        rules_by_path.setdefault(by_base.get(r.get("file", ""), r.get("file", "")), []).append(r)

    fails = warns = unknowns = 0
    for f in active_files:
        for c in f.get("checks", []):
            if c.get("ok"):
                continue
            sev = c.get("severity")
            if sev == "warning":
                warns += 1
            elif sev == "blocked":
                unknowns += 1
            else:
                fails += 1
        frules = rules_by_path.get(f["path"], [])
        all_abs = bool(frules) and all(not r.get("applicable", True) for r in frules)
        for r in frules:
            if r.get("applicable", True):
                if r.get("ok"):
                    continue
                sev = r.get("severity")
                if sev == "warning":
                    warns += 1
                elif sev == "blocked":
                    unknowns += 1
                else:
                    fails += 1
            elif r.get("rule") in pipeline.CRITICAL_RULES or all_abs:
                unknowns += 1

    fails += len(report.get("missing", []))
    if not files and report.get("verdict") == "fail":
        fails += 1
    return fails, warns, unknowns


def _validate_sarif(sarif_doc: dict) -> None:
    jsonschema.validate(instance=sarif_doc, schema=SARIF_SCHEMA)
    assert sarif_doc["$schema"] == report_formats.SARIF_SCHEMA_URI
    assert sarif_doc["version"] == "2.1.0"
    run = sarif_doc["runs"][0]
    driver = run["tool"]["driver"]
    assert driver["name"] == "cad-deliver-mcp"
    rule_ids = {r["id"] for r in driver["rules"]}
    assert len(rule_ids) == len(driver["rules"]), "duplicate rule ids in SARIF driver.rules"
    for res in run["results"]:
        assert res["ruleId"] in rule_ids, f"result ruleId {res['ruleId']!r} missing from driver.rules"
        assert driver["rules"][res["ruleIndex"]]["id"] == res["ruleId"]


def test_real_and_real_sw_all_five_formats_consistent():
    cases = [
        (ROOT / "benchmarks" / "fixtures" / "real", 0, "pass", (15, 0, 0)),
        (ROOT / "benchmarks" / "fixtures" / "real_sw", 1, "fail", (15, 2, 13)),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        for folder, expected_exit, expected_verdict, expected_junit in cases:
            deliveries: dict[str, dict] = {}
            outputs: dict[str, str] = {}
            for fmt in ("tty", "json", "sarif", "junit", "github"):
                out_file = tmp_path / f"{folder.name}_{fmt}.json"
                code, stdout = _run_cli_capture(
                    [str(folder), "--profile", "GB_T_TIER1", "--out", str(out_file), "--format", fmt]
                )
                assert code == expected_exit, f"{folder.name} {fmt}: expected exit {expected_exit}, got {code}"
                rep = json.loads(out_file.read_text(encoding="utf-8"))
                assert rep["verdict"] == expected_verdict
                deliveries[fmt] = rep
                outputs[fmt] = stdout

            # delivery.json verdict & counts identical across all formats
            base = deliveries["tty"]
            exp_fail, exp_warn, exp_unknown = _expected_finding_counts(base)
            for fmt, rep in deliveries.items():
                assert rep["verdict"] == base["verdict"], fmt
                assert rep["counts"] == base["counts"], fmt
                assert rep["missing"] == base["missing"], fmt
                assert len(rep["rules"]) == len(base["rules"]), fmt

            # JSON stdout matches delivery.json
            json_stdout = json.loads(outputs["json"])
            assert json_stdout["verdict"] == base["verdict"]
            assert json_stdout["counts"] == base["counts"]

            # SARIF validation + counts
            sarif = json.loads(outputs["sarif"])
            _validate_sarif(sarif)
            run = sarif["runs"][0]
            assert run["properties"]["verdict"] == expected_verdict
            assert run["properties"]["counts"] == base["counts"]
            results = run["results"]
            sarif_fail = sum(1 for r in results if r["properties"]["verdict"] == "FAIL")
            sarif_warn = sum(1 for r in results if r["properties"]["verdict"] == "WARNING")
            sarif_unk = sum(1 for r in results if r["properties"]["verdict"] == "UNKNOWN")
            assert (sarif_fail, sarif_warn, sarif_unk) == (exp_fail, exp_warn, exp_unknown)
            assert all(r["level"] == "error" for r in results if r["properties"]["verdict"] in ("FAIL", "UNKNOWN"))
            assert all(r["level"] == "warning" for r in results if r["properties"]["verdict"] == "WARNING")

            if folder.name == "real_sw":
                dim_results = [r for r in results if r["ruleId"] == "E_DIM_TEXT_MISMATCH"]
                assert dim_results, "expected E_DIM_TEXT_MISMATCH in real_sw SARIF output"
                loc_lists = dim_results[0]["locations"][0]["logicalLocations"]
                assert any("D4" in loc["name"] or "D4" in loc["fullyQualifiedName"] for loc in loc_lists), loc_lists

            # GitHub annotations: 1 line per finding, no fake line=, matching levels
            gh_lines = [line for line in outputs["github"].splitlines() if line]
            assert len(gh_lines) == len(results)
            assert all("line=" not in line for line in gh_lines)
            gh_err = sum(1 for line in gh_lines if line.startswith("::error "))
            gh_warn = sum(1 for line in gh_lines if line.startswith("::warning "))
            assert gh_err == exp_fail + exp_unknown
            assert gh_warn == exp_warn

            # JUnit XML: valid, skipped=0, exact tests/failures/errors
            root_el = ET.fromstring(outputs["junit"])
            assert root_el.tag == "testsuite"
            exp_tests, exp_jfail, exp_jerr = expected_junit
            assert int(root_el.attrib["tests"]) == exp_tests
            assert int(root_el.attrib["failures"]) == exp_jfail
            assert int(root_el.attrib["errors"]) == exp_jerr
            assert root_el.attrib["skipped"] == "0"
            assert len(root_el.findall(".//skipped")) == 0
            assert len(root_el.findall(".//failure")) == exp_jfail
            assert len(root_el.findall(".//error")) == exp_jerr


def test_blocked_and_unknown_semantics():
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        corrupt_dxf = tmp_path / "corrupt.dxf"
        corrupt_dxf.write_bytes(b"NOT A DXF AT ALL\n" + b"x" * 3000)
        notes_txt = tmp_path / "notes.txt"
        notes_txt.write_text("unsupported file\n", encoding="utf-8")
        sw_part1 = ROOT / "benchmarks" / "fixtures" / "real_sw" / "part-001.dxf"

        for target, expected_rule_hint in (
            (sw_part1, "gb.title_block"),
            (corrupt_dxf, "dxf.parsed"),
            (notes_txt, "file.kind"),
        ):
            for fmt in ("tty", "json", "sarif", "junit", "github"):
                out_file = tmp_path / f"{target.stem}_{fmt}.json"
                code, stdout = _run_cli_capture(
                    [str(target), "--profile", "GB_T_TIER1", "--out", str(out_file), "--format", fmt]
                )
                assert code == 2, f"{target.name} {fmt}: expected exit 2, got {code}"
                rep = json.loads(out_file.read_text(encoding="utf-8"))
                assert rep["verdict"] == "unknown"

                if fmt == "sarif":
                    sarif = json.loads(stdout)
                    _validate_sarif(sarif)
                    run = sarif["runs"][0]
                    unk_results = [r for r in run["results"] if r["ruleId"] == expected_rule_hint]
                    assert unk_results, f"expected {expected_rule_hint} in SARIF for {target.name}"
                    for res in unk_results:
                        assert res["level"] == "error", "BLOCKED/UNKNOWN must never map to note"
                        assert res["properties"]["verdict"] == "UNKNOWN"
                        assert res["properties"]["blocked"] is True
                    rule_desc = next(r for r in run["tool"]["driver"]["rules"] if r["id"] == expected_rule_hint)
                    assert rule_desc["defaultConfiguration"]["level"] == "error"
                    assert "UNKNOWN is not a pass" in rule_desc["fullDescription"]["text"]

                elif fmt == "github":
                    err_lines = [line for line in stdout.splitlines() if line.startswith("::error ")]
                    assert err_lines, f"expected ::error in GitHub annotations for {target.name}"
                    assert any("UNKNOWN" in line for line in err_lines)
                    assert all("line=" not in line for line in err_lines)

                elif fmt == "junit":
                    root_el = ET.fromstring(stdout)
                    assert root_el.attrib["skipped"] == "0"
                    assert len(root_el.findall(".//skipped")) == 0
                    errs = root_el.findall(".//error")
                    assert len(errs) == 1
                    assert errs[0].attrib["type"] == "UNKNOWN"


def test_json_alias_and_quiet_flag_and_conflict():
    acad_file = ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)

        out_alias = tmp_path / "alias.json"
        code_alias, stdout_alias = _run_cli_capture(
            [str(acad_file), "--profile", "GB_T_TIER1", "--out", str(out_alias), "--json"]
        )
        out_fmt = tmp_path / "fmt.json"
        code_fmt, stdout_fmt = _run_cli_capture(
            [str(acad_file), "--profile", "GB_T_TIER1", "--out", str(out_fmt), "--format", "json"]
        )
        assert code_alias == code_fmt == 0
        alias_obj = json.loads(stdout_alias)
        fmt_obj = json.loads(stdout_fmt)
        assert alias_obj["verdict"] == fmt_obj["verdict"] == "pass"
        assert alias_obj["counts"] == fmt_obj["counts"]
        assert json.loads(out_alias.read_text(encoding="utf-8"))["verdict"] == "pass"

        # --quiet suppresses verbose lines on tty only
        _, tty_verbose = _run_cli_capture(
            [str(acad_file), "--profile", "GB_T_TIER1", "--out", str(tmp_path / "tv.json")]
        )
        _, tty_quiet = _run_cli_capture(
            [str(acad_file), "--profile", "GB_T_TIER1", "--out", str(tmp_path / "tq.json"), "--quiet"]
        )
        assert len(tty_quiet.splitlines()) < len(tty_verbose.splitlines())
        assert "verdict:" in tty_quiet

        for fmt in ("json", "sarif", "junit", "github"):
            _, out_q = _run_cli_capture(
                [str(acad_file), "--profile", "GB_T_TIER1", "--out", str(tmp_path / f"q_{fmt}.json"), "--format", fmt, "--quiet"]
            )
            assert out_q.strip(), f"--quiet must not suppress --format {fmt}"

        # --json + conflicting --format fails via argparse
        stderr_buf = io.StringIO()
        try:
            with contextlib.redirect_stderr(stderr_buf):
                cli.main([str(acad_file), "--json", "--format", "sarif"])
            raise AssertionError("expected SystemExit for --json --format sarif")
        except SystemExit as exc:
            assert exc.code == 2


def test_missing_required_and_empty_dir_formats():
    acad_file = ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()

        cases = [
            ([str(empty_dir), "--profile", "GB_T_TIER1"], "delivery.empty"),
            ([str(acad_file), "--profile", "GB_T_TIER1", "--require", "pdf"], "delivery.missing"),
        ]
        for base_args, expected_code in cases:
            sarif_code, sarif_out = _run_cli_capture(
                [*base_args, "--out", str(tmp_path / f"{expected_code}_s.json"), "--format", "sarif"]
            )
            assert sarif_code == 1
            sarif = json.loads(sarif_out)
            _validate_sarif(sarif)
            matching = [r for r in sarif["runs"][0]["results"] if r["ruleId"] == expected_code]
            assert len(matching) == 1
            assert matching[0]["level"] == "error"
            assert "locations" not in matching[0]

            gh_code, gh_out = _run_cli_capture(
                [*base_args, "--out", str(tmp_path / f"{expected_code}_g.json"), "--format", "github"]
            )
            assert gh_code == 1
            assert any(
                line.startswith("::error ") and f"title={expected_code}" in line
                for line in gh_out.splitlines()
            )

            ju_code, ju_out = _run_cli_capture(
                [*base_args, "--out", str(tmp_path / f"{expected_code}_j.json"), "--format", "junit"]
            )
            assert ju_code == 1
            root_el = ET.fromstring(ju_out)
            assert root_el.attrib["skipped"] == "0"
            assert int(root_el.attrib["failures"]) >= 1
            assert any(
                tc.attrib["name"].startswith(expected_code) for tc in root_el.findall("testcase")
            )


def test_duplicate_basenames_across_subdirs_not_collided():
    import ezdxf

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dir_a = base / "a"
        dir_b = base / "b"
        dir_a.mkdir()
        dir_b.mkdir()

        def _make_dxf(path: Path, *, blank_title: bool) -> None:
            doc = ezdxf.new("R2018", setup=True)
            doc.header["$INSUNITS"] = 4
            doc.layers.add("粗实线", lineweight=50)
            doc.layers.add("标注", lineweight=13)
            doc.styles.add("GB", font="fangsong.ttf")
            msp = doc.modelspace()
            msp.add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=True, dxfattribs={"layer": "粗实线"})
            msp.add_linear_dim(base=(0, -12), p1=(0, 0), p2=(100, 0), dimstyle="Standard", dxfattribs={"layer": "标注"}).render()
            blk = doc.blocks.new("TITLEBLOCK")
            blk.add_attdef("图名", insert=(5, 5), dxfattribs={"height": 3.5, "style": "GB"})
            blk.add_attdef("图号", insert=(5, 10), dxfattribs={"height": 3.5, "style": "GB"})
            blk.add_attdef("比例", insert=(5, 15), dxfattribs={"height": 3.5, "style": "GB"})
            sheet = doc.layouts.get("Layout1")
            sheet.dxf.paper_width, sheet.dxf.paper_height = 420.0, 297.0
            sheet.add_blockref("TITLEBLOCK", (10, 10)).add_auto_attribs(
                {"图名": "" if blank_title else "盖板", "图号": "GB-100", "比例": "1:1"}
            )
            sheet.add_text("比例 1:1", dxfattribs={"height": 4, "style": "GB"}).set_placement((20, 20))
            doc.saveas(path)

        _make_dxf(dir_a / "part.dxf", blank_title=False)
        _make_dxf(dir_b / "part.dxf", blank_title=True)

        out = base / "delivery.json"
        rc, sarif_out = _run_cli_capture(
            [str(base), "--isolated", "--profile", "GB_T_TIER1", "--out", str(out), "--format", "sarif"]
        )
        assert rc == 1
        sarif = json.loads(sarif_out)
        _validate_sarif(sarif)
        blank_hits = [r for r in sarif["runs"][0]["results"] if r["ruleId"] == "E_TITLE_BLOCK_BLANK"]
        assert len(blank_hits) == 1
        uri = blank_hits[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        assert "b/part.dxf" in uri and "a/part.dxf" not in uri


def test_crashed_file_reported_in_all_formats():
    fv = pipeline.FileVerdict(
        path=str(ROOT / "nonexistent_crash.dxf"),
        kind="drawing",
        bytes=10,
        sha256="0" * 64,
        crashed="BoomError: exploded",
    )
    rep = cli.build_report([fv], "GB_T_TIER1", "GB_T_TIER1", "normal", [], [])
    assert rep["verdict"] == "fail"
    assert rep["counts"]["failures"] == 1
    assert rep["files"][0]["crashed"] == "BoomError: exploded"

    sarif = report_formats.to_sarif(rep)
    _validate_sarif(sarif)
    crash_res = [r for r in sarif["runs"][0]["results"] if r["ruleId"] == "E_FILE_CRASHED"]
    assert len(crash_res) == 1 and crash_res[0]["level"] == "error"

    gh = report_formats.to_github(rep)
    assert "title=E_FILE_CRASHED" in gh and "BoomError: exploded" in gh

    ju = ET.fromstring(report_formats.to_junit(rep))
    assert ju.attrib["failures"] == "1"
    assert "E_FILE_CRASHED" in (ju.find(".//failure").text or "")


def test_junit_mixed_fail_and_unknown_emits_system_err():
    rep = {
        "verdict": "fail",
        "profile": "GB_T_TIER1",
        "rule_profile": "GB_T_TIER1",
        "delivery_mode": "normal",
        "counts": {"files": 1, "failures": 1, "warnings": 0, "blocked": 1},
        "missing": [],
        "rules": [],
        "files": [
            {
                "path": str(ROOT / "mixed.dxf"),
                "kind": "drawing",
                "bytes": 100,
                "sha256": "0" * 64,
                "checks": [
                    {"id": "drawing.units", "ok": False, "severity": "error", "detail": "unitless"},
                    {"id": "dxf.parsed", "ok": False, "severity": "blocked", "detail": "partial read"},
                ],
            }
        ],
    }
    ju = ET.fromstring(report_formats.to_junit(rep))
    assert ju.attrib["failures"] == "1"
    tc = ju.find("testcase")
    assert tc is not None
    assert tc.find("failure") is not None
    sys_err = tc.find("system-err")
    assert sys_err is not None and "UNKNOWN dxf.parsed" in (sys_err.text or "")


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"  ok   {test.__name__}")
        except AssertionError as exc:
            failed += 1
            print(f"  FAIL {test.__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  ERROR {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\nreport_formats: {len(tests) - failed}/{len(tests)} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
