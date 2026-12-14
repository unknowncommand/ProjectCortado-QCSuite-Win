import base64
import csv
import io
import os
import re
import shutil
import tempfile
import unicodedata
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from app.core.diff_engine import (
    compute_best_static_diff,
    levenshtein,
    normalize_for_static_comparison,
    render_diff_rich_html,
)
from app.core.ocr_engine import OCRBox, RapidOCREngine
from .evaluators import ImageTechInspector, LockupCenteringEvaluator, SafeZoneEvaluator
from .models import (
    CopyCheckOutcome,
    CopyColumnCheck,
    ExtraFolderFile,
    LockupCenteringSettings,
    PSDInspectionReport,
    ParsedWorkbook,
    QCAssetResult,
    QCIssue,
    SafeZoneGuide,
    SafeZoneSettings,
    ScanDiagnostics,
    SourceReference,
    SpecialInstructionRule,
    VisionReport,
    WorkOrderItem,
)
from .psd_inspector import PSDDeepInspector


SUPPORTED_STATIC_EXTS: Set[str] = {"jpg", "jpeg", "png", "psd", "psb", "tif", "tiff", "webp"}


@dataclass
class FilenameMatchResult:
    path: str
    revision_number: int
    revision_tag: Optional[str]
    has_non_allowed_case_mismatch: bool
    matched_via_all_ctas_fallback: bool = False


class FilenameMatcher:
    _LOCALE_RE = re.compile(r"^[a-zA-Z]{2,3}-(?:[a-zA-Z]{2}|[a-zA-Z]{4}|\d{3}|multi)$", re.IGNORECASE)
    _REV_RE = re.compile(r"([_\-\s]?[Rr](\d+))$")

    @classmethod
    def strip_revision_suffix(cls, stem: str) -> Tuple[str, int, Optional[str]]:
        m = cls._REV_RE.search(stem)
        if not m:
            return stem, 0, None
        base = stem[: m.start(1)]
        if not base:
            return stem, 0, None
        return base, int(m.group(2)), m.group(1)

    @classmethod
    def canonicalize_stem(cls, stem: str, expected_locale: str) -> str:
        exp_loc_low = expected_locale.strip().lower()
        tokens = re.split(r"([_ ])", stem)
        out: List[str] = []
        for tok in tokens:
            if tok in ("_", " ", ""):
                out.append(tok)
                continue
            low = tok.lower()
            if low in ("pre", "post"):
                out.append(low)
            elif exp_loc_low and low == exp_loc_low:
                out.append(low)
            elif cls._LOCALE_RE.match(tok):
                out.append(low)
            elif "-" in tok:
                subs = [s.lower() if s.lower() in ("pre", "post") else s for s in tok.split("-")]
                out.append("-".join(subs))
            else:
                out.append(tok)
        return "".join(out)

    @staticmethod
    def replace_pre_post_with_all_ctas(stem: str) -> Optional[str]:
        tokens = re.split(r"([_\- ])", stem)
        replaced = False
        out: List[str] = []
        for tok in tokens:
            if not replaced and tok.lower() in ("pre", "post"):
                out.append("ALLCTAS")
                replaced = True
            else:
                out.append(tok)
        return "".join(out) if replaced else None

    @staticmethod
    def normalize_name(raw: str) -> str:
        s = raw.replace("\u00A0", " ").replace("\u200B", "").replace("\uFEFF", "").strip()
        return unicodedata.normalize("NFC", s)

    @staticmethod
    def _exts_compatible(exp: str, act: str) -> bool:
        if not exp:
            return True
        if exp == act:
            return True
        pairs = {("jpg", "jpeg"), ("jpeg", "jpg"), ("tif", "tiff"), ("tiff", "tif"), ("psd", "psb"), ("psb", "psd")}
        return (exp, act) in pairs

    @classmethod
    def find_best_match(
        cls,
        expected_filename: str,
        expected_file_type: str,
        expected_locale: str,
        candidates: List[str],
        allow_revision_suffixes: bool = True,
    ) -> Optional[FilenameMatchResult]:
        clean_exp = cls.normalize_name(expected_filename)
        if not clean_exp:
            return None
        p_exp = Path(clean_exp)
        raw_ext = p_exp.suffix.lstrip(".").lower()
        if raw_ext in SUPPORTED_STATIC_EXTS:
            exp_stem = p_exp.stem
            exp_ext = raw_ext
        else:
            exp_stem = clean_exp
            exp_ext = expected_file_type.strip().lstrip(".").lower()

        exp_canon = cls.canonicalize_stem(exp_stem, expected_locale)
        exp_low = exp_stem.lower()
        matches: List[FilenameMatchResult] = []

        for path_str in candidates:
            act_name = cls.normalize_name(Path(path_str).name)
            p_act = Path(act_name)
            act_stem = p_act.stem
            act_ext = p_act.suffix.lstrip(".").lower()
            if not cls._exts_compatible(exp_ext, act_ext):
                continue

            if act_stem == exp_stem:
                matches.append(FilenameMatchResult(path_str, 0, None, False))
                continue
            act_canon = cls.canonicalize_stem(act_stem, expected_locale)
            if act_canon == exp_canon:
                matches.append(FilenameMatchResult(path_str, 0, None, False))
                continue
            if act_stem.lower() == exp_low:
                matches.append(FilenameMatchResult(path_str, 0, None, True))
                continue

            if allow_revision_suffixes:
                base, rev_num, rev_tag = cls.strip_revision_suffix(act_stem)
                if rev_num > 0:
                    base_canon = cls.canonicalize_stem(base, expected_locale)
                    if base == exp_stem or base_canon == exp_canon:
                        matches.append(FilenameMatchResult(path_str, rev_num, rev_tag, False))
                    elif base.lower() == exp_low:
                        matches.append(FilenameMatchResult(path_str, rev_num, rev_tag, True))

        if not matches and exp_ext in ("psd", "psb"):
            all_stem = cls.replace_pre_post_with_all_ctas(exp_stem)
            if all_stem:
                fb_canon = cls.canonicalize_stem(all_stem, expected_locale)
                fb_low = all_stem.lower()
                for path_str in candidates:
                    act_name = cls.normalize_name(Path(path_str).name)
                    p_act = Path(act_name)
                    act_stem = p_act.stem
                    act_ext = p_act.suffix.lstrip(".").lower()
                    if not cls._exts_compatible(exp_ext, act_ext):
                        continue
                    base, rev_num, rev_tag = cls.strip_revision_suffix(act_stem) if allow_revision_suffixes else (act_stem, 0, None)
                    base_canon = cls.canonicalize_stem(base, expected_locale)
                    if base == all_stem or base_canon == fb_canon:
                        matches.append(FilenameMatchResult(path_str, rev_num, rev_tag, False, True))
                    elif base.lower() == fb_low:
                        matches.append(FilenameMatchResult(path_str, rev_num, rev_tag, True, True))

        if not matches:
            return None
        matches.sort(key=lambda m: (-m.revision_number, m.has_non_allowed_case_mismatch, Path(m.path).name))
        return matches[0]


class StaticQCEngine:
    @staticmethod
    def auto_pair_sources(items: List[WorkOrderItem], sources: List[SourceReference]) -> Dict[str, str]:
        if not sources:
            return {}
        mapping: Dict[str, str] = {}
        by_deliv: Dict[str, List[WorkOrderItem]] = {}
        for it in items:
            by_deliv.setdefault(it.deliverable, []).append(it)
        for deliv, group in by_deliv.items():
            ratios = [x.expected_aspect_ratio for x in group if x.expected_aspect_ratio]
            if not ratios:
                mapping[deliv] = sources[0].id
            else:
                target = ratios[0]
                best = min(sources, key=lambda s: abs(s.aspect_ratio - target))
                mapping[deliv] = best.id
        return mapping

    @staticmethod
    def discover_images(folder_path: str) -> Tuple[List[str], ScanDiagnostics]:
        root = Path(folder_path)
        discovered: List[str] = []
        total_seen = 0
        subdirs = 0
        ext_counts: Dict[str, int] = {}
        errors: List[str] = []

        if not root.is_dir():
            errors.append(f"Folder not found: {folder_path}")
        else:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                if Path(dirpath) != root:
                    subdirs += 1
                for fn in filenames:
                    if fn.startswith("."):
                        continue
                    total_seen += 1
                    full = str(Path(dirpath) / fn)
                    ext = Path(fn).suffix.lstrip(".").lower()
                    if ext in SUPPORTED_STATIC_EXTS:
                        discovered.append(full)
                        ext_counts[ext.upper()] = ext_counts.get(ext.upper(), 0) + 1

        diag = ScanDiagnostics(
            scanned_folder_path=str(root),
            subdirectories_scanned=subdirs,
            total_files_seen=total_seen,
            supported_files_discovered=len(discovered),
            matched_count=0,
            missing_count=0,
            extra_count=0,
            extension_breakdown=ext_counts,
            permission_errors=errors,
            sample_filenames=[Path(p).name for p in discovered[:8]],
        )
        return discovered, diag

    @classmethod
    def run_qc(
        cls,
        workbook: ParsedWorkbook,
        final_folder: str,
        sources: List[SourceReference],
        deliverable_source_map: Dict[str, str],
        active_rules: List[SpecialInstructionRule],
        copy_checks: List[CopyColumnCheck],
        safe_guides: List[SafeZoneGuide],
        safe_settings: SafeZoneSettings,
        centering_settings: LockupCenteringSettings,
        run_ocr: bool,
        progress_cb: Optional[Callable[[float, str], None]] = None,
    ) -> Tuple[List[QCAssetResult], List[ExtraFolderFile], ScanDiagnostics]:
        if progress_cb:
            progress_cb(0.02, "Scanning final deliverables folder & subdirectories…")
        discovered, diag = cls.discover_images(final_folder)
        if progress_cb:
            progress_cb(0.06, f"Discovered {len(discovered)} image/PSD file(s)…")

        ocr_engine = RapidOCREngine.shared() if run_ocr else None
        src_by_id, src_bgr_cache = cls._prepare_sources(sources, ocr_engine, progress_cb)

        used_paths: Set[str] = set()
        results: List[QCAssetResult] = []
        total = max(len(workbook.work_order_items), 1)

        for idx, item in enumerate(workbook.work_order_items):
            if progress_cb and (idx % 3 == 0 or idx == total - 1):
                progress_cb(0.10 + 0.85 * (idx / float(total)), f"Checking {idx + 1}/{total}: {item.filename}")

            res = cls._evaluate_single(
                item=item,
                workbook=workbook,
                discovered=discovered,
                src_by_id=src_by_id,
                src_bgr_cache=src_bgr_cache,
                deliv_src_map=deliverable_source_map,
                active_rules=active_rules,
                copy_checks=copy_checks,
                safe_guides=safe_guides,
                safe_settings=safe_settings,
                centering_settings=centering_settings,
                ocr_engine=ocr_engine,
                run_ocr=run_ocr,
            )
            if res.matched_file_path:
                used_paths.add(res.matched_file_path)
            results.append(res)

        if progress_cb:
            progress_cb(0.96, "Checking for extra or misnamed files…")
        extras = cls._compute_extras(discovered, used_paths, results, final_folder)
        diag.matched_count = sum(1 for r in results if r.matched_file_path)
        diag.missing_count = sum(1 for r in results if r.automated_status == "Missing")
        diag.extra_count = len(extras)

        if progress_cb:
            progress_cb(1.0, f"QC scan complete ({len(discovered)} files discovered).")
        return results, extras, diag

    @classmethod
    def rescan_failed(
        cls,
        existing_results: List[QCAssetResult],
        workbook: ParsedWorkbook,
        final_folder: str,
        sources: List[SourceReference],
        deliverable_source_map: Dict[str, str],
        active_rules: List[SpecialInstructionRule],
        copy_checks: List[CopyColumnCheck],
        safe_guides: List[SafeZoneGuide],
        safe_settings: SafeZoneSettings,
        centering_settings: LockupCenteringSettings,
        run_ocr: bool,
        include_missing: bool = False,
        progress_cb: Optional[Callable[[float, str], None]] = None,
    ) -> Tuple[List[QCAssetResult], List[ExtraFolderFile], ScanDiagnostics]:
        discovered, diag = cls.discover_images(final_folder)
        targets = [
            i for i, r in enumerate(existing_results)
            if r.automated_status == "Fail" or (include_missing and r.automated_status == "Missing")
        ]
        if not targets:
            return existing_results, [], diag

        ocr_engine = RapidOCREngine.shared() if run_ocr else None
        src_by_id, src_bgr_cache = cls._prepare_sources(sources, ocr_engine, progress_cb)
        updated = list(existing_results)

        for step, idx in enumerate(targets):
            ex = existing_results[idx]
            if progress_cb:
                progress_cb(0.10 + 0.85 * (step / float(max(len(targets), 1))), f"Re-scanning {step + 1}/{len(targets)}: {ex.filename}")
            rescanned = cls._evaluate_single(
                item=ex.work_order_item,
                workbook=workbook,
                discovered=discovered,
                src_by_id=src_by_id,
                src_bgr_cache=src_bgr_cache,
                deliv_src_map=deliverable_source_map,
                active_rules=active_rules,
                copy_checks=copy_checks,
                safe_guides=safe_guides,
                safe_settings=safe_settings,
                centering_settings=centering_settings,
                ocr_engine=ocr_engine,
                run_ocr=run_ocr,
                existing_id=ex.id,
                preserved_notes=ex.operator_notes,
                preserved_checklist=list(ex.completed_checklist),
            )
            updated[idx] = rescanned

        used = {r.matched_file_path for r in updated if r.matched_file_path}
        extras = cls._compute_extras(discovered, used, updated, final_folder)
        diag.matched_count = sum(1 for r in updated if r.matched_file_path)
        diag.missing_count = sum(1 for r in updated if r.automated_status == "Missing")
        diag.extra_count = len(extras)
        if progress_cb:
            progress_cb(1.0, f"Re-scanned {len(targets)} asset(s).")
        return updated, extras, diag

    @staticmethod
    def _prepare_sources(
        sources: List[SourceReference],
        ocr_engine: Optional[RapidOCREngine],
        progress_cb: Optional[Callable[[float, str], None]],
    ) -> Tuple[Dict[str, SourceReference], Dict[str, object]]:
        src_by_id: Dict[str, SourceReference] = {}
        bgr_cache: Dict[str, object] = {}
        if ocr_engine and ocr_engine.is_available and sources and progress_cb:
            progress_cb(0.08, "Indexing Source Reference JPEGs with RapidOCR…")
        for src in sources:
            bgr = ImageTechInspector.load_bgr(src.path, max_pixel_size=2000)
            if bgr is not None:
                bgr_cache[src.id] = bgr
                if ocr_engine and ocr_engine.is_available and not src.extracted_tokens:
                    boxes = ocr_engine.recognize_bgr(bgr, pass_label="Source")
                    src.extracted_tokens = [b.text.strip() for b in boxes if len(b.text.strip()) >= 4]
            src_by_id[src.id] = src
        return src_by_id, bgr_cache

    @classmethod
    def _evaluate_single(
        cls,
        item: WorkOrderItem,
        workbook: ParsedWorkbook,
        discovered: List[str],
        src_by_id: Dict[str, SourceReference],
        src_bgr_cache: Dict[str, object],
        deliv_src_map: Dict[str, str],
        active_rules: List[SpecialInstructionRule],
        copy_checks: List[CopyColumnCheck],
        safe_guides: List[SafeZoneGuide],
        safe_settings: SafeZoneSettings,
        centering_settings: LockupCenteringSettings,
        ocr_engine: Optional[RapidOCREngine],
        run_ocr: bool,
        existing_id: Optional[str] = None,
        preserved_notes: str = "",
        preserved_checklist: Optional[List[str]] = None,
    ) -> QCAssetResult:
        mtt = workbook.mtt_entries.get(item.normalized_locale_code)
        rules = [r for r in active_rules if r.applies(item)]
        src_id = deliv_src_map.get(item.deliverable)
        paired_src = src_by_id.get(src_id) if src_id else None
        issues: List[QCIssue] = []

        # A. Cross-tab audit
        if mtt:
            wo_t = item.localized_main_title.strip()
            mtt_t = mtt.main_title_translation.strip()
            if wo_t and mtt_t and wo_t != mtt_t:
                issues.append(QCIssue("Spreadsheet Audit", "WARN", f"Work Order Title ('{wo_t}') differs from MTT - CTA ('{mtt_t}')."))
            wo_b = item.branding.strip()
            mtt_b = mtt.branding.strip()
            if wo_b and mtt_b and wo_b.lower() != mtt_b.lower():
                issues.append(QCIssue("Spreadsheet Audit", "WARN", f"Work Order Branding ('{wo_b}') differs from MTT - CTA ('{mtt_b}')."))
        elif workbook.mtt_entries:
            issues.append(QCIssue("Spreadsheet Audit", "WARN", f"Locale '{item.target_language_code}' not found in MTT - CTA tab."))

        brand_override = next((r.branding_override.strip() for r in reversed(rules) if r.branding_override.strip()), None)
        gt_title = mtt.main_title_translation if (mtt and mtt.main_title_translation.strip()) else item.localized_main_title
        gt_brand = brand_override or (mtt.branding if (mtt and mtt.branding.strip()) else item.branding)

        # B. Special instructions flags
        for r in rules:
            prefix = "Custom • " if r.is_custom else ""
            if r.require_manual_review:
                sev = "INFO" if r.violation_severity == "INFO" else "WARN"
                issues.append(QCIssue("Special Instructions", sev, f"[{prefix}{r.scope}] Manual verify: {r.title}"))
            elif not r.has_automated_checks:
                issues.append(QCIssue("Special Instructions", "INFO", f"[{prefix}{r.scope}] {r.title}"))

        # C. Manifest match
        match = FilenameMatcher.find_best_match(item.filename, item.file_type, item.target_language_code, discovered, True)
        if not match:
            issues.append(QCIssue("Manifest", "FAIL", f"Missing deliverable file: '{item.filename}'."))
            res = QCAssetResult(
                work_order_item=item,
                mtt_entry=mtt,
                applicable_instructions=rules,
                matched_source_id=src_id,
                issues=issues,
                automated_status="Missing",
                base_automated_status="Missing",
                completed_checklist=preserved_checklist or [],
                operator_notes=preserved_notes,
            )
            if existing_id:
                res.id = existing_id
            return res

        if match.revision_tag:
            issues.append(QCIssue("Revision Matched", "INFO", f"Verified revised deliverable '{Path(match.path).name}' ({match.revision_tag})."))
        if match.matched_via_all_ctas_fallback:
            issues.append(QCIssue("ALLCTAS PSD", "INFO", f"Matched via combined ALLCTAS master PSD '{Path(match.path).name}'."))
        if match.has_non_allowed_case_mismatch:
            issues.append(QCIssue("Naming", "WARN", f"Filename case mismatch: expected '{item.filename}', found '{Path(match.path).name}'."))

        # D. Tech specs
        tech = ImageTechInspector.inspect(match.path)
        if tech.file_size_bytes == 0:
            issues.append(QCIssue("File Integrity", "FAIL", "File is 0 bytes."))
        exp_ext = item.file_type.upper()
        act_ext = tech.actual_extension.upper()
        if exp_ext and not (exp_ext == act_ext or {exp_ext, act_ext} <= {"JPG", "JPEG"} or {exp_ext, act_ext} <= {"TIF", "TIFF"}):
            issues.append(QCIssue("File Type", "FAIL", f"Expected {exp_ext}, found .{act_ext}."))

        if item.expected_width and item.expected_height:
            if tech.width and tech.height:
                if tech.width != item.expected_width or tech.height != item.expected_height:
                    issues.append(QCIssue("Dimensions", "FAIL", f"Dimension mismatch: expected {item.expected_width}x{item.expected_height}, actual {tech.width}x{tech.height}."))
            else:
                issues.append(QCIssue("Dimensions", "FAIL", "Could not read pixel dimensions."))

        if tech.color_mode and tech.color_mode.upper() == "CMYK":
            issues.append(QCIssue("Color Mode", "FAIL", "File is CMYK; digital static deliverables require RGB."))

        for r in rules:
            if r.max_file_size_mb and r.max_file_size_mb > 0 and tech.file_size_mb > r.max_file_size_mb:
                issues.append(QCIssue("File Size Limit", r.violation_severity, f"Rule '{r.title}': file is {tech.file_size_mb:.2f} MB (limit {r.max_file_size_mb:.1f} MB)."))

        # D3. Binary PSD / ALLCTAS inspection
        psd_report: Optional[PSDInspectionReport] = None
        if act_ext in ("PSD", "PSB"):
            psd_report = PSDDeepInspector.inspect(match.path, gt_title, rules)
            if psd_report:
                if not psd_report.has_merged_composite:
                    issues.append(QCIssue("PSD Structure", "WARN", "PSD saved without 'Maximize Compatibility' composite preview."))
                if psd_report.live_title_matched is True:
                    issues.append(QCIssue("PSD Live Text", "INFO", f"MTT title verified in editable PSD layer '{psd_report.matched_title_layer_path}'."))
                elif psd_report.live_title_matched is False and psd_report.smart_object_count == 0:
                    issues.append(QCIssue("PSD Live Text", "WARN", "Editable PSD text layers did not match expected MTT title."))
                for mf in psd_report.missing_required_fonts:
                    issues.append(QCIssue("PSD Font Check", "WARN", f"Required font '{mf}' not found in PSD text layers."))
                if psd_report.all_ctas.is_all_ctas:
                    row_phase = item.detected_campaign_phase
                    if psd_report.all_ctas.both_phases_visible:
                        issues.append(QCIssue("ALLCTAS PSD", "FAIL", "Both PRE and POST CTA groups are visible simultaneously — hide one phase."))
                    if row_phase in ("Any Phase", "PRE Only") and not psd_report.all_ctas.has_pre_group:
                        issues.append(QCIssue("ALLCTAS PSD", "WARN", "ALLCTAS PSD is missing a PRE CTA layer group."))
                    if row_phase in ("Any Phase", "POST Only") and not psd_report.all_ctas.has_post_group:
                        issues.append(QCIssue("ALLCTAS PSD", "WARN", "ALLCTAS PSD is missing a POST CTA layer group."))

        # Applicable Copy Column Checks
        is_combined_allctas = bool(psd_report and psd_report.all_ctas.is_all_ctas and item.detected_campaign_phase in ("Any Phase", "FINAL Only"))
        applicable_copy_checks: List[Tuple[CopyColumnCheck, str]] = []
        for chk in copy_checks:
            if not chk.is_enabled:
                continue
            phase_ok = (
                chk.campaign_phase == "Any Phase"
                or item.detected_campaign_phase == chk.campaign_phase
                or (is_combined_allctas and chk.campaign_phase in ("PRE Only", "POST Only"))
            )
            if not phase_ok:
                continue
            exp_txt = chk.expected_text(item, mtt)
            if exp_txt:
                applicable_copy_checks.append((chk, exp_txt))

        # E. Multi-Pass RapidOCR + Visual Similarity
        vision_report: Optional[VisionReport] = None
        all_boxes: List[OCRBox] = []
        if run_ocr and ocr_engine and ocr_engine.is_available:
            vision_report, all_boxes = cls._run_rapid_ocr_pipeline(
                asset_path=match.path,
                item=item,
                expected_title=gt_title,
                expected_branding=gt_brand,
                paired_src=paired_src,
                src_bgr_cache=src_bgr_cache,
                ocr_engine=ocr_engine,
            )
            psd_verified_title = bool(psd_report and psd_report.live_title_matched is True)
            if not psd_verified_title:
                if vision_report.title_check_status == "Not Found":
                    hint = f" Closest OCR: '{vision_report.title_diff_observed}' ({vision_report.title_diff_percent})." if vision_report.title_diff_observed else ""
                    issues.append(QCIssue("RapidOCR Copy", "WARN", f"Expected title '{gt_title.replace(chr(10), ' / ')}' not detected.{hint}"))
                elif vision_report.title_check_status == "Manual Verify":
                    hint = f" Closest OCR: '{vision_report.title_diff_observed}' ({vision_report.title_diff_percent})." if vision_report.title_diff_observed else ""
                    issues.append(QCIssue("RapidOCR Copy", "WARN", f"Partial OCR match on stylized/multiline title.{hint}"))

            if vision_report.branding_check_status == "Not Found":
                b_sev = next((r.violation_severity for r in reversed(rules) if r.branding_override.strip()), "WARN")
                issues.append(QCIssue("RapidOCR Branding", b_sev, f"Expected branding '{gt_brand}' not detected by RapidOCR."))

            if vision_report.source_bleed_matches:
                issues.append(QCIssue("Source Text Bleed", "FAIL", f"Possible untranslated Source copy found: {', '.join(vision_report.source_bleed_matches)}."))

            norm_ocr = normalize_for_static_comparison(" ".join(b.text for b in all_boxes))
            if norm_ocr:
                for r in rules:
                    if r.scope == "AV / Video Scope":
                        continue
                    req_clean = [t.strip() for t in r.required_terms if t.strip()]
                    if req_clean:
                        if r.require_all_terms:
                            for rt in req_clean:
                                nr = normalize_for_static_comparison(rt)
                                if nr and nr not in norm_ocr:
                                    issues.append(QCIssue("Instruction OCR Check", r.violation_severity, f"Rule '{r.title}' expects '{rt}' (not detected)."))
                        else:
                            if not any(normalize_for_static_comparison(rt) in norm_ocr for rt in req_clean):
                                issues.append(QCIssue("Instruction OCR Check", r.violation_severity, f"Rule '{r.title}' expects any of [{ ' | '.join(req_clean) }]."))
                    for ft in r.forbidden_terms:
                        nf = normalize_for_static_comparison(ft)
                        if nf and nf in norm_ocr:
                            issues.append(QCIssue("Instruction OCR Check", r.violation_severity, f"Rule '{r.title}' disallows '{ft}' (detected)."))

            if vision_report.visual_similarity_score is not None and vision_report.visual_similarity_score < 0.35:
                issues.append(QCIssue("Visual Match", "WARN", f"Low visual similarity to paired Source JPEG ({vision_report.visual_similarity_summary})."))

        # E3. Copy Column Checks (PSD live text first, then RapidOCR)
        copy_outcomes: List[CopyCheckOutcome] = []
        for chk, exp_txt in applicable_copy_checks:
            if psd_report:
                psd_ok, psd_path = PSDDeepInspector.match_live_text(exp_txt, psd_report, chk.campaign_phase, chk.split_on_pipe)
                if psd_ok:
                    copy_outcomes.append(
                        CopyCheckOutcome(chk.id, chk.label, chk.column_name, chk.source_tab, chk.role, chk.campaign_phase, exp_txt, "Matched", True, psd_path, note=f"Verified in PSD layer '{psd_path}'.")
                    )
                    issues.append(QCIssue(f"Copy Check ({chk.label})", "INFO", f"Verified '{exp_txt.replace(chr(10), ' / ')}' in PSD layer '{psd_path}'."))
                    continue

            if run_ocr and all_boxes:
                st, diff_res = cls._eval_copy_boxes(exp_txt, all_boxes, chk.split_on_pipe)
                d_html = render_diff_rich_html(diff_res.segments) if diff_res else None
                d_pct = diff_res.percent_formatted if diff_res else None
                copy_outcomes.append(CopyCheckOutcome(chk.id, chk.label, chk.column_name, chk.source_tab, chk.role, chk.campaign_phase, exp_txt, st, False, None, d_html, d_pct))
                if st in ("Not Found", "Manual Verify"):
                    issues.append(QCIssue(f"Copy Check ({chk.label})", chk.violation_severity, f"{st}: expected '{exp_txt.replace(chr(10), ' / ')}' from [{chk.column_name}]."))
            else:
                copy_outcomes.append(CopyCheckOutcome(chk.id, chk.label, chk.column_name, chk.source_tab, chk.role, chk.campaign_phase, exp_txt, "Skipped", False, note="Verify visually."))

        # F. Safe Zone Evaluation
        sz_report = None
        if safe_settings.is_enabled and tech.width and tech.height:
            guide = SafeZoneEvaluator.matching_guide(tech.width, tech.height, Path(match.path).name, item.deliverable, safe_guides)
            if guide:
                sz_report = SafeZoneEvaluator.evaluate(all_boxes, tech.width, tech.height, guide, safe_settings.tolerance_px)
                for v in sz_report.violations:
                    issues.append(QCIssue("Safe Zone", safe_settings.violation_severity, f"Text '{v.text}' breaches {guide.name} — {', '.join(v.breached_edges)}."))

        # G. CTA Lockup Horizontal Centering (Non-16:9)
        ctr_report = None
        if centering_settings.is_enabled and tech.width and tech.height:
            ctr_report = LockupCenteringEvaluator.evaluate(
                match.path, tech.width, tech.height, item, psd_report, all_boxes, paired_src, centering_settings
            )
            if ctr_report and not ctr_report.is_skipped:
                for pr in ctr_report.phase_results:
                    if pr.needs_manual_verify:
                        issues.append(QCIssue("CTA Lockup Centering", "INFO", f"{pr.phase_label}: {pr.note}"))
                    elif not pr.passed:
                        issues.append(QCIssue("CTA Lockup Centering", centering_settings.violation_severity, f"{pr.phase_label} off-center by {pr.direction_description}."))

        status = "Fail" if any(i.severity == "FAIL" for i in issues) else ("Needs Review" if any(i.severity == "WARN" for i in issues) else "Pass")

        res = QCAssetResult(
            work_order_item=item,
            mtt_entry=mtt,
            applicable_instructions=rules,
            matched_file_path=match.path,
            matched_revision_tag=match.revision_tag,
            matched_via_all_ctas_fallback=match.matched_via_all_ctas_fallback,
            matched_source_id=src_id,
            tech_metadata=tech,
            vision_report=vision_report,
            safe_zone_report=sz_report,
            lockup_centering_report=ctr_report,
            psd_report=psd_report,
            copy_check_outcomes=copy_outcomes,
            issues=issues,
            automated_status=status,
            base_automated_status=status,
            completed_checklist=preserved_checklist or [],
            operator_notes=preserved_notes,
        )
        if existing_id:
            res.id = existing_id
        return res

    @classmethod
    def _run_rapid_ocr_pipeline(
        cls,
        asset_path: str,
        item: WorkOrderItem,
        expected_title: str,
        expected_branding: str,
        paired_src: Optional[SourceReference],
        src_bgr_cache: Dict[str, object],
        ocr_engine: RapidOCREngine,
    ) -> Tuple[VisionReport, List[OCRBox]]:
        bgr = ImageTechInspector.load_bgr(asset_path, max_pixel_size=2600)
        if bgr is None:
            return VisionReport("Skipped", "Skipped", notes=["Preview unavailable (PSD without Maximize Compatibility)."]), []

        all_boxes: List[OCRBox] = []
        passes: List[str] = []
        rois = paired_src.roi_regions if paired_src else []

        # 1. ROI Passes
        for roi in rois:
            r_tuple = (roi.rect.x, roi.rect.y, roi.rect.width, roi.rect.height)
            passes.append(f"ROI:{roi.label} (Raw)")
            r_boxes = ocr_engine.recognize_bgr(bgr, pass_label=f"ROI:{roi.label}", roi_top_left=r_tuple)
            if not r_boxes:
                hc = ocr_engine.make_high_contrast_luma(bgr)
                passes.append(f"ROI:{roi.label} (Hi-Contrast)")
                r_boxes = ocr_engine.recognize_bgr(hc, pass_label=f"ROI:{roi.label}-HC", roi_top_left=r_tuple)
            all_boxes = cls._merge_boxes(all_boxes, r_boxes)

        # 2. Full-Frame Pass 1 (Raw)
        passes.append("Full (Raw)")
        raw_boxes = ocr_engine.recognize_bgr(bgr, pass_label="Full (Raw)")
        all_boxes = cls._merge_boxes(all_boxes, raw_boxes)

        t_stat = cls._eval_title(expected_title, all_boxes)
        b_stat = cls._eval_branding(expected_branding, all_boxes)

        # 3. Full-Frame Pass 2 (Hi-Contrast) if needed
        if t_stat in ("Not Found", "Manual Verify") or b_stat in ("Not Found", "Manual Verify"):
            hc_full = ocr_engine.make_high_contrast_luma(bgr)
            passes.append("Full (Hi-Contrast)")
            all_boxes = cls._merge_boxes(all_boxes, ocr_engine.recognize_bgr(hc_full, pass_label="Full (Hi-Contrast)"))
            t_stat = cls._eval_title(expected_title, all_boxes)
            b_stat = cls._eval_branding(expected_branding, all_boxes)

        # 4. Full-Frame Pass 3 (Inverted Polarity) if still needed
        if t_stat in ("Not Found", "Manual Verify") or b_stat in ("Not Found", "Manual Verify"):
            inv_full = ocr_engine.make_inverted_contrast_luma(bgr)
            passes.append("Full (Invert)")
            all_boxes = cls._merge_boxes(all_boxes, ocr_engine.recognize_bgr(inv_full, pass_label="Full (Invert)"))
            t_stat = cls._eval_title(expected_title, all_boxes)
            b_stat = cls._eval_branding(expected_branding, all_boxes)

        # Diff
        diff_res = compute_best_static_diff(expected_title, [b.text for b in all_boxes]) if expected_title.strip() else None

        # Source Bleed check
        bleed: List[str] = []
        norm_full = normalize_for_static_comparison(" ".join(b.text for b in all_boxes))
        if paired_src and paired_src.extracted_tokens:
            norm_exp_t = normalize_for_static_comparison(expected_title)
            norm_exp_b = normalize_for_static_comparison(expected_branding)
            for tok in paired_src.extracted_tokens:
                nt = normalize_for_static_comparison(tok)
                if len(nt) < 4 or "prime" in nt or "original" in nt:
                    continue
                if norm_exp_t and (nt in norm_exp_t or norm_exp_t in nt):
                    continue
                if norm_exp_b and nt in norm_exp_b:
                    continue
                if nt in norm_full:
                    bleed.append(tok)

        # Visual similarity vs paired source
        sim_score = None
        if paired_src and paired_src.id in src_bgr_cache:
            sim_score = ImageTechInspector.compute_visual_similarity(src_bgr_cache[paired_src.id], bgr)

        box_dicts = [
            {"text": b.text, "x": b.x, "y": b.y, "width": b.width, "height": b.height, "confidence": b.confidence, "source_pass": b.source_pass}
            for b in all_boxes
        ]
        rep = VisionReport(
            title_check_status=t_stat,
            branding_check_status=b_stat,
            boxes=box_dicts,
            full_recognized_text="\n".join(b.text for b in all_boxes),
            source_bleed_matches=bleed,
            visual_similarity_score=sim_score,
            title_diff_expected=diff_res.expected if diff_res else "",
            title_diff_observed=diff_res.observed if diff_res else "",
            title_diff_percent=diff_res.percent_formatted if diff_res else "",
            title_diff_html=render_diff_rich_html(diff_res.segments) if diff_res else "",
            passes_executed=passes,
            used_rois=bool(rois),
        )
        return rep, all_boxes

    @staticmethod
    def _merge_boxes(existing: List[OCRBox], incoming: List[OCRBox]) -> List[OCRBox]:
        merged = list(existing)
        for inc in incoming:
            ni = normalize_for_static_comparison(inc.text)
            if not ni:
                continue
            dup = any(
                normalize_for_static_comparison(ex.text) == ni and abs(ex.x - inc.x) < 0.06 and abs(ex.y - inc.y) < 0.06
                for ex in merged
            )
            if not dup:
                merged.append(inc)
        return merged

    @staticmethod
    def _eval_title(expected_title: str, boxes: List[OCRBox]) -> str:
        lines = [l.strip() for l in expected_title.splitlines() if l.strip()]
        if not lines:
            return "Skipped"
        combined = normalize_for_static_comparison(" ".join(b.text for b in boxes))
        words = combined.split()

        def line_ok(line: str) -> bool:
            nl = normalize_for_static_comparison(line)
            if not nl:
                return True
            if nl in combined:
                return True
            if len(nl) >= 4:
                max_d = 2 if len(nl) >= 8 else 1
                if any(abs(len(w) - len(nl)) <= max_d and levenshtein(w, nl) <= max_d for w in words):
                    return True
            return False

        if all(line_ok(l) for l in lines):
            return "Matched"
        if any(line_ok(l) for l in lines):
            return "Manual Verify"
        return "Not Found"

    @staticmethod
    def _eval_branding(expected_branding: str, boxes: List[OCRBox]) -> str:
        up = expected_branding.strip().upper()
        if not up:
            return "Skipped"
        combined = normalize_for_static_comparison(" ".join(b.text for b in boxes))
        if "PRIME ORIGINAL" in up:
            hp, ho = "prime" in combined, "original" in combined
            return "Matched" if (hp and ho) else ("Manual Verify" if (hp or ho) else "Not Found")
        if "PRIME VIDEO" in up:
            return "Matched" if "prime video" in combined else ("Manual Verify" if "prime" in combined else "Not Found")
        if "AMAZON PRIME" in up or up == "APV":
            return "Matched" if ("amazon" in combined and "prime" in combined) else ("Manual Verify" if "prime" in combined else "Not Found")
        if up in ("PV", "PV/APV", "APV/PV") or "PRIME" in up:
            return "Matched" if "prime" in combined else "Not Found"
        ne = normalize_for_static_comparison(expected_branding)
        return "Matched" if (ne and ne in combined) else "Manual Verify"

    @staticmethod
    def _eval_copy_boxes(expected: str, boxes: List[OCRBox], split_on_pipe: bool):
        splitter = r"[\r\n|]+" if split_on_pipe else r"[\r\n]+"
        segs = [s.strip() for s in re.split(splitter, expected) if s.strip()]
        if not segs:
            return "Skipped", None
        combined = normalize_for_static_comparison(" ".join(b.text for b in boxes))
        words = combined.split()

        def seg_ok(seg: str) -> bool:
            ns = normalize_for_static_comparison(seg)
            if not ns:
                return True
            if ns in combined:
                return True
            seg_words = ns.split()
            if len(seg_words) > 1:
                return all(
                    w in combined or (len(w) >= 4 and any(abs(len(cw) - len(w)) <= 1 and levenshtein(cw, w) <= 1 for cw in words))
                    for w in seg_words
                )
            return len(ns) >= 4 and any(abs(len(cw) - len(ns)) <= 1 and levenshtein(cw, ns) <= 1 for cw in words)

        disp = re.sub(r"\s+", " ", expected.replace("|", " ")) if split_on_pipe else expected
        diff_res = compute_best_static_diff(disp, [b.text for b in boxes])
        if all(seg_ok(s) for s in segs):
            return "Matched", diff_res
        if any(seg_ok(s) for s in segs):
            return "Manual Verify", diff_res
        return "Not Found", diff_res

    @staticmethod
    def _compute_extras(discovered: List[str], used: Set[str], results: List[QCAssetResult], folder: str) -> List[ExtraFolderFile]:
        missing_names = [r.filename for r in results if r.automated_status == "Missing"]
        extras: List[ExtraFolderFile] = []
        root_p = Path(folder)
        for path_str in discovered:
            if path_str in used:
                continue
            p = Path(path_str)
            try:
                rel = str(p.relative_to(root_p))
            except Exception:
                rel = p.name
            best_sug = None
            best_dist = None
            for mn in missing_names:
                d = levenshtein(p.name.lower(), mn.lower())
                if d <= 12 and (best_dist is None or d < best_dist):
                    best_dist = d
                    best_sug = mn
            extras.append(ExtraFolderFile(path_str, p.name, rel, best_sug, best_dist))
        return extras

    # MARK: - Exports (CSV, Interactive HTML, Vendor Kickback ZIP)

    @staticmethod
    def generate_csv_bytes(results: List[QCAssetResult], extras: List[ExtraFolderFile]) -> bytes:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "Row", "Work Order Filename", "Verified Actual Filename", "Revision",
            "Deliverable", "Locale", "Language", "File Type",
            "Expected Dimension", "Actual Dimension", "Color Mode", "Bit Depth", "File Size",
            "Expected MTT Title", "Expected Branding",
            "Final Status", "Base Automated Status", "Operator Sign-Off", "Visual Audit Checklist",
            "OCR Title Check", "OCR Branding Check", "Copy Column Checks", "Safe Zone Check",
            "CTA Lockup Centering", "PSD Live Text / ALLCTAS", "PSD Fonts", "Visual Similarity",
            "Source Bleed Flags", "Applicable Special Instructions", "All Issues", "Operator Notes",
        ])
        for r in results:
            wo = r.work_order_item
            title = (r.mtt_entry.main_title_translation if r.mtt_entry else wo.localized_main_title).replace("\n", " / ")
            issues_txt = " | ".join(f"[{i.severity}] {i.category}: {i.message}" for i in r.issues)
            rules_txt = " | ".join(rl.title for rl in r.applicable_instructions)
            copy_txt = " | ".join(f"{c.label}: {c.status_display_label} [{c.expected_text.replace(chr(10), ' / ')}]" for c in r.copy_check_outcomes)
            psd_txt = ""
            if r.psd_report:
                t_lbl = "Live Title OK" if r.psd_report.live_title_matched is True else ("Title Mismatch" if r.psd_report.live_title_matched is False else "No Live Title")
                psd_txt = f"{t_lbl} • ALLCTAS: {r.psd_report.all_ctas.summary_line}" if r.psd_report.all_ctas.is_all_ctas else f"{t_lbl} • {r.psd_report.text_layer_count} text layer(s)"
            writer.writerow([
                wo.row_number,
                wo.filename,
                Path(r.matched_file_path).name if r.matched_file_path else "MISSING",
                r.matched_revision_tag or "",
                wo.deliverable,
                wo.target_language_code,
                wo.target_language,
                wo.file_type,
                wo.dimension_string,
                r.tech_metadata.dimension_string if r.tech_metadata else "MISSING",
                r.tech_metadata.color_mode if r.tech_metadata else "",
                r.tech_metadata.bit_depth if (r.tech_metadata and r.tech_metadata.bit_depth) else "",
                r.tech_metadata.formatted_file_size if r.tech_metadata else "",
                title,
                r.effective_expected_branding,
                r.automated_status,
                r.base_automated_status,
                r.sign_off,
                r.audit_progress_label,
                r.vision_report.title_check_status if r.vision_report else "",
                r.vision_report.branding_check_status if r.vision_report else "",
                copy_txt,
                r.safe_zone_report.summary_text if r.safe_zone_report else "",
                r.lockup_centering_report.summary_text if r.lockup_centering_report else "",
                psd_txt,
                "; ".join(r.psd_report.all_fonts) if r.psd_report else "",
                r.vision_report.visual_similarity_summary if r.vision_report else "",
                "; ".join(r.vision_report.source_bleed_matches) if r.vision_report else "",
                rules_txt,
                issues_txt,
                r.operator_notes,
            ])
        if extras:
            writer.writerow([])
            writer.writerow(["UNEXPECTED / EXTRA FILES IN FINAL FOLDER"])
            writer.writerow(["Filename", "Relative Path", "Suggested Work Order Match", "Edit Distance"])
            for ex in extras:
                writer.writerow([ex.filename, ex.relative_path, ex.suggested_work_order_filename or "", ex.edit_distance or ""])
        return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")

    @staticmethod
    def generate_html_bytes(
        workbook: Optional[ParsedWorkbook],
        results: List[QCAssetResult],
        extras: List[ExtraFolderFile],
        sources: List[SourceReference],
        deliv_src_map: Dict[str, str],
    ) -> bytes:
        def esc(s: str) -> str:
            return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

        wb_name = Path(workbook.file_path).name if workbook else "Project Cortado - QC Suite"
        ts = datetime.now().strftime("%b %d, %Y %I:%M %p")
        pass_c = sum(1 for r in results if r.automated_status == "Pass")
        fail_c = sum(1 for r in results if r.automated_status == "Fail")
        miss_c = sum(1 for r in results if r.automated_status == "Missing")
        rev_c = sum(1 for r in results if r.automated_status == "Needs Review")

        src_uris: Dict[str, str] = {}
        src_names: Dict[str, str] = {}
        for s in sources:
            src_names[s.id] = s.filename
            uri = ImageTechInspector.make_jpeg_data_uri(s.path, max_pixel_size=720, quality=76)
            if uri:
                src_uris[s.id] = uri

        cards: List[str] = []
        for r in results:
            slug = {"Pass": "pass", "Needs Review": "warning", "Fail": "fail", "Missing": "missing"}.get(r.automated_status, "pending")
            sid = deliv_src_map.get(r.deliverable) or r.matched_source_id or ""
            s_uri = src_uris.get(sid)
            f_uri = ImageTechInspector.make_jpeg_data_uri(r.matched_file_path, max_pixel_size=720, quality=75) if r.matched_file_path else None
            s_img = f'<img class="shot" src="{s_uri}" onclick="openLB(this)">' if s_uri else '<div class="ph">No Source Paired</div>'
            f_img = f'<img class="shot" src="{f_uri}" onclick="openLB(this)">' if f_uri else '<div class="ph">Missing / No Preview</div>'
            notes_html = f'<div class="notes"><strong>QC Notes:</strong> {esc(r.operator_notes)}</div>' if r.operator_notes.strip() else ""
            iss_html = "".join(f'<li><span class="sev sev-{i.severity.lower()}">{esc(i.severity)}</span> <strong>{esc(i.category)}:</strong> {esc(i.message)}</li>' for i in r.issues) or '<li style="color:#4ade80;">No issues flagged.</li>'
            diff_html = f'<div class="diff"><div>OCR Diff ({esc(r.vision_report.title_diff_percent)}):</div><div>{r.vision_report.title_diff_html}</div></div>' if (r.vision_report and r.vision_report.title_diff_html and r.vision_report.title_check_status != "Matched") else ""
            cards.append(f"""
            <article class="card b-{slug}" data-st="{slug}" data-q="{esc((r.filename + ' ' + r.locale_code + ' ' + r.operator_notes).lower())}">
              <div class="ch"><div><div class="fn">{esc(r.filename)}</div><div class="meta">{esc(r.deliverable)} • {esc(r.locale_code)} • {esc(r.file_type)}</div></div><span class="badge bg-{slug}">{esc(r.automated_status)}</span></div>
              {notes_html}
              <div class="shots"><div class="sc"><div class="cap">Source ({esc(src_names.get(sid, 'None'))})</div>{s_img}</div><div class="sc"><div class="cap">Final ({esc(r.tech_metadata.dimension_string if r.tech_metadata else 'Missing')})</div>{f_img}</div></div>
              {diff_html}
              <ul class="iss">{iss_html}</ul>
            </article>""")

        default_f = "fail" if fail_c > 0 else ("action" if miss_c > 0 else "all")
        html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Project Cortado - QC Suite (Static) — {esc(wb_name)}</title>
        <style>
        body{{margin:0;background:#0f1117;color:#eceff4;font-family:"Segoe UI",sans-serif}}
        header{{background:#181b24;padding:18px 26px;border-bottom:1px solid #2e3446}}
        h1{{margin:0;font-size:20px}} .sub{{color:#9aa4b8;font-size:12.5px;margin-top:3px}}
        .kpis{{display:flex;gap:10px;margin-top:12px}} .kpi{{background:#222634;padding:8px 14px;border-radius:8px;cursor:pointer;border:1px solid #2e3446}}
        .bar{{position:sticky;top:0;background:#181b24;padding:10px 26px;border-bottom:1px solid #2e3446;display:flex;gap:8px;align-items:center}}
        .btn{{background:#222634;color:#eceff4;border:1px solid #2e3446;border-radius:999px;padding:5px 12px;cursor:pointer;font-weight:600}}
        .btn.act{{background:#2D7FF9;border-color:#2D7FF9;color:#fff}}
        input{{margin-left:auto;background:#222634;color:#fff;border:1px solid #2e3446;border-radius:6px;padding:5px 10px;width:230px}}
        main{{max-width:1360px;margin:0 auto;padding:18px 26px}}
        .card{{background:#181b24;border:1px solid #2e3446;border-left-width:4px;border-radius:10px;padding:14px 16px;margin-bottom:14px}}
        .b-fail{{border-left-color:#ef4444}} .b-warning{{border-left-color:#f59e0b}} .b-pass{{border-left-color:#22c55e}} .b-missing{{border-left-color:#a855f7}}
        .ch{{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px}} .fn{{font-weight:700;font-size:14.5px}} .meta{{color:#9aa4b8;font-size:12px}}
        .badge{{padding:3px 10px;border-radius:999px;font-size:11px;font-weight:700;text-transform:uppercase}}
        .bg-pass{{background:rgba(34,197,94,.2);color:#4ade80}} .bg-fail{{background:rgba(239,68,68,.2);color:#f87171}} .bg-warning{{background:rgba(245,158,11,.2);color:#fbbf24}} .bg-missing{{background:rgba(168,85,247,.2);color:#c084fc}}
        .notes{{background:rgba(239,68,68,.14);border:1px solid rgba(239,68,68,.4);padding:8px 12px;border-radius:7px;margin-bottom:10px;font-size:13px}}
        .shots{{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:10px}}
        .sc{{background:#07080b;border:1px solid #2e3446;border-radius:8px;padding:6px;text-align:center}} .cap{{font-size:11px;color:#9aa4b8;margin-bottom:4px;text-align:left}}
        .shot{{max-width:100%;max-height:270px;object-fit:contain;cursor:zoom-in}} .ph{{height:160px;display:flex;align-items:center;justify-content:center;color:#70798B;font-size:12px}}
        .diff{{background:#222634;padding:8px 10px;border-radius:7px;margin-bottom:8px;font-family:Consolas,monospace;font-size:13px}}
        .iss{{margin:0;padding-left:18px;font-size:12.5px}} .sev{{font-size:10px;font-weight:700;padding:1px 5px;border-radius:4px}}
        .sev-fail{{background:rgba(239,68,68,.24);color:#f87171}} .sev-warn{{background:rgba(245,158,11,.22);color:#fbbf24}} .sev-info{{background:rgba(59,130,246,.22);color:#93c5fd}}
        #lb{{display:none;position:fixed;inset:0;background:rgba(0,0,0,.92);align-items:center;justify-content:center;z-index:99}} #lb.open{{display:flex}} #lb img{{max-width:94vw;max-height:90vh}}
        </style></head><body>
        <header><h1>Project Cortado - QC Suite — Static Asset QC</h1><div class="sub">{esc(wb_name)} • Generated {esc(ts)}</div>
        <div class="kpis">
          <div class="kpi" onclick="setF('all')">Total: <strong>{len(results)}</strong></div>
          <div class="kpi" onclick="setF('fail')">Failed: <strong style="color:#f87171">{fail_c}</strong></div>
          <div class="kpi" onclick="setF('missing')">Missing: <strong style="color:#c084fc">{miss_c}</strong></div>
          <div class="kpi" onclick="setF('warning')">Review: <strong style="color:#fbbf24">{rev_c}</strong></div>
          <div class="kpi" onclick="setF('pass')">Passed: <strong style="color:#4ade80">{pass_c}</strong></div>
        </div></header>
        <div class="bar">
          <button class="btn" data-f="fail" onclick="setF('fail')">Failed ({fail_c})</button>
          <button class="btn" data-f="action" onclick="setF('action')">Failed &amp; Missing ({fail_c + miss_c})</button>
          <button class="btn" data-f="warning" onclick="setF('warning')">Needs Review ({rev_c})</button>
          <button class="btn" data-f="pass" onclick="setF('pass')">Passed ({pass_c})</button>
          <button class="btn" data-f="all" onclick="setF('all')">All ({len(results)})</button>
          <input type="search" id="q" placeholder="Filter filename, locale, notes…" oninput="apply()">
        </div>
        <main>{''.join(cards)}</main>
        <div id="lb" onclick="this.classList.remove('open')"><img id="lbi"></div>
        <script>
        let cur='{default_f}';
        function setF(f){{cur=f;document.querySelectorAll('.btn').forEach(b=>b.classList.toggle('act',b.dataset.f===f));apply();}}
        function apply(){{const q=(document.getElementById('q').value||'').toLowerCase();document.querySelectorAll('.card').forEach(c=>{{const s=c.dataset.st;let ok=cur==='all'||(cur==='action'?(s==='fail'||s==='missing'):s===cur);if(ok&&q&&!c.dataset.q.includes(q))ok=false;c.style.display=ok?'':'none';}});}}
        function openLB(img){{document.getElementById('lbi').src=img.src;document.getElementById('lb').classList.add('open');}}
        setF(cur);
        </script></body></html>"""
        return html.encode("utf-8")

    @classmethod
    def export_kickback_zip(
        cls,
        dest_zip_path: str,
        workbook: Optional[ParsedWorkbook],
        results: List[QCAssetResult],
        sources: List[SourceReference],
        deliv_src_map: Dict[str, str],
        include_missing: bool = True,
        include_rasters: bool = True,
        include_psds: bool = False,
    ) -> int:
        targets = [
            r for r in results
            if r.automated_status == "Fail" or r.sign_off == "Kickback" or (include_missing and r.automated_status == "Missing")
        ]
        if not targets:
            raise ValueError("No Failed, Kickback, or Missing assets to package.")

        staging = Path(tempfile.mkdtemp(prefix="Cortado_Kickback_"))
        try:
            base = Path(dest_zip_path).stem
            pkg = staging / base
            pkg.mkdir(parents=True, exist_ok=True)

            (pkg / "Kickback_QC_Report.html").write_bytes(
                cls.generate_html_bytes(workbook, targets, [], sources, deliv_src_map)
            )
            (pkg / "Kickback_Manifest.csv").write_bytes(cls.generate_csv_bytes(targets, []))

            lines = [
                "PROJECT CORTADO - QC SUITE — VENDOR KICKBACK SUMMARY",
                f"Work Order: {Path(workbook.file_path).name if workbook else 'Static QC'}",
                f"Total Kickback / Failed / Missing Assets: {len(targets)}",
                "=" * 60,
                "",
            ]
            for r in targets:
                lines.append(f"• [{r.locale_code}] {r.filename} [{r.automated_status}]")
                if r.operator_notes.strip():
                    lines.append(f"    QC Note: {r.operator_notes.strip()}")
                for iss in r.issues[:4]:
                    lines.append(f"    - [{iss.severity}] {iss.category}: {iss.message}")
            (pkg / "Kickback_Email_Summary.txt").write_text("\n".join(lines), encoding="utf-8")

            if include_rasters or include_psds:
                assets_dir = pkg / "Failed_Assets"
                copied = set()
                for r in targets:
                    if not r.matched_file_path or r.matched_file_path in copied:
                        continue
                    ext = Path(r.matched_file_path).suffix.lstrip(".").lower()
                    is_psd = ext in ("psd", "psb")
                    if (is_psd and not include_psds) or (not is_psd and not include_rasters):
                        continue
                    assets_dir.mkdir(exist_ok=True)
                    shutil.copy2(r.matched_file_path, assets_dir / Path(r.matched_file_path).name)
                    copied.add(r.matched_file_path)

            with zipfile.ZipFile(dest_zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for p in sorted(pkg.rglob("*")):
                    if p.is_file():
                        zf.write(p, arcname=str(p.relative_to(staging)))
            return len(targets)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
