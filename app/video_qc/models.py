from dataclasses import dataclass, field
from typing import Dict, List, Optional
import uuid


def _vid_id() -> str:
    return str(uuid.uuid4())


@dataclass
class SheetSummary:
    id: str
    name: str
    index: int


@dataclass
class ExcelColumn:
    letter: str
    header: str

    @property
    def display_name(self) -> str:
        return f"{self.letter}: {self.header}" if self.header else f"Column {self.letter}"


@dataclass
class ExpectedField:
    id: str  # column letter
    column_header: str
    expected_text: str


@dataclass
class ExpectedScriptRow:
    row_number: int
    raw_locale: str
    locale_code: str
    fields: List[ExpectedField] = field(default_factory=list)


@dataclass
class ExpectedFileEntry:
    row_number: int
    raw_name: str
    normalized_full_name: str
    normalized_stem: str
    has_video_extension: bool
    expects_subtitles: bool
    raw_subtitle_flag: str
    expects_vo: bool
    raw_vo_flag: str
    id: str = field(default_factory=_vid_id)


@dataclass
class VideoNormRect:
    x: float
    y: float
    width: float
    height: float

    @property
    def area(self) -> float:
        return max(0.0, self.width) * max(0.0, self.height)

    def intersection_area(self, other: "VideoNormRect") -> float:
        ix1 = max(self.x, other.x)
        iy1 = max(self.y, other.y)
        ix2 = min(self.x + self.width, other.x + other.width)
        iy2 = min(self.y + self.height, other.y + other.height)
        if ix2 <= ix1 or iy2 <= iy1:
            return 0.0
        return (ix2 - ix1) * (iy2 - iy1)


@dataclass
class OCRTextBox:
    text: str
    rect: VideoNormRect
    id: str = field(default_factory=_vid_id)


@dataclass
class OCRFrameSegment:
    timestamp: float
    lines: List[str]
    boxes: List[OCRTextBox] = field(default_factory=list)
    id: str = field(default_factory=_vid_id)

    @property
    def full_text(self) -> str:
        return " ".join(self.lines)


SAFE_ZONE_PROFILES = [
    "Auto (Filename & Aspect Ratio)",
    "9:16 TikTok Social UI",
    "Standard 9:16 Safe Zone",
    "1:1 Square Safe Zone (95% Bottom)",
    "Broadcast Title Safe (90%)",
    "Action Safe (93%)",
]


def safe_zone_short_label(profile: str) -> str:
    return {
        "Auto (Filename & Aspect Ratio)": "Auto",
        "9:16 TikTok Social UI": "9:16 TikTok UI",
        "Standard 9:16 Safe Zone": "Standard 9:16",
        "1:1 Square Safe Zone (95% Bottom)": "1:1 Safe (95%)",
        "Broadcast Title Safe (90%)": "Title Safe 90%",
        "Action Safe (93%)": "Action Safe 93%",
    }.get(profile, profile)


def resolve_safe_zone_profile(profile: str, width: int, height: int, filename: str = "") -> str:
    if profile != "Auto (Filename & Aspect Ratio)":
        return profile
    if width > 0 and height > 0:
        aspect = width / float(height)
        if aspect < 0.70:
            return "9:16 TikTok Social UI" if "tiktok" in filename.lower() else "Standard 9:16 Safe Zone"
        if abs(aspect - 1.0) <= 0.08:
            return "1:1 Square Safe Zone (95% Bottom)"
        return "Broadcast Title Safe (90%)"
    if "1x1" in filename.lower():
        return "1:1 Square Safe Zone (95% Bottom)"
    return "Broadcast Title Safe (90%)"


@dataclass
class SafeZoneViolation:
    timestamp: float
    text: str
    zone_name: str
    profile_name: str
    text_rect: VideoNormRect
    overlap_percent: float
    thumbnail_jpeg_b64: Optional[str] = None
    is_overridden: bool = False
    id: str = field(default_factory=_vid_id)


@dataclass
class FieldVerificationResult:
    column_header: str
    expected_text: str
    best_ocr_match: str
    score: float
    timestamp: Optional[float]
    status: str  # "PASS", "REVIEW", "FAIL"
    thumbnail_jpeg_b64: Optional[str] = None
    is_overridden: bool = False
    id: str = field(default_factory=_vid_id)


@dataclass
class SubtitleCue:
    index: int
    start_time: float
    end_time: float
    text: str

    @property
    def midpoint(self) -> float:
        return (self.start_time + self.end_time) * 0.5


@dataclass
class SubtitleFile:
    id: str
    path: str
    filename: str
    fmt: str  # "ITT" or "SRT"
    locale_code: Optional[str]
    cues: List[SubtitleCue] = field(default_factory=list)


@dataclass
class SubtitleCueResult:
    cue_index: int
    start_time: float
    end_time: float
    expected_text: str
    detected_ocr: str
    score: float
    matched_timestamp: Optional[float]
    status: str  # "PASS", "REVIEW", "FAIL"
    thumbnail_jpeg_b64: Optional[str] = None
    is_overridden: bool = False
    id: str = field(default_factory=_vid_id)


@dataclass
class VOLanguageResult:
    expected_locale: str
    expected_base_language: str
    detected_language: Optional[str]
    confidence: float
    status: str  # "PASS", "MISMATCH", "NO SPEECH", "REVIEW", "SKIP", "ERROR"
    audio_mode: str
    window_used: str
    detail: Optional[str] = None


@dataclass
class EncodingPreset:
    id: str
    name: str
    file_path: str
    is_bundled: bool
    expected_container: Optional[str] = None
    expected_video_codec: Optional[str] = None
    expected_prores_profile: Optional[str] = None
    expected_width: Optional[int] = None
    expected_height: Optional[int] = None
    expected_fps: Optional[float] = None
    target_bitrate_mbps: Optional[float] = None
    max_bitrate_mbps: Optional[float] = None
    expected_audio_codec: Optional[str] = None
    expected_audio_sample_rate: Optional[int] = None
    expected_audio_channels: Optional[int] = None
    target_loudness_lufs: Optional[float] = None
    loudness_tolerance_lu: Optional[float] = None
    max_true_peak_dbtp: Optional[float] = None

    @property
    def summary_line(self) -> str:
        parts: List[str] = []
        if self.expected_width and self.expected_height:
            parts.append(f"{self.expected_width}×{self.expected_height}")
        else:
            parts.append("Match Size")
        if self.expected_fps:
            parts.append(f"{self.expected_fps:.2f} fps")
        if self.expected_video_codec:
            if self.expected_prores_profile:
                parts.append(f"ProRes {self.expected_prores_profile}")
            else:
                parts.append(self.expected_video_codec.upper())
        if self.expected_audio_sample_rate:
            parts.append(f"{self.expected_audio_sample_rate // 1000}kHz")
        if self.target_loudness_lufs is not None:
            parts.append(f"{self.target_loudness_lufs:.0f} LUFS")
        return " · ".join(parts)


@dataclass
class SpecCheckResult:
    parameter: str
    expected: str
    actual: str
    status: str  # "PASS", "WARN", "FAIL", "SKIP"
    detail: Optional[str] = None
    is_overridden: bool = False
    id: str = field(default_factory=_vid_id)


@dataclass
class GFXMarker:
    column_letter: str
    column_header: str
    timestamp: float
    window_seconds: float = 0.5
    roi: Optional[VideoNormRect] = None
    id: str = field(default_factory=_vid_id)


@dataclass
class GFXReferenceProfile:
    name: str
    reference_video_path: Optional[str]
    reference_filename: str
    video_width: int
    video_height: int
    duration_seconds: float
    preset_id: Optional[str] = None
    markers: List[GFXMarker] = field(default_factory=list)
    id: str = field(default_factory=_vid_id)

    @property
    def aspect_ratio(self) -> float:
        return (self.video_width / float(self.video_height)) if (self.video_width > 0 and self.video_height > 0) else 0.0

    @property
    def aspect_label(self) -> str:
        if self.video_width <= 0 or self.video_height <= 0:
            return "Unknown"
        r = self.aspect_ratio
        if abs(r - 16.0 / 9.0) < 0.06:
            return "16:9"
        if abs(r - 9.0 / 16.0) < 0.05:
            return "9:16"
        if abs(r - 1.0) < 0.06:
            return "1:1"
        if abs(r - 0.8) < 0.05:
            return "4:5"
        return f"{self.video_width}×{self.video_height}"

    @property
    def summary_line(self) -> str:
        dur = f"{self.duration_seconds:.1f}s" if self.duration_seconds > 0 else "—"
        return f"{self.aspect_label} · {dur} · {len(self.markers)} marker(s)"


ISSUE_STATUSES = {
    "REVIEW", "OCR FAIL", "SUB FAIL", "UNEXPECTED SUBS",
    "SAFE ZONE", "SPEC FAIL", "MISSING FILE", "ORPHAN FILE", "NOT IN LIST", "ERROR",
}


@dataclass
class VideoQCItem:
    locale_code: Optional[str]
    video_path: Optional[str]
    filename: str
    expected_row: Optional[ExpectedScriptRow] = None
    expected_manifest_entry: Optional[ExpectedFileEntry] = None
    expects_subtitles: bool = False
    expects_vo: bool = False
    matched_subtitle_file: Optional[SubtitleFile] = None
    unexpected_subtitle_file: Optional[SubtitleFile] = None
    unexpected_subtitle_hits: List[SubtitleCueResult] = field(default_factory=list)
    vo_result: Optional[VOLanguageResult] = None
    matched_preset: Optional[EncodingPreset] = None
    matched_reference_profile_name: Optional[str] = None
    status_label: str = "PENDING"  # "PENDING", "SCANNING", "PASS", "REVIEW", "OCR FAIL", "SUB FAIL", "UNEXPECTED SUBS", "VO: XX", "SAFE ZONE", "SPEC FAIL", "LEAK: xx", "MISSING FILE", "ORPHAN FILE", "NOT IN LIST", "ERROR"
    field_results: List[FieldVerificationResult] = field(default_factory=list)
    subtitle_results: List[SubtitleCueResult] = field(default_factory=list)
    subtitle_time_offset_applied: float = 0.0
    spec_results: List[SpecCheckResult] = field(default_factory=list)
    safe_zone_profile_used: Optional[str] = None
    safe_zone_violations: List[SafeZoneViolation] = field(default_factory=list)
    ocr_timeline: List[OCRFrameSegment] = field(default_factory=list)
    overall_score: float = 0.0
    duration_seconds: float = 0.0
    video_width: int = 0
    video_height: int = 0
    frames_scanned: int = 0
    frames_skipped: int = 0
    processing_time: float = 0.0
    scanned_file_mtime: Optional[float] = None
    scanned_file_size: Optional[int] = None
    is_file_modified_on_disk: bool = False
    is_manually_approved: bool = False
    manual_approval_note: str = ""
    pre_override_status_label: Optional[str] = None
    is_vo_overridden: bool = False
    is_unexpected_subs_overridden: bool = False
    id: str = field(default_factory=_vid_id)

    @property
    def is_issue(self) -> bool:
        return self.status_label not in ("PASS", "PENDING", "SCANNING")

    @property
    def spec_fail_count(self) -> int:
        return sum(1 for s in self.spec_results if s.status == "FAIL" and not s.is_overridden)

    @property
    def subtitle_pass_count(self) -> int:
        return sum(1 for c in self.subtitle_results if c.status == "PASS" or c.is_overridden)

    @property
    def subtitle_fail_count(self) -> int:
        return sum(1 for c in self.subtitle_results if c.status == "FAIL" and not c.is_overridden)

    @property
    def active_safe_zone_violations_count(self) -> int:
        return sum(1 for v in self.safe_zone_violations if not v.is_overridden)

    @property
    def has_any_reviewer_override(self) -> bool:
        return (
            self.is_manually_approved
            or self.is_vo_overridden
            or self.is_unexpected_subs_overridden
            or any(f.is_overridden for f in self.field_results)
            or any(c.is_overridden for c in self.subtitle_results)
            or any(s.is_overridden for s in self.spec_results)
            or any(v.is_overridden for v in self.safe_zone_violations)
        )
