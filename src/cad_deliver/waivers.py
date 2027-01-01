"""Waiver model, TOML loader, auto-discovery, and finding matcher.

Waivers suppress **judged ERROR-level failures** only — with a mandatory reason,
an expiration date, and stale detection. They can never turn a BLOCKED check or
a critical rule abstention (UNKNOWN) into a PASS.

This module uses the standard library plus `core.FIX_HINTS` and the rule
registry metadata; it must never import CAD libraries, `parsers/`, or `pipeline`.
"""

from __future__ import annotations

import fnmatch
import os
import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from .core import FIX_HINTS
from .rules import all_rules
from .rules.codes import ALL_CODES

DEFAULT_WAIVERS_FILENAME = ".cad-deliver-waivers.toml"

KNOWN_CHECK_IDS: frozenset[str] = frozenset(FIX_HINTS) | frozenset(
    {
        "file.kind",
        "drawing.layers",
        "dxf.encoding",
        "pdf.sheet",
        "pdf.text",
        "dwg.header",
        "standards.material_table",
        "standards.roughness",
        "standards.fit",
        "standards.heat_treatment",
        "standards.surface_treatment",
        "standards.general_tolerance",
    }
)

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TOKEN_SPLIT_RE = re.compile(r"[,\s]+")


class WaiverConfigError(ValueError):
    """Raised when a waivers file cannot be read or violates schema rules."""


def _posix_lower(value: str) -> str:
    return value.replace("\\", "/").lower()


def _parse_expires(raw: object, index: int) -> date:
    if isinstance(raw, datetime):
        raise WaiverConfigError(
            f"waiver #{index}: 'expires' must be a calendar date (YYYY-MM-DD), not a datetime"
        )
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not _ISO_DATE_RE.match(text):
            raise WaiverConfigError(
                f"waiver #{index}: invalid 'expires' date {raw!r}; expected YYYY-MM-DD"
            )
        try:
            return date.fromisoformat(text)
        except ValueError as exc:
            raise WaiverConfigError(
                f"waiver #{index}: invalid 'expires' date {raw!r}: {exc}"
            ) from exc
    raise WaiverConfigError(
        f"waiver #{index}: 'expires' is required and must be a YYYY-MM-DD date"
    )


@dataclass(frozen=True)
class Waiver:
    code: str | None
    rule: str | None
    file_glob: str
    handle: str | None
    reason: str
    owner: str
    expires: date
    source: str

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "rule": self.rule,
            "file": self.file_glob,
            "handle": self.handle,
            "reason": self.reason,
            "owner": self.owner,
            "expires": self.expires.isoformat(),
            "source": self.source,
        }

    def matches_file(
        self,
        path: str,
        *,
        base_dir: str | None = None,
        source_path: str | None = None,
    ) -> bool:
        pattern = _posix_lower(self.file_glob.strip())
        if not pattern:
            return False

        candidates: list[str] = []
        raw_paths = [p for p in (path, source_path) if p]
        base = base_dir or os.getcwd()
        for p in raw_paths:
            candidates.append(_posix_lower(os.path.basename(p)))
            candidates.append(_posix_lower(p))
            try:
                candidates.append(_posix_lower(os.path.relpath(p, base)))
            except ValueError:
                pass
            candidates.append(_posix_lower(Path(p).as_posix()))

        for candidate in candidates:
            if fnmatch.fnmatchcase(candidate, pattern):
                return True
            if "/" in pattern and fnmatch.fnmatchcase(candidate, f"*/{pattern}"):
                return True
        return False

    def matches_evidence(self, evidence: Sequence[dict]) -> bool:
        if self.handle is None:
            return True
        wanted = self.handle.strip().lower()
        if not wanted:
            return True
        for ev in evidence:
            if ev.get("kind") not in ("handle", "location"):
                continue
            raw_val = str(ev.get("value", "")).strip().lower()
            if not raw_val:
                continue
            if raw_val == wanted:
                return True
            tokens = [tok for tok in _TOKEN_SPLIT_RE.split(raw_val) if tok]
            if wanted in tokens:
                return True
        return False

    def matches_finding(
        self,
        *,
        path: str,
        code: str,
        rule: str | None,
        evidence: Sequence[dict],
        base_dir: str | None = None,
        source_path: str | None = None,
    ) -> bool:
        if self.code is not None and self.code != code:
            return False
        if self.rule is not None and self.rule != rule:
            return False
        if not self.matches_file(path, base_dir=base_dir, source_path=source_path):
            return False
        if not self.matches_evidence(evidence):
            return False
        return True


def _extract_entries(data: dict, source: str) -> list:
    if not data:
        return []
    if "waiver" in data:
        extra = set(data) - {"waiver"}
        if extra:
            raise WaiverConfigError(
                f"{source}: unexpected top-level key(s): {', '.join(sorted(extra))}"
            )
        entries = data["waiver"]
        if not isinstance(entries, list):
            raise WaiverConfigError(f"{source}: 'waiver' must be a list of tables ([[waiver]])")
        return entries

    if "tool" in data:
        tool = data["tool"]
        if not isinstance(tool, dict) or not isinstance(tool.get("cad-deliver"), dict):
            raise WaiverConfigError(
                f"{source}: expected [[waiver]] or [tool.cad-deliver] waivers table"
            )
        section = tool["cad-deliver"]
        if "waiver" in section:
            entries = section["waiver"]
        elif "waivers" in section:
            entries = section["waivers"]
        else:
            return []
        if not isinstance(entries, list):
            raise WaiverConfigError(
                f"{source}: [tool.cad-deliver] waivers must be a list of tables"
            )
        return entries

    raise WaiverConfigError(
        f"{source}: expected [[waiver]] entries, got top-level key(s): {', '.join(sorted(data))}"
    )


def load_waivers(path: str | os.PathLike) -> list[Waiver]:
    """Load and strictly validate waivers from a TOML file."""
    target = Path(path)
    source = str(target.resolve()) if target.exists() else str(target)
    try:
        raw_bytes = target.read_bytes()
    except OSError as exc:
        raise WaiverConfigError(f"cannot read waivers file {target}: {exc}") from exc

    try:
        data = tomllib.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise WaiverConfigError(f"invalid TOML in waivers file {target}: {exc}") from exc

    entries = _extract_entries(data, str(target))
    known_codes = ALL_CODES | KNOWN_CHECK_IDS
    known_rules = set(all_rules())

    waivers: list[Waiver] = []
    for idx, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise WaiverConfigError(f"waiver #{idx}: entry must be a TOML table")

        raw_code = entry.get("code")
        raw_rule = entry.get("rule")
        if raw_code is not None and not isinstance(raw_code, str):
            raise WaiverConfigError(f"waiver #{idx}: 'code' must be a string")
        if raw_rule is not None and not isinstance(raw_rule, str):
            raise WaiverConfigError(f"waiver #{idx}: 'rule' must be a string")

        code = raw_code.strip() if isinstance(raw_code, str) and raw_code.strip() else None
        rule = raw_rule.strip() if isinstance(raw_rule, str) and raw_rule.strip() else None
        if not code and not rule:
            raise WaiverConfigError(f"waiver #{idx}: must specify at least one of 'code' or 'rule'")

        if code is not None and code not in known_codes:
            raise WaiverConfigError(f"waiver #{idx}: unknown code {code!r}")
        if rule is not None and rule not in known_rules:
            raise WaiverConfigError(f"waiver #{idx}: unknown rule {rule!r}")

        raw_file = entry.get("file")
        if not isinstance(raw_file, str) or not raw_file.strip():
            raise WaiverConfigError(f"waiver #{idx}: 'file' is required and must be a non-empty glob")
        file_glob = raw_file.strip()

        raw_reason = entry.get("reason")
        if not isinstance(raw_reason, str) or not raw_reason.strip():
            raise WaiverConfigError(f"waiver #{idx}: 'reason' is required and cannot be blank")
        reason = raw_reason.strip()

        raw_owner = entry.get("owner", "")
        if not isinstance(raw_owner, str):
            raise WaiverConfigError(f"waiver #{idx}: 'owner' must be a string")
        owner = raw_owner.strip()

        expires = _parse_expires(entry.get("expires"), idx)

        handle: str | None = None
        if "match" in entry:
            raw_match = entry["match"]
            if not isinstance(raw_match, dict):
                raise WaiverConfigError(f"waiver #{idx}: 'match' must be a table")
            unknown_match = set(raw_match) - {"handle"}
            if unknown_match:
                raise WaiverConfigError(
                    f"waiver #{idx}: unsupported match key(s): {', '.join(sorted(unknown_match))}"
                )
            raw_handle = raw_match.get("handle")
            if raw_handle is not None:
                if not isinstance(raw_handle, str) or not raw_handle.strip():
                    raise WaiverConfigError(
                        f"waiver #{idx}: 'match.handle' must be a non-empty string"
                    )
                handle = raw_handle.strip()
        elif "handle" in entry:
            raw_handle = entry["handle"]
            if not isinstance(raw_handle, str) or not raw_handle.strip():
                raise WaiverConfigError(f"waiver #{idx}: 'handle' must be a non-empty string")
            handle = raw_handle.strip()

        waivers.append(
            Waiver(
                code=code,
                rule=rule,
                file_glob=file_glob,
                handle=handle,
                reason=reason,
                owner=owner,
                expires=expires,
                source=source,
            )
        )
    return waivers


def discover_waivers(targets: Sequence[str | os.PathLike]) -> Path | None:
    """Return the first `.cad-deliver-waivers.toml` found alongside `targets`."""
    for target in targets:
        p = Path(target)
        candidate = p / DEFAULT_WAIVERS_FILENAME if p.is_dir() else p.parent / DEFAULT_WAIVERS_FILENAME
        if candidate.is_file():
            return candidate.resolve()
    return None
