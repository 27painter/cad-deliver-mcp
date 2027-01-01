"""Tests for configuration file discovery, precedence, validation, and severity overrides."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import ezdxf

from cad_deliver import cli


def _run_cli(argv: list[str], env_extra: dict[str, str] | None = None) -> tuple[int, str, str]:
    old_env = {}
    if env_extra:
        for k, v in env_extra.items():
            old_env[k] = os.environ.get(k)
            os.environ[k] = v
    out = io.StringIO()
    err = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
    finally:
        if env_extra:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
    return code, out.getvalue(), err.getvalue()


def _build_blank_title_dxf(path: Path) -> None:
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
        {"图名": "", "图号": "GB-001", "比例": "1:1"}
    )
    sheet.add_text("比例 1:1", dxfattribs={"height": 4, "style": "GB"}).set_placement((20, 20))
    doc.saveas(path)


def test_upward_discovery_cad_deliver_toml_and_pyproject():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        sub = base / "proj" / "drawings" / "batch1"
        sub.mkdir(parents=True)
        dxf = sub / "part.dxf"
        _build_blank_title_dxf(dxf)

        # pyproject.toml at project root enables GB_T_TIER1 -> FAIL (1)
        (base / "proj" / "pyproject.toml").write_text(
            '[tool.cad-deliver]\nprofile = "GB_T_TIER1"\n', encoding="utf-8"
        )
        out_pyproj = base / "out_pyproj.json"
        rc, _, _ = _run_cli([str(sub), "--out", str(out_pyproj)], {"CAD_DELIVER_USER_CONFIG": str(base / "none.toml")})
        assert rc == 1
        assert json.loads(out_pyproj.read_text(encoding="utf-8"))["profile"] == "GB_T_TIER1"

        # cad-deliver.toml in same folder overrides upward pyproject.toml -> LEGACY_COMPAT (0)
        (base / "proj" / "cad-deliver.toml").write_text(
            'profile = "LEGACY_COMPAT"\n', encoding="utf-8"
        )
        out_cad = base / "out_cad.json"
        rc2, _, _ = _run_cli([str(sub), "--out", str(out_cad)], {"CAD_DELIVER_USER_CONFIG": str(base / "none.toml")})
        assert rc2 == 0
        assert json.loads(out_cad.read_text(encoding="utf-8"))["profile"] == "LEGACY_COMPAT"


def test_precedence_four_levels():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        proj = base / "proj"
        proj.mkdir()
        dxf = proj / "part.dxf"
        _build_blank_title_dxf(dxf)
        user_cfg = base / "user.toml"
        user_cfg.write_text('profile = "GB_T_TIER1"\n', encoding="utf-8")
        explicit_cfg = base / "explicit.toml"
        explicit_cfg.write_text('profile = "LEGACY_COMPAT"\n', encoding="utf-8")
        env = {"CAD_DELIVER_USER_CONFIG": str(user_cfg)}

        # 1. User config applies when no project config exists
        out1 = base / "o1.json"
        rc1, _, _ = _run_cli([str(proj), "--out", str(out1)], env)
        assert rc1 == 1 and json.loads(out1.read_text(encoding="utf-8"))["profile"] == "GB_T_TIER1"

        # 2. Upward project config overrides user config
        (proj / "cad-deliver.toml").write_text('profile = "GEOMETRY_ONLY"\n', encoding="utf-8")
        out2 = base / "o2.json"
        rc2, _, _ = _run_cli([str(proj), "--out", str(out2)], env)
        assert rc2 == 0 and json.loads(out2.read_text(encoding="utf-8"))["profile"] == "GEOMETRY_ONLY"

        # 3. Explicit --config file overrides project config
        out3 = base / "o3.json"
        rc3, _, _ = _run_cli([str(proj), "--config", str(explicit_cfg), "--out", str(out3)], env)
        assert rc3 == 0 and json.loads(out3.read_text(encoding="utf-8"))["profile"] == "LEGACY_COMPAT"

        # 4. Inline --config "key = value" overrides explicit file
        out4 = base / "o4.json"
        rc4, _, _ = _run_cli(
            [str(proj), "--config", str(explicit_cfg), "--config", "profile = 'GB_T_TIER1'", "--out", str(out4)],
            env,
        )
        assert rc4 == 1 and json.loads(out4.read_text(encoding="utf-8"))["profile"] == "GB_T_TIER1"

        # 5. CLI --profile overrides inline --config
        out5 = base / "o5.json"
        rc5, _, _ = _run_cli(
            [
                str(proj),
                "--config",
                "profile = 'GB_T_TIER1'",
                "--profile",
                "LEGACY_COMPAT",
                "--out",
                str(out5),
            ],
            env,
        )
        assert rc5 == 0 and json.loads(out5.read_text(encoding="utf-8"))["profile"] == "LEGACY_COMPAT"


def test_isolated_ignores_config_and_auto_waivers():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        work = base / "work"
        work.mkdir()
        dxf = work / "part.dxf"
        _build_blank_title_dxf(dxf)
        (work / "cad-deliver.toml").write_text('profile = "GB_T_TIER1"\n', encoding="utf-8")
        (work / ".cad-deliver-waivers.toml").write_text(
            '[[waiver]]\ncode = "E_TITLE_BLOCK_BLANK"\nfile = "part.dxf"\n'
            'reason = "auto waiver"\nexpires = "2099-12-31"\n',
            encoding="utf-8",
        )
        user_cfg = base / "user.toml"
        user_cfg.write_text('profile = "GB_T_TIER1"\n', encoding="utf-8")
        env = {"CAD_DELIVER_USER_CONFIG": str(user_cfg)}

        # Without --isolated: GB_T_TIER1 + auto waiver -> PASS (waived=1)
        out_normal = base / "normal.json"
        rc_n, _, _ = _run_cli([str(work), "--out", str(out_normal)], env)
        rep_n = json.loads(out_normal.read_text(encoding="utf-8"))
        assert rc_n == 0 and rep_n["profile"] == "GB_T_TIER1" and rep_n["counts"]["waived"] == 1

        # With --isolated: falls back to LEGACY_COMPAT, ignores auto waiver
        out_iso = base / "iso.json"
        rc_i, _, _ = _run_cli([str(work), "--isolated", "--out", str(out_iso)], env)
        rep_i = json.loads(out_iso.read_text(encoding="utf-8"))
        assert rc_i == 0 and rep_i["profile"] == "LEGACY_COMPAT" and rep_i["counts"]["waived"] == 0

        # With --isolated --profile GB_T_TIER1: auto waiver still ignored -> FAIL (1)
        out_iso_gb = base / "iso_gb.json"
        rc_ig, _, _ = _run_cli(
            [str(work), "--isolated", "--profile", "GB_T_TIER1", "--out", str(out_iso_gb)], env
        )
        rep_ig = json.loads(out_iso_gb.read_text(encoding="utf-8"))
        assert rc_ig == 1 and rep_ig["counts"]["waived"] == 0


def test_bad_toml_and_invalid_values_fail_loudly():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"

        bad_toml = base / "bad.toml"
        bad_toml.write_text("profile = [\n", encoding="utf-8")
        bad_profile = base / "bad_profile.toml"
        bad_profile.write_text('profile = "DOES_NOT_EXIST"\n', encoding="utf-8")
        bad_fmt = base / "bad_fmt.toml"
        bad_fmt.write_text('format = "xml"\n', encoding="utf-8")
        missing = base / "missing.toml"

        for cfg_arg in (str(bad_toml), str(bad_profile), str(bad_fmt), str(missing)):
            rc, _, err = _run_cli([str(dxf), "--config", cfg_arg, "--out", str(base / "o.json")])
            assert rc == 2, f"expected exit 2 for {cfg_arg}, got {rc}"
            assert "config error:" in err


def test_unknown_config_keys_warn_without_crashing():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"
        cfg = base / "warn.toml"
        cfg.write_text('profile = "GB_T_TIER1"\nfuture_option = 42\n', encoding="utf-8")
        out = base / "out.json"
        rc, _, err = _run_cli([str(dxf), "--config", str(cfg), "--out", str(out)])
        assert rc == 0
        assert "unknown configuration key" in err
        assert "future_option" in err
        assert json.loads(out.read_text(encoding="utf-8"))["profile"] == "GB_T_TIER1"


def test_severity_override_escalates_warning_to_error():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        work = base / "work"
        work.mkdir()
        dxf = work / "unclassified_layer.dxf"
        doc = ezdxf.new("R2018", setup=True)
        doc.header["$INSUNITS"] = 4
        doc.layers.add("粗实线", lineweight=50)
        doc.layers.add("标注", lineweight=13)
        doc.layers.add("MISC_MYSTERY", lineweight=13)
        doc.styles.add("GB", font="fangsong.ttf")
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=True, dxfattribs={"layer": "粗实线"})
        msp.add_line((0, 0), (10, 10), dxfattribs={"layer": "MISC_MYSTERY"})
        msp.add_linear_dim(base=(0, -12), p1=(0, 0), p2=(100, 0), dxfattribs={"layer": "标注"}).render()
        blk = doc.blocks.new("TITLEBLOCK")
        blk.add_attdef("图名", insert=(5, 5), dxfattribs={"height": 3.5, "style": "GB"})
        blk.add_attdef("图号", insert=(5, 10), dxfattribs={"height": 3.5, "style": "GB"})
        blk.add_attdef("比例", insert=(5, 15), dxfattribs={"height": 3.5, "style": "GB"})
        sheet = doc.layouts.get("Layout1")
        sheet.dxf.paper_width, sheet.dxf.paper_height = 420.0, 297.0
        sheet.add_blockref("TITLEBLOCK", (10, 10)).add_auto_attribs(
            {"图名": "板", "图号": "GB-1", "比例": "1:1"}
        )
        sheet.add_text("比例 1:1", dxfattribs={"height": 4, "style": "GB"}).set_placement((20, 20))
        doc.saveas(dxf)

        # Default GB_T_TIER1: W_LAYER_UNCLASSIFIED is warning -> PASS (0)
        out_w = base / "warn.json"
        rc_w, _, _ = _run_cli([str(work), "--isolated", "--profile", "GB_T_TIER1", "--out", str(out_w)])
        assert rc_w == 0

        # Config escalates W_LAYER_UNCLASSIFIED to error -> FAIL (1)
        (work / "cad-deliver.toml").write_text(
            'profile = "GB_T_TIER1"\n[severity]\nW_LAYER_UNCLASSIFIED = "error"\n',
            encoding="utf-8",
        )
        out_e = base / "err.json"
        rc_e, _, _ = _run_cli([str(work), "--out", str(out_e)], {"CAD_DELIVER_USER_CONFIG": str(base / "none.toml")})
        rep_e = json.loads(out_e.read_text(encoding="utf-8"))
        assert rc_e == 1
        assert rep_e["verdict"] == "fail"
        assert rep_e["counts"]["failures"] == 1


def test_mcp_user_config_fallback_for_allowed_targets():
    import asyncio
    import inspect
    from cad_deliver.server import create_server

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

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        allowed = base / "approved"
        denied = base / "denied"
        allowed.mkdir()
        denied.mkdir()
        staging = base / "user_staging"
        user_cfg = base / "user.toml"
        user_cfg.write_text(
            f'staging_dir = {json.dumps(str(staging))}\n'
            f'allowed_targets = [{json.dumps(str(allowed))}]\n',
            encoding="utf-8",
        )
        dxf = ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"

        old_ucfg = os.environ.get("CAD_DELIVER_USER_CONFIG")
        old_allowed = os.environ.pop("CAD_DELIVER_ALLOWED_TARGETS", None)
        old_staging = os.environ.pop("CAD_DELIVER_STAGING", None)
        os.environ["CAD_DELIVER_USER_CONFIG"] = str(user_cfg)
        try:
            server = create_server()
            staged = _call(server, "deliver_stage", {"paths": str(dxf), "profile": "GB_T_TIER1"})
            sid = staged["staging_id"]
            assert (staging / sid).exists(), "expected MCP staging_dir fallback from user config"
            verified = _call(server, "deliver_verify", {"staging_id": sid})
            assert verified["ok"] is True

            bad_commit = _call(server, "deliver_commit", {"staging_id": sid, "target_dir": str(denied)})
            assert bad_commit["ok"] is False and bad_commit["code"] == "E_TARGET_NOT_ALLOWED"

            ok_commit = _call(server, "deliver_commit", {"staging_id": sid, "target_dir": str(allowed)})
            assert ok_commit["ok"] is True
        finally:
            if old_ucfg is None:
                os.environ.pop("CAD_DELIVER_USER_CONFIG", None)
            else:
                os.environ["CAD_DELIVER_USER_CONFIG"] = old_ucfg
            if old_allowed is not None:
                os.environ["CAD_DELIVER_ALLOWED_TARGETS"] = old_allowed
            if old_staging is not None:
                os.environ["CAD_DELIVER_STAGING"] = old_staging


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
    print(f"\nconfig: {len(tests) - failed}/{len(tests)} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
