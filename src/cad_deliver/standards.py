"""Part of cad-deliver-mcp. Moved from dsh-sw-cad/lib/deliver.py."""

from __future__ import annotations

import json
import os
import re

from .models import Check, ParsedDrawing


# Read-only default fallback for legacy callers; callers should pass
# `delivery_mode` explicitly into `verify_file` / `check_drawing`.
PROFILE = "normal"

STANDARDS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "standards.json")
_STANDARDS_REF = "cad_deliver/standards.json"
_WRAP_CHARS = " \t\r\n\"'“”‘’()（）[]【】"
_MATERIAL_SUFFIX_RE = re.compile(r"(?:号钢|钢制|钢板|钢棒|钢|棒|板)$")
_SLASH_FIT_RE = re.compile(
    r"([A-Z]{1,2}\d{1,2}/[a-z]{1,2}\d{1,2}|[a-z]{1,2}\d{1,2}/[A-Z]{1,2}\d{1,2})(?![0-9A-Za-z])"
)
_SINGLE_FIT_RE = re.compile(
    r"(?:[φΦ⌀]|%%[cC])\s*\d+(?:\.\d+)?\s*([A-Z]{1,2}\d{1,2}|[a-z]{1,2}\d{1,2})(?![0-9A-Za-z/])"
)
_GTOL_STD_RE = re.compile(r"GB/?T?\s*1804\s*[-—–]\s*([A-Za-z])(?![A-Za-z0-9])", re.I)
_GTOL_FIELD_RE = re.compile(
    r"(?:未注公差(?:等级)?|GENERAL\s*TOLERANCE)\s*[:：]?\s*([A-Za-z])(?![A-Za-z0-9])",
    re.I,
)


def load_standards():
    with open(STANDARDS_FILE, "r", encoding="utf-8") as handle:
        return json.load(handle)


def drawing_text(drawing: ParsedDrawing) -> str:
    """Every string the drawing carries, wherever it sits."""
    parts = [item.content for item in drawing.texts]
    for dim in drawing.dimensions:
        if dim.text_is_overridden:
            parts.append(dim.text)
    return "\n".join(parts)


def _clip(text: str, limit: int = 40) -> str:
    flat = re.sub(r"\s+", " ", text).strip()
    if len(flat) <= limit:
        return flat
    return flat[: limit - 1] + "…"


def _strip_wrappers(raw: str) -> str:
    return raw.strip(_WRAP_CHARS)


def _normalize_material(raw: str) -> str:
    cleaned = _strip_wrappers(raw)
    return _MATERIAL_SUFFIX_RE.sub("", cleaned).strip()


def _extract_field(text: str, label_pattern: str) -> tuple[str | None, str | None]:
    match = re.search(rf"(?:{label_pattern})\s*[:：]?\s*([^\s,，;；]{{1,20}})", text, re.I)
    if not match:
        return None, None
    return match.group(1), match.group(0)


def _check_optional_field(
    text: str,
    check_id: str,
    label_pattern: str,
    display_label: str,
    allowed: set[str],
    missing_detail: str,
) -> Check:
    pattern = re.compile(rf"(?:{label_pattern})\s*[:：]?\s*([^\s,，;；]{{1,20}})", re.I)
    matches = list(pattern.finditer(text))
    if not matches:
        return Check(check_id, True, missing_detail, severity="warning")

    pairs = [(_strip_wrappers(m.group(1)), _clip(m.group(0))) for m in matches]
    unknown = [(val, snip) for val, snip in pairs if val not in allowed]
    if unknown:
        bad = ", ".join(f"{val!r} ({snip})" for val, snip in unknown)
        return Check(
            check_id,
            False,
            f"{display_label} not in {_STANDARDS_REF}: {bad}",
        )
    ok_items = ", ".join(f"{val} ({snip})" for val, snip in pairs)
    return Check(check_id, True, f"{display_label}: {ok_items}")


def check_standards(drawing: ParsedDrawing) -> list[Check]:
    """Half-delivery checks: the values must come from the table, not from the
    model's imagination. Mandatory items fail when missing; optional
    declarations warn when absent and fail when present outside the table."""
    table = load_standards()
    text = drawing_text(drawing)
    checks: list[Check] = []

    # 1. Material (mandatory) — field extraction first, then bounded label window.
    material_names = sorted(
        [
            name
            for group, values in table["materials"].items()
            if not group.startswith("_")
            for name in values
        ],
        key=len,
        reverse=True,
    )
    material_lookup = {name.upper(): name for name in material_names}

    raw_val, snippet = _extract_field(text, r"材料|MATERIAL")
    if raw_val is not None and snippet is not None:
        norm = _normalize_material(raw_val)
        matched = material_lookup.get(norm.upper())
        clipped = _clip(snippet)
        if matched is not None:
            checks.append(Check("standards.material", True, f"材料 {matched} ({clipped})"))
        else:
            checks.append(
                Check(
                    "standards.material",
                    False,
                    f"材料字段值 {raw_val!r} ({clipped}) not in {_STANDARDS_REF}",
                )
            )
            checks.append(
                Check(
                    "standards.material_table",
                    False,
                    f"材料栏写的是 {raw_val!r} ({clipped}), which is not in {_STANDARDS_REF} — add it to the table or use a listed grade",
                )
            )
    else:
        win_hit: str | None = None
        win_snip: str | None = None
        for label_match in re.finditer(r"材料|MATERIAL", text, re.I):
            start = max(0, label_match.start() - 20)
            end = min(len(text), label_match.end() + 20)
            window = text[start:end]
            for name in material_names:
                if re.search(r"(?<![0-9A-Za-z])" + re.escape(name) + r"(?![0-9A-Za-z])", window):
                    win_hit = name
                    win_snip = _clip(window)
                    break
            if win_hit is not None:
                break
        if win_hit is not None:
            checks.append(Check("standards.material", True, f"材料 {win_hit} ({win_snip})"))
        else:
            checks.append(
                Check(
                    "standards.material",
                    False,
                    f"no material field from {_STANDARDS_REF} appears on the drawing",
                )
            )

    # 2. Fit (optional declaration) — slash fits first, then diameter-prefixed single tolerances.
    # No leading \b: in "φ40H7/g6" the H follows a digit, so a word boundary never appears there.
    known_fits = {
        item
        for group, values in table["fits"].items()
        if not group.startswith("_")
        for item in values
    }
    fits = set(_SLASH_FIT_RE.findall(text))
    text_no_slash = _SLASH_FIT_RE.sub(" ", text)
    fits.update(_SINGLE_FIT_RE.findall(text_no_slash))
    if fits:
        unknown = sorted(fits - known_fits)
        checks.append(
            Check(
                "standards.fit",
                not unknown,
                f"{', '.join(sorted(fits))}"
                if not unknown
                else f"not in {_STANDARDS_REF}: {', '.join(unknown)}",
            )
        )
    else:
        checks.append(Check("standards.fit", True, "no fit code on the drawing", severity="warning"))

    # 3. Roughness Ra (mandatory).
    rough = set(re.findall(r"Ra\s*([0-9]+(?:\.[0-9]+)?)", text, re.I))
    if rough:
        allowed_ra = {f"{value:g}" for value in table["roughness_ra"]["values"]}
        unknown_ra = sorted(value for value in rough if f"{float(value):g}" not in allowed_ra)
        checks.append(
            Check(
                "standards.roughness",
                not unknown_ra,
                "Ra " + ", ".join(sorted(rough))
                if not unknown_ra
                else f"Ra {', '.join(unknown_ra)} not in the preferred series",
            )
        )
    else:
        checks.append(
            Check(
                "standards.roughness",
                False,
                "no Ra value anywhere; a half-delivery drawing states surface finish",
            )
        )

    # 4. Heat treatment (optional declaration).
    checks.append(
        _check_optional_field(
            text,
            "standards.heat_treatment",
            r"热处理|HEAT\s*TREATMENT",
            "热处理",
            set(table["heat_treatment"]["values"]),
            "no heat treatment declared on the drawing",
        )
    )

    # 5. Surface treatment (optional declaration).
    checks.append(
        _check_optional_field(
            text,
            "standards.surface_treatment",
            r"表面处理|SURFACE\s*TREATMENT",
            "表面处理",
            set(table["surface_treatment"]["values"]),
            "no surface treatment declared on the drawing",
        )
    )

    # 6. General tolerance (optional declaration).
    allowed_gtol = {v.lower() for v in table["general_tolerance"]["values"]}
    gtol_matches: list[tuple[str, str]] = []
    for match in _GTOL_STD_RE.finditer(text):
        gtol_matches.append((match.group(1), _clip(match.group(0))))
    text_no_std = _GTOL_STD_RE.sub(" ", text)
    for match in _GTOL_FIELD_RE.finditer(text_no_std):
        gtol_matches.append((match.group(1), _clip(match.group(0))))

    if not gtol_matches:
        checks.append(
            Check(
                "standards.general_tolerance",
                True,
                "no general tolerance declared on the drawing",
                severity="warning",
            )
        )
    else:
        unknown_gtol = [(val, snip) for val, snip in gtol_matches if val.lower() not in allowed_gtol]
        if unknown_gtol:
            bad = ", ".join(f"{val!r} ({snip})" for val, snip in unknown_gtol)
            checks.append(
                Check(
                    "standards.general_tolerance",
                    False,
                    f"未注公差等级 not in {_STANDARDS_REF}: {bad}",
                )
            )
        else:
            ok_items = ", ".join(f"{val.lower()} ({snip})" for val, snip in gtol_matches)
            checks.append(Check("standards.general_tolerance", True, f"未注公差等级: {ok_items}"))

    return checks


# ------------------------------------------------------------------ driver
