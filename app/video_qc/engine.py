import csv
import io
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from app.core.diff_engine import LocaleUtilities
from .models import (
    EncodingPreset,
    ExpectedField,
    ExpectedFileEntry,
    ExpectedScriptRow,
    FieldVerificationResult,
    GFXMarker,
    GFXReferenceProfile,
    OCRFrameSegment,
    SpecCheckResult,
    SubtitleCue,
    SubtitleCueResult,
    SubtitleFile,
    VideoNormRect,
    VideoQCItem,
    VOLanguageResult,
)
from .services import (
    SUPPORTED_VIDEO_EXTS,
    EPRPresetParser,
    GFXMarkerService,
    SafeZoneService,
    SubtitleService,
    TechSpecVerifier,
    TextMatcher,
    VideoOCRService,
    VOLanguageService,
    format_timecode,
    parse_revision_stem,
)


def parse_canonical_rel_path(raw_path: str) -> Tuple[str, int]:
    norm = raw_path.replace("\\", "/")
    p = Path(norm)
    ext = p.suffix.lstrip(".").lower()
    without_ext = str(p.with_suffix("")) if ext in SUPPORTED_VIDEO_EXTS else norm
    p2 = Path(without_ext)
    parent = str(p2.parent).replace("\\", "/")
    canon_stem, rev = parse_revision_stem(p2.name)
    if parent in ("", "."):
        return canon_stem, rev
    return f"{parent.lower()}/{canon_stem}", rev


class VideoQCEngine:
    @staticmethod
    def collect_videos(folder_path: str) -> List[str]:
        root = Path(folder_path)
        if not root.is_dir():
            return []
        found: List[str] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for fn in filenames:
                if fn.startswith("."):
                    continue
                if Path(fn).suffix.lstrip(".").lower() in SUPPORTED_VIDEO_EXTS:
                    found.append(str(Path(dirpath) / fn))
        found.sort(key=lambda x: VideoQCEngine.relative_display_path(x, folder_path).lower())
        return found

    @staticmethod
    def relative_display_path(file_path: str, root_folder: str) -> str:
        try:
            return str(Path(file_path).resolve().relative_to(Path(root_folder).resolve())).replace("\\", "/")
        except Exception:
            return Path(file_path).name

    @classmethod
    def build_preflight_queue(
        cls,
        video_folder: Optional[str],
        rows_by_locale: Dict[str, ExpectedScriptRow],
        expected_files: List[ExpectedFileEntry],
        use_manifest: bool,
        has_manifest_vo_col: bool,
        presets: List[EncodingPreset],
        subtitles: List[SubtitleFile],
        enable_specs: bool,
        enable_subs: bool,
        check_unexp_subs: bool,
        enable_vo: bool,
        enable_sz: bool,
    ) -> Tuple[List[VideoQCItem], str]:
        known_locales = list(rows_by_locale.keys())

        if use_manifest and expected_files:
            if not video_folder or not Path(video_folder).is_dir():
                items: List[VideoQCItem] = []
                for entry in expected_files:
                    loc = LocaleUtilities.match_locale(Path(entry.raw_name), None, known_locales) if known_locales else LocaleUtilities.extract_locale_from_filename(Path(entry.raw_name))
                    pr = EPRPresetParser.match_preset(entry.raw_name, None, presets) if enable_specs else None
                    sub = SubtitleService.match_subtitle_file(loc, entry.raw_name, subtitles) if (enable_subs and entry.expects_subtitles) else None
                    exp_vo = entry.expects_vo if has_manifest_vo_col else (enable_vo and loc is not None)
                    items.append(
                        VideoQCItem(
                            locale_code=loc,
                            video_path=None,
                            filename=entry.raw_name,
                            expected_row=rows_by_locale.get(loc) if loc else None,
                            expected_manifest_entry=entry,
                            expects_subtitles=entry.expects_subtitles,
                            expects_vo=exp_vo,
                            matched_subtitle_file=sub,
                            matched_preset=pr,
                            status_label="MISSING FILE",
                        )
                    )
                return items, f"Loaded {len(expected_files)} expected files · {len(rows_by_locale)} language rows."

            videos = cls.collect_videos(video_folder)
            cands = []
            for vpath in videos:
                rel_low = cls.relative_display_path(vpath, video_folder).lower()
                p = Path(vpath)
                c_stem, rev = parse_revision_stem(p.stem.lower())
                c_rel, _ = parse_canonical_rel_path(rel_low)
                cands.append({
                    "path": vpath,
                    "rel_low": rel_low,
                    "fn_low": p.name.lower(),
                    "stem_low": p.stem.lower(),
                    "canon_stem": c_stem,
                    "canon_rel": c_rel,
                    "rev": rev,
                })
            cands.sort(key=lambda c: (-c["rev"], c["rel_low"]))

            resolved: Dict[int, str] = {}
            matched_paths: Set[str] = set()
            matched_stems: Set[str] = set()

            def claim(cand: dict, idx: int) -> None:
                resolved[idx] = cand["path"]
                matched_paths.add(cand["path"])
                matched_stems.add(cand["canon_stem"])

            for idx, entry in enumerate(expected_files):
                e_stem, _ = parse_revision_stem(entry.normalized_stem)
                e_rel, _ = parse_canonical_rel_path(entry.raw_name)
                if "/" in entry.raw_name:
                    hit = next((c for c in cands if c["path"] not in matched_paths and c["canon_rel"] == e_rel), None)
                    if hit:
                        claim(hit, idx)
                        continue
                hit = next((c for c in cands if c["path"] not in matched_paths and c["canon_stem"] == e_stem), None)
                if hit:
                    claim(hit, idx)

            built: List[VideoQCItem] = []
            for idx, entry in enumerate(expected_files):
                vpath = resolved.get(idx)
                if vpath:
                    disp = cls.relative_display_path(vpath, video_folder)
                    pr = EPRPresetParser.match_preset(vpath, video_folder, presets) if enable_specs else None
                    loc = LocaleUtilities.match_locale(Path(vpath), Path(video_folder), known_locales) if known_locales else LocaleUtilities.extract_locale_from_filename(Path(vpath))
                    row = rows_by_locale.get(loc) if loc else None
                    sub = SubtitleService.match_subtitle_file(loc, vpath, subtitles) if (enable_subs and entry.expects_subtitles) else None
                    exp_vo = entry.expects_vo if has_manifest_vo_col else (enable_vo and loc is not None)
                    built.append(
                        VideoQCItem(
                            locale_code=loc,
                            video_path=vpath,
                            filename=disp,
                            expected_row=row,
                            expected_manifest_entry=entry,
                            expects_subtitles=entry.expects_subtitles,
                            expects_vo=exp_vo,
                            matched_subtitle_file=sub,
                            matched_preset=pr,
                            status_label="PENDING",
                        )
                    )
                else:
                    loc = LocaleUtilities.match_locale(Path(entry.raw_name), None, known_locales) if known_locales else LocaleUtilities.extract_locale_from_filename(Path(entry.raw_name))
                    pr = EPRPresetParser.match_preset(entry.raw_name, None, presets) if enable_specs else None
                    exp_vo = entry.expects_vo if has_manifest_vo_col else (enable_vo and loc is not None)
                    built.append(
                        VideoQCItem(
                            locale_code=loc,
                            video_path=None,
                            filename=entry.raw_name,
                            expected_row=rows_by_locale.get(loc) if loc else None,
                            expected_manifest_entry=entry,
                            expects_subtitles=entry.expects_subtitles,
                            expects_vo=exp_vo,
                            matched_preset=pr,
                            status_label="MISSING FILE",
                        )
                    )

            for c in cands:
                if c["path"] in matched_paths or c["canon_stem"] in matched_stems:
                    continue
                pr = EPRPresetParser.match_preset(c["path"], video_folder, presets) if enable_specs else None
                loc = LocaleUtilities.match_locale(Path(c["path"]), Path(video_folder), known_locales) if known_locales else LocaleUtilities.extract_locale_from_filename(Path(c["path"]))
                built.append(
                    VideoQCItem(
                        locale_code=loc,
                        video_path=c["path"],
                        filename=cls.relative_display_path(c["path"], video_folder),
                        expected_row=rows_by_locale.get(loc) if loc else None,
                        matched_preset=pr,
                        status_label="NOT IN LIST",
                    )
                )

            found_c = sum(1 for it in built if it.expected_manifest_entry and it.video_path)
            miss_c = sum(1 for it in built if it.status_label == "MISSING FILE")
            extra_c = sum(1 for it in built if it.status_label == "NOT IN LIST")
            return built, f"Manifest: {found_c}/{len(expected_files)} found · {miss_c} missing · {extra_c} extra"

        # Standard (non-manifest) mode
        if not video_folder or not Path(video_folder).is_dir():
            if rows_by_locale:
                items = [
                    VideoQCItem(locale_code=loc, video_path=None, filename=f"No video matched for {loc}", expected_row=row, expects_vo=enable_vo, status_label="MISSING FILE")
                    for loc, row in sorted(rows_by_locale.items())
                ]
                return items, f"Loaded {len(rows_by_locale)} language rows · {len(presets)} presets ready. Pick a video folder."
            return [], f"{len(presets)} presets preloaded. Pick an Excel script and/or video folder."

        videos = cls.collect_videos(video_folder)
        matched_locs: Set[str] = set()
        built = []
        for vpath in videos:
            disp = cls.relative_display_path(vpath, video_folder)
            pr = EPRPresetParser.match_preset(vpath, video_folder, presets) if enable_specs else None
            loc = LocaleUtilities.match_locale(Path(vpath), Path(video_folder), known_locales) if known_locales else LocaleUtilities.extract_locale_from_filename(Path(vpath))
            exp_vo = enable_vo and (loc is not None)
            if loc and loc in rows_by_locale:
                matched_locs.add(loc)
                built.append(VideoQCItem(loc, vpath, disp, expected_row=rows_by_locale[loc], expects_vo=exp_vo, matched_preset=pr, status_label="PENDING"))
            elif not rows_by_locale and (pr is not None or exp_vo or enable_sz):
                built.append(VideoQCItem(loc, vpath, disp, expected_row=None, expects_vo=exp_vo, matched_preset=pr, status_label="PENDING"))
            else:
                built.append(VideoQCItem(loc, vpath, disp, expected_row=None, expects_vo=False, matched_preset=pr, status_label="ORPHAN FILE"))

        for loc in sorted(rows_by_locale.keys()):
            if loc not in matched_locs:
                built.append(VideoQCItem(loc, None, f"Missing delivery for {loc}", expected_row=rows_by_locale[loc], expects_vo=enable_vo, status_label="MISSING FILE"))

        ready_c = sum(1 for it in built if it.video_path and it.status_label == "PENDING")
        return built, f"Pre-flight: {ready_c} ready · {len(presets)} presets loaded."

    @classmethod
    def process_single_item(
        cls,
        item: VideoQCItem,
        all_rows: Dict[str, ExpectedScriptRow],
        all_subtitles: List[SubtitleFile],
        sample_interval: float,
        pass_threshold: float,
        review_threshold: float,
        run_specs: bool,
        bitrate_tol: float,
        run_subs: bool,
        run_unexp_subs: bool,
        restrict_subs_bottom: bool,
        run_vo: bool,
        whisper_model_path: Optional[str],
        vo_min_conf: float,
        run_sz: bool,
        sz_profile: str,
        fail_on_sz: bool,
        run_loudness: bool,
        fallback_lufs: Optional[float],
        fallback_peak: Optional[float],
        marker_profiles: List[GFXReferenceProfile],
        strict_marker_only: bool,
        marker_fallback_full: bool,
        cancel_flag: Optional[Callable[[], bool]] = None,
    ) -> VideoQCItem:
        import time
        t0 = time.time()
        if not item.video_path or not Path(item.video_path).is_file():
            return item

        vpath = item.video_path
        specs: List[SpecCheckResult] = []
        if run_specs and item.matched_preset:
            specs = TechSpecVerifier.verify(vpath, item.matched_preset, run_loudness, fallback_lufs, fallback_peak, bitrate_tol)

        vo_res: Optional[VOLanguageResult] = None
        if run_vo and item.expects_vo and item.locale_code:
            vo_res = VOLanguageService.detect_language(vpath, item.locale_code, whisper_model_path, vo_min_conf)

        all_segments: List[OCRFrameSegment] = []
        full_frame_times: List[float] = []
        scanned = 0
        skipped = 0
        dur, vw, vh = VideoOCRService.load_video_metadata(vpath)
        ocr_status: Optional[str] = None

        # Branch 3: Graphics OCR
        if item.expected_row:
            row = item.expected_row
            matched_ref = GFXMarkerService.match_profile(vw, vh, dur, item.matched_preset.id if item.matched_preset else None, marker_profiles)
            best_matches: List[Tuple[float, str, Optional[float]]] = [(0.0, "", None)] * len(row.fields)

            if matched_ref:
                prof, use_roi = matched_ref
                mode_tag = "Marker-Only" if strict_marker_only else ("ROI" if use_roi else "Timestamps")
                item.matched_reference_profile_name = f"{prof.name} ({mode_tag})"
                markers_by_col = {}
                for mk in prof.markers:
                    markers_by_col.setdefault(mk.column_letter.upper(), []).append(mk)

                for idx, fld in enumerate(row.fields):
                    col_mks = markers_by_col.get(fld.id.upper(), [])
                    if not col_mks:
                        continue
                    f_segs: List[OCRFrameSegment] = []
                    for mk in col_mks:
                        times = cls._marker_times(mk, dur)
                        eff_roi = mk.roi if use_roi else None
                        if eff_roi is None:
                            full_frame_times.extend(times)
                        segs = VideoOCRService.scan_target_timestamps(vpath, times, False, eff_roi)
                        f_segs.extend(segs)
                        all_segments.extend(segs)
                        scanned += len(times)
                    sc, m_txt, m_ts = TextMatcher.best_match(fld.expected_text, row.locale_code, f_segs)
                    if sc < pass_threshold:
                        for mk in col_mks:
                            times = cls._marker_times(mk, dur)
                            eff_roi = mk.roi if use_roi else None
                            r_segs = VideoOCRService.scan_target_timestamps(vpath, times, True, eff_roi)
                            f_segs.extend(r_segs)
                            all_segments.extend(r_segs)
                            scanned += len(times)
                        sc2, m_txt2, m_ts2 = TextMatcher.best_match(fld.expected_text, row.locale_code, f_segs)
                        if sc2 > sc:
                            sc, m_txt, m_ts = sc2, m_txt2, m_ts2
                    best_matches[idx] = (sc, m_txt, m_ts)

                if strict_marker_only:
                    for idx, fld in enumerate(row.fields):
                        if best_matches[idx][0] == 0.0:
                            best_matches[idx] = TextMatcher.best_match(fld.expected_text, row.locale_code, all_segments)
                elif marker_fallback_full and any(m[0] < pass_threshold for m in best_matches):
                    _, _, _, f_segs, f_sc, f_sk = VideoOCRService.scan_video(vpath, sample_interval, False, cancel_flag)
                    all_segments.extend(f_segs)
                    full_frame_times.extend(s.timestamp for s in f_segs)
                    scanned += f_sc
                    skipped += f_sk
                    for idx, fld in enumerate(row.fields):
                        if best_matches[idx][0] < pass_threshold:
                            sc2, m2, t2 = TextMatcher.best_match(fld.expected_text, row.locale_code, all_segments)
                            if sc2 > best_matches[idx][0]:
                                best_matches[idx] = (sc2, m2, t2)
            else:
                dur, vw, vh, p1_segs, sc1, sk1 = VideoOCRService.scan_video(vpath, sample_interval, False, cancel_flag)
                all_segments.extend(p1_segs)
                scanned += sc1
                skipped += sk1
                best_matches = [TextMatcher.best_match(f.expected_text, row.locale_code, all_segments) for f in row.fields]

                if any(m[0] < pass_threshold for m in best_matches):
                    _, _, _, r_segs, sc2, _ = VideoOCRService.scan_video(vpath, sample_interval, True, cancel_flag)
                    all_segments.extend(r_segs)
                    scanned += sc2
                    for idx, fld in enumerate(row.fields):
                        if best_matches[idx][0] < pass_threshold:
                            resc = TextMatcher.best_match(fld.expected_text, row.locale_code, all_segments)
                            if resc[0] > best_matches[idx][0]:
                                best_matches[idx] = resc
                full_frame_times = [s.timestamp for s in all_segments]

            f_results: List[FieldVerificationResult] = []
            for idx, fld in enumerate(row.fields):
                sc, m_txt, m_ts = best_matches[idx]
                fst = "PASS" if sc >= pass_threshold else ("REVIEW" if sc >= review_threshold else "FAIL")
                thumb = VideoOCRService.capture_thumbnail_b64(vpath, m_ts) if m_ts is not None else None
                f_results.append(FieldVerificationResult(fld.column_header, fld.expected_text, m_txt, sc, m_ts, fst, thumb))

            item.field_results = f_results
            item.overall_score = (sum(f.score for f in f_results) / float(len(f_results))) if f_results else 0.0
            if all(f.status == "PASS" for f in f_results):
                ocr_status = "PASS"
            elif any(f.status == "FAIL" for f in f_results):
                leak = TextMatcher.detect_wrong_language_leak(row.locale_code, all_rows, all_segments)
                ocr_status = f"LEAK: {leak[0]}" if leak else "OCR FAIL"
            else:
                ocr_status = "REVIEW"
        elif run_sz:
            dur, vw, vh, sweep, sc1, sk1 = VideoOCRService.scan_video(vpath, sample_interval, False, cancel_flag)
            all_segments.extend(sweep)
            full_frame_times = [s.timestamp for s in sweep]
            scanned += sc1
            skipped += sk1

        # Branch 4: Burned-In Subtitles & Unexpected Subtitles
        has_sub_fail = False
        has_sub_rev = False
        unexp_subs_label: Optional[str] = None
        sub_roi = VideoOCRService.SUBTITLE_BOTTOM_BAND_ROI if restrict_subs_bottom else None

        if run_subs and item.expects_subtitles:
            sub_file = item.matched_subtitle_file
            if sub_file and sub_file.cues:
                t_loc = item.locale_code or sub_file.locale_code or "en-US"
                norm_cues, offset_app = SubtitleService.normalize_cue_timestamps(sub_file.cues, dur)
                item.subtitle_time_offset_applied = offset_app
                missing_mids = [c.midpoint for c in norm_cues if not any(abs(et - c.midpoint) <= 0.25 for et in full_frame_times)]
                if missing_mids:
                    c_segs = VideoOCRService.scan_target_timestamps(vpath, missing_mids, False, sub_roi)
                    all_segments.extend(c_segs)
                    scanned += len(missing_mids)

                cue_matches = [cls._match_sub_cue(c, t_loc, all_segments, pass_threshold) for c in norm_cues]
                rescue_idxs = [i for i, m in enumerate(cue_matches) if m[0] < pass_threshold]
                if rescue_idxs:
                    r_times = [norm_cues[i].midpoint for i in rescue_idxs]
                    r_segs = VideoOCRService.scan_target_timestamps(vpath, r_times, True, None)
                    all_segments.extend(r_segs)
                    scanned += len(r_times)
                    for i in rescue_idxs:
                        resc = cls._match_sub_cue(norm_cues[i], t_loc, all_segments, pass_threshold)
                        if resc[0] > cue_matches[i][0]:
                            cue_matches[i] = resc

                sub_res: List[SubtitleCueResult] = []
                for idx, cue in enumerate(norm_cues):
                    sc, m_txt, m_ts = cue_matches[idx]
                    cst = "PASS" if sc >= pass_threshold else ("REVIEW" if sc >= review_threshold else "FAIL")
                    if cst == "FAIL":
                        has_sub_fail = True
                    elif cst == "REVIEW":
                        has_sub_rev = True
                    thumb = VideoOCRService.capture_thumbnail_b64(vpath, m_ts if m_ts is not None else cue.midpoint) if cst != "PASS" else None
                    sub_res.append(SubtitleCueResult(cue.index, cue.start_time, cue.end_time, cue.text, m_txt, sc, m_ts, cst, thumb))
                item.subtitle_results = sub_res
            else:
                has_sub_fail = True
        elif run_subs and run_unexp_subs and not item.expects_subtitles and all_subtitles:
            prim_sub = SubtitleService.match_subtitle_file(item.locale_code, vpath, all_subtitles)
            probe_sub = prim_sub or all_subtitles[0]
            if probe_sub.cues:
                norm_p, _ = SubtitleService.normalize_cue_timestamps(probe_sub.cues, dur)
                step = max(1, len(norm_p) // 8)
                p_times = [c.midpoint for c in norm_p[::step]][:8]
                uncov = [t for t in p_times if not any(abs(et - t) <= 0.35 for et in full_frame_times)]
                if uncov:
                    all_segments.extend(VideoOCRService.scan_target_timestamps(vpath, uncov, False, sub_roi))
                    scanned += len(uncov)
            if all_segments:
                ordered_subs = ([prim_sub] + [s for s in all_subtitles if s.id != prim_sub.id]) if prim_sub else all_subtitles
                det = cls._detect_unexpected_subs(vpath, dur, ordered_subs, item.expected_row.fields if item.expected_row else [], all_segments)
                if det:
                    item.unexpected_subtitle_file, item.unexpected_subtitle_hits = det
                    unexp_subs_label = "UNEXPECTED SUBS"

        # Branch 5: Safe Zone Check
        has_sz_fail = False
        has_sz_rev = False
        if run_sz and all_segments:
            res_prof, sz_viols = SafeZoneService.evaluate(all_segments, vpath, vw, vh, sz_profile, item.locale_code or "en-US")
            item.safe_zone_profile_used = res_prof
            item.safe_zone_violations = sz_viols
            if sz_viols:
                if fail_on_sz:
                    has_sz_fail = True
                else:
                    has_sz_rev = True

        item.duration_seconds = dur
        item.video_width = vw
        item.video_height = vh
        item.ocr_timeline = sorted(all_segments, key=lambda s: s.timestamp)
        item.frames_scanned = scanned
        item.frames_skipped = skipped
        item.spec_results = specs
        item.vo_result = vo_res

        has_spec_fail = any(s.status == "FAIL" for s in specs)
        vo_mismatch = (vo_res and vo_res.status == "MISMATCH")
        vo_rev = (vo_res and vo_res.status in ("REVIEW", "ERROR"))

        if ocr_status and (ocr_status.startswith("LEAK:") or ocr_status == "OCR FAIL"):
            item.status_label = ocr_status
        elif unexp_subs_label:
            item.status_label = unexp_subs_label
        elif has_sub_fail:
            item.status_label = "SUB FAIL"
        elif vo_mismatch and vo_res:
            item.status_label = f"VO: {(vo_res.detected_language or '?').upper()}"
        elif has_spec_fail:
            item.status_label = "SPEC FAIL"
        elif has_sz_fail:
            item.status_label = "SAFE ZONE"
        elif ocr_status == "REVIEW" or has_sub_rev or vo_rev or has_sz_rev:
            item.status_label = "REVIEW"
        else:
            item.status_label = "PASS"

        st = os.stat(vpath)
        item.scanned_file_mtime = st.st_mtime
        item.scanned_file_size = st.st_size
        item.is_file_modified_on_disk = False
        item.processing_time = time.time() - t0
        return item

    @staticmethod
    def _marker_times(marker: GFXMarker, duration: float) -> List[float]:
        mx = max(0.0, duration - 0.05)
        c = min(max(0.0, marker.timestamp), mx)
        if marker.window_seconds < 0.05:
            return [c]
        raw = [max(0.0, c - marker.window_seconds), c, min(mx, c + marker.window_seconds)]
        uniq: List[float] = []
        for t in raw:
            if not any(abs(u - t) < 0.04 for u in uniq):
                uniq.append(t)
        return uniq

    @staticmethod
    def _match_sub_cue(cue: SubtitleCue, locale: str, segs: List[OCRFrameSegment], pass_thresh: float) -> Tuple[float, str, Optional[float]]:
        local_w = [s for s in segs if (cue.start_time - 2.5) <= s.timestamp <= (cue.end_time + 2.5)]
        lm = TextMatcher.best_match(cue.text, locale, local_w)
        if lm[0] >= pass_thresh:
            return lm
        gm = TextMatcher.best_match(cue.text, locale, segs)
        return gm if gm[0] > lm[0] else lm

    @classmethod
    def _detect_unexpected_subs(
        cls,
        vpath: str,
        dur: float,
        cands: List[SubtitleFile],
        exp_gfx: List[ExpectedField],
        segs: List[OCRFrameSegment],
    ) -> Optional[Tuple[SubtitleFile, List[SubtitleCueResult]]]:
        best_file = None
        best_hits = []
        for sub in cands:
            if not sub.cues:
                continue
            loc = sub.locale_code or "en-US"
            min_ch = 3 if LocaleUtilities.is_cjk_or_non_spaced(loc) else 6
            norm_gfx = [TextMatcher.normalize(f.expected_text, loc) for f in exp_gfx if len(TextMatcher.normalize(f.expected_text, loc)) >= 3]
            norm_cues, _ = SubtitleService.normalize_cue_timestamps(sub.cues, dur)
            hits = []
            for cue in norm_cues[:14]:
                nc = TextMatcher.normalize(cue.text, loc)
                if len(nc) < min_ch:
                    continue
                if any(nc in ng or (len(ng) >= 4 and ng in nc) for ng in norm_gfx):
                    continue
                sc, m_txt, m_ts = cls._match_sub_cue(cue, loc, segs, 0.85)
                if sc >= 0.85:
                    hits.append((cue, sc, m_txt, m_ts))
            if len(hits) >= 2 or (hits and hits[0][1] >= 0.92 and len(TextMatcher.normalize(hits[0][0].text, loc)) >= 8):
                if len(hits) > len(best_hits):
                    best_file = sub
                    best_hits = hits
        if not best_file or not best_hits:
            return None
        res_cues = [
            SubtitleCueResult(c.index, c.start_time, c.end_time, c.text, mt, sc, mts, "FAIL", VideoOCRService.capture_thumbnail_b64(vpath, mts if mts is not None else c.midpoint) if idx < 5 else None)
            for idx, (c, sc, mt, mts) in enumerate(best_hits)
        ]
        return best_file, res_cues

    @staticmethod
    def generate_csv_bytes(items: List[VideoQCItem]) -> bytes:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Filename", "Locale", "Preset", "Status", "ReviewerNote", "ExpectsVO", "VOStatus", "DetectedVO", "VOConfidence", "ExpectsSubs", "SubtitleFile", "SubStatus", "SpecStatus", "SafeZoneStatus", "OCRScore", "Column", "ExpectedText", "BestOCRMatch", "FieldScore", "Timestamp"])
        for it in items:
            base = [
                it.filename,
                it.locale_code or "",
                it.matched_preset.id if it.matched_preset else "",
                it.status_label,
                it.manual_approval_note,
                "Yes" if it.expects_vo else "No",
                it.vo_result.status if it.vo_result else "",
                it.vo_result.detected_language or "" if it.vo_result else "",
                f"{int(round(it.vo_result.confidence*100))}%" if (it.vo_result and it.vo_result.confidence > 0) else "",
                "Yes" if it.expects_subtitles else "No",
                it.matched_subtitle_file.filename if it.matched_subtitle_file else "",
                f"{it.subtitle_pass_count}/{len(it.subtitle_results)}" if it.subtitle_results else "",
                "FAIL" if it.spec_fail_count > 0 else ("PASS" if it.spec_results else ""),
                f"BREACH ({it.active_safe_zone_violations_count})" if it.active_safe_zone_violations_count > 0 else ("PASS" if it.safe_zone_profile_used else ""),
                f"{it.overall_score*100:.1f}%" if it.field_results else "",
            ]
            if not it.field_results:
                w.writerow(base + ["", "", "", "", ""])
            else:
                for f in it.field_results:
                    w.writerow(base + [f.column_header, f.expected_text, f.best_ocr_match, f"{f.score*100:.1f}%", format_timecode(f.timestamp) if f.timestamp is not None else ""])
        return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")

    @staticmethod
    def generate_html_bytes(items: List[VideoQCItem], excel_name: Optional[str], folder_name: Optional[str]) -> bytes:
        def esc(s: str) -> str:
            return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

        pass_c = sum(1 for i in items if i.status_label == "PASS")
        iss_c = sum(1 for i in items if i.is_issue)
        cards: List[str] = []
        for it in items:
            cls = "pass" if it.status_label == "PASS" else ("miss" if it.status_label in ("MISSING FILE", "ORPHAN FILE", "NOT IN LIST") else "fail")
            f_html = ""
            for f in it.field_results:
                img = f'<img class="th" src="data:image/jpeg;base64,{f.thumbnail_jpeg_b64}">' if f.thumbnail_jpeg_b64 else ""
                f_html += f'<div class="fc"><div><strong>{esc(f.column_header)}</strong> ({int(round(f.score*100))}%)<br><small>Expected:</small> {esc(f.expected_text)}<br><small>OCR:</small> {esc(f.best_ocr_match)}</div>{img}</div>'
            cards.append(f'<div class="item" data-iss="{1 if it.is_issue else 0}" data-p="{1 if it.status_label=="PASS" else 0}" data-q="{esc((it.filename+" "+(it.locale_code or "")).lower())}"><div class="ih"><span class="b b-{cls}">{esc(it.status_label)}</span> <strong>{esc(it.filename)}</strong></div><div class="ib">{f_html}</div></div>')

        html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Project Cortado - QC Suite — Video QC Report</title>
        <style>body{{margin:0;background:#0f1115;color:#eceff4;font-family:"Segoe UI",sans-serif}}.wrap{{max-width:1200px;margin:0 auto;padding:24px}}
        .kpis{{display:flex;gap:12px;margin:16px 0}}.kpi{{background:#181b22;border:1px solid #2c3340;border-radius:10px;padding:12px 16px}}
        .item{{background:#181b22;border:1px solid #2c3340;border-radius:10px;margin-bottom:14px;overflow:hidden}}.ih{{padding:12px 16px;background:#1f242e}}
        .ib{{padding:12px 16px}}.fc{{display:flex;justify-content:space-between;gap:12px;background:#1f242e;padding:10px;border-radius:8px;margin-bottom:8px}}
        .th{{width:190px;border-radius:6px}}.b{{padding:3px 8px;border-radius:999px;font-size:11px;font-weight:700}}
        .b-pass{{background:rgba(34,197,94,.2);color:#22c55e}}.b-fail{{background:rgba(239,68,68,.2);color:#ef4444}}.b-miss{{background:rgba(168,85,247,.2);color:#a855f7}}
        </style></head><body><div class="wrap"><h1>Project Cortado - QC Suite — Video QC Report</h1>
        <div style="color:#98a2b3">Generated {esc(datetime.now().strftime("%b %d, %Y %I:%M %p"))} · Script: {esc(excel_name or "None")} · Folder: {esc(folder_name or "None")}</div>
        <div class="kpis"><div class="kpi">Total: <strong>{len(items)}</strong></div><div class="kpi">Passed: <strong style="color:#22c55e">{pass_c}</strong></div><div class="kpi">Issues: <strong style="color:#ef4444">{iss_c}</strong></div></div>
        {''.join(cards)}</div></body></html>"""
        return html.encode("utf-8")
