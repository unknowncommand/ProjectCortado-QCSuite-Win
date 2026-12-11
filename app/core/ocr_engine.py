import threading
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np

try:
    import cv2
except ImportError:
    cv2 = None

try:
    from rapidocr_onnxruntime import RapidOCR
except ImportError:
    RapidOCR = None


@dataclass
class OCRBox:
    """Unified OCR text box using TOP-LEFT normalized coordinates (x, y, width, height in 0..1)."""
    text: str
    confidence: float
    x: float
    y: float
    width: float
    height: float
    source_pass: str = "Raw"
    alternates: List[str] = field(default_factory=list)

    @property
    def all_candidates(self) -> List[str]:
        return [self.text] + self.alternates

    @property
    def area(self) -> float:
        return max(0.0, self.width) * max(0.0, self.height)

    def intersection_area(self, other_x: float, other_y: float, other_w: float, other_h: float) -> float:
        ix1 = max(self.x, other_x)
        iy1 = max(self.y, other_y)
        ix2 = min(self.x + self.width, other_x + other_w)
        iy2 = min(self.y + self.height, other_y + other_h)
        if ix2 <= ix1 or iy2 <= iy1:
            return 0.0
        return (ix2 - ix1) * (iy2 - iy1)


class RapidOCREngine:
    """Thread-safe offline RapidOCR (ONNX Runtime) singleton with 3-pass preprocessing & ROI back-projection."""

    _instance: Optional["RapidOCREngine"] = None
    _init_lock = threading.Lock()

    def __init__(self) -> None:
        self._run_lock = threading.Lock()
        self._engine = None
        self._error: Optional[str] = None
        if RapidOCR is None:
            self._error = "rapidocr-onnxruntime is not installed. Run: pip install rapidocr-onnxruntime"
        else:
            try:
                self._engine = RapidOCR()
            except Exception as exc:
                self._error = f"RapidOCR failed to initialize: {exc}"

    @classmethod
    def shared(cls) -> "RapidOCREngine":
        with cls._init_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @property
    def is_available(self) -> bool:
        return self._engine is not None

    @property
    def error_message(self) -> Optional[str]:
        return self._error

    def recognize_bgr(
        self,
        bgr_image: np.ndarray,
        pass_label: str = "Raw",
        roi_top_left: Optional[Tuple[float, float, float, float]] = None,
        min_confidence: float = 0.20,
    ) -> List[OCRBox]:
        """Runs RapidOCR on a BGR numpy image, optionally cropping a top-left normalized ROI (x, y, w, h)."""
        if self._engine is None or bgr_image is None or bgr_image.size == 0:
            return []

        h_full, w_full = bgr_image.shape[:2]
        if h_full < 4 or w_full < 4:
            return []

        eff_x, eff_y, eff_w, eff_h = 0.0, 0.0, 1.0, 1.0
        target = bgr_image

        if roi_top_left is not None:
            rx, ry, rw, rh = roi_top_left
            x0 = max(0, min(w_full - 2, int(round(rx * w_full))))
            y0 = max(0, min(h_full - 2, int(round(ry * h_full))))
            x1 = max(x0 + 2, min(w_full, int(round((rx + rw) * w_full))))
            y1 = max(y0 + 2, min(h_full, int(round((ry + rh) * h_full))))
            target = bgr_image[y0:y1, x0:x1]
            eff_x = x0 / float(w_full)
            eff_y = y0 / float(h_full)
            eff_w = (x1 - x0) / float(w_full)
            eff_h = (y1 - y0) / float(h_full)

        th, tw = target.shape[:2]
        if th < 4 or tw < 4:
            return []

        # Upscale very small ROI crops so RapidOCR's detector reads small branding/CTAs cleanly
        scale = 1.0
        run_img = target
        if cv2 is not None and min(tw, th) < 120:
            scale = min(3.0, 160.0 / max(1.0, float(min(tw, th))))
            run_img = cv2.resize(target, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        rh_img, rw_img = run_img.shape[:2]

        with self._run_lock:
            try:
                result, _ = self._engine(run_img)
            except Exception:
                return []

        if not result:
            return []

        boxes: List[OCRBox] = []
        for entry in result:
            if not entry or len(entry) < 3:
                continue
            poly, text, conf = entry[0], str(entry[1] or "").strip(), float(entry[2] or 0.0)
            if not text or conf < min_confidence:
                continue

            xs = [float(pt[0]) for pt in poly]
            ys = [float(pt[1]) for pt in poly]
            lx = max(0.0, min(1.0, min(xs) / float(rw_img)))
            ly = max(0.0, min(1.0, min(ys) / float(rh_img)))
            lw = max(0.0, min(1.0 - lx, (max(xs) - min(xs)) / float(rw_img)))
            lh = max(0.0, min(1.0 - ly, (max(ys) - min(ys)) / float(rh_img)))

            full_x = max(0.0, min(1.0, eff_x + lx * eff_w))
            full_y = max(0.0, min(1.0, eff_y + ly * eff_h))
            full_w = max(0.0, min(1.0 - full_x, lw * eff_w))
            full_h = max(0.0, min(1.0 - full_y, lh * eff_h))

            boxes.append(
                OCRBox(
                    text=text,
                    confidence=conf,
                    x=full_x,
                    y=full_y,
                    width=full_w,
                    height=full_h,
                    source_pass=pass_label,
                )
            )

        # Sort reading order top-to-bottom, left-to-right
        boxes.sort(key=lambda b: (round(b.y / 0.025), b.x))
        return boxes

    @staticmethod
    def make_high_contrast_luma(bgr_image: np.ndarray) -> np.ndarray:
        """Pass 2: High-contrast grayscale luminance + unsharp mask (mirrors CoreImage Pass 2)."""
        if cv2 is None:
            return bgr_image
        gray = cv2.cvtColor(bgr_image, cv2.COLOR_BGR2GRAY)
        # Increase contrast ~1.55x around midpoint 128 + slight brightness lift
        contrasted = cv2.convertScaleAbs(gray, alpha=1.55, beta=-62)
        blurred = cv2.GaussianBlur(contrasted, (0, 0), sigmaX=1.6)
        sharpened = cv2.addWeighted(contrasted, 1.9, blurred, -0.9, 0)
        return cv2.cvtColor(sharpened, cv2.COLOR_GRAY2BGR)

    @staticmethod
    def make_inverted_contrast_luma(bgr_image: np.ndarray) -> np.ndarray:
        """Pass 3: Inverted polarity + high-contrast luma (mirrors CoreImage Pass 3)."""
        if cv2 is None:
            return bgr_image
        inverted = cv2.bitwise_not(bgr_image)
        gray = cv2.cvtColor(inverted, cv2.COLOR_BGR2GRAY)
        contrasted = cv2.convertScaleAbs(gray, alpha=1.48, beta=-58)
        return cv2.cvtColor(contrasted, cv2.COLOR_GRAY2BGR)
