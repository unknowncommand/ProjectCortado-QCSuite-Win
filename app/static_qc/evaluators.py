import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageOps

try:
    import cv2
except ImportError:
    cv2 = None

from app.core.ocr_engine import OCRBox
from app.core.paths import resource_path
from .models import (
    LockupCenteringReport,
    LockupCenteringSettings,
    LockupPhaseCenteringResult,
    NormRect,
    PSDInspectionReport,
    SafeZoneGuide,
    SafeZoneReport,
    SafeZoneSettings,
    SafeZoneViolation,
    SourceReference,
    TechMetadata,
    WorkOrderItem,
)
from .psd_inspector import PSDDeepInspector


class ImageTechInspector:
    """Cross-platform image metadata, BGR array loader, ROI cropper, and visual similarity comparator."""

    @staticmethod
    def inspect(path: str) -> TechMetadata:
        p = Path(path)
        ext = p.suffix.lstrip(".").upper()
        try:
            file_size = os.path.getsize(path)
        except OSError:
            file_size = 0

        if ext in ("PSD", "PSB"):
            hdr = PSDDeepInspector.inspect_header(path)
            if not hdr:
                return TechMetadata(file_size, ext, None, None, None, None, "Corrupt or unreadable PSD", False)
            has_preview = False
            try:
                with Image.open(path) as im:
                    has_preview = im.size[0] > 0 and im.size[1] > 0
            except Exception:
                has_preview = False
            return TechMetadata(
                file_size_bytes=file_size,
                actual_extension=ext,
                width=hdr["width"],
                height=hdr["height"],
                color_mode=hdr["color_mode"],
                bit_depth=hdr["bit_depth"],
                format_detail=hdr["format_detail"],
                has_preview_image=has_preview,
            )

        try:
            with Image.open(path) as im:
                im_t = ImageOps.exif_transpose(im)
                w, h = im_t.size
                mode = im_t.mode
                cm = "CMYK" if mode == "CMYK" else ("Grayscale" if mode in ("L", "LA", "1") else "RGB")
                depth = 16 if mode in ("I;16", "I;16B", "I;16L") else 8
                return TechMetadata(
                    file_size_bytes=file_size,
                    actual_extension=ext,
                    width=w,
                    height=h,
                    color_mode=cm,
                    bit_depth=depth,
                    format_detail=ext or (im.format or "Image"),
                    has_preview_image=True,
                )
        except Exception:
            return TechMetadata(file_size, ext, None, None, None, None, "Unreadable Image", False)

    @staticmethod
    def load_bgr(path: str, max_pixel_size: Optional[int] = 2600) -> Optional[np.ndarray]:
        """Loads an image (JPG, PNG, TIFF, WebP, or PSD composite) into an OpenCV BGR ndarray."""
        try:
            with Image.open(path) as im:
                im_t = ImageOps.exif_transpose(im)
                if max_pixel_size and max(im_t.size) > max_pixel_size:
                    im_t.thumbnail((max_pixel_size, max_pixel_size), Image.Resampling.LANCZOS)
                rgb = im_t.convert("RGB")
                arr = np.asarray(rgb, dtype=np.uint8)
                # RGB -> BGR
                return arr[:, :, ::-1].copy()
        except Exception:
            return None

    @staticmethod
    def make_jpeg_data_uri(path: str, max_pixel_size: int = 760, quality: int = 78) -> Optional[str]:
        import base64
        import io
        try:
            with Image.open(path) as im:
                im_t = ImageOps.exif_transpose(im)
                if max(im_t.size) > max_pixel_size:
                    im_t.thumbnail((max_pixel_size, max_pixel_size), Image.Resampling.LANCZOS)
                rgb = im_t.convert("RGB")
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=quality)
                b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                return f"data:image/jpeg;base64,{b64}"
        except Exception:
            return None

    @staticmethod
    def compute_visual_similarity(bgr_a: np.ndarray, bgr_b: np.ndarray) -> Optional[float]:
        """Computes normalized visual similarity (0..1, 1 = identical) between Source & Final artwork."""
        if bgr_a is None or bgr_b is None or bgr_a.size == 0 or bgr_b.size == 0:
            return None
        try:
            if cv2 is not None:
                a_small = cv2.resize(bgr_a, (160, 160), interpolation=cv2.INTER_AREA)
                b_small = cv2.resize(bgr_b, (160, 160), interpolation=cv2.INTER_AREA)
                # Combine spatial gradient correlation + HSV color histogram correlation
                g_a = cv2.cvtColor(a_small, cv2.COLOR_BGR2GRAY).astype(np.float32)
                g_b = cv2.cvtColor(b_small, cv2.COLOR_BGR2GRAY).astype(np.float32)
                g_a = (g_a - g_a.mean()) / (g_a.std() + 1e-5)
                g_b = (g_b - g_b.mean()) / (g_b.std() + 1e-5)
                spatial_corr = float(np.clip(np.mean(g_a * g_b), -1.0, 1.0))
                spatial_sim = (spatial_corr + 1.0) * 0.5

                hsv_a = cv2.cvtColor(a_small, cv2.COLOR_BGR2HSV)
                hsv_b = cv2.cvtColor(b_small, cv2.COLOR_BGR2HSV)
                hist_a = cv2.calcHist([hsv_a], [0, 1], None, [24, 24], [0, 180, 0, 256])
                hist_b = cv2.calcHist([hsv_b], [0, 1], None, [24, 24], [0, 180, 0, 256])
                cv2.normalize(hist_a, hist_a, 0, 1, cv2.NORM_MINMAX)
                cv2.normalize(hist_b, hist_b, 0, 1, cv2.NORM_MINMAX)
                hist_corr = float(cv2.compareHist(hist_a, hist_b, cv2.HISTCMP_CORREL))
                hist_sim = max(0.0, min(1.0, (hist_corr + 1.0) * 0.5))

                return 0.65 * spatial_sim + 0.35 * hist_sim
            return None
        except Exception:
            return None


class SafeZoneEvaluator:
    """Built-in & custom safe-zone guide analyzer and OCR bounding-box evaluator."""

    @staticmethod
    def built_in_guides() -> List[SafeZoneGuide]:
        ref_dir = resource_path("resources", "ReferenceSafeZones")

        def ref_img(name: str) -> Optional[str]:
            p = ref_dir / name
            return str(p) if p.is_file() else None

        return [
            SafeZoneGuide(
                id="11111111-1080-1350-0000-000000000001",
                name="1080×1350 Type Safety (4:5)",
                width=1080,
                height=1350,
                left_px=38,
                right_px=38,
                top_px=38,
                bottom_px=37,
                mask_style="Rectangular Margins",
                custom_image_path=ref_img("1080x1350_safe.jpg"),
                is_enabled=True,
                is_built_in=True,
            ),
            SafeZoneGuide(
                id="11111111-1080-1920-0000-000000000002",
                name="1080×1920 Safety Area (9:16)",
                width=1080,
                height=1920,
                left_px=64,
                right_px=64,
                top_px=150,
                bottom_px=150,
                mask_style="Rectangular Margins",
                custom_image_path=ref_img("1080x1920_safe.jpg"),
                is_enabled=True,
                is_built_in=True,
            ),
            SafeZoneGuide(
                id="11111111-2000-3000-0000-000000000003",
                name="2000×3000 Type Safety (2:3)",
                width=2000,
                height=3000,
                left_px=74,
                right_px=74,
                top_px=74,
                bottom_px=74,
                mask_style="Rectangular Margins",
                custom_image_path=ref_img("2000x3000_safe.jpg"),
                is_enabled=True,
                is_built_in=True,
            ),
            SafeZoneGuide(
                id="11111111-3000-3000-0000-000000000004",
                name="3000×3000 Type Safety (1:1)",
                width=3000,
                height=3000,
                left_px=120,
                right_px=120,
                top_px=120,
                bottom_px=120,
                mask_style="Rectangular Margins",
                custom_image_path=ref_img("3000x3000_safe.jpg"),
                is_enabled=True,
                is_built_in=True,
            ),
            SafeZoneGuide(
                id="11111111-3840-2160-0000-000000000005",
                name="3840×2160 Type Safety (16:9)",
                width=3840,
                height=2160,
                left_px=102,
                right_px=102,
                top_px=102,
                bottom_px=102,
                mask_style="Rectangular Margins",
                custom_image_path=ref_img("3840x2160_safe.jpg"),
                is_enabled=True,
                is_built_in=True,
            ),
        ]

    @staticmethod
    def analyze_custom_guide_image(path: str, custom_name: Optional[str] = None, filename_keyword: str = "") -> Optional[SafeZoneGuide]:
        try:
            with Image.open(path) as im:
                im_t = ImageOps.exif_transpose(im)
                full_w, full_h = im_t.size
                if full_w <= 16 or full_h <= 16:
                    return None
                rgba = im_t.convert("RGBA")
                rgba.thumbnail((1024, 1024), Image.Resampling.BILINEAR)
                bw, bh = rgba.size
                arr = np.asarray(rgba, dtype=np.uint8)
        except Exception:
            return None

        is_alpha = int(arr[bh // 2, bw // 2, 3]) < 128

        def is_safe(x: int, y: int) -> bool:
            if is_alpha:
                return int(arr[y, x, 3]) < 128
            return int(arr[y, x, 0]) + int(arr[y, x, 1]) + int(arr[y, x, 2]) < 48

        mid_y, mid_x = bh // 2, bw // 2
        lb = 0
        while lb < bw and not is_safe(lb, mid_y):
            lb += 1
        rb = bw - 1
        while rb > lb and not is_safe(rb, mid_y):
            rb -= 1
        tb = 0
        while tb < bh and not is_safe(mid_x, tb):
            tb += 1
        bb = bh - 1
        while bb > tb and not is_safe(mid_x, bb):
            bb -= 1

        sx = full_w / float(bw)
        sy = full_h / float(bh)
        if lb < rb and tb < bb:
            l_px = int(round(lb * sx))
            r_px = int(round((bw - 1 - rb) * sx))
            t_px = int(round(tb * sy))
            b_px = int(round((bh - 1 - bb) * sy))
        else:
            l_px = r_px = t_px = b_px = 0

        resolved_name = (custom_name or "").strip() or Path(path).stem
        return SafeZoneGuide(
            name=resolved_name,
            width=full_w,
            height=full_h,
            left_px=l_px,
            right_px=r_px,
            top_px=t_px,
            bottom_px=b_px,
            filename_keyword=filename_keyword,
            mask_style="Transparent PNG Overlay" if is_alpha else "Black-Interior Image",
            custom_image_path=str(Path(path).resolve()),
            is_enabled=True,
            is_built_in=False,
        )

    @staticmethod
    def matching_guide(width: int, height: int, filename: str, deliverable: str, guides: List[SafeZoneGuide]) -> Optional[SafeZoneGuide]:
        haystack = f"{filename} {deliverable}".lower()
        matches = []
        for g in guides:
            if not g.is_enabled or g.width != width or g.height != height:
                continue
            kw = g.filename_keyword.strip().lower()
            if kw and kw not in haystack:
                continue
            matches.append(g)
        if not matches:
            return None
        matches.sort(key=lambda g: (not bool(g.filename_keyword.strip()), g.is_built_in, g.name))
        return matches[0]

    @staticmethod
    def evaluate(
        boxes: List[OCRBox],
        asset_width: int,
        asset_height: int,
        guide: SafeZoneGuide,
        tolerance_px: int,
    ) -> SafeZoneReport:
        w = float(max(asset_width, 1))
        h = float(max(asset_height, 1))
        tol = float(max(0, tolerance_px))

        safe_left = float(guide.left_px) - tol
        safe_right = w - float(guide.right_px) + tol
        safe_top = float(guide.top_px) - tol
        safe_bottom = h - float(guide.bottom_px) + tol

        unsafe_mask = None
        if guide.mask_style != "Rectangular Margins" and guide.custom_image_path and Path(guide.custom_image_path).is_file():
            try:
                with Image.open(guide.custom_image_path) as im:
                    rgba = ImageOps.exif_transpose(im).convert("RGBA")
                    rgba.thumbnail((320, 320), Image.Resampling.BILINEAR)
                    arr = np.asarray(rgba, dtype=np.uint8)
                    if guide.mask_style == "Transparent PNG Overlay":
                        unsafe_mask = arr[:, :, 3] >= 128
                    else:
                        unsafe_mask = (arr[:, :, 0].astype(int) + arr[:, :, 1].astype(int) + arr[:, :, 2].astype(int)) >= 48
            except Exception:
                unsafe_mask = None

        violations: List[SafeZoneViolation] = []
        for box in boxes:
            trimmed = box.text.strip()
            if not trimmed:
                continue
            min_x = box.x * w
            max_x = (box.x + box.width) * w
            min_y = box.y * h
            max_y = (box.y + box.height) * h

            breached: List[str] = []
            max_intr = 0

            def check_edges() -> None:
                nonlocal max_intr
                if guide.left_px > 0 and min_x < safe_left:
                    d = int(round(float(guide.left_px) - min_x))
                    if d > 0:
                        breached.append(f"Left ({d} px)")
                        max_intr = max(max_intr, d)
                if guide.right_px > 0 and max_x > safe_right:
                    d = int(round(max_x - (w - float(guide.right_px))))
                    if d > 0:
                        breached.append(f"Right ({d} px)")
                        max_intr = max(max_intr, d)
                if guide.top_px > 0 and min_y < safe_top:
                    d = int(round(float(guide.top_px) - min_y))
                    if d > 0:
                        breached.append(f"Top ({d} px)")
                        max_intr = max(max_intr, d)
                if guide.bottom_px > 0 and max_y > safe_bottom:
                    d = int(round(max_y - (h - float(guide.bottom_px))))
                    if d > 0:
                        breached.append(f"Bottom ({d} px)")
                        max_intr = max(max_intr, d)

            if unsafe_mask is not None:
                mh, mw = unsafe_mask.shape
                nx0 = max(0.0, min(1.0, (min_x + tol) / w))
                nx1 = max(0.0, min(1.0, (max_x - tol) / w))
                ny0 = max(0.0, min(1.0, (min_y + tol) / h))
                ny1 = max(0.0, min(1.0, (max_y - tol) / h))
                if nx1 > nx0 and ny1 > ny0:
                    xs = np.linspace(nx0 * (mw - 1), nx1 * (mw - 1), 7).round().astype(int)
                    ys = np.linspace(ny0 * (mh - 1), ny1 * (mh - 1), 5).round().astype(int)
                    grid = unsafe_mask[np.ix_(ys, xs)]
                    overlap = float(grid.mean())
                    if overlap > 0.04:
                        check_edges()
                        if not breached:
                            pct = int(round(overlap * 100.0))
                            breached.append(f"Custom Mask Zone ({pct}% overlap)")
                            max_intr = max(1, int(round(min(max_x - min_x, max_y - min_y) * overlap)))
            else:
                check_edges()

            if breached:
                violations.append(
                    SafeZoneViolation(
                        text=trimmed,
                        rect=NormRect(box.x, box.y, box.width, box.height),
                        breached_edges=breached,
                        max_intrusion_px=max_intr,
                    )
                )

        return SafeZoneReport(
            guide_id=guide.id,
            guide_name=guide.name,
            guide_resolution=guide.resolution_key,
            left_px=guide.left_px,
            right_px=guide.right_px,
            top_px=guide.top_px,
            bottom_px=guide.bottom_px,
            mask_style=guide.mask_style,
            custom_image_path=guide.custom_image_path,
            checked_box_count=len(boxes),
            violations=violations,
        )


class LockupCenteringEvaluator:
    """Horizontal centering evaluator for bottom CTA + Prime/Amazon Prime logo lockup on non-16:9 deliverables."""

    IGNORED_LAYER_KWS = (
        "background", "backdrop", "vignette", "gradient", "grad", "guide",
        "safe", "safety", "grid", "keyart", "key art", "artwork", "photo",
        "matte", "frame", "border", "bleed", "template", "mask",
    )

    @classmethod
    def evaluate(
        cls,
        asset_path: str,
        asset_width: int,
        asset_height: int,
        item: WorkOrderItem,
        psd_report: Optional[PSDInspectionReport],
        ocr_boxes: List[OCRBox],
        source_ref: Optional[SourceReference],
        settings: LockupCenteringSettings,
    ) -> Optional[LockupCenteringReport]:
        if not settings.is_enabled or asset_width <= 16 or asset_height <= 16:
            return None

        if settings.skip_sixteen_by_nine:
            ratio = asset_width / float(max(asset_height, 1))
            tag = f"{item.deliverable} {Path(asset_path).name}".lower()
            if ratio >= 1.70 or "16x9" in tag or "16_9" in tag:
                return LockupCenteringReport("Skipped (16:9 aspect ratio)", settings.tolerance_px, settings.bottom_band_fraction, [])

        cta_roi = next((r for r in (source_ref.roi_regions if source_ref else []) if r.role == "CTA / Copy"), None)

        if psd_report and psd_report.layers:
            psd_res = cls._eval_psd(psd_report, asset_width, asset_height, item.detected_campaign_phase, cta_roi, settings)
            if psd_res:
                return LockupCenteringReport(None, settings.tolerance_px, settings.bottom_band_fraction, psd_res)

        raster_res = cls._eval_raster(asset_path, asset_width, asset_height, ocr_boxes, cta_roi, settings)
        return LockupCenteringReport(None, settings.tolerance_px, settings.bottom_band_fraction, [raster_res] if raster_res else [])

    @classmethod
    def _eval_psd(
        cls,
        psd: PSDInspectionReport,
        aw: int,
        ah: int,
        row_phase: str,
        cta_roi,
        settings: LockupCenteringSettings,
    ) -> List[LockupPhaseCenteringResult]:
        band_min_y = max(0.50, cta_roi.rect.y - 0.04) if cta_roi else (1.0 - settings.bottom_band_fraction)
        band_max_y = min(1.0, cta_roi.rect.y + cta_roi.rect.height + 0.04) if cta_roi else 1.0

        cands = []
        for l in psd.layers:
            if l.kind in ("Group", "Adjustment") or not l.bounds:
                continue
            b = l.bounds
            if not (0.004 < b.width < 0.86 and 0.004 < b.height < 0.45):
                continue
            mid_y = b.y + b.height * 0.5
            if not (band_min_y <= mid_y <= band_max_y):
                continue
            low_path = l.full_path.lower()
            if any(k in low_path for k in cls.IGNORED_LAYER_KWS):
                continue
            if l.kind == "Pixel" and b.width > 0.72:
                continue
            cands.append(l)

        if not cands:
            return []

        def build_res(label: str, pool) -> Optional[LockupPhaseCenteringResult]:
            rects = [x.bounds for x in pool if x.bounds]
            if not rects:
                return None
            min_x = min(r.x for r in rects)
            max_x = max(r.x + r.width for r in rects)
            min_y = min(r.y for r in rects)
            max_y = max(r.y + r.height for r in rects)
            sw, sh = max(0.0, max_x - min_x), max(0.0, max_y - min_y)
            if sw <= 0.01 or sh <= 0.005:
                return None
            mid_x = (min_x + max_x) * 0.5
            off_norm = mid_x - 0.5
            off_px = int(round(off_norm * aw))
            passed = abs(off_px) <= settings.tolerance_px
            return LockupPhaseCenteringResult(
                phase_label=label,
                method="PSD Layer Bounds",
                bounds=NormRect(min_x, min_y, sw, sh),
                asset_width=aw,
                asset_height=ah,
                offset_px=off_px,
                offset_percent=off_norm * 100.0,
                passed=passed,
                matched_layer_names=[x.full_path for x in pool],
                note=None if passed else f"Combined width of {len(pool)} bottom lockup layer(s) is off-center by {abs(off_px)} px (tolerance ±{settings.tolerance_px} px).",
            )

        if psd.all_ctas.is_all_ctas:
            pre_l = [l for l in cands if l.cta_phase == "PRE Only"]
            post_l = [l for l in cands if l.cta_phase == "POST Only"]
            shared = [l for l in cands if l.cta_phase is None and l.effective_visible]
            out: List[LockupPhaseCenteringResult] = []
            if pre_l and row_phase in ("Any Phase", "FINAL Only", "PRE Only"):
                r = build_res("PRE Lockup", pre_l + shared)
                if r:
                    out.append(r)
            if post_l and row_phase in ("Any Phase", "FINAL Only", "POST Only"):
                r = build_res("POST Lockup", post_l + shared)
                if r:
                    out.append(r)
            if out:
                return out

        vis = [l for l in cands if l.effective_visible]
        if not vis:
            return []
        r = build_res("Bottom Lockup", vis)
        return [r] if r else []

    @classmethod
    def _eval_raster(
        cls,
        asset_path: str,
        aw: int,
        ah: int,
        ocr_boxes: List[OCRBox],
        cta_roi,
        settings: LockupCenteringSettings,
    ) -> Optional[LockupPhaseCenteringResult]:
        band_min_y = max(0.50, cta_roi.rect.y - 0.03) if cta_roi else (1.0 - settings.bottom_band_fraction)
        band_max_y = min(0.99, cta_roi.rect.y + cta_roi.rect.height + 0.03) if cta_roi else 0.99
        min_x_lim = max(0.02, cta_roi.rect.x - 0.06) if cta_roi else 0.04
        max_x_lim = min(0.98, cta_roi.rect.x + cta_roi.rect.width + 0.06) if cta_roi else 0.96

        bottom_rects: List[NormRect] = []
        for b in ocr_boxes:
            mid_y = b.y + b.height * 0.5
            mid_x = b.x + b.width * 0.5
            if band_min_y <= mid_y <= band_max_y and min_x_lim <= mid_x <= max_x_lim and b.width < 0.85 and b.height < 0.25:
                bottom_rects.append(NormRect(b.x, b.y, b.width, b.height))

        ocr_union = cls._union(bottom_rects)

        if ocr_union:
            ink_min_y = max(band_min_y, ocr_union.y - 0.022)
            ink_max_y = min(0.99, ocr_union.y + ocr_union.height + 0.028)
        else:
            ink_min_y = max(band_min_y, 1.0 - min(settings.bottom_band_fraction, 0.16))
            ink_max_y = 0.985

        ink_rect: Optional[NormRect] = None
        ink_too_wide = False
        if settings.expand_with_pixel_ink:
            bgr = ImageTechInspector.load_bgr(asset_path, max_pixel_size=960)
            if bgr is not None:
                det = cls._detect_bottom_ink(bgr, min_x_lim, max_x_lim, ink_min_y, ink_max_y, ocr_union)
                if det:
                    if det.width > 0.86:
                        ink_too_wide = True
                    else:
                        ink_rect = det

        if ocr_union and ink_rect:
            final_rect = cls._union([ocr_union, ink_rect])
            method = "RapidOCR + Pixel Ink"
        elif ocr_union:
            final_rect = ocr_union
            method = "RapidOCR Bounds"
        elif ink_rect:
            final_rect = ink_rect
            method = "Bottom-Band Pixel Ink"
        else:
            if ink_too_wide:
                fb = NormRect(min_x_lim, ink_min_y, max_x_lim - min_x_lim, max(0.04, ink_max_y - ink_min_y))
                return LockupPhaseCenteringResult(
                    "Bottom Lockup", "Bottom-Band Pixel Ink", fb, aw, ah, 0, 0.0, True, True,
                    note="Bright background spans bottom band — verify alignment visually against the 50% centerline.",
                )
            return None

        if not final_rect or final_rect.width <= 0.02:
            return None

        mid_x = final_rect.x + final_rect.width * 0.5
        off_norm = mid_x - 0.5
        off_px = int(round(off_norm * aw))
        passed = abs(off_px) <= settings.tolerance_px
        return LockupPhaseCenteringResult(
            phase_label="Bottom Lockup",
            method=method,
            bounds=final_rect,
            asset_width=aw,
            asset_height=ah,
            offset_px=off_px,
            offset_percent=off_norm * 100.0,
            passed=passed,
            note=None if passed else f"Measured bottom lockup midpoint is {abs(off_px)} px {'left' if off_px < 0 else 'right'} of center (tolerance ±{settings.tolerance_px} px).",
        )

    @staticmethod
    def _detect_bottom_ink(
        bgr: np.ndarray,
        min_x_norm: float,
        max_x_norm: float,
        min_y_norm: float,
        max_y_norm: float,
        anchor_ocr: Optional[NormRect],
    ) -> Optional[NormRect]:
        h, w = bgr.shape[:2]
        x0 = max(0, min(w - 1, int(min_x_norm * w)))
        x1 = max(x0 + 1, min(w, int(max_x_norm * w)))
        y0 = max(0, min(h - 1, int(min_y_norm * h)))
        y1 = max(y0 + 1, min(h, int(max_y_norm * h)))
        band = bgr[y0:y1, x0:x1]
        bh, bw = band.shape[:2]
        if bw < 16 or bh < 8:
            return None

        b_ch = band[:, :, 0].astype(np.int16)
        g_ch = band[:, :, 1].astype(np.int16)
        r_ch = band[:, :, 2].astype(np.int16)
        max_ch = np.maximum(r_ch, np.maximum(g_ch, b_ch))
        p75 = int(np.percentile(max_ch, 75))
        bright_thresh = max(150, min(230, p75 + 65))

        is_bright = max_ch > bright_thresh
        is_prime_blue = (b_ch > 155) & ((b_ch - r_ch) > 70)
        active = is_bright | is_prime_blue

        col_counts = active.sum(axis=0)
        min_px_col = max(2, int(round(bh * 0.025)))
        max_gap = max(8, int(round(w * 0.065)))

        clusters = []
        in_run = False
        start_c = last_c = gap = 0
        for c in range(bw):
            if col_counts[c] >= min_px_col:
                if not in_run:
                    in_run = True
                    start_c = c
                last_c = c
                gap = 0
            elif in_run:
                gap += 1
                if gap > max_gap:
                    sub = active[:, start_c : last_c + 1]
                    ys = np.where(sub.any(axis=1))[0]
                    if len(ys) > 0:
                        clusters.append((start_c, last_c, int(ys.min()), int(ys.max()), int(sub.sum())))
                    in_run = False
        if in_run:
            sub = active[:, start_c : last_c + 1]
            ys = np.where(sub.any(axis=1))[0]
            if len(ys) > 0:
                clusters.append((start_c, last_c, int(ys.min()), int(ys.max()), int(sub.sum())))

        if not clusters:
            return None

        if anchor_ocr:
            ocr_s = int(round((anchor_ocr.x - 0.05) * w)) - x0
            ocr_e = int(round((anchor_ocr.x + anchor_ocr.width + 0.05) * w)) - x0
            anchored = [cl for cl in clusters if cl[1] >= ocr_s and cl[0] <= ocr_e]
            if anchored:
                chosen = (
                    min(c[0] for c in anchored),
                    max(c[1] for c in anchored),
                    min(c[2] for c in anchored),
                    max(c[3] for c in anchored),
                    sum(c[4] for c in anchored),
                )
            else:
                chosen = max(clusters, key=lambda c: c[4])
        else:
            chosen = max(clusters, key=lambda c: c[4])

        nx = (x0 + chosen[0]) / float(w)
        nw = (chosen[1] - chosen[0] + 1) / float(w)
        ny = (y0 + chosen[2]) / float(h)
        nh = (chosen[3] - chosen[2] + 1) / float(h)
        return NormRect(nx, ny, nw, nh) if nw >= 0.04 else None

    @staticmethod
    def _union(rects: List[NormRect]) -> Optional[NormRect]:
        if not rects:
            return None
        x0 = min(r.x for r in rects)
        y0 = min(r.y for r in rects)
        x1 = max(r.x + r.width for r in rects)
        y1 = max(r.y + r.height for r in rects)
        return NormRect(x0, y0, max(0.0, x1 - x0), max(0.0, y1 - y0))
