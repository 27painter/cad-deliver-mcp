"""The verification kernel: one path in, one structured verdict out.

Both entry points sit on top of this — the MCP server now, the CLI after phase 3
— so the two can never disagree about what "verified" means. Nothing here writes
files: verification is a read of what is already on disk.

Three verdicts, and the third is the one that matters:

    PASS     every check ran and passed
    FAIL     something ran and failed
    UNKNOWN  something could not run (no reader), so the delivery was not judged

UNKNOWN is not a soft PASS. A skipped check must never be reported as a success,
because the caller stops looking at "PASS".
"""

from __future__ import annotations

import os
import traceback
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .core import CRITICAL_RULES, FIX_HINTS, KIND_BY_EXT, MIN_BYTES, sha256
from .geometry import dxf_checks, model_checks, pdf_checks, review_checks, step_checks, topology
from .models import Check, ParsedDrawing, Severity, Verdict
from .parsers import dxf as dxf_parser
from .parsers import pdf as pdf_parser
from .rules import DEFAULT_PROFILE, PROFILES, RuleResult, run_profile
from .waivers import Waiver


def classify(path: str) -> str | None:
    name = os.path.basename(path).lower()
    if name.endswith("review_report.json") or name == "review.json":
        return "report"
    return KIND_BY_EXT.get(os.path.splitext(name)[1])


def fix_for(check: Check) -> str | None:
    if check.ok:
        return None
    return FIX_HINTS.get(check.ident)


@dataclass
class FileVerdict:
    path: str
    kind: str
    bytes: int
    sha256: str
    checks: list[Check] = field(default_factory=list)
    rules: list[RuleResult] = field(default_factory=list)
    drawing: ParsedDrawing | None = None
    crashed: str | None = None

    # -------------------------------------------------------------- verdict

    @property
    def not_applicable(self) -> list:
        """Rules that stepped aside because their precondition did not hold."""
        return [r for r in self.rules if not r.applicable]

    @property
    def errors(self) -> list:
        bad = [c for c in self.checks if not c.ok and c.severity == Severity.ERROR.value]
        bad += [r for r in self.rules if not r.ok and r.severity is Severity.ERROR and r.applicable]
        return bad

    @property
    def blocked(self) -> list:
        bad = [c for c in self.checks if not c.ok and c.severity == Severity.BLOCKED.value]
        bad += [r for r in self.rules if not r.ok and r.severity is Severity.BLOCKED and r.applicable]
        return bad

    @property
    def warnings(self) -> list:
        bad = [c for c in self.checks if not c.ok and c.severity == Severity.WARNING.value]
        bad += [r for r in self.rules if not r.ok and r.severity is Severity.WARNING and r.applicable]
        return bad

    @property
    def verdict(self) -> Verdict:
        if self.crashed:
            return Verdict.FAIL
        if self.errors:
            return Verdict.FAIL
        if self.blocked:
            return Verdict.UNKNOWN
        # A pass means the checks that matter were run and came back clean. When a
        # rule stepped aside, that dimension of compliance was not verified at all —
        # and for the dimensions below, unverified is not the same as compliant: a
        # drawing with no sheet format and one layer has "no title block problem"
        # only in the sense that nobody looked.
        skipped = [r for r in self.rules if not r.applicable]
        if any(r.rule_id in CRITICAL_RULES for r in skipped):
            return Verdict.UNKNOWN
        if self.rules and all(not r.applicable for r in self.rules):
            return Verdict.UNKNOWN
        return Verdict.PASS

    def fixes(self) -> list[str]:
        """Concrete actions, most blocking first. Not "please check"."""
        out: list[str] = []
        if self.crashed:
            out.append(
                f"verification could not read or process {os.path.basename(self.path)} "
                f"({self.crashed}); confirm the file exists, is readable, and retry"
            )
        blocking = [
            fix_for(c) for c in self.checks if not c.ok and c.severity == Severity.ERROR.value
        ]
        out.extend(fix for fix in blocking if fix)
        out += [r.fix for r in self.rules if not r.ok and r.fix and r.applicable]
        # Keep the order, drop duplicates: two failures often share one action.
        seen: set[str] = set()
        unique = []
        for fix in out:
            if fix not in seen:
                seen.add(fix)
                unique.append(fix)
        return unique

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "kind": self.kind,
            "bytes": self.bytes,
            "sha256": self.sha256,
            "verdict": self.verdict.value,
            "checks": [c.as_dict() for c in self.checks],
            "rules": [r.as_dict() for r in self.rules],
            "abstained": [r.rule_id for r in self.rules if not r.applicable],
            "counts": {
                "errors": len(self.errors),
                "warnings": len(self.warnings),
                "blocked": len(self.blocked),
            },
            "fixes": self.fixes(),
            "crashed": self.crashed,
        }


@dataclass
class DeliveryVerdict:
    verdict: Verdict
    profile: str
    files: list[FileVerdict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def counts(self) -> dict:
        return {
            "files": len(self.files),
            "errors": sum(len(f.errors) for f in self.files),
            "warnings": sum(len(f.warnings) for f in self.files),
            "blocked": sum(len(f.blocked) for f in self.files),
        }

    def as_dict(self) -> dict:
        return {
            "verdict": self.verdict.value,
            "profile": self.profile,
            "counts": self.counts,
            "files": [f.as_dict() for f in self.files],
            "fixes": [fix for f in self.files for fix in f.fixes()],
            "notes": self.notes,
        }


# ---------------------------------------------------------------- one file


def verify_file(
    path: str | os.PathLike,
    profile: str = DEFAULT_PROFILE,
    delivery_mode: str = "normal",
) -> FileVerdict:
    """Read one file and judge it. Never raises: a crash becomes a failed check."""
    path = str(path)
    kind = classify(path) or "other"
    verdict = FileVerdict(path=os.path.abspath(path), kind=kind, bytes=0, sha256="")

    try:
        size = os.path.getsize(path)
        verdict.bytes = size
        verdict.sha256 = sha256(path)

        if kind == "other":
            verdict.checks.append(
                Check(
                    "file.kind",
                    False,
                    "unsupported type, nothing was inspected",
                    severity=Severity.BLOCKED.value,
                )
            )
            return verdict

        minimum = MIN_BYTES.get(kind, 1)
        verdict.checks.append(
            Check("file.size", size >= minimum, f"{size} bytes (minimum {minimum})")
        )

        drawing: ParsedDrawing | None = None
        if kind == "drawing":
            outcome = dxf_parser.parse(path)
            verdict.checks.extend(outcome.checks)
            drawing = outcome.drawing
            if drawing is not None:
                has_dim_text_rule = "gb.dim_text" in PROFILES.get(profile, ())
                verdict.checks.extend(
                    dxf_checks.check_drawing(
                        drawing,
                        delivery_mode=delivery_mode,
                        check_dim_values=not has_dim_text_rule,
                    )
                )
        elif kind == "pdf":
            outcome = pdf_parser.parse(path)
            verdict.checks.extend(outcome.checks)
            drawing = outcome.drawing
            if drawing is not None:
                verdict.checks.extend(pdf_checks.check_pdf(drawing))
        elif kind == "step":
            verdict.checks.extend(step_checks.check_step(path, size))
        elif kind == "model":
            verdict.checks.extend(model_checks.check_model(path, size))
        elif kind == "report":
            verdict.checks.extend(review_checks.check_review_report(path, size))

        verdict.drawing = drawing

        # Closure is analysed once, here, and written back onto the drawing so
        # the rule layer reads a fact instead of recomputing the same graph.
        if drawing is not None:
            outline = topology.analyse(drawing)
            drawing.open_profiles = outline.open
            drawing.closed_profiles = outline.closed

        # Standard rules only make sense on a parsed drawing. A STEP header has
        # no layers or title block to classify.
        if drawing is not None:
            verdict.rules.extend(run_profile(drawing, profile))
    except Exception:
        verdict.crashed = traceback.format_exc(limit=2).strip().splitlines()[-1]

    return verdict


# ---------------------------------------------------------------- many files


@dataclass
class Summary:
    """Single-source-of-truth delivery aggregation shared by CLI and MCP."""

    verdict: Verdict
    counts: dict[str, int]
    missing: list[str]
    blocked: list[dict]
    waived: list[dict]
    waiver_issues: list[dict]
    abstained: bool = False


def summarize(
    verdicts: Sequence[FileVerdict],
    *,
    required: Sequence[str] = (),
    waivers: Sequence[Waiver] | None = None,
    waiver_error: str | None = None,
    strict_waivers: bool = False,
    today: date | None = None,
    base_dir: str | None = None,
    source_paths: dict[str, str] | None = None,
    allow_empty: bool = False,
) -> Summary:
    """Aggregate file verdicts, required kinds, and waivers into one Summary.

    Waivers apply ONLY to judged ERROR-level findings (`ok is False`,
    `severity == "error"`, and for rules `applicable is True`). BLOCKED checks
    and critical rule abstentions (UNKNOWN) can never be waived into PASS.
    """
    current_date = today or date.today()
    waiver_list = list(waivers or ())
    src_map = source_paths or {}

    checked_verdicts = [v for v in verdicts if v.kind != "other"]
    active_verdicts = checked_verdicts if checked_verdicts else list(verdicts)

    present = {v.kind for v in checked_verdicts}
    missing = [kind for kind in required if kind not in present]

    blocked_items: list[dict] = []
    waived: list[dict] = []
    waiver_issues: list[dict] = []
    matched_indices: set[int] = set()
    expired_reported: set[int] = set()

    if waiver_error is not None:
        waiver_issues.append(
            {
                "id": "waiver.config",
                "code": "E_WAIVER_CONFIG",
                "severity": Severity.BLOCKED.value,
                "detail": waiver_error,
            }
        )
        blocked_items.append(
            {"path": "", "id": "waiver.config", "detail": waiver_error}
        )

    def _find_waiver(
        path: str, code: str, rule_id: str | None, evidence: list[dict]
    ) -> tuple[int, Waiver] | None:
        if waiver_error is not None or not waiver_list:
            return None
        source_path = src_map.get(path)
        for idx, w in enumerate(waiver_list):
            if w.matches_finding(
                path=path,
                code=code,
                rule=rule_id,
                evidence=evidence,
                base_dir=base_dir,
                source_path=source_path,
            ):
                return idx, w
        return None

    remaining_errors = 0
    warnings = 0
    abstained = False

    for v in active_verdicts:
        for check in v.checks:
            if check.ok:
                continue
            if check.severity == Severity.WARNING.value:
                warnings += 1
            elif check.severity == Severity.BLOCKED.value:
                blocked_items.append(
                    {"path": v.path, "id": check.ident, "detail": check.detail}
                )
            elif check.severity == Severity.ERROR.value:
                hit = _find_waiver(v.path, check.ident, None, [])
                if hit is not None:
                    idx, w = hit
                    matched_indices.add(idx)
                    if w.expires < current_date:
                        remaining_errors += 1
                        if idx not in expired_reported:
                            expired_reported.add(idx)
                            waiver_issues.append(
                                {
                                    "code": "E_WAIVER_EXPIRED",
                                    "severity": Severity.ERROR.value,
                                    "detail": (
                                        f"waiver for {w.code or w.rule} ({w.file_glob}) "
                                        f"expired on {w.expires.isoformat()}"
                                    ),
                                    "waiver": w.as_dict(),
                                }
                            )
                    else:
                        waived.append(
                            {
                                "file": os.path.basename(v.path),
                                "path": v.path,
                                "code": check.ident,
                                "rule": None,
                                "severity": Severity.ERROR.value,
                                "detail": check.detail,
                                "evidence": [],
                                "fix": fix_for(check),
                                "reason": w.reason,
                                "owner": w.owner,
                                "expires": w.expires.isoformat(),
                                "waiver_file": w.file_glob,
                                "source": w.source,
                            }
                        )
                else:
                    remaining_errors += 1

        skipped = [r for r in v.rules if not r.applicable]
        if any(r.rule_id in CRITICAL_RULES for r in skipped) or (
            v.rules and all(not r.applicable for r in v.rules)
        ):
            abstained = True

        for r in v.rules:
            if not r.applicable or r.ok:
                continue
            if r.severity is Severity.WARNING:
                warnings += 1
            elif r.severity is Severity.BLOCKED:
                blocked_items.append({"path": v.path, "id": r.code, "detail": r.detail})
            elif r.severity is Severity.ERROR:
                ev_dicts = [e.__dict__ for e in r.evidence]
                hit = _find_waiver(v.path, r.code, r.rule_id, ev_dicts)
                if hit is not None:
                    idx, w = hit
                    matched_indices.add(idx)
                    if w.expires < current_date:
                        remaining_errors += 1
                        if idx not in expired_reported:
                            expired_reported.add(idx)
                            waiver_issues.append(
                                {
                                    "code": "E_WAIVER_EXPIRED",
                                    "severity": Severity.ERROR.value,
                                    "detail": (
                                        f"waiver for {w.code or w.rule} ({w.file_glob}) "
                                        f"expired on {w.expires.isoformat()}"
                                    ),
                                    "waiver": w.as_dict(),
                                }
                            )
                    else:
                        waived.append(
                            {
                                "file": os.path.basename(v.path),
                                "path": v.path,
                                "code": r.code,
                                "rule": r.rule_id,
                                "severity": Severity.ERROR.value,
                                "detail": r.detail,
                                "evidence": ev_dicts,
                                "fix": r.fix,
                                "reason": w.reason,
                                "owner": w.owner,
                                "expires": w.expires.isoformat(),
                                "waiver_file": w.file_glob,
                                "source": w.source,
                            }
                        )
                else:
                    remaining_errors += 1

    if waiver_error is None:
        for idx, w in enumerate(waiver_list):
            if idx not in matched_indices:
                waiver_issues.append(
                    {
                        "code": "W_WAIVER_STALE",
                        "severity": (
                            Severity.ERROR.value if strict_waivers else Severity.WARNING.value
                        ),
                        "detail": (
                            f"waiver for {w.code or w.rule} ({w.file_glob}) matched no finding"
                        ),
                        "waiver": w.as_dict(),
                    }
                )

    waiver_err_count = sum(
        1 for wi in waiver_issues if wi["severity"] == Severity.ERROR.value
    )
    waiver_warn_count = sum(
        1 for wi in waiver_issues if wi["severity"] == Severity.WARNING.value
    )

    failures = remaining_errors + len(missing) + waiver_err_count
    if not verdicts and not allow_empty:
        # A job that produced nothing must never report success.
        failures += 1

    total_warnings = warnings + waiver_warn_count
    total_blocked = len(blocked_items)
    crashed = [v for v in verdicts if v.crashed]

    if waiver_error is not None:
        verdict = Verdict.UNKNOWN
    elif failures or crashed:
        verdict = Verdict.FAIL
    elif total_blocked or abstained:
        verdict = Verdict.UNKNOWN
    else:
        verdict = Verdict.PASS

    counts = {
        "files": len(verdicts),
        "checked": len(checked_verdicts),
        "failures": failures,
        "warnings": total_warnings,
        "blocked": total_blocked,
        "waived": len(waived),
    }
    return Summary(
        verdict=verdict,
        counts=counts,
        missing=missing,
        blocked=blocked_items,
        waived=waived,
        waiver_issues=waiver_issues,
        abstained=abstained,
    )


def verify_paths(
    paths: list[str] | list[os.PathLike],
    profile: str = DEFAULT_PROFILE,
    delivery_mode: str = "normal",
) -> DeliveryVerdict:
    files = [verify_file(path, profile, delivery_mode=delivery_mode) for path in paths]
    notes: list[str] = []

    if not files:
        notes.append("no file was verified: the delivery is empty")

    if any(f.verdict is Verdict.FAIL for f in files):
        verdict = Verdict.FAIL
    elif not files or any(f.verdict is Verdict.UNKNOWN for f in files):
        verdict = Verdict.UNKNOWN
    else:
        verdict = Verdict.PASS

    return DeliveryVerdict(verdict=verdict, profile=profile, files=files, notes=notes)