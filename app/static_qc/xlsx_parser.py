import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import openpyxl

from .models import (
    CopyColumnCheck,
    MTTEntry,
    ParsedWorkbook,
    SpecialInstructionRule,
    WorkOrderItem,
)


def _clean_header(raw: object) -> str:
    if raw is None:
        return ""
    s = str(raw).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return re.sub(r"\s+", " ", s).strip()


def _cell_str(val: object) -> str:
    if val is None:
        return ""
    return str(val).strip()


def parse_dimensions(dim_str: str) -> Tuple[Optional[int], Optional[int]]:
    m = re.search(r"(\d{2,5})\s*[xX×]\s*(\d{2,5})", dim_str)
    if not m:
        return None, None
    return int(m.group(1)), int(m.group(2))


def parse_static_workbook(path: str) -> ParsedWorkbook:
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        sheet_names = list(wb.sheetnames)
        wo_name = next((n for n in sheet_names if "work order" in n.lower()), None)
        if not wo_name:
            raise ValueError(f"No worksheet tab containing 'Work Order' was found. Available tabs: {', '.join(sheet_names)}")

        si_name = next((n for n in sheet_names if "special instruction" in n.lower()), None)
        mtt_name = next((n for n in sheet_names if "mtt" in n.lower() or "cta" in n.lower()), None)

        wo_items, wo_headers = _parse_work_order(wb[wo_name])
        special_rules = _parse_special_instructions(wb[si_name]) if si_name else []
        mtt_list, mtt_headers = _parse_mtt(wb[mtt_name]) if mtt_name else ([], [])
        mtt_dict = {e.normalized_locale_code: e for e in mtt_list}

        return ParsedWorkbook(
            file_path=str(Path(path).resolve()),
            sheet_names=sheet_names,
            work_order_sheet_name=wo_name,
            special_instructions_sheet_name=si_name,
            mtt_sheet_name=mtt_name,
            work_order_column_headers=wo_headers,
            mtt_column_headers=mtt_headers,
            work_order_items=wo_items,
            special_instructions=special_rules,
            mtt_entries=mtt_dict,
            mtt_list=mtt_list,
        )
    finally:
        wb.close()


def _parse_work_order(ws) -> Tuple[List[WorkOrderItem], List[str]]:
    rows = list(ws.iter_rows(values_only=True))
    header_idx = None
    for idx, row in enumerate(rows):
        vals = [_clean_header(c).lower() for c in row if c is not None]
        if any(v in ("filename", "file name") for v in vals) or any("target language" in v or "target lang" in v for v in vals):
            header_idx = idx
            break
    if header_idx is None:
        return [], []

    header_row = rows[header_idx]
    col_map: Dict[str, int] = {}
    display_by_col: Dict[int, str] = {}
    ordered_headers: List[str] = []

    for col_idx, raw in enumerate(header_row):
        clean = _clean_header(raw)
        if not clean:
            continue
        col_map[clean.lower()] = col_idx
        display_by_col[col_idx] = clean
        if clean not in ordered_headers:
            ordered_headers.append(clean)

    def val(row, keys: List[str]) -> str:
        for k in keys:
            c = col_map.get(k)
            if c is not None and c < len(row) and row[c] is not None:
                return str(row[c]).strip()
        return ""

    items: List[WorkOrderItem] = []
    for offset, row in enumerate(rows[header_idx + 1 :], start=header_idx + 2):
        filename = val(row, ["filename", "file name", "asset filename"])
        locale = val(row, ["target language code", "target lang code", "language code", "lang code", "locale"])
        if not filename and not locale:
            continue
        dim_str = val(row, ["dimension", "dimensions", "size", "resolution"])
        ew, eh = parse_dimensions(dim_str)
        raw_title = val(row, ["localized main title"])

        extra: Dict[str, str] = {}
        for c_idx, cell_val in enumerate(row):
            s = _cell_str(cell_val)
            if s and c_idx in display_by_col:
                extra[display_by_col[c_idx]] = s

        items.append(
            WorkOrderItem(
                row_number=offset,
                filename=filename,
                deliverable=val(row, ["deliverable"]),
                target_language=val(row, ["target language", "target language name", "language"]),
                target_language_code=locale,
                localized_main_title=raw_title,
                branding=val(row, ["branding"]),
                dimension_string=dim_str,
                expected_width=ew,
                expected_height=eh,
                file_type=val(row, ["file type", "format"]).upper(),
                cta_type=val(row, ["cta type", "phase", "campaign phase"]),
                marketing_asset_type=val(row, ["marketing asset type", "asset type"]),
                creative_look=val(row, ["creative look", "look"]),
                vendor_job_type=val(row, ["vendor job type", "job type"]),
                extra_columns=extra,
            )
        )
    return items, ordered_headers


def _parse_mtt(ws) -> Tuple[List[MTTEntry], List[str]]:
    rows = list(ws.iter_rows(values_only=True))
    header_idx = None
    for idx, row in enumerate(rows):
        vals = [_clean_header(c).lower() for c in row if c is not None]
        if any("language code" in v or "lang code" in v or "main title" in v for v in vals):
            header_idx = idx
            break
    if header_idx is None:
        return [], []

    header_row = rows[header_idx]
    col_map: Dict[str, int] = {}
    display_by_col: Dict[int, str] = {}
    ordered_headers: List[str] = []

    for col_idx, raw in enumerate(header_row):
        clean = _clean_header(raw)
        if not clean:
            continue
        col_map[clean.lower()] = col_idx
        display_by_col[col_idx] = clean
        if clean not in ordered_headers:
            ordered_headers.append(clean)

    def val(row, keys: List[str]) -> str:
        for k in keys:
            c = col_map.get(k)
            if c is not None and c < len(row) and row[c] is not None:
                return str(row[c]).strip()
        return ""

    entries: List[MTTEntry] = []
    for row in rows[header_idx + 1 :]:
        code = val(row, ["target language code", "target lang code", "language code", "lang code", "locale"])
        if not code:
            continue
        extra: Dict[str, str] = {}
        for c_idx, cell_val in enumerate(row):
            s = _cell_str(cell_val)
            if s and c_idx in display_by_col:
                extra[display_by_col[c_idx]] = s

        cta_direct = val(row, ["cta", "call to action"])
        if not cta_direct:
            pre = val(row, ["cta pre", "pre cta"])
            post = val(row, ["cta post", "post cta"])
            cta_direct = " / ".join(p for p in (pre, post) if p)

        entries.append(
            MTTEntry(
                target_language_name=val(row, ["target language name", "target language", "language"]),
                target_language_code=code,
                branding=val(row, ["branding"]),
                main_title_translation=val(row, ["main title translations", "main title translation", "localized main title", "mtt"]),
                tagline=val(row, ["tagline", "tagline translation"]),
                pedigree=val(row, ["pedigree"]),
                cta=cta_direct,
                extra_fields=extra,
            )
        )
    return entries, ordered_headers


def default_copy_column_checks(wb: ParsedWorkbook) -> List[CopyColumnCheck]:
    checks: List[CopyColumnCheck] = []

    def wo_cnt(col: str) -> int:
        return sum(1 for it in wb.work_order_items if it.extra_columns.get(col, "").strip())

    def mtt_cnt(col: str) -> int:
        return sum(1 for e in wb.mtt_list if e.extra_fields.get(col, "").strip())

    wo_taglines = [h for h in wb.work_order_column_headers if "tagline" in h.lower() and wo_cnt(h) > 0]
    has_multi = any("multi" in h.lower() for h in wo_taglines)
    for col in wo_taglines:
        is_one = "1 line" in col.lower() or "one line" in col.lower()
        checks.append(CopyColumnCheck(col, "Work Order Tab", col, "Tagline", "Any Phase", "WARN", False, not (is_one and has_multi)))

    if not wo_taglines:
        for col in wb.mtt_column_headers:
            if "tagline" in col.lower() and mtt_cnt(col) > 0:
                checks.append(CopyColumnCheck(col, "MTT - CTA Tab", col, "Tagline", "Any Phase", "WARN", False, True))

    wo_pre = next((h for h in wb.work_order_column_headers if "cta" in h.lower() and "pre" in h.lower() and "type" not in h.lower() and wo_cnt(h) > 0), None)
    if wo_pre:
        checks.append(CopyColumnCheck(wo_pre, "Work Order Tab", wo_pre, "CTA", "PRE Only", "WARN", True, True))
    else:
        mtt_pre = next((h for h in wb.mtt_column_headers if "cta" in h.lower() and "pre" in h.lower() and mtt_cnt(h) > 0), None)
        if mtt_pre:
            checks.append(CopyColumnCheck(mtt_pre, "MTT - CTA Tab", mtt_pre, "CTA", "PRE Only", "WARN", True, True))

    wo_post = next((h for h in wb.work_order_column_headers if "cta" in h.lower() and "post" in h.lower() and "type" not in h.lower() and wo_cnt(h) > 0), None)
    if wo_post:
        checks.append(CopyColumnCheck(wo_post, "Work Order Tab", wo_post, "CTA", "POST Only", "WARN", True, True))
    else:
        mtt_post = next((h for h in wb.mtt_column_headers if "cta" in h.lower() and "post" in h.lower() and mtt_cnt(h) > 0), None)
        if mtt_post:
            checks.append(CopyColumnCheck(mtt_post, "MTT - CTA Tab", mtt_post, "CTA", "POST Only", "WARN", True, True))

    for col in wb.work_order_column_headers:
        if ("pedigree" in col.lower() or "talent" in col.lower()) and wo_cnt(col) > 0:
            checks.append(CopyColumnCheck(col, "Work Order Tab", col, "Pedigree / Talent", "Any Phase", "WARN", True, True))

    return checks


def _parse_special_instructions(ws) -> List[SpecialInstructionRule]:
    blocks: List[List[str]] = []
    cur: List[str] = []
    for idx, row in enumerate(ws.iter_rows(values_only=True)):
        parts = [_cell_str(c) for c in row if _cell_str(c)]
        line = " | ".join(parts)
        if idx == 0 and line.upper() == "SPECIAL INSTRUCTIONS":
            continue
        if not line:
            if cur:
                blocks.append(cur)
                cur = []
        else:
            cur.append(line)
    if cur:
        blocks.append(cur)

    rules: List[SpecialInstructionRule] = []
    for lines in blocks:
        title = lines[0]
        body = lines[1:]
        combined = "\n".join(lines)
        low = combined.lower()

        # Extract locales from heading chunk first
        hdr = "\n".join(lines[:2])
        locales = sorted({m.lower() for m in re.findall(r"\b([a-z]{2}-(?:[A-Z]{2}|[A-Z][a-z]{3}|419|Multi))\b", hdr)})
        if not locales:
            if "japanese" in hdr.lower():
                locales.append("ja-jp")
            if "indian" in hdr.lower():
                locales.extend(["en-in", "hi-in", "ta-in", "te-in", "kn-in", "ml-in"])
            if "polish" in hdr.lower():
                locales.append("pl-pl")
        if not locales:
            locales = sorted({m.lower() for m in re.findall(r"\b([a-z]{2}-(?:[A-Z]{2}|[A-Z][a-z]{3}|419|Multi))\b", combined)})

        # Scope
        if "draper" in low and "social" not in low and "static" not in low and "av asset" not in low:
            scope = "Draper / On-Platform"
        elif ("off platform" in low or "social" in low) and "draper" not in low:
            scope = "Social / Off-Platform"
        elif any(k in low for k in ("av asset", "dubmov", "ov audio", "burn-in subs")) and "static" not in low:
            scope = "AV / Video Scope"
        elif any(k in low for k in ("branding", "font", "cta", "dub line")):
            scope = "Branding / Copy"
        else:
            scope = "Static / General"

        # Phase
        m_post = any(k in low for k in ("post cta", "post assets", "post-launch"))
        m_pre = any(k in low for k in ("pre cta", "pre assets", "pre-launch"))
        phase = "POST Only" if (m_post and not m_pre) else ("PRE Only" if (m_pre and not m_post) else "Any Phase")

        # Required / forbidden / branding override
        required = re.findall(r'(?i)(?:use|should be)\s+"([^"]+)"', combined)
        brand_override = ""
        for term in required:
            if term.upper() in ("PRIME VIDEO", "AMAZON PRIME", "PRIME ORIGINAL"):
                brand_override = term
                break
        forbidden = []
        for forb in re.findall(r"(?i)\(not\s+([A-Z0-9\s]+)\)", combined):
            f_clean = forb.strip()
            if f_clean and not any(f_clean.lower() in r.lower() for r in required):
                forbidden.append(f_clean)

        include_kws: List[str] = []
        if scope == "AV / Video Scope":
            include_kws = ["av", "video", "dubmov", "trailer", "teaser"]
        elif scope == "Social / Off-Platform":
            include_kws = ["social", "tiktok", "instagram", "meta", "9x16", "4x5"]
        elif scope == "Draper / On-Platform":
            include_kws = ["draper"]

        rules.append(
            SpecialInstructionRule(
                title=title,
                body_lines=body,
                target_locale_codes=sorted(set(locales)),
                campaign_phase=phase,
                include_asset_keywords=include_kws,
                scope=scope,
                violation_severity="INFO" if scope == "AV / Video Scope" else "WARN",
                require_manual_review=(scope != "AV / Video Scope"),
                required_terms=required,
                forbidden_terms=forbidden,
                branding_override=brand_override,
                is_enabled=True,
                is_custom=False,
            )
        )
    return rules
