"""Tests for `cad-deliver baseline`, `--baseline`, stale detection, and fingerprint semantics."""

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

import ezdxf
import jsonschema

from cad_deliver import cli
from cad_deliver.core import sha256

SARIF_SCHEMA = json.loads(
    (Path(__file__).resolve().parent / "schemas" / "sarif-schema-2.1.0.json").read_text(
        encoding="utf-8"
    )
)


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def _build_dxf(path: Path, *, blank_title: bool = False, bad_dim_text: str | None = None) -> None:
    doc = ezdxf.new("R2018", setup=True)
    doc.header["$INSUNITS"] = 4
    doc.layers.add("粗实线", lineweight=50)
    doc.layers.add("标注", lineweight=13)
    doc.styles.add("GB", font="fangsong.ttf")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=True, dxfattribs={"layer": "粗实线"})
    msp.add_linear_dim(
        base=(0, -12),
        p1=(0, 0),
        p2=(100, 0),
        dimstyle="Standard",
        text=bad_dim_text if bad_dim_text is not None else "<>",
        dxfattribs={"layer": "标注"},
    ).render()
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


def test_baseline_passes_and_formats_consistent():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        work = base / "work"
        work.mkdir()
        dxf = work / "legacy.dxf"
        _build_dxf(dxf, blank_title=True)
        bl_path = work / ".cad-deliver-baseline.json"

        rc_gen, gen_out, _ = _run_cli(
            ["baseline", str(work), "--isolated", "--profile", "GB_T_TIER1", "--out", str(bl_path)]
        )
        assert rc_gen == 0 and "1 error finding(s)" in gen_out
        bl_data = json.loads(bl_path.read_text(encoding="utf-8"))
        assert bl_data["rule_profile"] == "GB_T_TIER1"
        assert bl_data["ruleset_digest"]
        assert len(bl_data["entries"]) == 1

        out_json = base / "delivery.json"
        rc, tty_out, _ = _run_cli(
            [
                str(work),
                "--isolated",
                "--profile",
                "GB_T_TIER1",
                "--baseline",
                str(bl_path),
                "--show-baselined",
                "--out",
                str(out_json),
            ]
        )
        rep = json.loads(out_json.read_text(encoding="utf-8"))
        assert rc == 0, tty_out
        assert rep["verdict"] == "pass"
        assert rep["counts"]["failures"] == 0
        assert rep["counts"]["baselined"] == 1
        assert not rep["baseline_issues"]
        assert "baselined:" in tty_out
        assert "1 baselined" in tty_out

        # SARIF / GitHub / JUnit agree with PASS
        s_rc, s_out, _ = _run_cli(
            [str(work), "--isolated", "--profile", "GB_T_TIER1", "--baseline", str(bl_path), "--out", str(out_json), "--format", "sarif"]
        )
        assert s_rc == 0
        sarif = json.loads(s_out)
        jsonschema.validate(instance=sarif, schema=SARIF_SCHEMA)
        assert not [r for r in sarif["runs"][0]["results"] if r["ruleId"] == "E_TITLE_BLOCK_BLANK"]

        g_rc, g_out, _ = _run_cli(
            [str(work), "--isolated", "--profile", "GB_T_TIER1", "--baseline", str(bl_path), "--out", str(out_json), "--format", "github"]
        )
        assert g_rc == 0 and "E_TITLE_BLOCK_BLANK" not in g_out

        j_rc, j_out, _ = _run_cli(
            [str(work), "--isolated", "--profile", "GB_T_TIER1", "--baseline", str(bl_path), "--out", str(out_json), "--format", "junit"]
        )
        assert j_rc == 0
        root_el = ET.fromstring(j_out)
        assert root_el.attrib["failures"] == "0"
        assert root_el.attrib["errors"] == "0"
        assert root_el.attrib["skipped"] == "0"


def test_new_defect_after_file_edit_still_fails():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = base / "part.dxf"
        _build_dxf(dxf, blank_title=True)
        old_sha = sha256(dxf)

        bl_path = base / "baseline.json"
        rc_gen, _, _ = _run_cli(
            ["baseline", str(dxf), "--isolated", "--profile", "GB_T_TIER1", "--out", str(bl_path)]
        )
        assert rc_gen == 0

        # Rewrite the same file (new SHA-256) with a NEW defect while keeping the old blank title
        _build_dxf(dxf, blank_title=True, bad_dim_text="137")
        assert sha256(dxf) != old_sha

        out_json = base / "delivery.json"
        rc, _, _ = _run_cli(
            [str(dxf), "--isolated", "--profile", "GB_T_TIER1", "--baseline", str(bl_path), "--out", str(out_json)]
        )
        rep = json.loads(out_json.read_text(encoding="utf-8"))
        assert rc == 1
        assert rep["verdict"] == "fail"
        assert rep["counts"]["baselined"] == 1
        assert rep["counts"]["failures"] == 1
        assert rep["baselined"][0]["code"] == "E_TITLE_BLOCK_BLANK"


def test_profile_or_ruleset_change_emits_w_baseline_stale():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = base / "part.dxf"
        _build_dxf(dxf, blank_title=True)
        bl_path = base / "baseline.json"
        _run_cli(["baseline", str(dxf), "--isolated", "--profile", "GB_T_TIER1", "--out", str(bl_path)])

        # Different profile -> W_BASELINE_STALE
        out_p = base / "prof.json"
        _run_cli(
            [str(dxf), "--isolated", "--profile", "LEGACY_COMPAT", "--baseline", str(bl_path), "--out", str(out_p)]
        )
        rep_p = json.loads(out_p.read_text(encoding="utf-8"))
        assert any(i["code"] == "W_BASELINE_STALE" for i in rep_p["baseline_issues"])

        # Same profile, different severity override -> digest mismatch -> W_BASELINE_STALE
        cfg = base / "sev.toml"
        cfg.write_text('profile = "GB_T_TIER1"\n[severity]\nW_LAYER_UNCLASSIFIED = "error"\n', encoding="utf-8")
        out_s = base / "sev.json"
        _run_cli([str(dxf), "--config", str(cfg), "--baseline", str(bl_path), "--out", str(out_s)])
        rep_s = json.loads(out_s.read_text(encoding="utf-8"))
        assert any(i["code"] == "W_BASELINE_STALE" for i in rep_s["baseline_issues"])


def test_baseline_never_suppresses_blocked_or_unknown():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        corrupt = base / "corrupt.dxf"
        corrupt.write_bytes(b"NOT A DXF\n" + b"x" * 3000)
        sw = ROOT / "benchmarks" / "fixtures" / "real_sw" / "part-001.dxf"

        for idx, target in enumerate((corrupt, sw)):
            bl_path = base / f"bl_{idx}.json"
            _run_cli(["baseline", str(target), "--isolated", "--profile", "GB_T_TIER1", "--out", str(bl_path)])
            assert json.loads(bl_path.read_text(encoding="utf-8"))["entries"] == []

            out_json = base / f"out_{idx}.json"
            rc, _, _ = _run_cli(
                [str(target), "--isolated", "--profile", "GB_T_TIER1", "--baseline", str(bl_path), "--out", str(out_json)]
            )
            rep = json.loads(out_json.read_text(encoding="utf-8"))
            assert rc == 2
            assert rep["verdict"] == "unknown"
            assert rep["counts"]["baselined"] == 0


def test_bad_or_missing_baseline_is_unknown():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"
        bad = base / "bad.json"
        bad.write_text("{not valid json", encoding="utf-8")
        missing = base / "missing.json"

        for idx, bl_path in enumerate((bad, missing)):
            out_json = base / f"out_{idx}.json"
            rc, _, _ = _run_cli(
                [str(dxf), "--isolated", "--profile", "GB_T_TIER1", "--baseline", str(bl_path), "--out", str(out_json)]
            )
            rep = json.loads(out_json.read_text(encoding="utf-8"))
            assert rc == 2
            assert rep["verdict"] == "unknown"
            assert any(b["id"] == "baseline.config" for b in rep["blocked"])


def test_config_and_baseline_files_ignored_by_collect():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        work = base / "work"
        work.mkdir()
        _build_dxf(work / "part.dxf")
        (work / "cad-deliver.toml").write_text('profile = "GB_T_TIER1"\n', encoding="utf-8")
        (work / ".cad-deliver-baseline.json").write_text("{}", encoding="utf-8")

        out_json = base / "delivery.json"
        rc, _, _ = _run_cli([str(work), "--out", str(out_json)], )
        rep = json.loads(out_json.read_text(encoding="utf-8"))
        assert rc == 0
        assert rep["counts"]["files"] == 1


def test_baseline_duplicate_basenames_across_subdirs():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dir_a = base / "a"
        dir_b = base / "b"
        dir_a.mkdir()
        dir_b.mkdir()
        _build_dxf(dir_a / "part.dxf", blank_title=True)
        bl_path = base / "bl.json"

        rc_gen, _, _ = _run_cli(
            ["baseline", str(dir_a), "--isolated", "--profile", "GB_T_TIER1", "--out", str(bl_path)]
        )
        assert rc_gen == 0
        bl_data = json.loads(bl_path.read_text(encoding="utf-8"))
        assert bl_data["entries"][0]["relpath"]

        # Create a second part.dxf in b/ with the same blank title; it MUST fail.
        _build_dxf(dir_b / "part.dxf", blank_title=True)
        out = base / "delivery.json"
        rc, tty_out, _ = _run_cli(
            [str(base), "--isolated", "--profile", "GB_T_TIER1", "--baseline", str(bl_path), "--out", str(out)]
        )
        rep = json.loads(out.read_text(encoding="utf-8"))
        assert rc == 1
        assert rep["counts"]["baselined"] == 1
        assert rep["counts"]["failures"] == 1
        assert "a/part.dxf" in rep["baselined"][0]["path"].replace("\\", "/")
        assert "  base E_TITLE_BLOCK_BLANK" in tty_out


def test_baseline_legacy_entry_without_relpath_still_matches():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = base / "legacy.dxf"
        _build_dxf(dxf, blank_title=True)
        bl_path = base / "legacy_bl.json"
        _run_cli(["baseline", str(dxf), "--isolated", "--profile", "GB_T_TIER1", "--out", str(bl_path)])
        bl_data = json.loads(bl_path.read_text(encoding="utf-8"))
        for entry in bl_data["entries"]:
            entry.pop("relpath", None)
        bl_path.write_text(json.dumps(bl_data), encoding="utf-8")

        out = base / "out.json"
        rc, _, _ = _run_cli(
            [str(dxf), "--isolated", "--profile", "GB_T_TIER1", "--baseline", str(bl_path), "--out", str(out)]
        )
        rep = json.loads(out.read_text(encoding="utf-8"))
        assert rc == 0 and rep["counts"]["baselined"] == 1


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
    print(f"\nbaseline: {len(tests) - failed}/{len(tests)} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
