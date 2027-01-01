"""MCP server: stage, verify offline, commit.

Transport note — read this before adding a log line anywhere in this package.

MCP over stdio uses **stdout for JSON-RPC frames**. Anything else written there
corrupts the stream and the client disconnects with a parse error that says
nothing about the real cause. So this module, at import time:

  * points `print` at stderr for the whole process, and
  * configures `logging` to stderr.

`sys.stdout` itself is left alone, because the MCP transport writes the protocol
through it. A stray `print("debug")` then lands in the server's stderr log
instead of in the middle of a JSON-RPC frame. That is the isolation the whole
server depends on, and it is done first, before anything else is imported.
"""

from __future__ import annotations

import builtins
import logging
import os
import re
import shutil
import sys

# --------------------------------------------------------------------------
# stdout guard — must run before the MCP transport grabs sys.stdout.
# --------------------------------------------------------------------------
_ORIGINAL_PRINT = builtins.print


def _print_to_stderr(*args, **kwargs):  # pragma: no cover - trivial shim
    kwargs.setdefault("file", sys.stderr)
    _ORIGINAL_PRINT(*args, **kwargs)


builtins.print = _print_to_stderr

_log_level_name = os.environ.get("CAD_DELIVER_LOG_LEVEL", "INFO").upper()
_log_level = getattr(logging, _log_level_name, logging.INFO)
logging.basicConfig(
    stream=sys.stderr,
    level=_log_level,
    format="[cad-deliver] %(levelname)s %(message)s",
)
log = logging.getLogger("cad_deliver.server")
logging.getLogger("ezdxf").setLevel(
    logging.DEBUG if _log_level <= logging.DEBUG else logging.WARNING
)

# --------------------------------------------------------------------------

import json  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

from .attestation import build_statement_from_record  # noqa: E402
from .baseline import DEFAULT_BASELINE_FILENAME  # noqa: E402
from .config import (  # noqa: E402
    CONFIG_FILENAME,
    Config,
    ConfigError,
    default_user_config_path,
    load_config_file,
)
from .models import StageState, Verdict  # noqa: E402
from .pipeline import classify, summarize, verify_file  # noqa: E402
from .rules import DEFAULT_PROFILE, available_profiles, rules_catalog  # noqa: E402
from .spec import DeliverySpec, SpecError, load_spec  # noqa: E402
from .state_machine import DuplicateNameError, StagingStore  # noqa: E402
from .waivers import (  # noqa: E402
    DEFAULT_WAIVERS_FILENAME,
    Waiver,
    WaiverConfigError,
    discover_waivers,
    load_waivers,
)

SERVER_NAME = "cad-deliver-mcp"

INSTRUCTIONS = """\
Pre-delivery gatekeeper for CAD artefacts. Three calls, in this order:

  deliver_stage(paths)                  copy the files and record their SHA-256
  deliver_verify(staging_id)            judge the staged copies offline
  deliver_commit(staging_id, target)    release them only if verification passed

Rules that matter:
  * commit refuses anything that is not VERIFIED, and refuses if the staged bytes
    changed since staging. Do not try to work around it; stage again.
  * commit never overwrites an existing file unless overwrite=true is passed
    explicitly. A name collision is a version question for a human, not something
    this tool resolves by appending a suffix.
  * a verdict of UNKNOWN means a reader was missing, not that the file is good.
    Install the dependency and verify again rather than reporting success.
"""


# ------------------------------------------------------------------ helpers


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _split_input_paths(paths: str | list[str]) -> list[str]:
    if isinstance(paths, str):
        if Path(paths).exists():
            return [paths]
        items = [part.strip() for part in re.split(r"[,;]", paths) if part.strip()]
        return items if items else [paths]
    return list(paths)


def _load_user_config() -> Config | None:
    """Load only the trusted user-level config (never project configs from target dirs)."""
    path = default_user_config_path()
    if not path.is_file():
        return None
    try:
        return load_config_file(path)
    except ConfigError as exc:
        log.warning("ignoring invalid user config %s: %s", path, exc)
        return None


def _expand(paths: str | list[str], exclude_root: Path | None = None) -> list[str]:
    """Accept one file, several files, a comma/semicolon list, or a folder."""
    items = _split_input_paths(paths)
    skip_names = {
        DEFAULT_WAIVERS_FILENAME.lower(),
        CONFIG_FILENAME.lower(),
        DEFAULT_BASELINE_FILENAME.lower(),
    }

    out: list[str] = []
    for item in items:
        target = Path(item)
        if target.is_dir():
            out.extend(
                str(p)
                for p in sorted(target.rglob("*"))
                if p.is_file() and p.name.lower() not in skip_names
            )
        elif target.is_file():
            out.append(str(target))
        else:
            raise FileNotFoundError(f"nothing at {item}")

    resolved_exclude = exclude_root.resolve() if exclude_root is not None else None
    filtered: list[str] = []
    for p in out:
        parts = Path(p).parts
        if ".deliver-staging" in parts or "cad-deliver-fixed" in parts:
            continue
        if resolved_exclude is not None and Path(p).resolve().is_relative_to(resolved_exclude):
            continue
        filtered.append(p)
    return filtered


def _check_allowed_target(
    target: Path, *, fallback_allowed: list[str] | None = None
) -> dict[str, Any] | None:
    """Enforce CAD_DELIVER_ALLOWED_TARGETS (or user-config allowed_targets) when configured."""
    raw = os.environ.get("CAD_DELIVER_ALLOWED_TARGETS", "").strip()
    if raw:
        entries = [entry.strip() for entry in raw.split(";") if entry.strip()]
    elif fallback_allowed:
        entries = [entry.strip() for entry in fallback_allowed if entry.strip()]
    else:
        return None
    roots = [Path(entry).resolve() for entry in entries]
    if not roots:
        return None
    resolved = target.resolve()
    if any(resolved.is_relative_to(root) for root in roots):
        return None
    return {
        "ok": False,
        "code": "E_TARGET_NOT_ALLOWED",
        "reason": f"target_dir {resolved} is outside CAD_DELIVER_ALLOWED_TARGETS",
        "allowed": [str(r) for r in roots],
    }


def _atomic_place(source: Path, destination: Path) -> None:
    """Put a file at its final name in one step.

    The copy lands as `<name>.partial` in the *destination* folder, is flushed to
    disk, and only then renamed. A crash therefore leaves either the old state or
    a .partial file — never a half-written file under the real name. Doing the
    rename inside the destination folder also keeps it atomic across drives,
    where `os.replace` between two folders would not be.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".partial")
    shutil.copy2(source, partial)
    with open(partial, "rb+") as handle:
        os.fsync(handle.fileno())
    os.replace(partial, destination)


# ------------------------------------------------------------------ server


def create_server(store: StagingStore | None = None) -> "FastMCP":
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise SystemExit(
            "the MCP SDK is not installed; install it with: pip install 'cad-deliver-mcp[mcp]'"
        ) from exc

    user_cfg = _load_user_config()
    staging_root = os.environ.get("CAD_DELIVER_STAGING") or (
        user_cfg.staging_dir if user_cfg else None
    )
    allowed_targets_fallback = user_cfg.allowed_targets if user_cfg else None
    store = store or StagingStore(staging_root)
    expired = store.expire_old()
    if expired:
        log.info("expired %d stale staging record(s) past TTL", len(expired))
    mcp = FastMCP(SERVER_NAME, instructions=INSTRUCTIONS)

    @mcp.tool()
    def deliver_stage(
        paths: str | list[str],
        profile: str = DEFAULT_PROFILE,
        waivers: str | None = None,
        spec: str | dict | None = None,
        auto_waivers: bool = False,
    ) -> dict[str, Any]:
        """Copy files into a staging area and record their SHA-256.

        `paths` is a file, a folder, a comma/semicolon-separated list, or a list
        of paths. `profile` chooses the standard rule set used later by
        deliver_verify: GB_T_TIER1 (default), ISO_216_TIER1, or LEGACY_COMPAT
        (no standard rules, file checks only). `waivers` optionally pins a TOML
        waivers file by path and SHA-256. Auto-discovery of
        `.cad-deliver-waivers.toml` is **off** by default on MCP so an inspected
        directory cannot silently supply its own waivers; pass `auto_waivers=True`
        to opt in. `spec` optionally accepts a delivery spec file path or inline
        JSON object/string and pins its SHA-256.
        Nothing is judged here — this only records what is being delivered.
        """
        loaded_spec: DeliverySpec | None = None
        spec_path: Path | None = None
        spec_inline: str | None = None
        spec_sha: str | None = None
        if spec is not None:
            try:
                loaded_spec = load_spec(spec)
            except SpecError as exc:
                return {"ok": False, "code": "E_INVALID_SPEC", "reason": str(exc)}
            spec_sha = loaded_spec.sha256
            if isinstance(spec, dict):
                spec_inline = json.dumps(spec, sort_keys=True, ensure_ascii=False)
            elif isinstance(spec, str) and spec.lstrip().startswith("{"):
                spec_inline = spec
            else:
                spec_path = Path(spec).resolve()
            if loaded_spec.profile and profile == DEFAULT_PROFILE:
                profile = loaded_spec.profile

        if profile not in available_profiles():
            return {
                "ok": False,
                "code": "E_UNKNOWN_PROFILE",
                "reason": f"unknown profile {profile!r}",
                "known": available_profiles(),
            }

        input_items = _split_input_paths(paths)
        resolved_waivers: Path | None = None
        if waivers is not None:
            candidate = Path(waivers)
            if not candidate.is_file():
                return {
                    "ok": False,
                    "code": "E_NO_INPUT",
                    "reason": f"waivers file not found: {waivers}",
                }
            resolved_waivers = candidate.resolve()
        elif loaded_spec and loaded_spec.waivers:
            candidate = Path(loaded_spec.waivers)
            if not candidate.is_file():
                return {
                    "ok": False,
                    "code": "E_NO_INPUT",
                    "reason": f"spec waivers file not found: {loaded_spec.waivers}",
                }
            resolved_waivers = candidate.resolve()
        elif auto_waivers:
            resolved_waivers = discover_waivers(input_items)

        try:
            files = _expand(paths, exclude_root=store.root)
        except FileNotFoundError as exc:
            return {"ok": False, "code": "E_NO_INPUT", "reason": str(exc)}

        if spec_path is not None:
            files = [p for p in files if Path(p).resolve() != spec_path]

        if not files:
            return {"ok": False, "code": "E_NO_INPUT", "reason": "no file to stage"}

        supported = [p for p in files if classify(p) is not None]
        unsupported = [p for p in files if classify(p) is None]
        to_stage = supported if supported else files

        try:
            record = store.create(
                to_stage,
                profile,
                waivers_path=resolved_waivers,
                spec_path=spec_path,
                spec_inline=spec_inline,
                spec_sha256=spec_sha,
            )
        except DuplicateNameError as exc:
            return {
                "ok": False,
                "code": "E_DUPLICATE_NAME",
                "reason": (
                    "duplicate filename(s) in staging input: "
                    + ", ".join(exc.duplicates)
                    + "; rename or stage them separately so files do not overwrite each other"
                ),
                "duplicates": exc.duplicates,
            }

        log.info("staged %s with %d file(s) under profile %s", record.staging_id, len(to_stage), profile)
        result: dict[str, Any] = {
            "ok": True,
            "staging_id": record.staging_id,
            "profile": record.profile,
            "state": record.state,
            "files": [
                {"name": f.name, "bytes": f.bytes, "sha256": f.sha256, "source": f.source}
                for f in record.files
            ],
            "unsupported": unsupported,
            "next": "deliver_verify",
        }
        if record.waivers_path:
            result["waivers"] = {
                "path": record.waivers_path,
                "sha256": record.waivers_sha256,
            }
        if record.spec_sha256:
            result["spec"] = {
                "path": record.spec_path or "inline",
                "sha256": record.spec_sha256,
            }
        if unsupported:
            result["note"] = (
                f"{len(unsupported)} unsupported file(s) will not be judged: "
                + ", ".join(Path(p).name for p in unsupported)
            )
        return result

    @mcp.tool()
    def deliver_verify(staging_id: str, strict_waivers: bool = False) -> dict[str, Any]:
        """Judge the staged copies offline: file checks, then the profile's rules.

        Runs no CAD application. A verdict of PASS means the files hold up;
        FAIL means they do not; UNKNOWN means a reader was missing, waiver
        config was invalid, or critical rules abstained. The staged bytes (and
        any pinned waivers/spec files) are re-hashed first, so edits after
        staging are caught here.
        """
        try:
            record = store.load(staging_id)
        except (KeyError, json.JSONDecodeError):
            return {"ok": False, "code": "E_UNKNOWN_STAGING", "reason": f"no staging record {staging_id}"}

        if record.state == StageState.EXPIRED.value:
            return {
                "ok": False,
                "code": "E_STAGING_EXPIRED",
                "reason": "the staging record is past its time to live; stage the files again",
            }

        record.attempts += 1
        record.touch(f"verify attempt {record.attempts}")

        changed = store.verify_hashes(record)
        if changed:
            record.state = StageState.FAILED.value
            record.reason = "staged bytes changed before verification: " + ", ".join(changed)
            record.code = "E_HASH_CHANGED"
            store.save(record)
            return {
                "ok": False,
                "staging_id": staging_id,
                "state": record.state,
                "verdict": Verdict.FAIL.value,
                "code": record.code,
                "reason": record.reason,
                "changed": changed,
            }

        waivers_list: list[Waiver] | None = None
        waiver_error: str | None = None
        if record.waivers_path:
            try:
                waivers_list = load_waivers(record.waivers_path)
            except WaiverConfigError as exc:
                waiver_error = str(exc)

        loaded_spec: DeliverySpec | None = None
        spec_error: str | None = None
        if record.spec_path:
            try:
                loaded_spec = load_spec(record.spec_path)
            except SpecError as exc:
                spec_error = str(exc)
        elif record.spec_inline:
            try:
                loaded_spec = load_spec(record.spec_inline)
            except SpecError as exc:
                spec_error = str(exc)

        verdicts = []
        source_paths: dict[str, str] = {}
        files = []
        rules: list[dict] = []
        checks: list[dict] = []
        fixes: list[str] = []
        for item in record.files:
            staged_path = store.files_dir(staging_id) / item.rel
            verdict = verify_file(
                staged_path,
                record.profile,
                extra_rules=loaded_spec.rules_for_kind(classify(str(staged_path)) or "other")
                if loaded_spec
                else None,
                required_values=loaded_spec.values
                if (loaded_spec and loaded_spec.values)
                else None,
            )
            verdicts.append(verdict)
            source_paths[verdict.path] = item.source
            files.append(verdict.as_dict())
            for check in verdict.checks:
                entry = check.as_dict()
                entry["file"] = item.name
                checks.append(entry)
            for rule in verdict.rules:
                entry = rule.as_dict()
                entry["file"] = item.name
                rules.append(entry)
            fixes.extend(verdict.fixes())

        summary = summarize(
            verdicts,
            waivers=waivers_list,
            waiver_error=waiver_error,
            strict_waivers=strict_waivers,
            spec=loaded_spec,
            spec_error=spec_error,
            source_paths=source_paths,
        )
        overall = summary.verdict

        record.verdict = overall.value
        record.checks = checks
        record.rules = rules
        record.waived = summary.waived
        record.waiver_issues = summary.waiver_issues
        record.spec_issues = summary.spec_issues
        record.counts = {
            "files": summary.counts["files"],
            "errors": summary.counts["failures"],
            "blocked": summary.counts["blocked"],
            "warnings": summary.counts["warnings"],
            "waived": summary.counts["waived"],
        }
        if overall is Verdict.PASS:
            record.state = StageState.VERIFIED.value
            record.code = None
            record.reason = None
        else:
            # Both FAIL and UNKNOWN leave the gate closed. They are reported
            # differently because "the drawing is wrong" and "I could not read
            # it" call for different actions from the caller.
            record.state = StageState.FAILED.value
            if overall is Verdict.UNKNOWN:
                record.code = "E_NOT_JUDGED"
                if waiver_error is not None:
                    record.reason = f"waiver configuration is invalid: {waiver_error}"
                elif spec_error is not None:
                    record.reason = f"delivery spec is invalid: {spec_error}"
                elif summary.blocked:
                    record.reason = (
                        "a reader was missing or file type was unsupported, "
                        "so the delivery was not judged"
                    )
                else:
                    record.reason = (
                        "critical compliance rule(s) abstained, so the delivery was not judged"
                    )
        record.touch(f"verify -> {overall.value}")
        store.save(record)

        log.info(
            "verify %s -> %s (errors=%d blocked=%d waived=%d)",
            staging_id,
            overall.value,
            record.counts["errors"],
            record.counts["blocked"],
            record.counts["waived"],
        )
        return {
            "ok": overall is Verdict.PASS,
            "staging_id": staging_id,
            "state": record.state,
            "verdict": overall.value,
            "profile": record.profile,
            "counts": record.counts,
            "files": files,
            "checks": checks,
            "rules": rules,
            "waived": record.waived,
            "waiver_issues": record.waiver_issues,
            "spec_issues": record.spec_issues,
            "fixes": fixes,
            "code": record.code,
            "reason": record.reason,
        }

    @mcp.tool()
    def deliver_commit(
        staging_id: str, target_dir: str, overwrite: bool = False
    ) -> dict[str, Any]:
        """Release verified files into the delivery folder.

        Refuses unless the record is VERIFIED and the staged bytes still match
        the hashes taken at stage time. Refuses to overwrite an existing file
        unless `overwrite` is passed explicitly: a name collision is a version
        decision, so no suffix is invented here.
        """
        try:
            record = store.load(staging_id)
        except (KeyError, json.JSONDecodeError):
            return {"ok": False, "code": "E_UNKNOWN_STAGING", "reason": f"no staging record {staging_id}"}

        if record.state == StageState.EXPIRED.value:
            return {"ok": False, "code": "E_STAGING_EXPIRED", "reason": "the staging record expired"}

        if record.state != StageState.VERIFIED.value:
            return {
                "ok": False,
                "code": "E_NOT_VERIFIED",
                "state": record.state,
                "reason": (
                    f"state is {record.state}, not VERIFIED"
                    + (f": {record.reason}" if record.reason else "")
                ),
            }

        changed = store.verify_hashes(record)
        if changed:
            record.state = StageState.FAILED.value
            record.code = "E_HASH_CHANGED"
            record.reason = "staged bytes changed after verification: " + ", ".join(changed)
            store.save(record)
            return {
                "ok": False,
                "code": record.code,
                "state": record.state,
                "reason": record.reason,
                "changed": changed,
            }

        seen_names: set[str] = set()
        dup_names: list[str] = []
        for item in record.files:
            key = os.path.normcase(item.name)
            if key in seen_names:
                dup_names.append(item.name)
            else:
                seen_names.add(key)
        if dup_names:
            unique_dups = sorted(set(dup_names))
            return {
                "ok": False,
                "code": "E_DUPLICATE_NAME",
                "reason": (
                    "staging record contains duplicate filename(s): "
                    + ", ".join(unique_dups)
                    + "; cannot commit without overwriting"
                ),
                "duplicates": unique_dups,
            }

        target = Path(target_dir)
        target_err = _check_allowed_target(
            target, fallback_allowed=allowed_targets_fallback
        )
        if target_err is not None:
            return target_err
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "code": "E_TARGET_UNWRITABLE", "reason": str(exc)}

        collisions = [item.name for item in record.files if (target / item.name).exists()]
        if collisions and not overwrite:
            return {
                "ok": False,
                "code": "E_TARGET_EXISTS",
                "reason": (
                    "the delivery folder already contains "
                    + ", ".join(sorted(collisions))
                    + "; pass overwrite=true only if replacing them is intended"
                ),
                "collisions": sorted(collisions),
            }

        placed = []
        try:
            for item in record.files:
                source = store.files_dir(staging_id) / item.rel
                destination = target / item.name
                _atomic_place(source, destination)
                placed.append(
                    {"path": str(destination), "bytes": destination.stat().st_size, "sha256": item.sha256}
                )
        except OSError as exc:
            record.state = StageState.FAILED.value
            record.reason = f"commit failed after placing {len(placed)} file(s): {exc}"
            record.code = "E_COMMIT_FAILED"
            store.save(record)
            return {
                "ok": False,
                "code": record.code,
                "reason": record.reason,
                "placed": placed,
            }

        record.state = StageState.COMMITTED.value
        record.committed_to = str(target.resolve())
        record.code = None
        record.reason = None
        record.touch(f"committed {len(placed)} file(s) to {target}")
        store.save(record)
        store.purge_files(staging_id)

        log.info("commit %s -> %s (%d file(s))", staging_id, target, len(placed))
        return {
            "ok": True,
            "staging_id": staging_id,
            "state": record.state,
            "target_dir": str(target.resolve()),
            "committed": placed,
            "committed_at": _now(),
        }

    @mcp.tool()
    def deliver_list(include_expired: bool = False) -> dict[str, Any]:
        """List staging records in the store (non-expired by default)."""
        store.expire_old()
        records = store.list_records(include_expired=include_expired)
        items = [
            {
                "id": r.staging_id,
                "staging_id": r.staging_id,
                "state": r.state,
                "profile": r.profile,
                "created_at": r.created_at,
                "verdict": r.verdict,
                "files": [f.name for f in r.files],
            }
            for r in records
        ]
        return {"ok": True, "count": len(items), "records": items}

    @mcp.tool()
    def deliver_abort(staging_id: str) -> dict[str, Any]:
        """Cancel a staging record, mark it EXPIRED, and delete its staged files."""
        try:
            record = store.abort(staging_id)
        except (KeyError, json.JSONDecodeError):
            return {"ok": False, "code": "E_UNKNOWN_STAGING", "reason": f"no staging record {staging_id}"}
        except ValueError as exc:
            return {"ok": False, "code": "E_ALREADY_COMMITTED", "reason": str(exc)}
        log.info("aborted %s", staging_id)
        return {
            "ok": True,
            "staging_id": record.staging_id,
            "state": record.state,
            "reason": record.reason,
        }

    @mcp.resource("deliver://rules")
    def rules_resource() -> str:
        """Read-only catalog of registered standard rules and built-in checks."""
        return json.dumps(rules_catalog(), indent=2, ensure_ascii=False)

    @mcp.resource("deliver://audit/{staging_id}")
    def audit(staging_id: str) -> str:
        """Full audit record: hashes, every verify attempt, findings, fixes, and attestation."""
        try:
            data = store.audit(staging_id)
            if data.get("verdict"):
                data["attestation"] = build_statement_from_record(data)
            return json.dumps(data, indent=2, ensure_ascii=False)
        except (KeyError, json.JSONDecodeError):
            return json.dumps({"error": f"no staging record {staging_id}"}, ensure_ascii=False)

    return mcp


def main(argv: list[str] | None = None) -> int:
    """Run the stdio server. Diagnostics go to stderr; stdout is the protocol."""
    user_cfg = _load_user_config()
    store_root = os.environ.get("CAD_DELIVER_STAGING") or (
        user_cfg.staging_dir if user_cfg else None
    )
    log.info("starting %s (staging root: %s)", SERVER_NAME, store_root or "<temp>")
    server = create_server(StagingStore(store_root))
    try:
        server.run("stdio")
    except KeyboardInterrupt:  # pragma: no cover
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())