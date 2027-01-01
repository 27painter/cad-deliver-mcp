"""Example company external rule: drawing number (图号) must start with PRJ-."""

from __future__ import annotations

from cad_deliver.models import ParsedDrawing, Severity
from cad_deliver.rules.base import BaseStandardRule, Evidence, RuleContext, RuleResult


class CompanyTitleCodeRule(BaseStandardRule):
    rule_id = "co.title_code"
    gb_ref = "CO-STD-01"
    layer = "standard"
    default_severity = Severity.ERROR
    codes = ("E_CO_TITLE_CODE",)
    summary = "Drawing number (图号) must carry the company project prefix 'PRJ-'."
    why = "Ensures released drawings trace back to an active project code."
    precondition_summary = "Requires a title-block attribute matching 图号 / DWGNO."
    thresholds = "图号 value must start with 'PRJ-'."
    evidence_fields = ("drawing_no (measured)",)
    fix_hint = "Prefix the title-block 图号 attribute with 'PRJ-'."
    code_docs = {
        "E_CO_TITLE_CODE": {
            "summary": "Title-block 图号 is missing the required 'PRJ-' prefix.",
            "fix": "Update 图号 in the title block to start with 'PRJ-'.",
        }
    }
    version_added = "1.0.0"

    def check(self, drawing: ParsedDrawing, ctx: RuleContext) -> list[RuleResult]:
        code = "E_CO_TITLE_CODE"
        item = None
        for layout in drawing.layouts:
            for block in layout.blocks:
                found = block.attribute("图号", "DWGNO", "DRAWINGNO", "PARTNO")
                if found is not None:
                    item = found
                    break
            if item is not None:
                break

        if item is None:
            return [
                RuleResult(
                    rule_id=self.rule_id,
                    code="NOT_APPLICABLE",
                    ok=True,
                    severity=Severity.WARNING,
                    detail="co.title_code does not apply: no 图号 attribute found",
                    evidence=[Evidence("name", "rule", self.rule_id)],
                    applicable=False,
                )
            ]

        val = item.value.strip()
        ok = val.startswith("PRJ-")
        return [
            RuleResult(
                rule_id=self.rule_id,
                code=code,
                ok=ok,
                severity=ctx.severity(code, self.default_severity),
                detail=(
                    f"drawing number {val!r} carries PRJ- prefix"
                    if ok
                    else f"drawing number {val!r} must start with 'PRJ-'"
                ),
                evidence=[Evidence("measured", "drawing_no", val)],
                fix=None if ok else "prefix the title-block 图号 attribute with 'PRJ-'",
            )
        ]
