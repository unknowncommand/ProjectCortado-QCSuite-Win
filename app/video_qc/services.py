import base64
import csv
import io
import json
import math
import os
import re
import subprocess
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

import numpy as np
import openpyxl
from openpyxl.utils import column_index_from_string, get_column_letter

try:
    import cv2
except ImportError:
    cv2 = None

from app.core.diff_engine import (
    CharacterDiffSegment,
    LocaleUtilities,
    diff_characters,
    normalized_levenshtein,
    render_diff_rich_html,
)
from app.core.ocr_engine import OCRBox, RapidOCREngine
from app.core.paths import (
    app_data_dir,
    locate_cli_binary,
    resource_path,
    subprocess_no_window_kwargs,
)
from .models import (
    EncodingPreset,
    ExcelColumn,
    ExpectedField,
    ExpectedFileEntry,
    ExpectedScriptRow,
    FieldVerificationResult,
    GFXMarker,
    GFXReferenceProfile,
    OCRFrameSegment,
    OCRTextBox,
    SafeZoneViolation,
    SheetSummary,
    SpecCheckResult,
    SubtitleCue,
    SubtitleCueResult,
    SubtitleFile,
    VideoNormRect,
    VideoQCItem,
    VOLanguageResult,
    resolve_safe_zone_profile,
    safe_zone_short_label,
)


SUPPORTED_VIDEO_EXTS: Set[str] = {"mov", "mp4", "m4v"}


def format_timecode(seconds: float) -> str:
    total_s = int(max(0.0, seconds))
    hrs = total_s // 3600
    mins = (total_s % 3600) // 60
    secs = total_s % 60
    tenths = int((max(0.0, seconds) - total_s) * 10)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}.{tenths:01d}"
    return f"{mins:02d}:{secs:02d}.{tenths:01d}"


def parse_revision_stem(stem: str) -> Tuple[str, int]:
    cur = stem.strip()
    highest = 0
    pat = re.compile(r"(?i)[_\-\.\s]+(?:r|rev|v)(\d+)$")
    while True:
        m = pat.search(cur)
        if not m:
            break
        rev = int(m.group(1))
        if rev > highest:
            highest = rev
        cur = cur[: m.start()].strip()
    return (cur.lower() if cur else stem.lower()), highest


# ==============================================================================
# 1. Video Excel Localization Grid & Expected Files Manifest Parser
# ==============================================================================

class VideoExcelService:
    @staticmethod
    def list_sheets(path: str) -> List[SheetSummary]:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        try:
            return [SheetSummary(id=name, name=name, index=i) for i, name in enumerate(wb.sheetnames)]
        finally:
            wb.close()

    @staticmethod
    def parse_columns(path: str, sheet_name: str, header_row: int = 1) -> List[ExcelColumn]:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        try:
            ws = wb[sheet_name]
            headers_by_col: Dict[str, str] = {}
            for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                for c_idx, val in enumerate(row, start=1):
                    letter = get_column_letter(c_idx)
                    txt = str(val).strip() if val is not None else ""
                    if r_idx == header_row:
                        headers_by_col[letter] = txt
                    elif letter not in headers_by_col and txt:
                        headers_by_col[letter] = ""
                if r_idx > header_row + 5 and headers_by_col:
                    break
            sorted_letters = sorted(headers_by_col.keys(), key=column_index_from_string)
            return [ExcelColumn(letter=l, header=headers_by_col[l]) for l in sorted_letters]
        finally:
            wb.close()

    @staticmethod
    def parse_script_rows(
        path: str,
        sheet_name: str,
        header_row: int,
        locale_col: str,
        text_cols: List[str],
        columns: List[ExcelColumn],
    ) -> Dict[str, ExpectedScriptRow]:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        try:
            ws = wb[sheet_name]
            hdr_lookup = {c.letter: (c.header or f"Col {c.letter}") for c in columns}
            ordered_cols = sorted(text_cols, key=column_index_from_string)
            loc_idx = column_index_from_string(locale_col) - 1
            col_indices = [(c, column_index_from_string(c) - 1) for c in ordered_cols]

            result: Dict[str, ExpectedScriptRow] = {}
            for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                if r_idx <= header_row:
                    continue
                if loc_idx >= len(row) or row[loc_idx] is None:
                    continue
                raw_loc = str(row[loc_idx]).strip()
                if not raw_loc:
                    continue
                norm_loc = LocaleUtilities.extract_locale_from_excel_cell(raw_loc)
                if not norm_loc:
                    continue

                fields: List[ExpectedField] = []
                for col_letter, c_i in col_indices:
                    if c_i < len(row) and row[c_i] is not None:
                        trimmed = str(row[c_i]).strip()
                        if trimmed and trimmed.lower() not in ("n/a", "-", "tbd"):
                            fields.append(ExpectedField(col_letter, hdr_lookup.get(col_letter, col_letter), trimmed))
                if fields:
                    result[norm_loc] = ExpectedScriptRow(r_idx, raw_loc, norm_loc, fields)
            return result
        finally:
            wb.close()

    @staticmethod
    def parse_expected_files(
        path: str,
        sheet_name: str,
        header_row: int,
        file_col: str,
        sub_col: str = "",
        vo_col: str = "",
    ) -> List[ExpectedFileEntry]:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        try:
            ws = wb[sheet_name]
            f_idx = column_index_from_string(file_col) - 1
            s_idx = (column_index_from_string(sub_col) - 1) if sub_col else None
            v_idx = (column_index_from_string(vo_col) - 1) if vo_col else None

            entries: List[ExpectedFileEntry] = []
            seen: Set[str] = set()
            for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                if r_idx <= header_row or f_idx >= len(row) or row[f_idx] is None:
                    continue
                raw = str(row[f_idx]).replace("\\", "/").strip()
                low = raw.lower()
                if not raw or low in ("n/a", "-", "tbd", "none"):
                    continue

                raw_sub = str(row[s_idx]).strip() if (s_idx is not None and s_idx < len(row) and row[s_idx] is not None) else ""
                raw_vo = str(row[v_idx]).strip() if (v_idx is not None and v_idx < len(row) and row[v_idx] is not None) else ""

                p = Path(raw)
                ext = p.suffix.lstrip(".").lower()
                has_v_ext = ext in SUPPORTED_VIDEO_EXTS
                stem = p.stem if has_v_ext else p.name
                norm_full = low
                norm_stem = stem.lower()
                dedupe = norm_full if has_v_ext else norm_stem
                if dedupe in seen:
                    continue
                seen.add(dedupe)

                entries.append(
                    ExpectedFileEntry(
                        row_number=r_idx,
                        raw_name=raw,
                        normalized_full_name=norm_full,
                        normalized_stem=norm_stem,
                        has_video_extension=has_v_ext,
                        expects_subtitles=VideoExcelService._is_sub_flag(raw_sub),
                        raw_subtitle_flag=raw_sub,
                        expects_vo=VideoExcelService._is_vo_flag(raw_vo),
                        raw_vo_flag=raw_vo,
                    )
                )
            return entries
        finally:
            wb.close()

    @staticmethod
    def _is_sub_flag(raw: str) -> bool:
        low = raw.strip().lower()
        if not low:
            return False
        neg = {"no", "n", "none", "false", "0", "n/a", "-", "nosub", "no sub", "no subs", "textless", "clean", "unsubtitled"}
        if low in neg or low.startswith("no ") or low.startswith("non-"):
            return False
        return "sub" in low or low in ("yes", "y", "true", "cc", "1")

    @staticmethod
    def _is_vo_flag(raw: str) -> bool:
        low = raw.strip().lower()
        if not low:
            return False
        neg = {"no", "n", "none", "false", "0", "n/a", "-", "novo", "no vo", "mos", "music", "music only", "m&e", "me", "clean", "silent", "ov", "original"}
        if low in neg or low.startswith("no ") or low.startswith("non-"):
            return False
        return low in ("vo", "yes", "y", "true", "1") or any(k in low for k in ("voice", "dub", "vo ", " vo", "localized"))


# ==============================================================================
# 2. Adobe Media Encoder (.epr) XML Preset Parser
# ==============================================================================

class EPRPresetParser:
    ADOBE_TICKS_PER_SEC = 254_016_000_000.0

    @classmethod
    def load_bundled_presets(cls) -> List[EncodingPreset]:
        root = resource_path("resources", "Media_Encoder_Presets")
        if not root.is_dir():
            return []
        return cls.load_presets(str(root), is_bundled=True)

    @classmethod
    def load_presets(cls, folder_path: str, is_bundled: bool = False) -> List[EncodingPreset]:
        root = Path(folder_path)
        if not root.is_dir():
            return []
        presets: List[EncodingPreset] = []
        seen: Set[str] = set()
        for p in sorted(root.rglob("*.epr")):
            if p.name.startswith("."):
                continue
            parsed = cls.parse(str(p), is_bundled=is_bundled)
            if parsed and parsed.id.lower() not in seen:
                seen.add(parsed.id.lower())
                presets.append(parsed)
        presets.sort(key=lambda x: x.id.lower())
        return presets

    @classmethod
    def parse(cls, path: str, is_bundled: bool) -> Optional[EncodingPreset]:
        try:
            tree = ET.parse(path)
            root = tree.getroot()
        except Exception:
            return None

        stem = Path(path).stem
        preset_name = stem
        exporter_name = ""
        exporter_ft = ""
        params: Dict[str, Tuple[str, bool, bool]] = {}  # key -> (val, disabled, hidden)

        for el in root.iter():
            tag = el.tag.split("}")[-1]
            txt = (el.text or "").strip()
            if tag == "PresetName" and txt:
                preset_name = cls._clean_adobe_str(txt) or stem
            elif tag == "ExporterName" and txt:
                exporter_name = txt
            elif tag in ("ExporterFileType", "FileType") and txt:
                exporter_ft = txt
            elif tag in ("ExporterParam", "FilterParam", "Param"):
                ident = ""
                val = ""
                dis = False
                hid = False
                for child in el:
                    ctag = child.tag.split("}")[-1]
                    ctxt = (child.text or "").strip()
                    if ctag in ("ParamIdentifier", "Identifier", "Name") and not ident:
                        ident = ctxt
                    elif ctag in ("ParamValue", "Value"):
                        val = ctxt
                    elif ctag == "ParamIsDisabled":
                        dis = ctxt.lower() in ("true", "1")
                    elif ctag == "ParamIsHidden":
                        hid = ctxt.lower() in ("true", "1")
                if ident:
                    k = ident.lower()
                    if k not in params or ((params[k][1] or params[k][2]) and not (dis or hid)):
                        params[k] = (val, dis, hid)

        def first_param(keys: List[str]) -> Optional[Tuple[str, bool, bool]]:
            for k in keys:
                if k.lower() in params:
                    return params[k.lower()]
            return None

        def is_match_source(keys: List[str], target) -> bool:
            if target and target[1]:
                return True
            for k in keys:
                hit = params.get(k.lower())
                if hit and hit[0].lower() in ("true", "1"):
                    return True
            return False

        w_p = first_param(["ADBEVideoWidth", "VideoWidth"])
        h_p = first_param(["ADBEVideoHeight", "VideoHeight"])
        sz_ms = is_match_source(["ADBEVideoWidthMatchSource", "ADBEVideoHeightMatchSource", "ADBEVideoFrameSizeMatchSource"], w_p)
        exp_w = None if sz_ms else cls._parse_int(w_p[0] if w_p else None)
        exp_h = None if sz_ms else cls._parse_int(h_p[0] if h_p else None)

        fps_p = first_param(["ADBEVideoFPS", "VideoFPS", "ADBEVideoFrameRate"])
        fps_ms = is_match_source(["ADBEVideoFPSMatchSource", "ADBEVideoFrameRateMatchSource"], fps_p)
        exp_fps = None if fps_ms else cls._parse_fps(fps_p[0] if fps_p else None)

        codec_raw = " ".join(filter(None, [
            exporter_ft,
            exporter_name,
            (first_param(["ADBEVideoCodec", "VideoCodec", "Codec"]) or ("", False, False))[0],
            preset_name,
            stem,
        ]))
        container, v_codec, prores_prof = cls._infer_codec(codec_raw, exporter_ft)

        t_br = cls._parse_bitrate((first_param(["ADBEVideoTargetBitrate", "VideoTargetBitrate", "TargetBitrate"]) or ("", False, False))[0])
        m_br = cls._parse_bitrate((first_param(["ADBEVideoMaxBitrate", "VideoMaxBitrate", "MaxBitrate"]) or ("", False, False))[0])

        a_raw = (first_param(["ADBEAudioCodec", "AudioCodec"]) or ("", False, False))[0]
        exp_a_codec = "aac" if ("aac" in a_raw.lower() or "mp4a" in a_raw.lower()) else (
            "pcm" if ("pcm" in a_raw.lower() or v_codec == "prores" or container == "mov") else ("aac" if container == "mp4" else None)
        )
        sr_raw = cls._parse_int((first_param(["ADBEAudioRatePerSecond", "AudioSampleRate", "ADBEAudioSampleRate"]) or ("", False, False))[0])
        exp_sr = sr_raw if (sr_raw and sr_raw >= 8000) else None
        ch_raw = cls._parse_int((first_param(["ADBEAudioNumChannels", "AudioChannels"]) or ("", False, False))[0])
        exp_ch = ch_raw if ch_raw in (1, 2, 4, 6, 8) else None

        l_en = first_param(["LoudnessNormalizationEnable", "ADBELoudnessNormalizationEnable", "EnableLoudnessNormalization", "LoudnessEnable"])
        l_off = bool(l_en and l_en[0].lower() in ("false", "0"))
        l_tgt = None if l_off else cls._parse_float((first_param(["TargetLoudness", "ADBETargetLoudness", "LoudnessTarget", "TargetLoudnessLUFS"]) or ("", False, False))[0])
        l_tol = None if l_off else cls._parse_float((first_param(["LoudnessTolerance", "Tolerance", "ADBELoudnessTolerance"]) or ("", False, False))[0])
        l_tp = None if l_off else cls._parse_float((first_param(["MaxTruePeakLevel", "MaxTruePeak", "TruePeak", "ADBELoudnessMaxTruePeak"]) or ("", False, False))[0])

        return EncodingPreset(
            id=stem,
            name=preset_name,
            file_path=path,
            is_bundled=is_bundled,
            expected_container=container,
            expected_video_codec=v_codec,
            expected_prores_profile=prores_prof,
            expected_width=exp_w if (exp_w and exp_w > 0) else None,
            expected_height=exp_h if (exp_h and exp_h > 0) else None,
            expected_fps=exp_fps,
            target_bitrate_mbps=t_br,
            max_bitrate_mbps=m_br,
            expected_audio_codec=exp_a_codec,
            expected_audio_sample_rate=exp_sr,
            expected_audio_channels=exp_ch,
            target_loudness_lufs=l_tgt,
            loudness_tolerance_lu=l_tol,
            max_true_peak_dbtp=l_tp,
        )

    @classmethod
    def match_preset(cls, video_path: str, root_folder: Optional[str], presets: List[EncodingPreset]) -> Optional[EncodingPreset]:
        if not presets:
            return None
        p = Path(video_path)
        stem = p.stem
        sorted_p = sorted(presets, key=lambda x: len(x.id), reverse=True)
        for pr in sorted_p:
            if cls._matches_key(pr.id, stem, True):
                return pr
        for pr in sorted_p:
            if len(pr.id) >= 6 and cls._matches_key(pr.id, stem, False):
                return pr
        if root_folder:
            try:
                rel = p.resolve().relative_to(Path(root_folder).resolve())
                for folder in reversed(rel.parts[:-1]):
                    for pr in sorted_p:
                        if cls._matches_key(pr.id, folder, True):
                            return pr
            except Exception:
                pass
        return None

    @staticmethod
    def _matches_key(key: str, text: str, strict: bool) -> bool:
        tokens = [re.escape(t) for t in re.split(r"[ _\-]+", key.strip()) if t]
        if not tokens:
            return False
        core = r"[\s_\-]?".join(tokens)
        pat = (r"(?:^|[^a-zA-Z0-9])" + core + r"(?:$|[^a-zA-Z0-9])") if strict else core
        return re.search(pat, text, flags=re.IGNORECASE) is not None

    @classmethod
    def _parse_fps(cls, raw: Optional[str]) -> Optional[float]:
        val = cls._parse_float(raw)
        if not val or val <= 0:
            return None
        if val > 1000:
            fps = cls.ADOBE_TICKS_PER_SEC / val
            return fps if 1.0 <= fps <= 240.0 else None
        return val if 1.0 <= val <= 240.0 else None

    @classmethod
    def _parse_bitrate(cls, raw: Optional[str]) -> Optional[float]:
        val = cls._parse_float(raw)
        if not val or val <= 0:
            return None
        if val > 500_000:
            return val / 1_000_000.0
        if val > 500:
            return val / 1000.0
        return val

    @staticmethod
    def _infer_codec(combined: str, ft: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        low = combined.lower()
        ftl = ft.lower()
        if "ap4x" in low or "4444 xq" in low:
            return "mov", "prores", "4444 XQ"
        if "ap4h" in low or "4444" in low:
            return "mov", "prores", "4444"
        if "apch" in low or "prores 422 hq" in low or "proreshq" in low:
            return "mov", "prores", "HQ"
        if "apcs" in low or "prores 422 lt" in low or "proreslt" in low:
            return "mov", "prores", "LT"
        if "apco" in low or "prores 422 proxy" in low:
            return "mov", "prores", "Proxy"
        if "apcn" in low or "prores" in low:
            return "mov", "prores", "Standard"
        if any(k in low for k in ("hevc", "h265", "h.265", "hvc1")):
            return ("mov" if "moov" in ftl else "mp4"), "hevc", None
        if any(k in low for k in ("h264", "h.264", "avc")) or "h264" in ftl:
            return ("mov" if "moov" in ftl else "mp4"), "h264", None
        if "moov" in ftl:
            return "mov", None, None
        if "mp4" in ftl:
            return "mp4", None, None
        return None, None, None

    @staticmethod
    def _clean_adobe_str(raw: str) -> str:
        s = raw.strip()
        if s.startswith("$$$/") and "=" in s:
            s = s.split("=", 1)[1]
            if s.endswith(")") and "(" not in s:
                s = s[:-1]
        return s.strip()

    @staticmethod
    def _parse_float(raw: Optional[str]) -> Optional[float]:
        if not raw:
            return None
        try:
            return float(raw.strip())
        except ValueError:
            return None

    @classmethod
    def _parse_int(cls, raw: Optional[str]) -> Optional[int]:
        f = cls._parse_float(raw)
        return int(round(f)) if f is not None else None


# ==============================================================================
# 3. Subtitle Parser (.itt / .srt)
# ==============================================================================

class SubtitleService:
    @classmethod
    def load_subtitles(cls, folder_path: str, known_locales: List[str]) -> List[SubtitleFile]:
        root = Path(folder_path)
        if not root.is_dir():
            return []
        out: List[SubtitleFile] = []
        for p in sorted(root.rglob("*")):
            if not p.is_file() or p.name.startswith("."):
                continue
            ext = p.suffix.lstrip(".").lower()
            if ext not in ("itt", "srt"):
                continue
            if ext == "itt":
                xml_lang, cues = cls.parse_itt(str(p))
                loc = cls._resolve_locale(p, root, xml_lang, known_locales)
                out.append(SubtitleFile(str(p.resolve()), str(p), p.name, "ITT", loc, cues))
            else:
                cues = cls.parse_srt(str(p))
                loc = cls._resolve_locale(p, root, None, known_locales)
                out.append(SubtitleFile(str(p.resolve()), str(p), p.name, "SRT", loc, cues))
        out.sort(key=lambda s: f"{s.locale_code or 'zzz'}_{s.filename}".lower())
        return out

    @staticmethod
    def match_subtitle_file(locale: Optional[str], video_path: Optional[str], subs: List[SubtitleFile]) -> Optional[SubtitleFile]:
        if not locale or not subs:
            return None
        norm_target = LocaleUtilities.normalize_bcp47(locale).lower()
        same = [s for s in subs if s.locale_code and LocaleUtilities.normalize_bcp47(s.locale_code).lower() == norm_target]
        if not same:
            return None
        if len(same) == 1 or not video_path:
            return same[0]
        loc_parts = set(norm_target.split("-"))
        v_toks = {t for t in re.split(r"[^a-z0-9]+", Path(video_path).stem.lower()) if len(t) >= 2 and t not in loc_parts}
        return max(same, key=lambda s: len(v_toks & {t for t in re.split(r"[^a-z0-9]+", Path(s.path).stem.lower()) if len(t) >= 2 and t not in loc_parts}))

    @staticmethod
    def normalize_cue_timestamps(cues: List[SubtitleCue], video_duration: float) -> Tuple[List[SubtitleCue], float]:
        if not cues or video_duration <= 0:
            return cues, 0.0
        first_start = cues[0].start_time
        if first_start < 3600.0 or video_duration >= first_start:
            return cues, 0.0
        offset = math.floor(first_start / 3600.0) * 3600.0
        if offset < 3600.0 or (first_start - offset) > video_duration + 5.0:
            return cues, 0.0
        adjusted = [SubtitleCue(c.index, max(0.0, c.start_time - offset), max(0.0, c.end_time - offset), c.text) for c in cues]
        return adjusted, offset

    @staticmethod
    def _resolve_locale(file_path: Path, root: Path, xml_lang: Optional[str], known_locales: List[str]) -> Optional[str]:
        if known_locales:
            m = LocaleUtilities.match_locale(file_path, root, known_locales)
            if m:
                return m
        if xml_lang:
            norm = LocaleUtilities.normalize_bcp47(xml_lang)
            if norm:
                hit = next((k for k in known_locales if k.lower() == norm.lower()), None)
                return hit or norm
        extracted = LocaleUtilities.extract_locale_from_excel_cell(file_path.stem)
        if "-" in extracted and len(extracted) <= 11:
            return extracted
        return LocaleUtilities.extract_locale_from_filename(file_path)

    @classmethod
    def parse_srt(cls, path: str) -> List[SubtitleCue]:
        raw = None
        for enc in ("utf-8-sig", "utf-16", "latin-1"):
            try:
                raw = Path(path).read_text(encoding=enc)
                break
            except Exception:
                continue
        if not raw:
            return []
        cleaned = raw.replace("\r\n", "\n").replace("\r", "\n")
        blocks = cleaned.split("\n\n")
        cues: List[SubtitleCue] = []
        time_re = re.compile(r"(\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3})")
        idx = 1
        for blk in blocks:
            lines = [l.strip() for l in blk.split("\n") if l.strip()]
            t_idx = next((i for i, l in enumerate(lines) if time_re.search(l)), None)
            if t_idx is None:
                continue
            m = time_re.search(lines[t_idx])
            if not m:
                continue
            st = cls._parse_srt_time(m.group(1))
            et = cls._parse_srt_time(m.group(2))
            if st is None or et is None:
                continue
            txt = cls._clean_text(" ".join(lines[t_idx + 1 :]))
            if txt:
                cues.append(SubtitleCue(idx, st, max(st, et), txt))
                idx += 1
        return cues

    @staticmethod
    def _parse_srt_time(raw: str) -> Optional[float]:
        parts = raw.replace(",", ".").split(":")
        if len(parts) != 3:
            return None
        try:
            return float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2])
        except ValueError:
            return None

    @classmethod
    def parse_itt(cls, path: str) -> Tuple[Optional[str], List[SubtitleCue]]:
        try:
            tree = ET.parse(path)
            root = tree.getroot()
        except Exception:
            return None, []
        xml_lang = root.attrib.get("{http://www.w3.org/XML/1998/namespace}lang") or root.attrib.get("lang")
        fps = 24.0
        tick_rate = 1.0
        for k, v in root.attrib.items():
            lk = k.split("}")[-1]
            if lk == "frameRate":
                try:
                    fps = float(v)
                except ValueError:
                    pass
            elif lk == "frameRateMultiplier":
                parts = [float(x) for x in v.split() if x]
                if len(parts) == 2 and parts[1] > 0:
                    fps *= parts[0] / parts[1]
            elif lk == "tickRate":
                try:
                    tr = float(v)
                    if tr > 0:
                        tick_rate = tr
                except ValueError:
                    pass

        cues: List[SubtitleCue] = []
        idx = 1
        for el in root.iter():
            if el.tag.split("}")[-1].lower() == "p":
                raw_txt = " ".join(el.itertext())
                txt = cls._clean_text(raw_txt)
                st = cls._parse_ttml_time(el.attrib.get("begin"), fps, tick_rate)
                if txt and st is not None:
                    et = cls._parse_ttml_time(el.attrib.get("end"), fps, tick_rate)
                    if et is None:
                        dur = cls._parse_ttml_time(el.attrib.get("dur"), fps, tick_rate)
                        et = st + (dur if dur is not None else 2.0)
                    cues.append(SubtitleCue(idx, st, max(st, et), txt))
                    idx += 1
        return xml_lang, cues

    @staticmethod
    def _parse_ttml_time(raw: Optional[str], fps: float, tick_rate: float) -> Optional[float]:
        if not raw:
            return None
        s = raw.strip()
        try:
            if s.endswith("ms"):
                return float(s[:-2]) / 1000.0
            if s.endswith("s"):
                return float(s[:-1])
            if s.endswith("m"):
                return float(s[:-1]) * 60.0
            if s.endswith("h"):
                return float(s[:-1]) * 3600.0
            if s.endswith("f") and fps > 0:
                return float(s[:-1]) / fps
            if s.endswith("t") and tick_rate > 0:
                return float(s[:-1]) / tick_rate
        except ValueError:
            return None

        parts = s.replace(";", ":").replace(",", ".").split(":")
        try:
            if len(parts) == 4 and fps > 0:
                return float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2]) + (float(parts[3]) / fps)
            if len(parts) == 3:
                return float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2])
        except ValueError:
            return None
        return None

    @staticmethod
    def _clean_text(raw: str) -> str:
        s = re.sub(r"<[^>]+>", " ", raw)
        s = re.sub(r"\{[^}]+\}", " ", s)
        for ent, rep in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'"), ("&#39;", "'"), ("&nbsp;", " ")):
            s = s.replace(ent, rep)
        return re.sub(r"\s+", " ", s).strip()


# ==============================================================================
# 4. FFprobe / FFmpeg Technical Spec & EBU R128 Verifier
# ==============================================================================

class TechSpecVerifier:
    @staticmethod
    def verify(
        video_path: str,
        preset: EncodingPreset,
        run_loudness: bool,
        fallback_lufs: Optional[float],
        fallback_peak: Optional[float],
        bitrate_lower_tol: float = 0.15,
    ) -> List[SpecCheckResult]:
        ffprobe = locate_cli_binary(["ffprobe"])
        if not ffprobe:
            return [SpecCheckResult("FFprobe Tool", "ffprobe.exe", "Not found", "FAIL", "Bundle or install ffmpeg/ffprobe to enable technical spec checks.")]

        proc = subprocess.run(
            [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", video_path],
            capture_output=True,
            text=True,
            **subprocess_no_window_kwargs(),
        )
        if proc.returncode != 0:
            return [SpecCheckResult("Media Probe", "Readable container", "FFprobe failed", "FAIL", proc.stderr.strip())]
        try:
            probe = json.loads(proc.stdout)
        except Exception:
            return [SpecCheckResult("Media Probe", "Valid JSON", "Parse failed", "FAIL")]

        checks: List[SpecCheckResult] = []
        streams = probe.get("streams", [])
        fmt = probe.get("format", {})
        v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
        a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

        if preset.expected_container:
            act_ext = Path(video_path).suffix.lstrip(".").lower()
            ok = act_ext == preset.expected_container.lower()
            checks.append(SpecCheckResult("Container", f".{preset.expected_container}", f".{act_ext}", "PASS" if ok else "FAIL"))

        if v_stream and v_stream.get("width") and v_stream.get("height"):
            aw, ah = int(v_stream["width"]), int(v_stream["height"])
            rot = int((v_stream.get("tags") or {}).get("rotate", 0) or 0)
            if abs(rot) % 180 == 90:
                aw, ah = ah, aw
            if preset.expected_width and preset.expected_height:
                ok = (aw == preset.expected_width and ah == preset.expected_height)
                checks.append(SpecCheckResult("Frame Size", f"{preset.expected_width}×{preset.expected_height}", f"{aw}×{ah}", "PASS" if ok else "FAIL"))
            else:
                checks.append(SpecCheckResult("Frame Size", "Match Source", f"{aw}×{ah}", "SKIP"))

        if v_stream:
            r_fps = TechSpecVerifier._parse_rat(v_stream.get("r_frame_rate"))
            a_fps = TechSpecVerifier._parse_rat(v_stream.get("avg_frame_rate"))
            m_fps = a_fps or r_fps
            if preset.expected_fps and m_fps:
                diff = abs(m_fps - preset.expected_fps)
                vfr = abs(r_fps - a_fps) > 0.15 if (r_fps and a_fps) else False
                ok = diff <= 0.03 and not vfr
                checks.append(SpecCheckResult("Frame Rate", f"{preset.expected_fps:.3f} fps", f"{m_fps:.3f} fps", "PASS" if ok else "FAIL", "VFR drift detected" if vfr else None))
            elif m_fps:
                checks.append(SpecCheckResult("Frame Rate", "Match Source", f"{m_fps:.3f} fps", "SKIP"))

        if v_stream and preset.expected_video_codec:
            ac = (v_stream.get("codec_name") or "unknown").lower()
            ap = v_stream.get("profile") or ""
            atag = (v_stream.get("codec_tag_string") or "").lower()
            ok = ac == preset.expected_video_codec.lower()
            exp_lbl = preset.expected_video_codec.upper()
            act_lbl = f"{ac.upper()} ({ap})" if ap else ac.upper()
            if preset.expected_video_codec.lower() == "prores" and preset.expected_prores_profile:
                exp_lbl = f"ProRes {preset.expected_prores_profile}"
                det_pr = {"ap4x": "4444 XQ", "ap4h": "4444", "apch": "HQ", "apcn": "Standard", "apcs": "LT", "apco": "Proxy"}.get(atag, ap or "Unknown")
                act_lbl = f"ProRes {det_pr}" if ac == "prores" else act_lbl
                ok = (ac == "prores") and (det_pr.lower() == preset.expected_prores_profile.lower())
            checks.append(SpecCheckResult("Video Codec", exp_lbl, act_lbl, "PASS" if ok else "FAIL"))

        exp_br = preset.target_bitrate_mbps or preset.max_bitrate_mbps
        if v_stream and exp_br:
            raw_bits = v_stream.get("bit_rate") or fmt.get("bit_rate")
            if raw_bits:
                try:
                    act_mbps = float(raw_bits) / 1_000_000.0
                    tol = max(0.0, min(0.95, bitrate_lower_tol))
                    min_mbps = exp_br * (1.0 - tol)
                    ok = act_mbps >= min_mbps
                    exp_s = f"≥ {min_mbps:.2f} Mbps (target {exp_br:.1f}, -{int(round(tol*100))}%)" if tol > 0 else f"≥ {exp_br:.1f} Mbps"
                    checks.append(SpecCheckResult("Video Bitrate", exp_s, f"{act_mbps:.2f} Mbps", "PASS" if ok else "FAIL"))
                except ValueError:
                    pass

        if a_stream:
            if preset.expected_audio_codec:
                aa = (a_stream.get("codec_name") or "unknown").lower()
                ok = aa.startswith("pcm") if preset.expected_audio_codec == "pcm" else (aa == preset.expected_audio_codec)
                checks.append(SpecCheckResult("Audio Codec", preset.expected_audio_codec.upper(), aa.upper(), "PASS" if ok else "FAIL"))
            if preset.expected_audio_sample_rate and a_stream.get("sample_rate"):
                asr = int(a_stream["sample_rate"])
                checks.append(SpecCheckResult("Audio Sample Rate", f"{preset.expected_audio_sample_rate} Hz", f"{asr} Hz", "PASS" if asr == preset.expected_audio_sample_rate else "FAIL"))
            if preset.expected_audio_channels and a_stream.get("channels"):
                ach = int(a_stream["channels"])
                checks.append(SpecCheckResult("Audio Channels", f"{preset.expected_audio_channels} ch", f"{ach} ch", "PASS" if ach == preset.expected_audio_channels else "FAIL"))

            tgt_lufs = preset.target_loudness_lufs if preset.target_loudness_lufs is not None else fallback_lufs
            tgt_peak = preset.max_true_peak_dbtp if preset.max_true_peak_dbtp is not None else fallback_peak
            tol_lu = preset.loudness_tolerance_lu or 1.0
            if run_loudness and (tgt_lufs is not None or tgt_peak is not None):
                ffmpeg = locate_cli_binary(["ffmpeg"])
                if ffmpeg:
                    meas_i, meas_tp = TechSpecVerifier._measure_ebu128(video_path, ffmpeg)
                    if meas_i is not None and tgt_lufs is not None:
                        ok = abs(meas_i - tgt_lufs) <= tol_lu
                        checks.append(SpecCheckResult("Audio Loudness", f"{tgt_lufs:.1f} LUFS (±{tol_lu:.1f})", f"{meas_i:.1f} LUFS", "PASS" if ok else "FAIL"))
                    if meas_tp is not None and tgt_peak is not None:
                        ok = meas_tp <= (tgt_peak + 0.1)
                        checks.append(SpecCheckResult("True Peak", f"≤ {tgt_peak:.1f} dBTP", f"{meas_tp:.1f} dBTP", "PASS" if ok else "FAIL"))
        elif preset.expected_audio_codec or preset.expected_audio_sample_rate:
            checks.append(SpecCheckResult("Audio Track", "Audio stream present", "Missing (MOS)", "FAIL"))

        return checks

    @staticmethod
    def _measure_ebu128(video_path: str, ffmpeg: str) -> Tuple[Optional[float], Optional[float]]:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-nostats", "-i", video_path, "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"],
            capture_output=True,
            text=True,
            **subprocess_no_window_kwargs(),
        )
        log = proc.stderr or ""
        idx = log.rfind("Summary:")
        sl = log[idx:] if idx != -1 else log
        mi = re.search(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", sl)
        mp = re.search(r"Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", sl)
        return (float(mi.group(1)) if mi else None), (float(mp.group(1)) if mp else None)

    @staticmethod
    def _parse_rat(raw: Optional[str]) -> Optional[float]:
        if not raw:
            return None
        if "/" in raw:
            a, b = raw.split("/", 1)
            try:
                den = float(b)
                return float(a) / den if den > 0 else None
            except ValueError:
                return None
        try:
            return float(raw)
        except ValueError:
            return None


# ==============================================================================
# 5. Voiceover Language Detection (whisper-cli + ffmpeg)
# ==============================================================================

class VOLanguageService:
    @staticmethod
    def whisper_cli_path() -> Optional[str]:
        return locate_cli_binary(["whisper-cli", "whisper-cpp"])

    @staticmethod
    def find_default_model() -> Optional[str]:
        search_dirs = [
            app_data_dir() / "Models",
            resource_path("resources", "Models"),
            Path.home() / "Models",
        ]
        cands: List[Path] = []
        for d in search_dirs:
            if d.is_dir():
                for p in d.glob("*.bin"):
                    low = p.name.lower()
                    if ".en." in low or low.endswith(".en.bin"):
                        continue
                    cands.append(p)
        priority = ["large-v3-turbo", "large-v3", "large", "medium", "small", "base", "tiny"]
        cands.sort(key=lambda p: next((i for i, k in enumerate(priority) if k in p.name.lower()), len(priority)))
        return str(cands[0]) if cands else None

    @staticmethod
    def canonical_whisper_lang(code: str) -> str:
        base = LocaleUtilities.primary_language_subtag(code).lower()
        return {"iw": "he", "in": "id", "nb": "no", "nn": "no", "fil": "tl", "cmn": "zh", "yue": "zh"}.get(base, base)

    @classmethod
    def detect_language(cls, video_path: str, expected_locale: str, model_path: Optional[str], min_conf: float = 0.65) -> VOLanguageResult:
        exp_base = cls.canonical_whisper_lang(expected_locale)
        w_cli = cls.whisper_cli_path()
        if not w_cli:
            return VOLanguageResult(expected_locale, exp_base, None, 0.0, "ERROR", "Unavailable", "—", "whisper-cli not found in bin/ or PATH.")
        ffmpeg = locate_cli_binary(["ffmpeg"])
        if not ffmpeg:
            return VOLanguageResult(expected_locale, exp_base, None, 0.0, "ERROR", "Unavailable", "—", "ffmpeg not found in bin/ or PATH.")
        if not model_path or not Path(model_path).is_file():
            return VOLanguageResult(expected_locale, exp_base, None, 0.0, "ERROR", "Unavailable", "—", "No multilingual GGML .bin model selected.")

        # Probe audio channels & duration
        channels, duration, has_audio = cls._probe_audio(video_path)
        if not has_audio:
            return VOLanguageResult(expected_locale, exp_base, None, 0.0, "NO SPEECH", "MOS (No Audio)", "—", "Deliverable contains no audio stream.")

        is_surround = channels >= 6
        prim_len = min(30.0, duration) if duration > 0 else 30.0
        prim_lbl = f"0:00–0:{int(round(prim_len)):02d}"
        chosen = cls._run_window(video_path, ffmpeg, w_cli, model_path, 0.0, prim_len, is_surround)
        chosen_win = prim_lbl

        prim_ok = bool(chosen["lang"] and cls.canonical_whisper_lang(chosen["lang"]) == exp_base and chosen["conf"] >= min_conf)
        if not prim_ok and duration > 14.0:
            tail_dur = min(12.0, duration)
            tail_start = max(0.0, duration - tail_dur)
            tail = cls._run_window(video_path, ffmpeg, w_cli, model_path, tail_start, tail_dur, is_surround)
            tail_ok = bool(tail["lang"] and cls.canonical_whisper_lang(tail["lang"]) == exp_base and tail["conf"] >= min_conf)
            if tail_ok or (not tail["silent"] and (chosen["silent"] or tail["conf"] > chosen["conf"])):
                chosen = tail
                chosen_win = f"Tail (last {int(round(tail_dur))}s)"

        if chosen["silent"]:
            return VOLanguageResult(expected_locale, exp_base, None, 0.0, "NO SPEECH", chosen["mode"], chosen_win, "Audio track energy below speech threshold.")
        if not chosen["lang"]:
            return VOLanguageResult(expected_locale, exp_base, None, 0.0, "REVIEW", chosen["mode"], chosen_win, chosen["err"] or "Whisper did not report a language.")

        det_base = cls.canonical_whisper_lang(chosen["lang"])
        if chosen["conf"] < min_conf:
            return VOLanguageResult(expected_locale, exp_base, det_base, chosen["conf"], "REVIEW", chosen["mode"], chosen_win, f"Confidence ({int(chosen['conf']*100)}%) below threshold ({int(min_conf*100)}%).")
        if det_base == exp_base:
            return VOLanguageResult(expected_locale, exp_base, det_base, chosen["conf"], "PASS", chosen["mode"], chosen_win, f"Base language '{det_base}' verified.")
        return VOLanguageResult(expected_locale, exp_base, det_base, chosen["conf"], "MISMATCH", chosen["mode"], chosen_win, f"Detected '{det_base}' instead of expected '{exp_base}'.")

    @staticmethod
    def _probe_audio(video_path: str) -> Tuple[int, float, bool]:
        ffprobe = locate_cli_binary(["ffprobe"])
        if not ffprobe:
            return 2, 30.0, True
        proc = subprocess.run(
            [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", "-select_streams", "a:0", video_path],
            capture_output=True,
            text=True,
            **subprocess_no_window_kwargs(),
        )
        if proc.returncode != 0:
            return 2, 30.0, True
        try:
            root = json.loads(proc.stdout)
            streams = root.get("streams") or []
            if not streams:
                return 0, 0.0, False
            st = streams[0]
            ch = int(st.get("channels") or 2)
            dur = float(st.get("duration") or (root.get("format") or {}).get("duration") or 30.0)
            return ch, dur, True
        except Exception:
            return 2, 30.0, True

    @classmethod
    def _run_window(cls, video_path: str, ffmpeg: str, w_cli: str, model_path: str, start: float, dur: float, surround: bool) -> dict:
        af = "pan=mono|c0=FC,highpass=f=180,lowpass=f=3600,dynaudnorm=f=150:g=15" if surround else "highpass=f=200,lowpass=f=3500,dynaudnorm=f=150:g=15"
        mode_lbl = "5.1 Center (FC) + Vocal Filter" if surround else "Stereo Vocal Bandpass"
        fd, wav_path = tempfile.mkstemp(prefix="cortado_vo_", suffix=".wav")
        os.close(fd)
        try:
            cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
            if start > 0:
                cmd.extend(["-ss", f"{start:.3f}"])
            cmd.extend(["-i", video_path, "-t", f"{dur:.3f}", "-vn", "-af", af, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav_path])
            p1 = subprocess.run(cmd, capture_output=True, text=True, **subprocess_no_window_kwargs())
            if p1.returncode != 0 or not os.path.isfile(wav_path) or os.path.getsize(wav_path) <= 44:
                return {"lang": None, "conf": 0.0, "mode": mode_lbl, "silent": False, "err": "ffmpeg audio extract failed."}

            # RMS check on PCM WAV
            raw = Path(wav_path).read_bytes()
            d_idx = raw.find(b"data")
            pcm_start = (d_idx + 8) if d_idx != -1 else 44
            samples = np.frombuffer(raw[pcm_start:], dtype="<i2").astype(np.float32) / 32768.0
            if samples.size == 0:
                return {"lang": None, "conf": 0.0, "mode": mode_lbl, "silent": True, "err": None}
            rms = float(np.sqrt(np.mean(samples[::4] ** 2)))
            dbfs = 20.0 * math.log10(rms) if rms > 1e-6 else -100.0
            if dbfs <= -54.0:
                return {"lang": None, "conf": 0.0, "mode": mode_lbl, "silent": True, "err": None}

            p2 = subprocess.run([w_cli, "-m", model_path, "-f", wav_path, "-dl", "-t", "4"], capture_output=True, text=True, **subprocess_no_window_kwargs())
            combined = f"{p2.stderr}\n{p2.stdout}"
            m = re.search(r"auto-detected language:\s*([a-zA-Z]{2,3})\s*\(\s*p\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*\)", combined, re.IGNORECASE)
            if m:
                return {"lang": m.group(1).lower(), "conf": float(m.group(2)), "mode": mode_lbl, "silent": False, "err": None}
            return {"lang": None, "conf": 0.0, "mode": mode_lbl, "silent": False, "err": (p2.stderr or "").strip()[:180]}
        finally:
            try:
                os.remove(wav_path)
            except OSError:
                pass


# ==============================================================================
# 6. Safe Zones, TextMatcher & Video RapidOCR Pipeline
# ==============================================================================

class SafeZoneService:
    @staticmethod
    def forbidden_regions(profile: str) -> List[Tuple[str, VideoNormRect]]:
        if profile == "9:16 TikTok Social UI":
            return [
                ("Top TikTok UI", VideoNormRect(0.0, 0.0, 1.0, 0.13)),
                ("Bottom TikTok Caption / CTA UI", VideoNormRect(0.0, 0.78, 1.0, 0.22)),
                ("Right TikTok Engagement Rail", VideoNormRect(0.84, 0.38, 0.16, 0.40)),
                ("Left Edge Margin", VideoNormRect(0.0, 0.13, 0.055, 0.65)),
            ]
        if profile == "Standard 9:16 Safe Zone":
            return [
                ("Top 9:16 Safe Margin (10%)", VideoNormRect(0.0, 0.0, 1.0, 0.10)),
                ("Bottom 9:16 Safe Margin (15%)", VideoNormRect(0.0, 0.85, 1.0, 0.15)),
                ("Left 9:16 Safe Margin (5%)", VideoNormRect(0.0, 0.10, 0.05, 0.75)),
                ("Right 9:16 Safe Margin (5%)", VideoNormRect(0.95, 0.10, 0.05, 0.75)),
            ]
        if profile == "1:1 Square Safe Zone (95% Bottom)":
            return [
                ("Top 1:1 Title Safe (5%)", VideoNormRect(0.0, 0.0, 1.0, 0.05)),
                ("Bottom 1:1 Safe Margin (2.5% / 95% Safe)", VideoNormRect(0.0, 0.975, 1.0, 0.025)),
                ("Left 1:1 Title Safe (5%)", VideoNormRect(0.0, 0.05, 0.05, 0.925)),
                ("Right 1:1 Title Safe (5%)", VideoNormRect(0.95, 0.05, 0.05, 0.925)),
            ]
        if profile == "Action Safe (93%)":
            return [
                ("Top Action Safe (3.5%)", VideoNormRect(0.0, 0.0, 1.0, 0.035)),
                ("Bottom Action Safe (3.5%)", VideoNormRect(0.0, 0.965, 1.0, 0.035)),
                ("Left Action Safe (3.5%)", VideoNormRect(0.0, 0.035, 0.035, 0.93)),
                ("Right Action Safe (3.5%)", VideoNormRect(0.965, 0.035, 0.035, 0.93)),
            ]
        return [
            ("Top Title Safe (5%)", VideoNormRect(0.0, 0.0, 1.0, 0.05)),
            ("Bottom Title Safe (5%)", VideoNormRect(0.0, 0.95, 1.0, 0.05)),
            ("Left Title Safe (5%)", VideoNormRect(0.0, 0.05, 0.05, 0.90)),
            ("Right Title Safe (5%)", VideoNormRect(0.95, 0.05, 0.05, 0.90)),
        ]

    @classmethod
    def evaluate(
        cls,
        segments: List[OCRFrameSegment],
        video_path: str,
        width: int,
        height: int,
        selected_profile: str,
        locale: str,
    ) -> Tuple[str, List[SafeZoneViolation]]:
        resolved = resolve_safe_zone_profile(selected_profile, width, height, Path(video_path).name)
        regions = cls.forbidden_regions(resolved)
        deduped: Dict[str, dict] = {}

        for seg in segments:
            for box in seg.boxes:
                trimmed = box.text.strip()
                if len(trimmed) < 2 or box.rect.area <= 0.00004:
                    continue
                worst_name = None
                worst_ov = 0.0
                for zname, zrect in regions:
                    inter = box.rect.intersection_area(zrect)
                    if inter > 0:
                        ratio = inter / box.rect.area
                        if ratio >= 0.08 and ratio > worst_ov:
                            worst_ov = ratio
                            worst_name = zname
                if not worst_name:
                    continue
                norm_t = TextMatcher.normalize(trimmed, locale)
                key = f"{worst_name}||{norm_t or trimmed.lower()}"
                if key not in deduped or worst_ov > deduped[key]["ov"]:
                    deduped[key] = {"ts": seg.timestamp, "txt": trimmed, "zone": worst_name, "rect": box.rect, "ov": worst_ov}

        hits = sorted(deduped.values(), key=lambda x: (round(x["ts"], 1), -x["ov"]))
        violations: List[SafeZoneViolation] = []
        for idx, h in enumerate(hits):
            thumb = VideoOCRService.capture_thumbnail_b64(video_path, h["ts"]) if idx < 8 else None
            violations.append(
                SafeZoneViolation(
                    timestamp=h["ts"],
                    text=h["txt"],
                    zone_name=h["zone"],
                    profile_name=safe_zone_short_label(resolved),
                    text_rect=h["rect"],
                    overlap_percent=h["ov"],
                    thumbnail_jpeg_b64=thumb,
                )
            )
        return resolved, violations


class TextMatcher:
    @staticmethod
    def normalize(text: str, locale: str) -> str:
        s = unicodedata.normalize("NFC", text)
        s = re.sub(r"[\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF]", "", s)
        for a, b in (("„", '"'), ("“", '"'), ("”", '"'), ("«", '"'), ("»", '"'), ("‘", "'"), ("’", "'"), ("—", " "), ("–", " "), ("|", " "), ("•", " "), ("\n", " "), ("\r", " ")):
            s = s.replace(a, b)
        s = s.lower()
        if LocaleUtilities.primary_language_subtag(locale) == "de":
            s = s.replace("ß", "ss")
        s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE).replace("_", " ")
        if LocaleUtilities.is_cjk_or_non_spaced(locale):
            return "".join(s.split())
        return " ".join(s.split())

    @classmethod
    def best_match(cls, expected: str, locale: str, segments: List[OCRFrameSegment]) -> Tuple[float, str, Optional[float]]:
        norm_exp = cls.normalize(expected, locale)
        if not norm_exp:
            return 1.0, "", None
        best_score = 0.0
        best_text = ""
        best_ts: Optional[float] = None

        for seg in segments:
            nf = cls.normalize(seg.full_text, locale)
            if nf:
                sc = cls._similarity(norm_exp, nf, locale)
                if sc > best_score:
                    best_score, best_text, best_ts = sc, seg.full_text, seg.timestamp
                    if best_score >= 0.999:
                        return 1.0, best_text, best_ts
            for line in seg.lines:
                nl = cls.normalize(line, locale)
                if not nl:
                    continue
                sc = cls._similarity(norm_exp, nl, locale)
                if sc > best_score:
                    best_score, best_text, best_ts = sc, line, seg.timestamp
                    if best_score >= 0.999:
                        return 1.0, best_text, best_ts

        # Rolling 3-second merged windows for sequential animated reveals
        if best_score < 0.95 and len(segments) > 1:
            ordered = sorted(segments, key=lambda x: x.timestamp)
            for i in range(len(ordered)):
                st = ordered[i].timestamp
                uniq_lines: List[str] = []
                seen_n: Set[str] = set()
                j = i
                while j < len(ordered) and (ordered[j].timestamp - st) <= 3.0:
                    for ln in ordered[j].lines:
                        nn = cls.normalize(ln, locale)
                        if nn and nn not in seen_n:
                            seen_n.add(nn)
                            uniq_lines.append(ln)
                    j += 1
                if len(uniq_lines) > 1:
                    merged = " ".join(uniq_lines)
                    sc = cls._similarity(norm_exp, cls.normalize(merged, locale), locale)
                    if sc > best_score:
                        best_score, best_text, best_ts = sc, merged, st
                        if best_score >= 0.999:
                            break
        return best_score, best_text, best_ts

    @classmethod
    def _similarity(cls, exp: str, obs: str, locale: str) -> float:
        if exp in obs:
            return 1.0
        if LocaleUtilities.is_cjk_or_non_spaced(locale):
            ec, oc = list(exp), list(obs)
            if not ec or not oc:
                return 0.0
            if len(oc) <= len(ec):
                return normalized_levenshtein(exp, obs)
            w = len(ec)
            return max((normalized_levenshtein(exp, "".join(oc[i : i + w])) for i in range(len(oc) - w + 1)), default=0.0)

        ew, ow = exp.split(), obs.split()
        if not ew or not ow:
            return 0.0
        if len(ow) <= len(ew):
            return normalized_levenshtein(exp, obs)
        min_w = max(1, len(ew) - 1)
        max_w = min(len(ow), len(ew) + 2)
        best = 0.0
        for ws in range(min_w, max_w + 1):
            for st in range(len(ow) - ws + 1):
                sc = normalized_levenshtein(exp, " ".join(ow[st : st + ws]))
                if sc > best:
                    best = sc
                    if best >= 0.999:
                        return 1.0
        return best

    @classmethod
    def detect_wrong_language_leak(
        cls,
        excluding_locale: str,
        all_rows: Dict[str, ExpectedScriptRow],
        segments: List[OCRFrameSegment],
        threshold: float = 0.85,
    ) -> Optional[Tuple[str, float]]:
        if not segments:
            return None
        top: Optional[Tuple[str, float]] = None
        for cand_loc, row in all_rows.items():
            if cand_loc == excluding_locale or not row.fields:
                continue
            scores = [cls.best_match(f.expected_text, cand_loc, segments)[0] for f in row.fields]
            avg = sum(scores) / float(len(scores))
            if avg >= threshold and (top is None or avg > top[1]):
                top = (cand_loc, avg)
        return top

    @staticmethod
    def build_diff_html(expected: str, detected: str) -> Tuple[str, str]:
        exp_c = unicodedata.normalize("NFC", expected).strip()
        det_c = unicodedata.normalize("NFC", detected).strip()
        if not exp_c:
            return "", ""
        if not det_c:
            return render_diff_rich_html([CharacterDiffSegment("missing", exp_c)]), ""
        segs = diff_characters(exp_c, det_c)
        exp_segs = [s for s in segs if s.kind in ("equal", "missing")]
        det_segs = [s for s in segs if s.kind in ("equal", "extra")]
        return render_diff_rich_html(exp_segs), render_diff_rich_html(det_segs)


class VideoOCRService:
    SUBTITLE_BOTTOM_BAND_ROI = VideoNormRect(0.0, 0.65, 1.0, 0.35)

    @staticmethod
    def load_video_metadata(video_path: str) -> Tuple[float, int, int]:
        if cv2 is not None:
            cap = cv2.VideoCapture(video_path)
            if cap.isOpened():
                fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
                frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0
                w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
                h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                cap.release()
                dur = (frames / fps) if (fps > 0 and frames > 0) else 0.0
                if dur > 0 or w > 0:
                    return dur, w, h
        return 0.0, 0, 0

    @classmethod
    def scan_video(
        cls,
        video_path: str,
        sample_interval: float,
        high_accuracy_rescue: bool = False,
        cancel_flag: Optional[Callable[[], bool]] = None,
    ) -> Tuple[float, int, int, List[OCRFrameSegment], int, int]:
        if cv2 is None:
            return 0.0, 0, 0, [], 0, 0
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return 0.0, 0, 0, [], 0, 0

        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        total_frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        duration = (total_frames / fps) if (fps > 0 and total_frames > 0) else 0.0
        if duration <= 0:
            cap.release()
            return 0.0, w, h, [], 0, 0

        step = min(0.4, max(0.2, sample_interval / 2.0)) if high_accuracy_rescue else max(0.25, sample_interval)
        times: List[float] = []
        t = 0.0
        while t < duration:
            times.append(t)
            t += step
        tail = max(0.0, duration - 0.2)
        if times and (tail - times[-1]) > 0.15:
            times.append(tail)

        ocr_eng = RapidOCREngine.shared()
        segments: List[OCRFrameSegment] = []
        last_fp: Optional[np.ndarray] = None
        scanned = 0
        skipped = 0

        for sec in times:
            if cancel_flag and cancel_flag():
                break
            cap.set(cv2.CAP_PROP_POS_MSEC, sec * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue

            if not high_accuracy_rescue:
                gray_small = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (24, 16), interpolation=cv2.INTER_AREA).astype(np.int16)
                if last_fp is not None:
                    diff = np.abs(gray_small - last_fp)
                    if float(diff.mean()) < 1.8 and int(diff.max()) < 14:
                        skipped += 1
                        continue
                last_fp = gray_small

            scanned += 1
            run_img = ocr_eng.make_high_contrast_luma(frame) if high_accuracy_rescue else frame
            raw_boxes = ocr_eng.recognize_bgr(run_img, pass_label="Rescue" if high_accuracy_rescue else "Video")
            if raw_boxes:
                v_boxes = [OCRTextBox(b.text, VideoNormRect(b.x, b.y, b.width, b.height)) for b in raw_boxes]
                segments.append(OCRFrameSegment(sec, [b.text for b in raw_boxes], v_boxes))

        cap.release()
        return duration, w, h, segments, scanned, skipped

    @classmethod
    def scan_target_timestamps(
        cls,
        video_path: str,
        timestamps: List[float],
        high_accuracy_rescue: bool = False,
        roi: Optional[VideoNormRect] = None,
    ) -> List[OCRFrameSegment]:
        if cv2 is None or not timestamps:
            return []
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return []
        fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
        frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0
        dur = (frames / fps) if (fps > 0 and frames > 0) else 0.0
        if dur <= 0:
            cap.release()
            return []

        ocr_eng = RapidOCREngine.shared()
        r_tuple = (roi.x, roi.y, roi.width, roi.height) if roi else None
        segs: List[OCRFrameSegment] = []
        for sec in sorted(min(max(0.0, t), max(0.0, dur - 0.05)) for t in timestamps):
            cap.set(cv2.CAP_PROP_POS_MSEC, sec * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            run_img = ocr_eng.make_high_contrast_luma(frame) if high_accuracy_rescue else frame
            raw_boxes = ocr_eng.recognize_bgr(run_img, roi_top_left=r_tuple)
            if raw_boxes:
                v_boxes = [OCRTextBox(b.text, VideoNormRect(b.x, b.y, b.width, b.height)) for b in raw_boxes]
                segs.append(OCRFrameSegment(sec, [b.text for b in raw_boxes], v_boxes))
        cap.release()
        return segs

    @staticmethod
    def capture_thumbnail_b64(video_path: str, seconds: float) -> Optional[str]:
        if cv2 is None:
            return None
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return None
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, seconds) * 1000.0)
        ok, frame = cap.read()
        cap.release()
        if not ok or frame is None:
            return None
        h, w = frame.shape[:2]
        if max(w, h) > 560:
            scale = 560.0 / float(max(w, h))
            frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
        ok_enc, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 76])
        if not ok_enc:
            return None
        return base64.b64encode(buf.tobytes()).decode("ascii")


class GFXMarkerService:
    @staticmethod
    def match_profile(width: int, height: int, duration: float, preset_id: Optional[str], profiles: List[GFXReferenceProfile]):
        populated = [p for p in profiles if p.markers]
        if not populated:
            return None
        t_asp = (width / float(height)) if (width > 0 and height > 0) else 0.0
        best = None
        for prof in populated:
            dur_delta = abs(duration - prof.duration_seconds) if (duration > 0 and prof.duration_seconds > 0) else 0.0
            dur_ok = (duration <= 0 or prof.duration_seconds <= 0) or dur_delta <= 1.5
            pr_ok = bool(preset_id and prof.preset_id and preset_id.lower() == prof.preset_id.lower())
            asp_ok = (t_asp > 0 and prof.aspect_ratio > 0 and abs(t_asp - prof.aspect_ratio) <= 0.08)

            rank = 0
            use_roi = False
            if pr_ok and dur_ok:
                rank, use_roi = 4, (asp_ok or t_asp == 0)
            elif asp_ok and dur_ok:
                rank, use_roi = 3, True
            elif dur_ok:
                rank, use_roi = 2, False
            elif pr_ok:
                rank, use_roi = 1, asp_ok

            if rank > 0:
                if best is None or rank > best[1] or (rank == best[1] and dur_delta < best[2]):
                    best = (prof, rank, dur_delta, use_roi)
        return (best[0], best[3]) if best else None
