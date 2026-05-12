from __future__ import annotations

import html
import os
import shutil
import time
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile
import xml.etree.ElementTree as ET


MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
NS = {"m": MAIN_NS, "r": REL_NS, "pr": PKG_REL_NS}


def _col_to_idx(col: str) -> int:
    n = 0
    for ch in col:
        n = n * 26 + (ord(ch.upper()) - ord("A") + 1)
    return n


def _idx_to_col(idx: int) -> str:
    out = ""
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


def _cell_ref_col(cell_ref: str) -> str:
    i = 0
    while i < len(cell_ref) and cell_ref[i].isalpha():
        i += 1
    return cell_ref[:i]


def _parse_shared_strings(zf: ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    out: list[str] = []
    for si in root.findall("m:si", NS):
        t = si.find("m:t", NS)
        if t is not None:
            out.append(t.text or "")
            continue
        parts: list[str] = []
        for run in si.findall("m:r", NS):
            rt = run.find("m:t", NS)
            if rt is not None and rt.text:
                parts.append(rt.text)
        out.append("".join(parts))
    return out


def _cell_value(cell: ET.Element, shared_strings: list[str]) -> str:
    t = cell.get("t")
    if t == "s":
        v = cell.find("m:v", NS)
        if v is None or not v.text:
            return ""
        try:
            return shared_strings[int(v.text)]
        except Exception:
            return ""
    if t == "inlineStr":
        tnode = cell.find("m:is/m:t", NS)
        return tnode.text if tnode is not None and tnode.text else ""
    v = cell.find("m:v", NS)
    return v.text if v is not None and v.text else ""


def _sheet_path_for_name(zf: ZipFile, sheet_name: str) -> str | None:
    wb = ET.fromstring(zf.read("xl/workbook.xml"))
    wb_rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rel_target: dict[str, str] = {}
    for rel in wb_rels.findall("pr:Relationship", NS):
        rel_id = rel.get("Id")
        target = rel.get("Target")
        if rel_id and target:
            rel_target[rel_id] = target
    for sheet in wb.findall("m:sheets/m:sheet", NS):
        if sheet.get("name") != sheet_name:
            continue
        rid = sheet.get(f"{{{REL_NS}}}id")
        if not rid:
            return None
        target = rel_target.get(rid)
        if not target:
            return None
        target = target.lstrip("/")
        if not target.startswith("xl/"):
            target = f"xl/{target}"
        return target
    return None


def _read_rows_from_sheet(ws_root: ET.Element, shared_strings: list[str]) -> tuple[list[str], list[dict[str, str]]]:
    sheet_data = ws_root.find("m:sheetData", NS)
    if sheet_data is None:
        return [], []
    rows = sheet_data.findall("m:row", NS)
    if not rows:
        return [], []

    header_map: dict[int, str] = {}
    for c in rows[0].findall("m:c", NS):
        ref = c.get("r") or ""
        col = _cell_ref_col(ref)
        if not col:
            continue
        header_map[_col_to_idx(col)] = _cell_value(c, shared_strings)
    max_header_idx = max(header_map.keys(), default=0)
    headers = [header_map.get(i, "") for i in range(1, max_header_idx + 1)]

    out_rows: list[dict[str, str]] = []
    for r in rows[1:]:
        row_map: dict[int, str] = {}
        for c in r.findall("m:c", NS):
            ref = c.get("r") or ""
            col = _cell_ref_col(ref)
            if not col:
                continue
            row_map[_col_to_idx(col)] = _cell_value(c, shared_strings)
        row_dict: dict[str, str] = {}
        for i, h in enumerate(headers, start=1):
            if not h:
                continue
            row_dict[h] = row_map.get(i, "")
        out_rows.append(row_dict)
    return headers, out_rows


def _xml_safe_text(s: str) -> str:
    out = []
    for ch in str(s):
        o = ord(ch)
        if o in (0x9, 0xA, 0xD) or (0x20 <= o <= 0xD7FF) or (0xE000 <= o <= 0xFFFD) or (0x10000 <= o <= 0x10FFFF):
            out.append(ch)
    return "".join(out)


def _make_sheet_xml(headers: list[str], rows: list[dict[str, str]]) -> bytes:
    if not headers:
        headers = ["col1"]
    last_col = _idx_to_col(len(headers))
    last_row = max(1, len(rows) + 1)
    p: list[str] = []
    p.append('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>')
    p.append('<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">')
    p.append(f'<dimension ref="A1:{last_col}{last_row}"/>')
    p.append('<sheetViews><sheetView workbookViewId="0"/></sheetViews>')
    p.append('<sheetFormatPr defaultRowHeight="15"/>')
    p.append("<sheetData>")
    p.append('<row r="1">')
    for i, h in enumerate(headers, start=1):
        ref = f"{_idx_to_col(i)}1"
        txt = html.escape(_xml_safe_text(h), quote=False)
        p.append(f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{txt}</t></is></c>')
    p.append("</row>")
    for r_idx, row in enumerate(rows, start=2):
        p.append(f'<row r="{r_idx}">')
        for i, h in enumerate(headers, start=1):
            ref = f"{_idx_to_col(i)}{r_idx}"
            txt = html.escape(_xml_safe_text(row.get(h, "")), quote=False)
            p.append(f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{txt}</t></is></c>')
        p.append("</row>")
    p.append("</sheetData>")
    p.append("</worksheet>")
    return "".join(p).encode("utf-8")


def _finalize_replace(temp_path: Path, dst_path: Path) -> None:
    last_err: Exception | None = None
    for _ in range(15):
        try:
            with open(temp_path, "rb") as src, open(dst_path, "wb") as dst:
                shutil.copyfileobj(src, dst)
            try:
                temp_path.unlink(missing_ok=True)
            except PermissionError:
                pass
            last_err = None
            break
        except PermissionError as e:
            last_err = e
            time.sleep(0.2)
    if last_err is not None:
        raise last_err


def _write_minimal_workbook(
    wb_path: Path,
    runs_headers: list[str],
    runs_rows: list[dict[str, str]],
    template_headers: list[str],
    template_rows: list[dict[str, str]],
) -> None:
    if not template_headers:
        template_headers = list(runs_headers)

    sheet1 = _make_sheet_xml(runs_headers, runs_rows)
    sheet2 = _make_sheet_xml(template_headers, template_rows)

    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
</Types>"""

    rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""

    workbook = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>
    <sheet name="Runs" sheetId="1" r:id="rId1"/>
    <sheet name="Template" sheetId="2" r:id="rId2"/>
  </sheets>
</workbook>"""

    workbook_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""

    styles = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>
  <fills count="1"><fill><patternFill patternType="none"/></fill></fills>
  <borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>
  <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""

    temp_path = wb_path.with_suffix(wb_path.suffix + ".tmp")
    with ZipFile(temp_path, "w", compression=ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("xl/workbook.xml", workbook)
        z.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        z.writestr("xl/styles.xml", styles)
        z.writestr("xl/worksheets/sheet1.xml", sheet1)
        z.writestr("xl/worksheets/sheet2.xml", sheet2)
    _finalize_replace(temp_path, wb_path)


def _key_for_row(row: dict[str, str]) -> tuple[str, str, str]:
    return (
        str(row.get("statement_path", "")),
        str(row.get("provider", "")),
        str(row.get("model", "")),
    )


def _build_new_rows(results: list[dict], created_at: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for r in results:
        statement_path = str(r.get("statement_path") or "")
        example = Path(statement_path).parent.name if statement_path else ""
        temp_folder = str(r.get("temp_folder") or "")
        java_code = ""
        if temp_folder:
            jp = Path(temp_folder) / "javaCode.txt"
            if jp.exists():
                try:
                    java_code = jp.read_text(encoding="utf-8", errors="replace").strip()
                except Exception:
                    java_code = ""
        out.append(
            {
                "created_at": created_at,
                "run_index": str(r.get("index") if r.get("index") is not None else ""),
                "example": example,
                "statement_file": str(r.get("statement_file") or ""),
                "statement_path": statement_path,
                "provider": str(r.get("provider") or ""),
                "model": str(r.get("model") or ""),
                "proof_status": str(r.get("proof_status") or ""),
                "proof_reason": str(r.get("proof_reason") or ""),
                "key_open_goals": str(r.get("key_open_goals") if r.get("key_open_goals") is not None else ""),
                "llm_log_path": str(r.get("llm_log_path") or ""),
                "synthesis_seconds": str(r.get("synthesis_seconds") if r.get("synthesis_seconds") is not None else ""),
                "java_code": java_code,
            }
        )
    return out


def update_examples_workbook(
    workbook_path: str | Path,
    results: list[dict],
    created_at: str,
    batch_file_path: str | Path,
) -> bool:
    wb_path = Path(workbook_path)
    if not wb_path.exists():
        print(f">>> Workbook not found, skip Excel update: {wb_path}")
        return False

    batch_name = Path(str(batch_file_path)).name.lower()
    mode = "upsert" if batch_name.startswith("batch_jobsold") else "append"
    new_rows = _build_new_rows(results, created_at=created_at)
    if not new_rows:
        return False

    with ZipFile(wb_path, "r") as zin:
        runs_path = _sheet_path_for_name(zin, "Runs")
        if not runs_path or runs_path not in zin.namelist():
            print(">>> Runs sheet not found in workbook, skip Excel update.")
            return False
        shared_strings = _parse_shared_strings(zin)
        runs_root = ET.fromstring(zin.read(runs_path))
        headers, existing_rows = _read_rows_from_sheet(runs_root, shared_strings)
        if not headers:
            print(">>> Runs sheet has no headers, skip Excel update.")
            return False

        template_headers: list[str] = []
        template_rows: list[dict[str, str]] = []
        template_path = _sheet_path_for_name(zin, "Template")
        if template_path and template_path in zin.namelist():
            try:
                temp_root = ET.fromstring(zin.read(template_path))
                template_headers, template_rows = _read_rows_from_sheet(temp_root, shared_strings)
            except Exception:
                template_headers, template_rows = [], []

    if mode == "upsert":
        key_to_index: dict[tuple[str, str, str], int] = {}
        for i, row in enumerate(existing_rows):
            k = _key_for_row(row)
            if k not in key_to_index:
                key_to_index[k] = i
        for nr in new_rows:
            k = _key_for_row(nr)
            if k in key_to_index:
                idx = key_to_index[k]
                merged = dict(existing_rows[idx])
                merged.update(nr)
                existing_rows[idx] = merged
            else:
                key_to_index[k] = len(existing_rows)
                existing_rows.append(nr)
    else:
        existing_rows.extend(new_rows)

    runs_rows = [{h: str(r.get(h, "")) for h in headers} for r in existing_rows]
    _write_minimal_workbook(
        wb_path=wb_path,
        runs_headers=headers,
        runs_rows=runs_rows,
        template_headers=template_headers,
        template_rows=template_rows,
    )
    print(f">>> Updated Excel workbook ({mode}) with {len(new_rows)} rows: {wb_path}")
    return True


def repair_examples_workbook(workbook_path: str | Path) -> bool:
    wb_path = Path(workbook_path)
    if not wb_path.exists():
        return False
    with ZipFile(wb_path, "r") as zin:
        runs_path = _sheet_path_for_name(zin, "Runs")
        if not runs_path or runs_path not in zin.namelist():
            return False
        shared_strings = _parse_shared_strings(zin)
        runs_root = ET.fromstring(zin.read(runs_path))
        runs_headers, runs_rows = _read_rows_from_sheet(runs_root, shared_strings)
        if not runs_headers:
            return False
        template_headers: list[str] = []
        template_rows: list[dict[str, str]] = []
        template_path = _sheet_path_for_name(zin, "Template")
        if template_path and template_path in zin.namelist():
            try:
                temp_root = ET.fromstring(zin.read(template_path))
                template_headers, template_rows = _read_rows_from_sheet(temp_root, shared_strings)
            except Exception:
                template_headers, template_rows = [], []
    _write_minimal_workbook(
        wb_path=wb_path,
        runs_headers=runs_headers,
        runs_rows=runs_rows,
        template_headers=template_headers,
        template_rows=template_rows,
    )
    print(f">>> Repaired Excel workbook: {wb_path}")
    return True
