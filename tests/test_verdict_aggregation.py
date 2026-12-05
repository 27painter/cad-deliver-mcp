"""Regression tests for V-batch: abstention, unknown types, and duplicate names."""

from __future__ import annotations

import asyncio
import inspect
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cad_deliver import cli, pipeline
from cad_deliver.models import StageState, Verdict
from cad_deliver.server import create_server
from cad_deliver.state_machine import DuplicateNameError, StagedFile, StagingRecord, StagingStore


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


def _write_step(target: Path, marker: str = "1") -> Path:
    lines = [
        "ISO-10303-21;",
        "HEADER;",
        f"FILE_DESCRIPTION(('marker-{marker}'),'2;1');",
        "FILE_NAME('part.step','2026-12-05T00:00:00',(''),(''),'','','');",
        "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));",
        "ENDSEC;",
        "DATA;",
    ]
    for i in range(1, 301):
        lines.append(f"#{i}=CARTESIAN_POINT('',({i}.0,0.0,0.0));")
    lines += ["ENDSEC;", "END-ISO-10303-21;", ""]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def test_sw_file_verdict_is_unknown_and_lists_abstained(root: Path):
    sw_file = root / "benchmarks" / "fixtures" / "real_sw" / "part-001.dxf"
    fv = pipeline.verify_file(sw_file, "GB_T_TIER1")

    assert fv.verdict is Verdict.UNKNOWN
    payload = fv.as_dict()
    assert payload["verdict"] == "UNKNOWN"
    for rule_id in ("gb.sheet_size", "gb.layer_taxonomy", "gb.title_block"):
        assert rule_id in payload["abstained"]

    delivery = pipeline.verify_paths([sw_file], "GB_T_TIER1")
    assert delivery.verdict is Verdict.UNKNOWN
    assert not hasattr(pipeline, "verdict_from")


def test_build_report_propagates_abstention_unknown(root: Path):
    sw_file = root / "benchmarks" / "fixtures" / "real_sw" / "part-001.dxf"
    fv = pipeline.verify_file(sw_file, "GB_T_TIER1")

    report = cli.build_report(
        [fv],
        profile_value="GB_T_TIER1",
        rule_profile="GB_T_TIER1",
        delivery_mode="normal",
        targets=[str(sw_file)],
        required=[],
    )
    assert report["verdict"] == "unknown"
    assert report["counts"]["failures"] == 0
    assert report["counts"]["blocked"] == 0


def test_cli_main_exit_codes_for_sw_and_acad(root: Path, tmp_path: Path):
    sw_file = root / "benchmarks" / "fixtures" / "real_sw" / "part-001.dxf"
    sw_out = tmp_path / "sw_delivery.json"
    sw_code = cli.main([str(sw_file), "--profile", "GB_T_TIER1", "--out", str(sw_out), "--quiet"])
    sw_report = json.loads(sw_out.read_text(encoding="utf-8"))
    assert sw_code == 2
    assert sw_report["verdict"] == "unknown"

    acad_file = root / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"
    acad_out = tmp_path / "acad_delivery.json"
    acad_code = cli.main([str(acad_file), "--profile", "GB_T_TIER1", "--out", str(acad_out), "--quiet"])
    acad_report = json.loads(acad_out.read_text(encoding="utf-8"))
    assert acad_code == 0
    assert acad_report["verdict"] == "pass"


def test_mcp_abstention_is_unknown_and_commit_refused(root: Path, tmp_path: Path):
    sw_file = root / "benchmarks" / "fixtures" / "real_sw" / "part-001.dxf"
    store = StagingStore(tmp_path / "staging")
    server = create_server(store)
    target = tmp_path / "delivery"

    staged = _call(server, "deliver_stage", {"paths": str(sw_file), "profile": "GB_T_TIER1"})
    assert staged["ok"] is True
    staging_id = staged["staging_id"]

    verified = _call(server, "deliver_verify", {"staging_id": staging_id})
    assert verified["ok"] is False
    assert verified["verdict"] == "UNKNOWN"
    assert verified["state"] == StageState.FAILED.value
    assert verified["code"] == "E_NOT_JUDGED"
    assert verified["files"][0]["abstained"]

    committed = _call(
        server, "deliver_commit", {"staging_id": staging_id, "target_dir": str(target)}
    )
    assert committed["ok"] is False
    assert committed["code"] == "E_NOT_VERIFIED"
    assert not target.exists()


def test_unsupported_txt_blocked_and_mixed_dir_judged_by_dxf(root: Path, tmp_path: Path):
    txt = tmp_path / "notes.txt"
    txt.write_text("just some notes\n", encoding="utf-8")

    fv = pipeline.verify_file(txt, "GB_T_TIER1")
    assert fv.verdict is Verdict.UNKNOWN
    assert any(c.ident == "file.kind" and not c.ok and c.severity == "blocked" for c in fv.checks)

    store = StagingStore(tmp_path / "staging")
    server = create_server(store)

    staged = _call(server, "deliver_stage", {"paths": str(txt), "profile": "GB_T_TIER1"})
    assert staged["ok"] is True
    assert staged["unsupported"] == [str(txt)]
    assert "note" in staged

    verified = _call(server, "deliver_verify", {"staging_id": staged["staging_id"]})
    assert verified["ok"] is False
    assert verified["verdict"] == "UNKNOWN"
    assert verified["state"] == StageState.FAILED.value

    committed = _call(
        server,
        "deliver_commit",
        {"staging_id": staged["staging_id"], "target_dir": str(tmp_path / "txt_out")},
    )
    assert committed["ok"] is False
    assert committed["code"] == "E_NOT_VERIFIED"
    assert not (tmp_path / "txt_out").exists()

    # Mixed directory: PART-001.DXF + notes.txt
    mixed = tmp_path / "mixed"
    mixed.mkdir()
    acad_src = root / "benchmarks" / "fixtures" / "real" / "PART-001.DXF"
    shutil.copy2(acad_src, mixed / "PART-001.DXF")
    shutil.copy2(txt, mixed / "notes.txt")

    staged_mixed = _call(server, "deliver_stage", {"paths": str(mixed), "profile": "GB_T_TIER1"})
    assert staged_mixed["ok"] is True
    assert [f["name"] for f in staged_mixed["files"]] == ["PART-001.DXF"]
    assert staged_mixed["unsupported"] == [str(mixed / "notes.txt")]
    assert "note" in staged_mixed

    verified_mixed = _call(server, "deliver_verify", {"staging_id": staged_mixed["staging_id"]})
    assert verified_mixed["ok"] is True
    assert verified_mixed["verdict"] == "PASS"
    assert verified_mixed["state"] == StageState.VERIFIED.value

    out_dir = tmp_path / "mixed_out"
    committed_mixed = _call(
        server, "deliver_commit", {"staging_id": staged_mixed["staging_id"], "target_dir": str(out_dir)}
    )
    assert committed_mixed["ok"] is True
    assert (out_dir / "PART-001.DXF").is_file()
    assert not (out_dir / "notes.txt").exists()

    # CLI on mixed dir stays PASS / 0 in both GB_T_TIER1 and LEGACY_COMPAT.
    for profile, out_name in (("GB_T_TIER1", "mix_gb.json"), ("LEGACY_COMPAT", "mix_leg.json")):
        out_json = tmp_path / out_name
        code = cli.main([str(mixed), "--profile", profile, "--out", str(out_json), "--quiet"])
        rep = json.loads(out_json.read_text(encoding="utf-8"))
        assert code == 0
        assert rep["verdict"] == "pass"


def test_cli_pure_txt_is_unknown_and_empty_dir_is_fail(tmp_path: Path):
    txt_dir = tmp_path / "only_txt"
    txt_dir.mkdir()
    (txt_dir / "notes.txt").write_text("just some notes\n", encoding="utf-8")

    txt_out = tmp_path / "txt_delivery.json"
    code = cli.main([str(txt_dir), "--out", str(txt_out), "--quiet"])
    report = json.loads(txt_out.read_text(encoding="utf-8"))
    assert code == 2
    assert report["verdict"] == "unknown"
    assert report["counts"]["blocked"] == 1
    assert report["counts"]["failures"] == 0
    assert report["blocked"][0]["id"] == "file.kind"

    req_out = tmp_path / "txt_req_delivery.json"
    req_code = cli.main([str(txt_dir), "--require", "drawing", "--out", str(req_out), "--quiet"])
    req_report = json.loads(req_out.read_text(encoding="utf-8"))
    assert req_code == 1
    assert req_report["verdict"] == "fail"
    assert req_report["missing"] == ["drawing"]

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    empty_out = tmp_path / "empty_delivery.json"
    empty_code = cli.main([str(empty_dir), "--out", str(empty_out), "--quiet"])
    empty_report = json.loads(empty_out.read_text(encoding="utf-8"))
    assert empty_code == 1
    assert empty_report["verdict"] == "fail"
    assert empty_report["counts"]["failures"] == 1


def test_duplicate_filenames_refused_with_e_duplicate_name(tmp_path: Path):
    part_a = _write_step(tmp_path / "src" / "a" / "part.step", marker="A")
    part_b = _write_step(tmp_path / "src" / "b" / "part.step", marker="B")

    store = StagingStore(tmp_path / "staging_direct")
    try:
        store.create([part_a, part_b], "GB_T_TIER1")
        raise AssertionError("expected DuplicateNameError")
    except DuplicateNameError as exc:
        assert exc.duplicates == ["part.step"]
    assert list(store.root.iterdir()) == []

    mcp_store = StagingStore(tmp_path / "staging_mcp")
    server = create_server(mcp_store)
    staged = _call(
        server, "deliver_stage", {"paths": str(tmp_path / "src"), "profile": "GB_T_TIER1"}
    )
    assert staged["ok"] is False
    assert staged["code"] == "E_DUPLICATE_NAME"
    assert staged["duplicates"] == ["part.step"]
    assert list(mcp_store.root.iterdir()) == []

    # Defensive guard in deliver_commit if a record somehow holds duplicate item.name.
    commit_store = StagingStore(tmp_path / "staging_commit")
    commit_server = create_server(commit_store)
    single = commit_store.create([part_a], "GB_T_TIER1")
    copy = StagedFile(
        name=single.files[0].name,
        rel=single.files[0].rel,
        bytes=single.files[0].bytes,
        sha256=single.files[0].sha256,
        source=str(part_b),
    )
    bad_record = StagingRecord(
        staging_id=single.staging_id,
        state=StageState.VERIFIED.value,
        profile=single.profile,
        created_at=single.created_at,
        updated_at=single.updated_at,
        files=[single.files[0], copy],
        verdict="PASS",
    )
    commit_store.save(bad_record)

    target_dir = tmp_path / "commit_out"
    committed = _call(
        commit_server,
        "deliver_commit",
        {"staging_id": single.staging_id, "target_dir": str(target_dir)},
    )
    assert committed["ok"] is False
    assert committed["code"] == "E_DUPLICATE_NAME"
    assert committed["duplicates"] == ["part.step"]
    assert not target_dir.exists()
