"""Tests for declarative delivery specifications (`--spec` and MCP `deliver_stage(spec=...)`)."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import io
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import ezdxf

from cad_deliver import cli
from cad_deliver.core import sha256
from cad_deliver.models import StageState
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


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def _build_dxf(path: Path, *, include_values: bool = True) -> None:
    doc = ezdxf.new("R2018", setup=True)
    doc.header["$INSUNITS"] = 4
    doc.layers.add("粗实线", lineweight=50)
    doc.layers.add("标注", lineweight=13)
    doc.styles.add("GB", font="fangsong.ttf")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=True, dxfattribs={"layer": "粗实线"})
    msp.add_linear_dim(base=(0, -12), p1=(0, 0), p2=(100, 0), dxfattribs={"layer": "标注"}).render()
    blk = doc.blocks.new("TITLEBLOCK")
    blk.add_attdef("图名", insert=(5, 5), dxfattribs={"height": 3.5, "style": "GB"})
    blk.add_attdef("图号", insert=(5, 10), dxfattribs={"height": 3.5, "style": "GB"})
    blk.add_attdef("比例", insert=(5, 15), dxfattribs={"height": 3.5, "style": "GB"})
    sheet = doc.layouts.get("Layout1")
    sheet.dxf.paper_width, sheet.dxf.paper_height = 420.0, 297.0
    sheet.add_blockref("TITLEBLOCK", (10, 10)).add_auto_attribs(
        {"图名": "支架", "图号": "GB-200", "比例": "1:1"}
    )
    notes = ["比例 1:1"]
    if include_values:
        notes.extend(["材料 45", "Ra 1.6"])
    for idx, text in enumerate(notes):
        sheet.add_text(text, dxfattribs={"height": 4, "style": "GB"}).set_placement((20, 20 + idx * 8))
    doc.saveas(path)


def test_spec_drives_full_verification_and_missing_items_fail():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        work = base / "pkg"
        work.mkdir()
        dxf = work / "part.dxf"
        _build_dxf(dxf, include_values=True)
        spec_file = work / "delivery-spec.toml"
        spec_file.write_text(
            'profile = "GB_T_TIER1"\n'
            'require = [{ kind = "dxf", rules = ["gb.title_block", "gb.sheet_size"] }]\n'
            "[values]\n"
            "material = true\n"
            "ra = true\n",
            encoding="utf-8",
        )

        # Complete package passes and records spec sha256
        out_ok = base / "ok.json"
        rc_ok, _, _ = _run_cli([str(work), "--isolated", "--spec", str(spec_file), "--out", str(out_ok)])
        rep_ok = json.loads(out_ok.read_text(encoding="utf-8"))
        assert rc_ok == 0 and rep_ok["verdict"] == "pass"
        assert rep_ok["spec"]["sha256"] == sha256(spec_file)
        assert rep_ok["counts"]["files"] == 1

        # Missing required PDF kind -> FAIL
        spec_pdf = base / "need_pdf.toml"
        spec_pdf.write_text(
            'profile = "GB_T_TIER1"\n'
            'require = [{ kind = "dxf" }, { kind = "pdf" }]\n',
            encoding="utf-8",
        )
        out_mp = base / "mp.json"
        rc_mp, _, _ = _run_cli([str(work), "--isolated", "--spec", str(spec_pdf), "--out", str(out_mp)])
        rep_mp = json.loads(out_mp.read_text(encoding="utf-8"))
        assert rc_mp == 1 and rep_mp["missing"] == ["pdf"]

        # Missing mandatory material/ra values -> FAIL
        _build_dxf(dxf, include_values=False)
        out_mv = base / "mv.json"
        rc_mv, _, _ = _run_cli([str(work), "--isolated", "--spec", str(spec_file), "--out", str(out_mv)])
        rep_mv = json.loads(out_mv.read_text(encoding="utf-8"))
        assert rc_mv == 1 and rep_mv["verdict"] == "fail"
        check_ids = {c["id"] for c in rep_mv["files"][0]["checks"] if not c["ok"]}
        assert "standards.material" in check_ids and "standards.roughness" in check_ids


def test_spec_rule_abstention_is_unknown_and_bad_spec_is_unknown():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        sw = ROOT / "benchmarks" / "fixtures" / "real_sw" / "part-001.dxf"
        spec = base / "sw_spec.toml"
        spec.write_text(
            'profile = "GB_T_TIER1"\n'
            'require = [{ kind = "dxf", rules = ["gb.title_block"] }]\n',
            encoding="utf-8",
        )
        out_sw = base / "sw.json"
        rc_sw, _, _ = _run_cli([str(sw), "--isolated", "--spec", str(spec), "--out", str(out_sw)])
        rep_sw = json.loads(out_sw.read_text(encoding="utf-8"))
        assert rc_sw == 2 and rep_sw["verdict"] == "unknown"

        bad_spec = base / "bad_spec.toml"
        bad_spec.write_text('require = [{ kind = "dxf", rules = ["gb.nope"] }]\n', encoding="utf-8")
        out_b = base / "bad.json"
        rc_b, _, _ = _run_cli(
            [str(ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"), "--isolated", "--spec", str(bad_spec), "--out", str(out_b)]
        )
        rep_b = json.loads(out_b.read_text(encoding="utf-8"))
        assert rc_b == 2 and rep_b["verdict"] == "unknown"
        assert any(b["id"] == "spec.config" for b in rep_b["blocked"])


def test_mcp_spec_file_inline_and_tamper_detection():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = base / "part.dxf"
        _build_dxf(dxf, include_values=True)
        spec_file = base / "spec.toml"
        spec_file.write_text(
            'profile = "GB_T_TIER1"\n'
            'require = [{ kind = "dxf", rules = ["gb.title_block"] }]\n'
            "[values]\nmaterial = true\nra = true\n",
            encoding="utf-8",
        )
        store = StagingStore(base / "staging")
        server = create_server(store)

        # File spec pinned and audited
        staged = _call(server, "deliver_stage", {"paths": str(dxf), "spec": str(spec_file)})
        assert staged["ok"] is True
        assert staged["spec"]["sha256"] == sha256(spec_file)
        sid = staged["staging_id"]
        verified = _call(server, "deliver_verify", {"staging_id": sid})
        assert verified["ok"] is True and verified["verdict"] == "PASS"
        assert store.audit(sid)["spec_sha256"] == sha256(spec_file)

        # Tampering with spec file before commit triggers E_HASH_CHANGED
        spec_file.write_text(spec_file.read_text(encoding="utf-8") + "# modified\n", encoding="utf-8")
        committed = _call(server, "deliver_commit", {"staging_id": sid, "target_dir": str(base / "out")})
        assert committed["ok"] is False and committed["code"] == "E_HASH_CHANGED"

        # Inline JSON spec works too
        inline = json.dumps(
            {"profile": "GB_T_TIER1", "require": [{"kind": "dxf", "rules": ["gb.title_block"]}], "values": {"material": True}}
        )
        st_in = _call(server, "deliver_stage", {"paths": str(dxf), "spec": inline})
        assert st_in["ok"] is True and st_in["spec"]["sha256"]
        ver_in = _call(server, "deliver_verify", {"staging_id": st_in["staging_id"]})
        assert ver_in["ok"] is True and ver_in["verdict"] == "PASS"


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
    print(f"\nspec: {len(tests) - failed}/{len(tests)} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
