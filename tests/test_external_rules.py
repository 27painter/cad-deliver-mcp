"""Tests for external rule loading (entry points & --rules-dir) and custom profiles."""

from __future__ import annotations

import contextlib
import importlib.metadata
import io
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import ezdxf

from cad_deliver import cli
from cad_deliver.rules import (
    RulePluginError,
    load_entry_point_rules,
    load_rules_from_dir,
    register_profile,
    reset_custom_profiles,
    rules_catalog,
    unregister_external_rules,
)

EXT_RULE_DIR = ROOT / "tests" / "fixtures" / "ext_rule"


def _cleanup() -> None:
    reset_custom_profiles()
    unregister_external_rules()


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def _build_dxf(path: Path, *, dwg_no: str) -> None:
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
        {"图名": "轴", "图号": dwg_no, "比例": "1:1"}
    )
    sheet.add_text("比例 1:1", dxfattribs={"height": 4, "style": "GB"}).set_placement((20, 20))
    doc.saveas(path)


def test_rules_dir_and_custom_profile_end_to_end():
    try:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            bad_dxf = base / "bad.dxf"
            good_dxf = base / "good.dxf"
            _build_dxf(bad_dxf, dwg_no="GB-001")
            _build_dxf(good_dxf, dwg_no="PRJ-001")

            cfg = base / "cad-deliver.toml"
            cfg.write_text(
                f'rules_dir = ["{EXT_RULE_DIR.as_posix()}"]\n'
                'profile = "COMPANY_TIER1"\n'
                "[profiles]\n"
                'COMPANY_TIER1 = ["gb.sheet_size", "co.title_code"]\n',
                encoding="utf-8",
            )

            # rules list / --json shows external source
            rc_r, out_r, _ = _run_cli(["rules", "list", "--json", "--rules-dir", str(EXT_RULE_DIR), "--isolated"])
            assert rc_r == 0
            cat = json.loads(out_r)
            ext_rows = [r for r in cat["rules"] if r["rule_id"] == "co.title_code"]
            assert len(ext_rows) == 1 and ext_rows[0]["source"] == "external"

            _cleanup()
            out_bad = base / "bad.json"
            rc_b, _, _ = _run_cli([str(bad_dxf), "--config", str(cfg), "--out", str(out_bad)])
            rep_b = json.loads(out_bad.read_text(encoding="utf-8"))
            assert rc_b == 1 and rep_b["verdict"] == "fail"
            assert any(r["code"] == "E_CO_TITLE_CODE" and not r["ok"] for r in rep_b["rules"])

            _cleanup()
            out_good = base / "good.json"
            rc_g, _, _ = _run_cli([str(good_dxf), "--config", str(cfg), "--out", str(out_good)])
            rep_g = json.loads(out_good.read_text(encoding="utf-8"))
            assert rc_g == 0 and rep_g["verdict"] == "pass"
    finally:
        _cleanup()


def test_entry_point_discovery_loads_external_rule():
    try:
        sys.path.insert(0, str(EXT_RULE_DIR))
        try:
            import co_title_code

            fake_ep = SimpleNamespace(
                name="co_title_code",
                value="co_title_code:CompanyTitleCodeRule",
                load=lambda: co_title_code.CompanyTitleCodeRule,
            )
            orig = importlib.metadata.entry_points
            importlib.metadata.entry_points = lambda *, group="": [fake_ep] if group == "cad_deliver.rules" else []
            try:
                loaded = load_entry_point_rules()
                assert "co.title_code" in loaded
                rows = {r["rule_id"]: r for r in rules_catalog()["rules"]}
                assert rows["co.title_code"]["source"] == "external"
            finally:
                importlib.metadata.entry_points = orig
        finally:
            if str(EXT_RULE_DIR) in sys.path:
                sys.path.remove(str(EXT_RULE_DIR))
    finally:
        _cleanup()


def test_unknown_rule_in_profile_and_invalid_plugins_fail_closed():
    try:
        # Unknown rule ID in custom profile fails closed
        try:
            register_profile("BAD_PROFILE", ["gb.sheet_size", "co.nonexistent"])
            raise AssertionError("expected RulePluginError for unknown rule ID")
        except RulePluginError as exc:
            assert "co.nonexistent" in str(exc)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # Unprefixed rule_id rejected
            no_prefix = base / "noprefix"
            no_prefix.mkdir()
            (no_prefix / "bad.py").write_text(
                "from cad_deliver.rules.base import BaseStandardRule\n"
                "class BadRule(BaseStandardRule):\n"
                "    rule_id = 'noprefix'\n"
                "    def check(self, drawing, ctx): return []\n",
                encoding="utf-8",
            )
            try:
                load_rules_from_dir(no_prefix)
                raise AssertionError("expected RulePluginError for unprefixed rule_id")
            except RulePluginError as exc:
                assert "namespace prefix" in str(exc)

            # Duplicate rule_id rejected
            dup_dir = base / "dup"
            dup_dir.mkdir()
            (dup_dir / "dup.py").write_text(
                "from cad_deliver.rules.base import BaseStandardRule\n"
                "class DupRule(BaseStandardRule):\n"
                "    rule_id = 'gb.sheet_size'\n"
                "    def check(self, drawing, ctx): return []\n",
                encoding="utf-8",
            )
            try:
                load_rules_from_dir(dup_dir)
                raise AssertionError("expected RulePluginError for duplicate rule_id")
            except RulePluginError as exc:
                assert "duplicate rule_id" in str(exc)

            # Layering violation (importing ezdxf) rejected before import
            bad_layer = base / "badlayer"
            bad_layer.mkdir()
            (bad_layer / "imp.py").write_text(
                "import ezdxf\n"
                "from cad_deliver.rules.base import BaseStandardRule\n"
                "class BadImp(BaseStandardRule):\n"
                "    rule_id = 'co.bad_imp'\n"
                "    def check(self, drawing, ctx): return []\n",
                encoding="utf-8",
            )
            try:
                load_rules_from_dir(bad_layer)
                raise AssertionError("expected RulePluginError for CAD library import")
            except RulePluginError as exc:
                assert "layering" in str(exc)

            # CLI exits 2 on bad custom profile
            dxf = ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"
            bad_cfg = base / "bad_prof.toml"
            bad_cfg.write_text(
                'profile = "BAD"\n[profiles]\nBAD = ["gb.sheet_size", "co.missing"]\n',
                encoding="utf-8",
            )
            rc, _, err = _run_cli([str(dxf), "--config", str(bad_cfg), "--out", str(base / "o.json")])
            assert rc == 2 and "co.missing" in err
    finally:
        _cleanup()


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
    print(f"\nexternal_rules: {len(tests) - failed}/{len(tests)} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
