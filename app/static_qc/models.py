from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Set
import uuid


def _new_id() -> str:
    return str(uuid.uuid4())


@dataclass
class NormRect:
    """Top-left normalized bounding rect (0..1)."""
    x: float
    y: float
    width: float
    height: float


@dataclass
class SourceROIRegion:
    role: str  # "Main Title", "Branding", "CTA / Copy", "Custom"
    label: str
    rect: NormRect
    id: str = field(default_factory=_new_id)


@dataclass
class SourceReference:
    path: str
    filename: str
    width: int
    height: int
    aspect_ratio: float
    id: str = field(default_factory=_new_id)
    extracted_tokens: List[str] = field(default_factory=list)
    roi_regions: List[SourceROIRegion] = field(default_factory=list)

    @property
    def dimension_label(self) -> str:
        return f"{self.width}x{self.height}"


@dataclass
class WorkOrderItem:
    row_number: int
    filename: str
    deliverable: str
    target_language: str
    target_language_code: str
    localized_main_title: str
    branding: str
    dimension_string: str
    expected_width: Optional[int]
    expected_height: Optional[int]
    file_type: str
    cta_type: str = ""
    marketing_asset_type: str = ""
    creative_look: str = ""
    vendor_job_type: str = ""
    extra_columns: Dict[str, str] = field(default_factory=dict)
    id: str = field(default_factory=_new_id)

    @property
    def normalized_locale_code(self) -> str:
        return self.target_language_code.strip().lower()

    @property
    def expected_aspect_ratio(self) -> Optional[float]:
        if self.expected_width and self.expected_height and self.expected_height > 0:
            return self.expected_width / float(self.expected_height)
        return None

    @property
    def combined_rule_search_text(self) -> str:
        return " ".join([
            self.marketing_asset_type,
            self.creative_look,
            self.deliverable,
            self.cta_type,
            self.vendor_job_type,
            self.filename,
        ]).lower()

    @property
    def detected_campaign_phase(self) -> str:
        import re
        cta_low = self.cta_type.strip().lower()
        if cta_low == "pre" or "pre" in re.split(r"[^a-z0-9]+", cta_low):
            return "PRE Only"
        if cta_low == "post" or "post" in re.split(r"[^a-z0-9]+", cta_low):
            return "POST Only"
        tokens = set(re.split(r"[^a-z0-9]+", f"{self.filename} {self.deliverable} {self.creative_look}".lower()))
        if "pre" in tokens:
            return "PRE Only"
        if "post" in tokens:
            return "POST Only"
        if "final" in tokens:
            return "FINAL Only"
        return "Any Phase"


@dataclass
class MTTEntry:
    target_language_name: str
    target_language_code: str
    branding: str
    main_title_translation: str
    tagline: str = ""
    pedigree: str = ""
    cta: str = ""
    extra_fields: Dict[str, str] = field(default_factory=dict)
    id: str = field(default_factory=_new_id)

    @property
    def normalized_locale_code(self) -> str:
        return self.target_language_code.strip().lower()


@dataclass
class SpecialInstructionRule:
    title: str
    body_lines: List[str] = field(default_factory=list)
    target_locale_codes: List[str] = field(default_factory=list)
    excluded_locale_codes: List[str] = field(default_factory=list)
    campaign_phase: str = "Any Phase"
    include_asset_keywords: List[str] = field(default_factory=list)
    exclude_asset_keywords: List[str] = field(default_factory=list)
    file_type_filter: str = "Any File Type"
    filename_pattern: str = ""
    scope: str = "Static / General"
    violation_severity: str = "WARN"  # "FAIL", "WARN", "INFO"
    require_manual_review: bool = True
    required_terms: List[str] = field(default_factory=list)
    require_all_terms: bool = True
    forbidden_terms: List[str] = field(default_factory=list)
    branding_override: str = ""
    max_file_size_mb: Optional[float] = None
    is_enabled: bool = True
    is_custom: bool = False
    id: str = field(default_factory=_new_id)

    @property
    def full_text(self) -> str:
        return "\n".join([self.title] + self.body_lines)

    @property
    def has_automated_checks(self) -> bool:
        return bool(
            self.required_terms
            or self.forbidden_terms
            or self.branding_override.strip()
            or (self.max_file_size_mb and self.max_file_size_mb > 0)
        )

    def applies(self, item: WorkOrderItem, ignore_enabled: bool = False) -> bool:
        import re
        if not ignore_enabled and not self.is_enabled:
            return False
        code = item.normalized_locale_code
        if self.target_locale_codes:
            if not any(code == t.lower() or code.startswith(t.lower() + "-") for t in self.target_locale_codes):
                return False
        if self.excluded_locale_codes:
            if any(code == e.lower() or code.startswith(e.lower() + "-") for e in self.excluded_locale_codes):
                return False
        if self.campaign_phase != "Any Phase" and item.detected_campaign_phase != self.campaign_phase:
            return False

        ft = (item.file_type or "").upper()
        if self.file_type_filter == "JPG / JPEG Only" and ft not in ("JPG", "JPEG"):
            return False
        if self.file_type_filter == "PNG Only" and ft != "PNG":
            return False
        if self.file_type_filter == "PSD / PSB Only" and ft not in ("PSD", "PSB"):
            return False
        if self.file_type_filter == "Raster (JPG/PNG/TIF)" and ft not in ("JPG", "JPEG", "PNG", "TIF", "TIFF", "WEBP"):
            return False

        haystack = item.combined_rule_search_text
        if self.include_asset_keywords:
            if not any(kw.strip().lower() in haystack for kw in self.include_asset_keywords if kw.strip()):
                return False
        if self.exclude_asset_keywords:
            if any(kw.strip().lower() in haystack for kw in self.exclude_asset_keywords if kw.strip()):
                return False

        pat = self.filename_pattern.strip()
        if pat:
            try:
                if not re.search(pat, item.filename, flags=re.IGNORECASE):
                    return False
            except re.error:
                if pat.lower() not in item.filename.lower():
                    return False
        return True

    @property
    def logic_summary(self) -> str:
        tags: List[str] = []
        tags.append(f"Locales: {', '.join(self.target_locale_codes)}" if self.target_locale_codes else "Locales: All")
        if self.excluded_locale_codes:
            tags.append(f"Except: {', '.join(self.excluded_locale_codes)}")
        if self.campaign_phase != "Any Phase":
            tags.append(self.campaign_phase)
        if self.file_type_filter != "Any File Type":
            tags.append(self.file_type_filter)
        if self.include_asset_keywords:
            tags.append(f"Assets: {' / '.join(self.include_asset_keywords)}")
        if self.max_file_size_mb:
            tags.append(f"Max {self.max_file_size_mb:.1f} MB")
        if self.branding_override.strip():
            tags.append(f"Branding -> {self.branding_override}")
        return "  •  ".join(tags)


@dataclass
class CopyColumnCheck:
    label: str
    source_tab: str  # "Work Order Tab" or "MTT - CTA Tab"
    column_name: str
    role: str = "Tagline"  # "Tagline", "CTA", "Main Title", "Pedigree / Talent", "Custom Copy"
    campaign_phase: str = "Any Phase"
    violation_severity: str = "WARN"
    split_on_pipe: bool = True
    is_enabled: bool = True
    id: str = field(default_factory=_new_id)

    def applies(self, item: WorkOrderItem, ignore_enabled: bool = False) -> bool:
        if not ignore_enabled and not self.is_enabled:
            return False
        if self.campaign_phase == "Any Phase":
            return True
        return item.detected_campaign_phase == self.campaign_phase

    def expected_text(self, item: WorkOrderItem, mtt: Optional[MTTEntry]) -> Optional[str]:
        raw = item.extra_columns.get(self.column_name) if self.source_tab == "Work Order Tab" else (
            mtt.extra_fields.get(self.column_name) if mtt else None
        )
        if raw and raw.strip():
            return raw.strip()
        return None


@dataclass
class CopyCheckOutcome:
    check_id: str
    label: str
    column_name: str
    source_tab: str
    role: str
    campaign_phase: str
    expected_text: str
    status: str  # "Matched", "Manual Verify", "Not Found", "Skipped"
    verified_via_psd: bool = False
    psd_layer_path: Optional[str] = None
    diff_html: Optional[str] = None
    diff_percent: Optional[str] = None
    note: Optional[str] = None

    @property
    def is_passed(self) -> bool:
        return self.status == "Matched" or self.verified_via_psd

    @property
    def status_display_label(self) -> str:
        return "PSD Live Text" if self.verified_via_psd else self.status


@dataclass
class ParsedWorkbook:
    file_path: str
    sheet_names: List[str]
    work_order_sheet_name: str
    special_instructions_sheet_name: Optional[str]
    mtt_sheet_name: Optional[str]
    work_order_column_headers: List[str]
    mtt_column_headers: List[str]
    work_order_items: List[WorkOrderItem]
    special_instructions: List[SpecialInstructionRule]
    mtt_entries: Dict[str, MTTEntry]
    mtt_list: List[MTTEntry]


@dataclass
class SafeZoneGuide:
    name: str
    width: int
    height: int
    left_px: int
    right_px: int
    top_px: int
    bottom_px: int
    filename_keyword: str = ""
    mask_style: str = "Rectangular Margins"  # or "Black-Interior Image", "Transparent PNG Overlay"
    custom_image_path: Optional[str] = None
    is_enabled: bool = True
    is_built_in: bool = False
    id: str = field(default_factory=_new_id)

    @property
    def resolution_key(self) -> str:
        return f"{self.width}x{self.height}"

    @property
    def margin_summary(self) -> str:
        if self.left_px == self.right_px == self.top_px == self.bottom_px:
            return f"{self.left_px} px all sides"
        if self.left_px == self.right_px and self.top_px == self.bottom_px:
            return f"L/R {self.left_px} px • T/B {self.top_px} px"
        return f"L:{self.left_px} R:{self.right_px} T:{self.top_px} B:{self.bottom_px} px"


@dataclass
class SafeZoneSettings:
    is_enabled: bool = True
    violation_severity: str = "FAIL"
    tolerance_px: int = 2


@dataclass
class SafeZoneViolation:
    text: str
    rect: NormRect  # top-left normalized
    breached_edges: List[str]
    max_intrusion_px: int


@dataclass
class SafeZoneReport:
    guide_id: str
    guide_name: str
    guide_resolution: str
    left_px: int
    right_px: int
    top_px: int
    bottom_px: int
    mask_style: str
    custom_image_path: Optional[str]
    checked_box_count: int
    violations: List[SafeZoneViolation] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return len(self.violations) == 0

    @property
    def summary_text(self) -> str:
        if not self.violations:
            return f"Pass ({self.guide_name} • {self.checked_box_count} text boxes checked)"
        mx = max(v.max_intrusion_px for v in self.violations)
        return f"{len(self.violations)} Breach(es) — max {mx} px into {self.guide_name}"


@dataclass
class LockupCenteringSettings:
    is_enabled: bool = True
    skip_sixteen_by_nine: bool = True
    violation_severity: str = "WARN"
    tolerance_px: int = 10
    bottom_band_fraction: float = 0.22
    expand_with_pixel_ink: bool = True


@dataclass
class LockupPhaseCenteringResult:
    phase_label: str
    method: str
    bounds: NormRect  # top-left normalized
    asset_width: int
    asset_height: int
    offset_px: int
    offset_percent: float
    passed: bool
    needs_manual_verify: bool = False
    matched_layer_names: List[str] = field(default_factory=list)
    note: Optional[str] = None

    @property
    def direction_description(self) -> str:
        if self.offset_px == 0:
            return "0 px (Dead Center)"
        d = "Left" if self.offset_px < 0 else "Right"
        sign = "+" if self.offset_px > 0 else ""
        return f"{sign}{self.offset_px} px {d} ({abs(self.offset_percent):.1f}%)"


@dataclass
class LockupCenteringReport:
    skipped_reason: Optional[str]
    tolerance_px: int
    bottom_band_fraction: float
    phase_results: List[LockupPhaseCenteringResult] = field(default_factory=list)

    @property
    def is_skipped(self) -> bool:
        return self.skipped_reason is not None

    @property
    def passed(self) -> bool:
        return (not self.is_skipped) and bool(self.phase_results) and all(r.passed and not r.needs_manual_verify for r in self.phase_results)

    @property
    def has_failure(self) -> bool:
        return any((not r.passed) and (not r.needs_manual_verify) for r in self.phase_results)

    @property
    def primary_result(self) -> Optional[LockupPhaseCenteringResult]:
        for r in self.phase_results:
            if not r.passed:
                return r
        return self.phase_results[0] if self.phase_results else None

    @property
    def summary_text(self) -> str:
        if self.skipped_reason:
            return self.skipped_reason
        if not self.phase_results:
            return "No bottom lockup detected (Manual Verify)"
        if len(self.phase_results) == 1:
            only = self.phase_results[0]
            if only.needs_manual_verify:
                return f"Manual Verify ({only.note or 'Check visually'})"
            st = "Centered" if only.passed else "Off-Center"
            return f"{st}: {only.direction_description} [{only.method}]"
        return "  •  ".join(
            f"{r.phase_label}: {'Manual' if r.needs_manual_verify else ('OK' if r.passed else 'Off-Center')} ({r.direction_description})"
            for r in self.phase_results
        )


@dataclass
class PSDLayerInfo:
    name: str
    group_path: List[str]
    kind: str  # "Text", "Smart Object", "Group", "Pixel", "Adjustment"
    is_visible: bool
    effective_visible: bool
    text_content: Optional[str] = None
    fonts: List[str] = field(default_factory=list)
    bounds: Optional[NormRect] = None

    @property
    def full_path(self) -> str:
        return " / ".join(self.group_path + [self.name])

    @property
    def cta_phase(self) -> Optional[str]:
        import re
        comps = [c.lower() for c in (self.group_path + [self.name])]
        has_cta = any("cta" in c for c in comps)
        for comp in reversed(comps):
            toks = set(re.split(r"[^a-z0-9]+", comp))
            if "pre" in toks:
                return "PRE Only"
            if "post" in toks:
                return "POST Only"
            if has_cta and comp.startswith("pre"):
                return "PRE Only"
            if has_cta and comp.startswith("post"):
                return "POST Only"
        return None


@dataclass
class PSDAllCTAsSummary:
    is_all_ctas: bool
    has_cta_group: bool
    has_pre_group: bool
    has_post_group: bool
    pre_group_visible: bool
    post_group_visible: bool
    pre_texts: List[str] = field(default_factory=list)
    post_texts: List[str] = field(default_factory=list)
    pre_fonts: List[str] = field(default_factory=list)
    post_fonts: List[str] = field(default_factory=list)

    @property
    def both_phases_visible(self) -> bool:
        return self.has_pre_group and self.has_post_group and self.pre_group_visible and self.post_group_visible

    @property
    def summary_line(self) -> str:
        if not self.is_all_ctas:
            return "Standard Single-State PSD"
        p1 = f"PRE ({'Visible' if self.pre_group_visible else 'Hidden'}, {len(self.pre_texts)} text)" if self.has_pre_group else "PRE Missing"
        p2 = f"POST ({'Visible' if self.post_group_visible else 'Hidden'}, {len(self.post_texts)} text)" if self.has_post_group else "POST Missing"
        return f"{p1}  •  {p2}"


@dataclass
class PSDInspectionReport:
    is_psb: bool
    has_merged_composite: bool
    icc_profile_name: Optional[str]
    total_layer_count: int
    text_layer_count: int
    smart_object_count: int
    all_fonts: List[str]
    layers: List[PSDLayerInfo]
    all_ctas: PSDAllCTAsSummary
    live_title_matched: Optional[bool]
    matched_title_layer_path: Optional[str]
    missing_required_fonts: List[str] = field(default_factory=list)
    parse_notes: List[str] = field(default_factory=list)


@dataclass
class TechMetadata:
    file_size_bytes: int
    actual_extension: str
    width: Optional[int]
    height: Optional[int]
    color_mode: Optional[str]
    bit_depth: Optional[int]
    format_detail: str
    has_preview_image: bool

    @property
    def dimension_string(self) -> str:
        return f"{self.width}x{self.height}" if (self.width and self.height) else "Unknown"

    @property
    def file_size_mb(self) -> float:
        return self.file_size_bytes / (1024.0 * 1024.0)

    @property
    def formatted_file_size(self) -> str:
        b = float(self.file_size_bytes)
        for unit in ("B", "KB", "MB", "GB"):
            if b < 1024.0 or unit == "GB":
                return f"{b:.1f} {unit}" if unit != "B" else f"{int(b)} B"
            b /= 1024.0
        return f"{self.file_size_bytes} B"


@dataclass
class QCIssue:
    category: str
    severity: str  # "FAIL", "WARN", "INFO"
    message: str


@dataclass
class VisionReport:
    title_check_status: str  # "Matched", "Manual Verify", "Not Found", "Skipped"
    branding_check_status: str
    boxes: List[dict] = field(default_factory=list)  # [{text, x, y, width, height, confidence, source_pass}]
    full_recognized_text: str = ""
    source_bleed_matches: List[str] = field(default_factory=list)
    visual_similarity_score: Optional[float] = None  # 0..1 (1 = identical)
    title_diff_expected: str = ""
    title_diff_observed: str = ""
    title_diff_percent: str = ""
    title_diff_html: str = ""
    passes_executed: List[str] = field(default_factory=list)
    used_rois: bool = False
    notes: List[str] = field(default_factory=list)

    @property
    def visual_similarity_summary(self) -> str:
        if self.visual_similarity_score is None:
            return "N/A"
        pct = int(round(self.visual_similarity_score * 100))
        if self.visual_similarity_score >= 0.72:
            return f"Strong Match ({pct}%)"
        if self.visual_similarity_score >= 0.45:
            return f"Moderate Shift ({pct}%)"
        return f"Low Match / Check Art ({pct}%)"


AUDIT_CHECKLIST_ITEMS = [
    "Title Copy & Diacritics",
    "Font & Typography",
    "Branding Lockup",
    "Safe Zones & Alignment",
    "Artwork & Crop Match",
    "Special Instructions",
]

DEFAULT_KICKBACK_TEMPLATES = [
    ("Safe Zone Breach", "Text or branding lockup breaches the safe zone — reposition inside type safety margins."),
    ("Missing Diacritic / Typo", "Localized title spelling or diacritic does not match the MTT - CTA sheet — please correct."),
    ("Wrong Branding", "Incorrect branding lockup used — verify against MTT - CTA and Special Instructions."),
    ("Sync PSD & JPG", "Please update the layered PSD and re-export the matching final JPG."),
    ("Source Text Bleed", "Untranslated source-language copy remains visible — remove or replace with localized copy."),
    ("Font Mismatch", "Incorrect font used on CTA/title layer — apply required font per Special Instructions."),
    ("ALLCTAS Layer State", "Check ALLCTAS PSD CTA/PRE and CTA/POST layer groups — ensure both exist with editable text and only one phase is visible."),
    ("Artwork / Crop Shift", "Key art crop or alignment shifted compared to Source Reference JPEG — please realign."),
]


@dataclass
class QCAssetResult:
    work_order_item: WorkOrderItem
    mtt_entry: Optional[MTTEntry] = None
    applicable_instructions: List[SpecialInstructionRule] = field(default_factory=list)
    matched_file_path: Optional[str] = None
    matched_revision_tag: Optional[str] = None
    matched_via_all_ctas_fallback: bool = False
    matched_source_id: Optional[str] = None
    tech_metadata: Optional[TechMetadata] = None
    vision_report: Optional[VisionReport] = None
    safe_zone_report: Optional[SafeZoneReport] = None
    lockup_centering_report: Optional[LockupCenteringReport] = None
    psd_report: Optional[PSDInspectionReport] = None
    copy_check_outcomes: List[CopyCheckOutcome] = field(default_factory=list)
    issues: List[QCIssue] = field(default_factory=list)
    automated_status: str = "Pending"  # "Pass", "Needs Review", "Fail", "Missing", "Pending"
    base_automated_status: str = "Pending"
    sign_off: str = "Pending"  # "Pending", "Approved", "Kickback"
    completed_checklist: List[str] = field(default_factory=list)
    operator_notes: str = ""
    id: str = field(default_factory=_new_id)

    @property
    def filename(self) -> str:
        return self.work_order_item.filename

    @property
    def actual_filename(self) -> str:
        from pathlib import Path
        return Path(self.matched_file_path).name if self.matched_file_path else self.work_order_item.filename

    @property
    def locale_code(self) -> str:
        return self.work_order_item.target_language_code

    @property
    def deliverable(self) -> str:
        return self.work_order_item.deliverable

    @property
    def file_type(self) -> str:
        return self.work_order_item.file_type

    @property
    def effective_expected_branding(self) -> str:
        for rule in reversed(self.applicable_instructions):
            if rule.branding_override.strip():
                return rule.branding_override.strip()
        if self.mtt_entry and self.mtt_entry.branding:
            return self.mtt_entry.branding
        return self.work_order_item.branding

    @property
    def has_branding_override(self) -> bool:
        return any(r.branding_override.strip() for r in self.applicable_instructions)

    @property
    def audit_progress_label(self) -> str:
        return f"{len(self.completed_checklist)}/{len(AUDIT_CHECKLIST_ITEMS)}"


@dataclass
class ExtraFolderFile:
    path: str
    filename: str
    relative_path: str
    suggested_work_order_filename: Optional[str] = None
    edit_distance: Optional[int] = None


@dataclass
class ScanDiagnostics:
    scanned_folder_path: str
    subdirectories_scanned: int
    total_files_seen: int
    supported_files_discovered: int
    matched_count: int
    missing_count: int
    extra_count: int
    extension_breakdown: Dict[str, int] = field(default_factory=dict)
    permission_errors: List[str] = field(default_factory=list)
    sample_filenames: List[str] = field(default_factory=list)
