"""Safe, copy-only DXF fix applier (Batch F1).

Lives under `parsers/` because `parsers/` is the only layer allowed to import
`ezdxf`. Never mutates the original file in place: always copies to `dest_dir`
(or `<stem>.fixed<suffix>` if `dest_dir` matches the source directory) and
applies only whitelisted non-geometric operations:

    set_var      safe header variables (currently $INSUNITS)
    move_entity  move an entity by handle onto a target layer
    set_attrib   fill an existing attribute on a matching block reference
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import ezdxf

SAFE_OPS = frozenset({"set_var", "move_entity", "set_attrib"})
SAFE_HEADER_VARS = frozenset({"$INSUNITS"})


def apply_fix_plan_to_copy(
    source_path: str | os.PathLike,
    ops: list[dict],
    dest_dir: str | os.PathLike,
    *,
    rel_path: str | os.PathLike | None = None,
    overwrite: bool = False,
) -> dict:
    """Copy `source_path` into `dest_dir`, apply safe ops to the copy, and save.

    When `rel_path` is provided, subdirectories are preserved under `dest_dir` so
    same-named files in different folders do not overwrite each other. Existing
    destination files are never silently overwritten unless `overwrite=True`.
    """
    src = Path(source_path).resolve()
    dst_root = Path(dest_dir).resolve()
    dst_root.mkdir(parents=True, exist_ok=True)
    if rel_path is not None:
        rel = Path(rel_path)
        if rel.is_absolute():
            raise ValueError(f"rel_path must be relative, got {rel_path!r}")
        copy_path = (dst_root / rel).resolve()
        if not copy_path.is_relative_to(dst_root):
            raise ValueError(f"rel_path escapes dest_dir: {rel_path!r}")
        copy_path.parent.mkdir(parents=True, exist_ok=True)
    elif dst_root == src.parent:
        copy_path = dst_root / f"{src.stem}.fixed{src.suffix}"
    else:
        copy_path = dst_root / src.name

    if copy_path.exists() and not overwrite:
        raise FileExistsError(
            f"refusing to overwrite existing fixed copy {copy_path}; pass overwrite=True to replace"
        )

    shutil.copy2(src, copy_path)
    doc = ezdxf.readfile(str(copy_path))

    applied: list[dict] = []
    skipped: list[dict] = []

    for op in ops:
        kind = op.get("op")
        if kind not in SAFE_OPS:
            skipped.append({"op": op, "reason": f"unsupported or unsafe op {kind!r}"})
            continue

        if kind == "set_var":
            name = op.get("name")
            value = op.get("value")
            if name not in SAFE_HEADER_VARS:
                skipped.append({"op": op, "reason": f"header variable {name!r} is not allowlisted"})
                continue
            doc.header[name] = value
            applied.append(op)

        elif kind == "move_entity":
            handle = str(op.get("handle") or "")
            layer = str(op.get("layer") or "")
            if not handle or not layer:
                skipped.append({"op": op, "reason": "missing handle or layer"})
                continue
            ent = doc.entitydb.get(handle)
            if ent is None:
                skipped.append({"op": op, "reason": f"handle {handle!r} not found"})
                continue
            if layer not in doc.layers:
                doc.layers.add(layer)
            ent.dxf.layer = layer
            applied.append(op)

        elif kind == "set_attrib":
            block_name = str(op.get("block") or "")
            tag = str(op.get("tag") or "")
            value = str(op.get("value") or "")
            if not block_name or not tag:
                skipped.append({"op": op, "reason": "missing block or tag"})
                continue
            tag_upper = tag.strip().upper()
            updated = False
            for layout in doc.layouts:
                for insert in layout.query(f'INSERT[name=="{block_name}"]'):
                    for attrib in insert.attribs:
                        if attrib.dxf.tag.strip().upper() == tag_upper:
                            attrib.dxf.text = value
                            updated = True
            if updated:
                applied.append(op)
            else:
                skipped.append(
                    {"op": op, "reason": f"attribute {tag!r} on block {block_name!r} not found"}
                )

    doc.saveas(str(copy_path))
    return {
        "source": str(src),
        "copy": str(copy_path),
        "applied": applied,
        "skipped": skipped,
    }
