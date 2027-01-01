"""Part of cad-deliver-mcp. Moved from dsh-sw-cad/lib/deliver.py."""

from __future__ import annotations

import hashlib
import os

KIND_BY_EXT = {
    ".dxf": "drawing",
    ".dwg": "drawing",
    ".pdf": "pdf",
    ".step": "step",
    ".stp": "step",
    ".sldprt": "model",
    ".sldasm": "model",
    ".prt": "model",
    ".ipt": "model",
    ".iam": "model",
}

# A drawing this small is a title block or a stray line, not a part drawing.
MIN_BYTES = {
    "drawing": 2 * 1024,
    "pdf": 1 * 1024,
    "step": 1 * 1024,
    "model": 10 * 1024,
}

# ISO 216 / GB/T 14689 sheet sizes, portrait w x h in mm.
SHEETS = {
    "A4": (210.0, 297.0),
    "A3": (297.0, 420.0),
    "A2": (420.0, 594.0),
    "A1": (594.0, 841.0),
    "A0": (841.0, 1189.0),
}
SHEET_TOLERANCE_MM = 2.0

# DWG carries its format version in the first six bytes: AC1015 is 2000,
# AC1032 is 2018, and so on.  A .dwg that does not start with AC is not a DWG
# whatever its name says.
DWG_VERSIONS = {
    "AC1009": "R11/12",
    "AC1012": "R13",
    "AC1014": "R14",
    "AC1015": "2000",
    "AC1018": "2004",
    "AC1021": "2007",
    "AC1024": "2010",
    "AC1027": "2013",
    "AC1032": "2018",
}

AP_SCHEMAS = {
    "AP203": "AP203 (geometry only, no assembly structure or colour)",
    "AP214": "AP214 (the usual mechanical exchange default)",
    "AP242": "AP242 (carries PMI and tolerances as semantics)",
}

# FILE_SCHEMA carries the schema's name, not its AP number, and exporters use
# several spellings of each.  Matching the name is the only reliable way in.
SCHEMA_NAMES = (
    ("AP242", ("ap242", "managed_model_based_3d_engineering")),
    ("AP214", ("automotive_design",)),
    ("AP203", ("config_control_design",)),
)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 256), b""):
            digest.update(block)
    return digest.hexdigest()


# A failure without an action is a complaint. The rule layer carries its own
# `fix` on every RuleResult; the geometry layer was written before that idea, so
# its check ids get a hint here rather than being left as "something is wrong".
FIX_HINTS: dict[str, str] = {
    "file.size": "the file is too small to be the artefact it claims to be; re-export it",
    "dxf.parsed": "install ezdxf, or run deliver with the interpreter that has it",
    "drawing.entities": "the drawing has no geometry in model space; re-export the drawing",
    "drawing.dimensions": "add real DIMENSION entities — text plus a leader is not a dimension",
    "drawing.units": "set $INSUNITS to the drawing unit (4 = mm) before saving",
    "drawing.sheets": "put the view and a title block on a paper-space layout",
    "drawing.sheet": "set the layout paper to an ISO 216 sheet (A4–A0)",
    "drawing.scale": "write 比例 1:x on the sheet, or set the plot scale",
    "drawing.titleblock": "insert a title block on the sheet",
    "drawing.lineweights": "give the outline and the thin lines different layer lineweights",
    "drawing.fonts": "point the text style at a CJK font (仿宋/宋体) before plotting",
    "drawing.dim_overlap": "move dimension texts apart — overlapping values cannot be read",
    "drawing.dim_values": "fix the dimension text, or fix the geometry it annotates, so the two agree",
    "step.schema": "re-export as AP214 or AP242",
    "step.entities": "the export carries almost no geometry; re-export the solid",
    "step.bbox": "the exported points have no extent; the part may have been scaled or empty",
    "pdf.parsed": "install pymupdf, or run deliver with the interpreter that has it",
    "pdf.pages": "the PDF has no pages; re-plot the drawing",
    "review.status": "re-run the review until it passes, or read its issues",
    "review.issues": "resolve the issues the review reported",
    "review.checks": "produce the review report with its checks block, not just a verdict",
    "review.previews": "export the preview views and confirm they are not blank",
    "review.outputs": "confirm the expected output files were actually written",
    "review.previews_on_disk": "keep the preview images next to the review report",
}


# Rules whose abstention leaves a compliance dimension unverified. A file that on
# one of these says "does not apply" cannot be called compliant — only "not shown
# to be wrong", which is the UNKNOWN verdict.
CRITICAL_RULES = frozenset(
    {
        "gb.title_block",
        "gb.sheet_size",
        "gb.layer_taxonomy",
        "gb.closed_profile",
    }
)
