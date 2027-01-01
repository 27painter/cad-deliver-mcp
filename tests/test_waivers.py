"""Tests for waiver loading, matching, expiration, stale detection, and CLI/MCP parity."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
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
from cad_deliver.models import StageState
from cad_deliver.server import create_server
from cad_deliver.state_machine import StagingStore, digest
from cad_deliver.waivers import DEFAULT_WAIVERS_FILENAME

SARIF_SCHEMA = json.loads(
    (Path(__file__).resolve().parent / "schemas" / "sarif-schema-2.1.0.json").read_text(
        encoding="utf-8"
    )
)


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


def _run_cli(argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli.main(argv)
    return code, buf.getvalue()


def _build_gb_dxf(path: Path, *, blank_title: bool = False, bad_dim_text: str | None = None) -> str | None:
    """Create a compliant GB A3 drawing with optionally one targeted ERROR defect.

    Returns the handle of the mismatched DIMENSION when `bad_dim_text` is set.
    """
    doc = ezdxf.new("R2018", setup=True)
    doc.header["$INSUNITS"] = 4
    doc.layers.add("粗实线", lineweight=50)
    doc.layers.add("细实线", lineweight=13)
    doc.layers.add("标注", lineweight=13)
    doc.styles.add("GB", font="fangsong.ttf")

    msp = doc.modelspace()
    msp.add_lwpolyline(
        [(0, 0), (100, 0), (100, 60), (0, 60)], close=True, dxfattribs={"layer": "粗实线"}
    )
    dim = msp.add_linear_dim(
        base=(0, -12),
        p1=(0, 0),
        p2=(100, 0),
        dimstyle="Standard",
        text=bad_dim_text if bad_dim_text is not None else "<>",
        dxfattribs={"layer": "标注"},
    )
    dim.render()
    dim_handle = dim.dimension.dxf.handle if bad_dim_text is not None else None

    blk = doc.blocks.new("TITLEBLOCK")
    blk.add_attdef("图名", insert=(5, 5), dxfattribs={"height": 3.5, "style": "GB"})
    blk.add_attdef("图号", insert=(5, 10), dxfattribs={"height": 3.5, "style": "GB"})
    blk.add_attdef("比例", insert=(5, 15), dxfattribs={"height": 3.5, "style": "GB"})
    sheet = doc.layouts.get("Layout1")
    sheet.dxf.paper_width, sheet.dxf.paper_height = 420.0, 297.0
    sheet.add_blockref("TITLEBLOCK", (10, 10)).add_auto_attribs(
        {"图名": "" if blank_title else "端盖", "图号": "GB-001", "比例": "1:1"}
    )
    sheet.add_text("比例 1:1", dxfattribs={"height": 4, "style": "GB"}).set_placement((20, 20))
    doc.saveas(path)
    return dim_handle


def _write_waivers(path: Path, body: str) -> Path:
    path.write_text(body.strip() + "\n", encoding="utf-8")
    return path


def test_waiver_hit_passes_and_preserves_evidence():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = base / "blank_title.dxf"
        _build_gb_dxf(dxf, blank_title=True)
        waiver_file = _write_waivers(
            base / "waivers.toml",
            """
            [[waiver]]
            code = "E_TITLE_BLOCK_BLANK"
            file = "blank_title.dxf"
            reason = "Customer template omits 图名, confirmed 2026-12-20"
            owner = "design@example.com"
            expires = "2099-12-31"
            """,
        )

        # CLI path (with --show-suppressed)
        out_json = base / "delivery.json"
        code, tty_out = _run_cli(
            [
                str(dxf),
                "--profile",
                "GB_T_TIER1",
                "--waivers",
                str(waiver_file),
                "--show-suppressed",
                "--out",
                str(out_json),
            ]
        )
        assert code == 0, tty_out
        rep = json.loads(out_json.read_text(encoding="utf-8"))
        assert rep["verdict"] == "pass"
        assert rep["counts"]["failures"] == 0
        assert rep["counts"]["waived"] == 1
        assert not rep["waiver_issues"]
        w_entry = rep["waived"][0]
        assert w_entry["code"] == "E_TITLE_BLOCK_BLANK"
        assert w_entry["rule"] == "gb.title_block"
        assert w_entry["evidence"]
        assert w_entry["fix"]
        assert w_entry["reason"] == "Customer template omits 图名, confirmed 2026-12-20"
        assert w_entry["owner"] == "design@example.com"
        assert w_entry["expires"] == "2099-12-31"
        assert "waived:" in tty_out
        assert "E_TITLE_BLOCK_BLANK" in tty_out
        assert "1 waived" in tty_out

        # Format consistency: SARIF / GitHub / JUnit agree with PASS
        s_code, s_out = _run_cli(
            [str(dxf), "--profile", "GB_T_TIER1", "--waivers", str(waiver_file), "--out", str(out_json), "--format", "sarif"]
        )
        assert s_code == 0
        sarif = json.loads(s_out)
        jsonschema.validate(instance=sarif, schema=SARIF_SCHEMA)
        assert not [r for r in sarif["runs"][0]["results"] if r["ruleId"] == "E_TITLE_BLOCK_BLANK"]

        g_code, g_out = _run_cli(
            [str(dxf), "--profile", "GB_T_TIER1", "--waivers", str(waiver_file), "--out", str(out_json), "--format", "github"]
        )
        assert g_code == 0
        assert "E_TITLE_BLOCK_BLANK" not in g_out

        j_code, j_out = _run_cli(
            [str(dxf), "--profile", "GB_T_TIER1", "--waivers", str(waiver_file), "--out", str(out_json), "--format", "junit"]
        )
        assert j_code == 0
        root_el = ET.fromstring(j_out)
        assert root_el.attrib["failures"] == "0"
        assert root_el.attrib["errors"] == "0"
        assert root_el.attrib["skipped"] == "0"

        # Handle-matched waiver on E_DIM_TEXT_MISMATCH
        dim_dxf = base / "bad_dim.dxf"
        handle = _build_gb_dxf(dim_dxf, bad_dim_text="137")
        assert handle
        dim_waiver = _write_waivers(
            base / "dim_waivers.toml",
            f"""
            [[waiver]]
            code = "E_DIM_TEXT_MISMATCH"
            file = "bad_dim.dxf"
            match = {{ handle = "{handle}" }}
            reason = "Approved manual override for prototype"
            expires = "2099-12-31"
            """,
        )
        d_out = base / "dim_delivery.json"
        d_code, _ = _run_cli(
            [str(dim_dxf), "--profile", "GB_T_TIER1", "--waivers", str(dim_waiver), "--out", str(d_out)]
        )
        d_rep = json.loads(d_out.read_text(encoding="utf-8"))
        assert d_code == 0 and d_rep["verdict"] == "pass" and d_rep["counts"]["waived"] == 1

        # MCP path: stage records hash, verify passes, audit stores waived, commit succeeds
        store = StagingStore(base / "staging")
        server = create_server(store)
        staged = _call(server, "deliver_stage", {"paths": str(dxf), "profile": "GB_T_TIER1", "waivers": str(waiver_file)})
        assert staged["ok"] is True
        assert staged["waivers"]["sha256"] == digest(waiver_file)
        sid = staged["staging_id"]

        verified = _call(server, "deliver_verify", {"staging_id": sid})
        assert verified["ok"] is True
        assert verified["verdict"] == "PASS"
        assert verified["state"] == StageState.VERIFIED.value
        assert verified["counts"]["waived"] == 1
        assert verified["waived"][0]["code"] == "E_TITLE_BLOCK_BLANK"

        audit = store.audit(sid)
        assert audit["waivers_sha256"] == digest(waiver_file)
        assert len(audit["waived"]) == 1

        committed = _call(server, "deliver_commit", {"staging_id": sid, "target_dir": str(base / "out")})
        assert committed["ok"] is True
        assert (base / "out" / "blank_title.dxf").is_file()


def test_waiver_expired_fails_with_e_waiver_expired():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = base / "blank_title.dxf"
        _build_gb_dxf(dxf, blank_title=True)
        waiver_file = _write_waivers(
            base / "expired.toml",
            """
            [[waiver]]
            code = "E_TITLE_BLOCK_BLANK"
            file = "blank_title.dxf"
            reason = "Temporary exception"
            owner = "qa@example.com"
            expires = "2020-01-01"
            """,
        )

        out_json = base / "delivery.json"
        code, _ = _run_cli(
            [str(dxf), "--profile", "GB_T_TIER1", "--waivers", str(waiver_file), "--out", str(out_json)]
        )
        rep = json.loads(out_json.read_text(encoding="utf-8"))
        assert code == 1
        assert rep["verdict"] == "fail"
        assert rep["counts"]["waived"] == 0
        assert rep["counts"]["failures"] == 1
        assert any(wi["code"] == "E_WAIVER_EXPIRED" for wi in rep["waiver_issues"])

        # JUnit emits one failing testcase for the finding and one for E_WAIVER_EXPIRED
        _, j_out = _run_cli(
            [str(dxf), "--profile", "GB_T_TIER1", "--waivers", str(waiver_file), "--out", str(out_json), "--format", "junit"]
        )
        root_el = ET.fromstring(j_out)
        assert int(root_el.attrib["failures"]) == 2
        tc_names = {tc.attrib["name"] for tc in root_el.findall("testcase")}
        assert "E_WAIVER_EXPIRED" in tc_names

        store = StagingStore(base / "staging")
        server = create_server(store)
        staged = _call(server, "deliver_stage", {"paths": str(dxf), "profile": "GB_T_TIER1", "waivers": str(waiver_file)})
        verified = _call(server, "deliver_verify", {"staging_id": staged["staging_id"]})
        assert verified["ok"] is False
        assert verified["verdict"] == "FAIL"
        assert verified["state"] == StageState.FAILED.value
        assert any(wi["code"] == "E_WAIVER_EXPIRED" for wi in verified["waiver_issues"])
        committed = _call(server, "deliver_commit", {"staging_id": staged["staging_id"], "target_dir": str(base / "out")})
        assert committed["ok"] is False and committed["code"] == "E_NOT_VERIFIED"


def test_waiver_unknown_code_and_rule_are_unknown():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"
        bad_code = _write_waivers(
            base / "bad_code.toml",
            """
            [[waiver]]
            code = "E_NOT_A_REAL_CODE"
            file = "*.dxf"
            reason = "Typo in code"
            expires = "2099-12-31"
            """,
        )
        bad_rule = _write_waivers(
            base / "bad_rule.toml",
            """
            [[waiver]]
            rule = "gb.does_not_exist"
            file = "*.dxf"
            reason = "Typo in rule"
            expires = "2099-12-31"
            """,
        )

        for idx, wf in enumerate((bad_code, bad_rule)):
            out_json = base / f"out_{idx}.json"
            code, _ = _run_cli(
                [str(dxf), "--profile", "GB_T_TIER1", "--waivers", str(wf), "--out", str(out_json)]
            )
            rep = json.loads(out_json.read_text(encoding="utf-8"))
            assert code == 2
            assert rep["verdict"] == "unknown"
            assert any(b["id"] == "waiver.config" for b in rep["blocked"])

            s_code, s_out = _run_cli(
                [str(dxf), "--profile", "GB_T_TIER1", "--waivers", str(wf), "--out", str(out_json), "--format", "sarif"]
            )
            assert s_code == 2
            sarif = json.loads(s_out)
            jsonschema.validate(instance=sarif, schema=SARIF_SCHEMA)
            wc = [r for r in sarif["runs"][0]["results"] if r["ruleId"] == "waiver.config"]
            assert len(wc) == 1 and wc[0]["level"] == "error" and wc[0]["properties"]["blocked"] is True

            store = StagingStore(base / f"staging_{idx}")
            server = create_server(store)
            staged = _call(server, "deliver_stage", {"paths": str(dxf), "profile": "GB_T_TIER1", "waivers": str(wf)})
            verified = _call(server, "deliver_verify", {"staging_id": staged["staging_id"]})
            assert verified["ok"] is False
            assert verified["verdict"] == "UNKNOWN"
            assert verified["code"] == "E_NOT_JUDGED"


def test_waiver_stale_warns_and_strict_fails():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"
        stale_file = _write_waivers(
            base / "stale.toml",
            """
            [[waiver]]
            code = "E_TITLE_BLOCK_BLANK"
            file = "PART-001.DXF"
            reason = "Leftover waiver after drawing was fixed"
            expires = "2099-12-31"
            """,
        )

        out_warn = base / "warn.json"
        code_warn, _ = _run_cli(
            [str(dxf), "--profile", "GB_T_TIER1", "--waivers", str(stale_file), "--out", str(out_warn)]
        )
        rep_warn = json.loads(out_warn.read_text(encoding="utf-8"))
        assert code_warn == 0
        assert rep_warn["verdict"] == "pass"
        assert any(wi["code"] == "W_WAIVER_STALE" and wi["severity"] == "warning" for wi in rep_warn["waiver_issues"])

        out_strict = base / "strict.json"
        code_strict, _ = _run_cli(
            [
                str(dxf),
                "--profile",
                "GB_T_TIER1",
                "--waivers",
                str(stale_file),
                "--strict-waivers",
                "--out",
                str(out_strict),
            ]
        )
        rep_strict = json.loads(out_strict.read_text(encoding="utf-8"))
        assert code_strict == 1
        assert rep_strict["verdict"] == "fail"
        assert any(wi["code"] == "W_WAIVER_STALE" and wi["severity"] == "error" for wi in rep_strict["waiver_issues"])

        store = StagingStore(base / "staging")
        server = create_server(store)
        staged = _call(server, "deliver_stage", {"paths": str(dxf), "profile": "GB_T_TIER1", "waivers": str(stale_file)})
        v_warn = _call(server, "deliver_verify", {"staging_id": staged["staging_id"]})
        assert v_warn["ok"] is True and v_warn["verdict"] == "PASS"
        assert any(wi["code"] == "W_WAIVER_STALE" and wi["severity"] == "warning" for wi in v_warn["waiver_issues"])

        v_strict = _call(server, "deliver_verify", {"staging_id": staged["staging_id"], "strict_waivers": True})
        assert v_strict["ok"] is False and v_strict["verdict"] == "FAIL"
        assert any(wi["code"] == "W_WAIVER_STALE" and wi["severity"] == "error" for wi in v_strict["waiver_issues"])


def test_waiver_empty_reason_and_bad_date_are_unknown():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"
        empty_reason = _write_waivers(
            base / "empty_reason.toml",
            """
            [[waiver]]
            code = "E_TITLE_BLOCK_BLANK"
            file = "*.dxf"
            reason = "   "
            expires = "2099-12-31"
            """,
        )
        bad_date = _write_waivers(
            base / "bad_date.toml",
            """
            [[waiver]]
            code = "E_TITLE_BLOCK_BLANK"
            file = "*.dxf"
            reason = "Valid reason"
            expires = "2099-13-45"
            """,
        )

        for idx, wf in enumerate((empty_reason, bad_date)):
            out_json = base / f"out_{idx}.json"
            code, _ = _run_cli(
                [str(dxf), "--profile", "GB_T_TIER1", "--waivers", str(wf), "--out", str(out_json)]
            )
            rep = json.loads(out_json.read_text(encoding="utf-8"))
            assert code == 2
            assert rep["verdict"] == "unknown"
            assert any(b["id"] == "waiver.config" for b in rep["blocked"])

            store = StagingStore(base / f"staging_{idx}")
            server = create_server(store)
            staged = _call(server, "deliver_stage", {"paths": str(dxf), "profile": "GB_T_TIER1", "waivers": str(wf)})
            verified = _call(server, "deliver_verify", {"staging_id": staged["staging_id"]})
            assert verified["ok"] is False
            assert verified["verdict"] == "UNKNOWN"
            assert verified["code"] == "E_NOT_JUDGED"


def test_waiver_cannot_bypass_blocked_or_abstained_unknown():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        corrupt = base / "corrupt.dxf"
        corrupt.write_bytes(b"NOT A DXF\n" + b"x" * 3000)
        corrupt_waiver = _write_waivers(
            base / "corrupt_w.toml",
            """
            [[waiver]]
            code = "dxf.parsed"
            file = "corrupt.dxf"
            reason = "Try to waive a blocked reader check"
            expires = "2099-12-31"
            """,
        )

        out_c = base / "corrupt.json"
        c_code, _ = _run_cli(
            [str(corrupt), "--profile", "GB_T_TIER1", "--waivers", str(corrupt_waiver), "--out", str(out_c)]
        )
        c_rep = json.loads(out_c.read_text(encoding="utf-8"))
        assert c_code == 2
        assert c_rep["verdict"] == "unknown"
        assert c_rep["counts"]["waived"] == 0

        sw_dxf = ROOT / "benchmarks" / "fixtures" / "real_sw" / "part-001.dxf"
        sw_waiver = _write_waivers(
            base / "sw_w.toml",
            """
            [[waiver]]
            rule = "gb.title_block"
            file = "*.dxf"
            reason = "Try to waive abstention"
            expires = "2099-12-31"

            [[waiver]]
            rule = "gb.sheet_size"
            file = "*.dxf"
            reason = "Try to waive abstention"
            expires = "2099-12-31"

            [[waiver]]
            rule = "gb.layer_taxonomy"
            file = "*.dxf"
            reason = "Try to waive abstention"
            expires = "2099-12-31"
            """,
        )
        out_sw = base / "sw.json"
        sw_code, _ = _run_cli(
            [str(sw_dxf), "--profile", "GB_T_TIER1", "--waivers", str(sw_waiver), "--out", str(out_sw)]
        )
        sw_rep = json.loads(out_sw.read_text(encoding="utf-8"))
        assert sw_code == 2
        assert sw_rep["verdict"] == "unknown"
        assert sw_rep["counts"]["waived"] == 0

        store = StagingStore(base / "staging")
        server = create_server(store)
        for target, wf in ((corrupt, corrupt_waiver), (sw_dxf, sw_waiver)):
            staged = _call(server, "deliver_stage", {"paths": str(target), "profile": "GB_T_TIER1", "waivers": str(wf)})
            verified = _call(server, "deliver_verify", {"staging_id": staged["staging_id"]})
            assert verified["ok"] is False
            assert verified["verdict"] == "UNKNOWN"
            assert verified["code"] == "E_NOT_JUDGED"
            assert verified["counts"]["waived"] == 0


def test_waiver_auto_discovery_and_mcp_tamper_detection():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        work = base / "delivery_pkg"
        work.mkdir()
        dxf = work / "blank_title.dxf"
        _build_gb_dxf(dxf, blank_title=True)
        waiver_file = _write_waivers(
            work / DEFAULT_WAIVERS_FILENAME,
            """
            [[waiver]]
            code = "E_TITLE_BLOCK_BLANK"
            file = "blank_title.dxf"
            reason = "Auto-discovered waiver"
            expires = "2099-12-31"
            """,
        )

        # CLI auto-discovers .cad-deliver-waivers.toml and skips it as an artefact
        out_json = base / "delivery.json"
        code, tty_out = _run_cli([str(work), "--profile", "GB_T_TIER1", "--out", str(out_json)])
        rep = json.loads(out_json.read_text(encoding="utf-8"))
        assert code == 0
        assert rep["verdict"] == "pass"
        assert rep["counts"]["files"] == 1
        assert rep["counts"]["waived"] == 1
        assert "  waiv E_TITLE_BLOCK_BLANK" in tty_out

        # MCP does NOT auto-discover waivers unless auto_waivers=True is passed
        store = StagingStore(base / "staging")
        server = create_server(store)
        staged_default = _call(server, "deliver_stage", {"paths": str(work), "profile": "GB_T_TIER1"})
        assert staged_default["ok"] is True
        assert "waivers" not in staged_default

        # Opting in via auto_waivers=True pins it and catches post-verify edits
        staged = _call(
            server,
            "deliver_stage",
            {"paths": str(work), "profile": "GB_T_TIER1", "auto_waivers": True},
        )
        assert staged["ok"] is True
        assert staged["unsupported"] == []
        assert staged["waivers"]["path"] == str(waiver_file.resolve())
        sid = staged["staging_id"]

        verified = _call(server, "deliver_verify", {"staging_id": sid})
        assert verified["ok"] is True and verified["verdict"] == "PASS"

        # Tamper with the waiver file between verify and commit
        waiver_file.write_text(
            waiver_file.read_text(encoding="utf-8") + "# tampered\n", encoding="utf-8"
        )
        committed = _call(server, "deliver_commit", {"staging_id": sid, "target_dir": str(base / "release")})
        assert committed["ok"] is False
        assert committed["code"] == "E_HASH_CHANGED"
        assert not (base / "release").exists()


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
    print(f"\nwaivers: {len(tests) - failed}/{len(tests)} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
