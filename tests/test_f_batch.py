"""Tests for Batch F (v1.7.0): fix plans, confidence, redaction, git diff, and caching."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import ezdxf

from cad_deliver import cli
from cad_deliver.core import sha256


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


def _build_fixable_dxf(path: Path, *, fill_title: bool = False) -> None:
    doc = ezdxf.new("R2018", setup=True)
    doc.header["$INSUNITS"] = 0  # triggers set_var $INSUNITS -> 4
    doc.layers.add("粗实线", lineweight=50)
    doc.layers.add("标注", lineweight=13)
    doc.styles.add("GB", font="fangsong.ttf")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=True, dxfattribs={"layer": "粗实线"})
    dim = msp.add_linear_dim(base=(0, -12), p1=(0, 0), p2=(100, 0), dxfattribs={"layer": "0"})
    dim.render()  # dimension on layer 0 -> move_entity to 标注
    blk = doc.blocks.new("TITLEBLOCK")
    blk.add_attdef("图名", insert=(5, 5), dxfattribs={"height": 3.5, "style": "GB"})
    blk.add_attdef("图号", insert=(5, 10), dxfattribs={"height": 3.5, "style": "GB"})
    blk.add_attdef("比例", insert=(5, 15), dxfattribs={"height": 3.5, "style": "GB"})
    sheet = doc.layouts.get("Layout1")
    sheet.dxf.paper_width, sheet.dxf.paper_height = 420.0, 297.0
    sheet.add_blockref("TITLEBLOCK", (10, 10)).add_auto_attribs(
        {"图名": "盖板" if fill_title else "", "图号": "GB-100", "比例": "1:1"}
    )
    sheet.add_text("比例 1:1", dxfattribs={"height": 4, "style": "GB"}).set_placement((20, 20))
    doc.saveas(path)


def _build_scaled_dxf(path: Path) -> None:
    doc = ezdxf.new("R2018", setup=True)
    doc.header["$INSUNITS"] = 4
    doc.layers.add("粗实线", lineweight=50)
    doc.layers.add("标注", lineweight=13)
    doc.styles.add("GB", font="fangsong.ttf")
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=True, dxfattribs={"layer": "粗实线"})
    msp.add_linear_dim(base=(0, -12), p1=(0, 0), p2=(100, 0), dimstyle="Standard", text="200", dxfattribs={"layer": "标注"}).render()
    msp.add_linear_dim(base=(112, 0), p1=(100, 0), p2=(100, 60), angle=90, dimstyle="Standard", text="120", dxfattribs={"layer": "标注"}).render()
    blk = doc.blocks.new("TITLEBLOCK")
    blk.add_attdef("图名", insert=(5, 5), dxfattribs={"height": 3.5, "style": "GB"})
    blk.add_attdef("图号", insert=(5, 10), dxfattribs={"height": 3.5, "style": "GB"})
    blk.add_attdef("比例", insert=(5, 15), dxfattribs={"height": 3.5, "style": "GB"})
    sheet = doc.layouts.get("Layout1")
    sheet.dxf.paper_width, sheet.dxf.paper_height = 420.0, 297.0
    sheet.add_blockref("TITLEBLOCK", (10, 10)).add_auto_attribs(
        {"图名": "板", "图号": "GB-200", "比例": "1:2"}
    )
    sheet.add_text("比例 1:2", dxfattribs={"height": 4, "style": "GB"}).set_placement((20, 20))
    doc.saveas(path)


def test_fix_dry_run_does_not_modify_files_and_outputs_safe_ops():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = base / "fixme.dxf"
        _build_fixable_dxf(dxf)
        before_sha = sha256(dxf)

        out = base / "delivery.json"
        rc, stdout, _ = _run_cli(
            [str(dxf), "--isolated", "--profile", "GB_T_TIER1", "--fix-dry-run", "--out", str(out)]
        )
        assert rc == 1
        assert sha256(dxf) == before_sha, "--fix-dry-run must never modify the drawing"
        data = json.loads(stdout)
        ops = data["plans"][0]["ops"]
        op_kinds = {op["op"] for op in ops}
        assert {"set_var", "move_entity"}.issubset(op_kinds), ops
        assert "set_attrib" not in op_kinds, "must never auto-fill blank title-block fields with TBD"


def test_apply_fixes_edits_copy_only_and_keeps_original_verdict():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = base / "fixme.dxf"
        _build_fixable_dxf(dxf, fill_title=True)
        before_sha = sha256(dxf)
        fix_dir = base / "fixed_copies"
        out = base / "delivery.json"

        rc, _, _ = _run_cli(
            [
                str(dxf),
                "--isolated",
                "--profile",
                "GB_T_TIER1",
                "--apply-fixes",
                "--fix-out-dir",
                str(fix_dir),
                "--out",
                str(out),
            ]
        )
        assert sha256(dxf) == before_sha, "--apply-fixes must never mutate the original"
        rep = json.loads(out.read_text(encoding="utf-8"))
        # Top-level verdict & exit code remain bound to original target
        assert rc == 1
        assert rep["verdict"] == "fail"
        assert rep["fix_applied"]["before_verdict"] == "fail"
        assert rep["fix_applied"]["after_verdict"] == "pass"
        assert rep["fix_applied"]["after_counts"]["failures"] == 0
        copy_file = fix_dir / "fixme.dxf"
        assert copy_file.is_file()
        assert sha256(copy_file) != before_sha

        # Blank title block stays FAIL even after copy fixes (no TBD bypass)
        blank = base / "blank.dxf"
        _build_fixable_dxf(blank, fill_title=False)
        out_b = base / "blank.json"
        rc_b, _, _ = _run_cli(
            [
                str(blank),
                "--isolated",
                "--profile",
                "GB_T_TIER1",
                "--apply-fixes",
                "--fix-out-dir",
                str(base / "fixed_blank"),
                "--out",
                str(out_b),
            ]
        )
        rep_b = json.loads(out_b.read_text(encoding="utf-8"))
        assert rc_b == 1
        assert rep_b["fix_applied"]["after_verdict"] == "fail"


def test_apply_fixes_preserves_subdirs_and_refuses_overwrite():
    from cad_deliver.parsers.dxf_fixer import apply_fix_plan_to_copy

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        sub_a = base / "src" / "a"
        sub_b = base / "src" / "b"
        sub_a.mkdir(parents=True)
        sub_b.mkdir(parents=True)
        _build_fixable_dxf(sub_a / "part.dxf", fill_title=True)
        _build_fixable_dxf(sub_b / "part.dxf", fill_title=True)
        fix_dir = base / "fixed"
        out = base / "delivery.json"

        rc, _, _ = _run_cli(
            [
                str(base / "src"),
                "--isolated",
                "--profile",
                "GB_T_TIER1",
                "--apply-fixes",
                "--fix-out-dir",
                str(fix_dir),
                "--out",
                str(out),
            ]
        )
        assert rc == 1
        assert (fix_dir / "a" / "part.dxf").is_file()
        assert (fix_dir / "b" / "part.dxf").is_file()

        # Refuses silent overwrite when overwrite=False
        try:
            apply_fix_plan_to_copy(
                sub_a / "part.dxf",
                [{"op": "set_var", "name": "$INSUNITS", "value": 4}],
                fix_dir,
                rel_path="a/part.dxf",
            )
            raise AssertionError("expected FileExistsError")
        except FileExistsError:
            pass

        # Explicit set_attrib with real value still works programmatically
        res = apply_fix_plan_to_copy(
            sub_a / "part.dxf",
            [{"op": "set_attrib", "block": "TITLEBLOCK", "tag": "图名", "value": "支座"}],
            base / "manual_fix",
            rel_path="a/part.dxf",
        )
        assert res["applied"] and res["applied"][0]["op"] == "set_attrib"


def test_confidence_marks_scaled_sheet_as_inferred():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = base / "scaled.dxf"
        _build_scaled_dxf(dxf)
        out = base / "delivery.json"
        rc, _, _ = _run_cli([str(dxf), "--isolated", "--profile", "GB_T_TIER1", "--out", str(out)])
        rep = json.loads(out.read_text(encoding="utf-8"))
        assert rc == 0
        assert rep["confidence"]["inferred"] >= 1
        dim_rules = [r for r in rep["rules"] if r["rule"] == "gb.dim_text"]
        assert dim_rules and dim_rules[0]["confidence"] == "inferred"
        other_rules = [r for r in rep["rules"] if r["rule"] != "gb.dim_text"]
        assert other_rules and all(r["confidence"] == "measured" for r in other_rules)


def test_redact_removes_absolute_paths_and_username():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"
        out = base / "redacted.json"
        rc, stdout, _ = _run_cli(
            [str(dxf), "--isolated", "--profile", "GB_T_TIER1", "--redact", "--format", "json", "--out", str(out)]
        )
        assert rc == 0
        raw_disk = out.read_text(encoding="utf-8")
        user = (os.environ.get("USERNAME") or os.environ.get("USER") or "").strip()
        home = str(Path.home())
        for text in (raw_disk, stdout):
            assert home.lower() not in text.lower()
            if user and len(user) >= 3:
                assert user.lower() not in text.lower()
            parsed = json.loads(text)
            assert not any(":\\" in t or t.startswith("/") for t in parsed["targets"])


def test_new_from_rev_filters_to_git_changed_files():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        repo = base / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)

        good = repo / "good.dxf"
        bad = repo / "bad.dxf"
        _build_scaled_dxf(good)
        _build_fixable_dxf(bad)
        subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo), check=True)

        # Clean tree -> 0 changed files -> PASS with explicit diff_filter & not_checked note
        out_clean = base / "clean.json"
        rc_clean, tty_clean, _ = _run_cli(
            [str(repo), "--isolated", "--profile", "GB_T_TIER1", "--new-from-rev", "HEAD", "--out", str(out_clean)]
        )
        assert rc_clean == 0
        rep_clean = json.loads(out_clean.read_text(encoding="utf-8"))
        assert rep_clean["counts"]["files"] == 0
        assert rep_clean["diff_filter"] == {"rev": "HEAD", "changed_files": 0}
        assert any("no files changed since HEAD" in s for s in rep_clean["not_checked"])
        assert "note: no files changed since HEAD" in tty_clean

        # Touch only good.dxf -> bad.dxf is skipped -> PASS
        good.write_bytes(good.read_bytes() + b"\n")
        out_diff = base / "diff.json"
        rc_diff, _, _ = _run_cli(
            [str(repo), "--isolated", "--profile", "GB_T_TIER1", "--new-from-rev", "HEAD", "--out", str(out_diff)]
        )
        rep_diff = json.loads(out_diff.read_text(encoding="utf-8"))
        assert rc_diff == 0
        assert rep_diff["counts"]["files"] == 1
        assert rep_diff["files"][0]["path"].endswith("good.dxf")


def test_sha256_cache_reuses_verdict():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        dxf = ROOT / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"
        cache_dir = base / "cache"
        out1 = base / "o1.json"
        out2 = base / "o2.json"

        rc1, _, _ = _run_cli(
            [str(dxf), "--isolated", "--profile", "GB_T_TIER1", "--cache-dir", str(cache_dir), "--out", str(out1)]
        )
        cached_files = list(cache_dir.glob("*.json"))
        assert rc1 == 0 and len(cached_files) == 1

        rc2, _, _ = _run_cli(
            [str(dxf), "--isolated", "--profile", "GB_T_TIER1", "--cache-dir", str(cache_dir), "--out", str(out2)]
        )
        assert rc2 == 0
        r1 = json.loads(out1.read_text(encoding="utf-8"))
        r2 = json.loads(out2.read_text(encoding="utf-8"))
        assert r1["verdict"] == r2["verdict"]
        assert r1["counts"] == r2["counts"]
        assert r1["rules"] == r2["rules"]


def test_external_rule_source_change_invalidates_ruleset_digest():
    from cad_deliver.rules import (
        load_rules_from_dir,
        register_profile,
        reset_custom_profiles,
        ruleset_digest,
        unregister_external_rules,
    )

    with tempfile.TemporaryDirectory() as tmp:
        rdir = Path(tmp)
        rule_file = rdir / "ext_cache_rule.py"
        tpl = (
            "from cad_deliver.models import Severity\n"
            "from cad_deliver.rules.base import BaseStandardRule, RuleResult, register_rule\n"
            "@register_rule\n"
            "class CacheTestRule(BaseStandardRule):\n"
            "    rule_id = 'co.cache_test'\n"
            "    codes = ('E_CACHE_TEST',)\n"
            "    default_severity = Severity.ERROR\n"
            "    def check(self, drawing, ctx):\n"
            "        return [RuleResult(self.rule_id, 'E_CACHE_TEST', {ok}, Severity.ERROR, 'msg')]\n"
        )
        try:
            rule_file.write_text(tpl.format(ok="True"), encoding="utf-8")
            load_rules_from_dir(rdir)
            register_profile("CACHE_EXT", ["co.cache_test"])
            d1 = ruleset_digest("CACHE_EXT")

            unregister_external_rules()
            reset_custom_profiles()

            rule_file.write_text(tpl.format(ok="False"), encoding="utf-8")
            load_rules_from_dir(rdir)
            register_profile("CACHE_EXT", ["co.cache_test"])
            d2 = ruleset_digest("CACHE_EXT")

            assert d1 != d2, "external rule source change must invalidate ruleset_digest"
        finally:
            unregister_external_rules()
            reset_custom_profiles()


def test_collect_skips_cad_deliver_fixed_dir():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        _build_scaled_dxf(base / "orig.dxf")
        fixed = base / "cad-deliver-fixed"
        fixed.mkdir()
        _build_scaled_dxf(fixed / "orig.dxf")
        collected = cli.collect([str(base)])
        assert len(collected) == 1 and collected[0].endswith("orig.dxf")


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
    print(f"\nf_batch: {len(tests) - failed}/{len(tests)} passed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
