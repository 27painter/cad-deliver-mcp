"""Tests covering C-batch (C1-C5) and R-batch (R1-R10) improvements."""

from __future__ import annotations

import asyncio
import builtins
import inspect
import json
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cad_deliver import cli, pipeline, taxonomy
from cad_deliver.geometry import step_checks
from cad_deliver.geometry.pdf_checks import check_pdf
from cad_deliver.models import LayerInfo, ParsedDrawing, StageState, Verdict
from cad_deliver.parsers import dxf as dxf_parser
from cad_deliver.server import create_server
from cad_deliver.state_machine import StagingStore


def _call(server, name: str, arguments: dict) -> dict:
    result = server.call_tool(name, arguments)
    if inspect.isawaitable(result):
        result = asyncio.run(result)
    if isinstance(result, dict):
        return result
    if isinstance(result, tuple) and len(result) == 2:
        content, structured = result
        if isinstance(structured, dict):
            return structured
        result = content
    if isinstance(result, (list, tuple)) and result:
        text = getattr(result[0], "text", None)
        if text:
            return json.loads(text)
    raise AssertionError(f"unexpected tool result: {result!r}")


def _write_step(target: Path, schema: str = "AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }", count: int = 200) -> Path:
    lines = [
        "ISO-10303-21;",
        "HEADER;",
        "FILE_DESCRIPTION((''),'2;1');",
        "FILE_NAME('part.step','2026-12-06T00:00:00',(''),(''),'','','');",
        f"FILE_SCHEMA(('{schema}'));",
        "ENDSEC;",
        "DATA;",
    ]
    for i in range(1, count + 1):
        lines.append(f"#{i}=CARTESIAN_POINT('',({i}.0,0.0,0.0));")
    lines += ["ENDSEC;", "END-ISO-10303-21;", ""]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def test_c1_corrupt_pdf_is_blocked_unknown(tmp_path: Path):
    bad_pdf = tmp_path / "corrupt.pdf"
    bad_pdf.write_bytes(b"%PDF-1.4\n" + b"broken bytes" * 200)

    fv = pipeline.verify_file(bad_pdf)
    assert fv.verdict is Verdict.UNKNOWN
    assert any(c.ident == "pdf.parsed" and not c.ok and c.severity == "blocked" for c in fv.checks)

    out = tmp_path / "delivery.json"
    code = cli.main([str(bad_pdf), "--out", str(out), "--quiet"])
    report = json.loads(out.read_text(encoding="utf-8"))
    assert code == 2
    assert report["verdict"] == "unknown"


def test_c2_stage_accepts_list_comma_semicolon_and_skips_staging_root(tmp_path: Path):
    work = tmp_path / "work"
    a = _write_step(work / "a.step")
    b = _write_step(work / "b.step")
    # Put staging root inside work/ so _expand(work) would hit it unless excluded.
    store = StagingStore(work / "cad-deliver-staging")
    server = create_server(store)

    r_comma = _call(server, "deliver_stage", {"paths": f"{a},{b}"})
    assert r_comma["ok"] and len(r_comma["files"]) == 2

    r_semi = _call(server, "deliver_stage", {"paths": f"{a};{b}"})
    assert r_semi["ok"] and len(r_semi["files"]) == 2

    r_list = _call(server, "deliver_stage", {"paths": [str(a), str(b)]})
    assert r_list["ok"] and len(r_list["files"]) == 2

    # Expanding work/ must not re-stage files already inside store.root.
    r_dir = _call(server, "deliver_stage", {"paths": str(work)})
    assert r_dir["ok"] and len(r_dir["files"]) == 2


def test_c3_verify_file_and_paths_never_raise_on_missing(tmp_path: Path):
    missing = tmp_path / "does_not_exist.dxf"
    fv = pipeline.verify_file(missing)
    assert fv.crashed is not None
    assert fv.verdict is Verdict.FAIL
    assert fv.fixes()

    dv = pipeline.verify_paths([missing])
    assert dv.verdict is Verdict.FAIL
    assert dv.files[0].crashed is not None


def test_c4_ttl_runs_on_startup_and_commit_purges_files_only(tmp_path: Path):
    store = StagingStore(tmp_path / "staging")
    part = _write_step(tmp_path / "part.step")

    stale = store.create([part], "GB_T_TIER1")
    stale.state = StageState.VERIFIED.value
    stale.created_at = "2000-01-01T00:00:00+00:00"
    store.save(stale)

    # Server startup expires old records and purges their files/.
    server = create_server(store)
    assert store.load(stale.staging_id).state == StageState.EXPIRED.value
    assert not store.files_dir(stale.staging_id).exists()

    expired_commit = _call(
        server,
        "deliver_commit",
        {"staging_id": stale.staging_id, "target_dir": str(tmp_path / "out_stale")},
    )
    assert not expired_commit["ok"] and expired_commit["code"] == "E_STAGING_EXPIRED"

    # Successful commit purges files/ while retaining state.json & audit resource.
    staged = _call(server, "deliver_stage", {"paths": str(part), "profile": "GB_T_TIER1"})
    sid = staged["staging_id"]
    assert _call(server, "deliver_verify", {"staging_id": sid})["ok"]
    committed = _call(
        server, "deliver_commit", {"staging_id": sid, "target_dir": str(tmp_path / "out_ok")}
    )
    assert committed["ok"]
    assert not store.files_dir(sid).exists()
    assert (store.folder(sid) / "state.json").is_file()
    assert store.audit(sid)["state"] == StageState.COMMITTED.value


def test_c5_mojibake_layer_detection_across_sw_and_acad(root: Path):
    sw_dir = root / "benchmarks" / "fixtures" / "real_sw"
    sw_files = sorted({p.resolve() for p in sw_dir.iterdir() if p.suffix.lower() == ".dxf"})
    assert len(sw_files) == 15
    for path in sw_files:
        res = dxf_parser.parse(str(path))
        enc = [c for c in res.checks if c.ident == "dxf.encoding"]
        assert len(enc) == 1 and not enc[0].ok and enc[0].severity == "warning", path.name
        assert "鏍囨敞→标注" in enc[0].detail
        assert any(n.startswith("dxf.encoding:") for n in res.drawing.notes)

    acad_dir = root / "benchmarks" / "fixtures" / "real"
    acad_files = sorted({p.resolve() for p in acad_dir.iterdir() if p.suffix.lower() == ".dxf"})
    assert len(acad_files) == 15
    for path in acad_files:
        res = dxf_parser.parse(str(path))
        assert not any(c.ident == "dxf.encoding" for c in res.checks), path.name


def test_r1_dim_text_deduplicated_and_single_standard_scale_passes(tmp_path: Path):
    import ezdxf

    def make_dxf(path: Path, dim_text: str) -> None:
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
            text=dim_text,
            dxfattribs={"layer": "标注"},
        ).render()
        blk = doc.blocks.new("TITLEBLOCK")
        blk.add_attdef("图名", insert=(5, 5), dxfattribs={"height": 3.5, "style": "GB"})
        blk.add_attdef("图号", insert=(5, 10), dxfattribs={"height": 3.5, "style": "GB"})
        blk.add_attdef("比例", insert=(5, 15), dxfattribs={"height": 3.5, "style": "GB"})
        sheet = doc.layouts.get("Layout1")
        sheet.dxf.paper_width, sheet.dxf.paper_height = 420.0, 297.0
        sheet.add_blockref("TITLEBLOCK", (10, 10)).add_auto_attribs(
            {"图名": "轴", "图号": "GB-1", "比例": "1:2"}
        )
        sheet.add_text("比例 1:2", dxfattribs={"height": 4, "style": "GB"}).set_placement((20, 20))
        doc.saveas(path)

    bad_path = tmp_path / "bad_dim.dxf"
    make_dxf(bad_path, "137")
    bad_fv = pipeline.verify_file(bad_path, "GB_T_TIER1")
    assert bad_fv.verdict is Verdict.FAIL
    assert bad_fv.as_dict()["counts"]["errors"] == 1
    assert len(bad_fv.fixes()) == 1

    # LEGACY_COMPAT (and CLI) must also catch the 100mm vs "137" mismatch!
    leg_fv = pipeline.verify_file(bad_path, "LEGACY_COMPAT")
    assert leg_fv.verdict is Verdict.FAIL
    assert leg_fv.as_dict()["counts"]["errors"] == 1
    leg_out = tmp_path / "leg_bad.json"
    gb_out = tmp_path / "gb_bad.json"
    assert cli.main([str(bad_path), "--profile", "LEGACY_COMPAT", "--out", str(leg_out), "--quiet"]) == 1
    assert cli.main([str(bad_path), "--profile", "GB_T_TIER1", "--out", str(gb_out), "--quiet"]) == 1

    scaled_path = tmp_path / "scaled_1_2.dxf"
    make_dxf(scaled_path, "200")
    for prof in ("GB_T_TIER1", "LEGACY_COMPAT"):
        scaled_fv = pipeline.verify_file(scaled_path, prof)
        assert scaled_fv.verdict is Verdict.PASS
        assert scaled_fv.as_dict()["counts"]["errors"] == 0


def test_r2_bbox_missing_extents_is_visible_abstention():
    d = ParsedDrawing(fmt="dxf", source_path="memory://no_ext.dxf", extents=None)
    fv = pipeline.FileVerdict(path="memory://no_ext.dxf", kind="drawing", bytes=0, sha256="")
    from cad_deliver.rules import run_profile

    fv.rules = run_profile(d, "GB_T_TIER1")
    payload = fv.as_dict()
    assert "geo.bbox_degenerate" in payload["abstained"]
    bbox_entries = [r for r in payload["rules"] if r["rule"] == "geo.bbox_degenerate"]
    assert len(bbox_entries) == 1 and bbox_entries[0]["applicable"] is False


def test_r3_delivery_mode_does_not_leak_between_calls(tmp_path: Path):
    import ezdxf

    dxf_path = tmp_path / "mode_test.dxf"
    doc = ezdxf.new("R2018", setup=True)
    doc.header["$INSUNITS"] = 4
    doc.layers.add("粗实线", lineweight=50)
    doc.layers.add("标注", lineweight=13)
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=True, dxfattribs={"layer": "粗实线"})
    msp.add_linear_dim(base=(0, -12), p1=(0, 0), p2=(100, 0), dxfattribs={"layer": "标注"}).render()
    sheet = doc.layouts.get("Layout1")
    sheet.dxf.paper_width, sheet.dxf.paper_height = 420.0, 297.0
    sheet.add_text("比例 1:1", dxfattribs={"height": 4}).set_placement((10, 10))
    doc.saveas(dxf_path)

    half_v = pipeline.verify_file(dxf_path, "LEGACY_COMPAT", delivery_mode="half")
    assert any(c.ident.startswith("standards.") for c in half_v.checks)
    assert half_v.verdict is Verdict.FAIL

    normal_v = pipeline.verify_file(dxf_path, "LEGACY_COMPAT", delivery_mode="normal")
    assert not any(c.ident.startswith("standards.") for c in normal_v.checks)
    assert normal_v.verdict is Verdict.PASS


def test_r4_step_checks_reads_file_once(tmp_path: Path, monkeypatch):
    step_path = _write_step(tmp_path / "single_pass.step", count=150)
    real_open = builtins.open
    open_count = 0

    def counting_open(file, *args, **kwargs):
        nonlocal open_count
        if Path(file) == step_path:
            open_count += 1
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", counting_open)
    checks = {c.ident: c for c in step_checks.check_step(str(step_path), step_path.stat().st_size)}
    assert open_count == 1
    assert checks["step.schema"].ok
    assert checks["step.entities"].ok and "150 entities, 150 CARTESIAN_POINTs" in checks["step.entities"].detail
    assert checks["step.bbox"].ok and "149.000 x 0.000 x 0.000" in checks["step.bbox"].detail


def test_r5_dwg_ac1014_recognized_and_blocked_without_converter(tmp_path: Path, monkeypatch):
    dwg = tmp_path / "legacy_r14.dwg"
    dwg.write_bytes(b"AC1014" + b"\x00" * 4000)
    monkeypatch.setenv("DSH_SW_CAD_DWG_CONVERTER", "")
    res = dxf_parser.parse(str(dwg))
    assert res.drawing is None
    assert res.checks[0].ident == "dwg.header" and res.checks[0].ok
    assert "AutoCAD R14" in res.checks[0].detail
    assert res.checks[1].ident == "drawing.entities" and res.checks[1].severity == "blocked"


def test_r6_pdf_multipage_text_passes_on_later_page(tmp_path: Path):
    import pymupdf

    two_page = tmp_path / "two_page.pdf"
    doc = pymupdf.open()
    w = 420.0 * 72.0 / 25.4
    h = 297.0 * 72.0 / 25.4
    doc.new_page(width=w, height=h)
    p2 = doc.new_page(width=w, height=h)
    for line_idx in range(12):
        p2.insert_text((72, 72 + line_idx * 16), f"PART 002 SCALE 1:1 [{line_idx}]")
    doc.save(str(two_page))
    doc.close()

    fv = pipeline.verify_file(two_page, "LEGACY_COMPAT")
    checks = {c.ident: c for c in fv.checks}
    assert checks["file.size"].ok
    assert checks["pdf.sheet"].ok
    assert checks["pdf.text"].ok
    assert fv.verdict is Verdict.PASS

    one_blank = tmp_path / "one_blank.pdf"
    doc_b = pymupdf.open()
    p = doc_b.new_page(width=w, height=h)
    for i in range(60):
        p.draw_line((10, 10 + i * 3), (w - 10, 10 + i * 3))
    doc_b.save(str(one_blank))
    doc_b.close()

    fv_b = pipeline.verify_file(one_blank, "LEGACY_COMPAT")
    assert fv_b.verdict is Verdict.FAIL
    assert not any(c.ok for c in fv_b.checks if c.ident == "pdf.text")


def test_r7_commit_target_allowlist(tmp_path: Path, monkeypatch):
    part = _write_step(tmp_path / "part.step")
    ok_root = tmp_path / "allowed"
    ok_root.mkdir()
    no_root = tmp_path / "forbidden"

    store = StagingStore(tmp_path / "staging")
    server = create_server(store)

    monkeypatch.setenv("CAD_DELIVER_ALLOWED_TARGETS", str(ok_root))
    staged = _call(server, "deliver_stage", {"paths": str(part)})
    sid = staged["staging_id"]
    assert _call(server, "deliver_verify", {"staging_id": sid})["ok"]

    blocked = _call(server, "deliver_commit", {"staging_id": sid, "target_dir": str(no_root)})
    assert not blocked["ok"] and blocked["code"] == "E_TARGET_NOT_ALLOWED"
    assert not no_root.exists()

    allowed = _call(
        server, "deliver_commit", {"staging_id": sid, "target_dir": str(ok_root / "sub")}
    )
    assert allowed["ok"] and (ok_root / "sub" / "part.step").is_file()


def test_r8_deliver_list_and_deliver_abort(tmp_path: Path):
    part = _write_step(tmp_path / "part.step")
    store = StagingStore(tmp_path / "staging")
    server = create_server(store)

    ids = [_call(server, "deliver_stage", {"paths": str(part)})["staging_id"] for _ in range(3)]
    listed = _call(server, "deliver_list", {})
    assert listed["ok"] and listed["count"] == 3

    aborted = _call(server, "deliver_abort", {"staging_id": ids[0]})
    assert aborted["ok"] and aborted["state"] == StageState.EXPIRED.value
    assert not store.files_dir(ids[0]).exists()

    listed_after = _call(server, "deliver_list", {})
    assert listed_after["count"] == 2
    assert all(r["id"] != ids[0] for r in listed_after["records"])

    commit_aborted = _call(
        server, "deliver_commit", {"staging_id": ids[0], "target_dir": str(tmp_path / "out")}
    )
    assert not commit_aborted["ok"] and commit_aborted["code"] == "E_STAGING_EXPIRED"

    # Aborting a committed record is rejected with E_ALREADY_COMMITTED.
    assert _call(server, "deliver_verify", {"staging_id": ids[1]})["ok"]
    assert _call(server, "deliver_commit", {"staging_id": ids[1], "target_dir": str(tmp_path / "out")})["ok"]
    abort_committed = _call(server, "deliver_abort", {"staging_id": ids[1]})
    assert not abort_committed["ok"] and abort_committed["code"] == "E_ALREADY_COMMITTED"


def test_r9_ezdxf_logger_silenced_by_default():
    assert logging.getLogger("ezdxf").level == logging.WARNING


def test_r10_taxonomy_unicode_dashes_and_occupied_layers_check():
    assert taxonomy.classify("粗实线－A") == taxonomy.classify("粗实线-A")
    assert taxonomy.classify("粗实线—A") == taxonomy.classify("粗实线-A")
    assert taxonomy.classify("粗实线–A") == taxonomy.classify("粗实线-A")

    from cad_deliver.geometry.dxf_checks import check_drawing

    empty_layers = ParsedDrawing(
        fmt="dxf",
        source_path="memory://empty_layers.dxf",
        layers=[LayerInfo(name="0", entity_count=0)],
    )
    checks = {c.ident: c for c in check_drawing(empty_layers)}
    assert not checks["drawing.layers"].ok
