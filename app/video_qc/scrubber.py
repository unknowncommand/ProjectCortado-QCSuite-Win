from pathlib import Path
from typing import List, Optional, Tuple

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

try:
    import cv2
except ImportError:
    cv2 = None

from app.core.theme import DarkroomPalette, make_tag_label
from .models import (
    GFXMarker,
    OCRFrameSegment,
    OCRTextBox,
    SafeZoneViolation,
    VideoNormRect,
    resolve_safe_zone_profile,
    safe_zone_short_label,
)
from .services import SafeZoneService, format_timecode


class _VideoFrameCanvas(QWidget):
    """Paints decoded video frames with Safe-Zone dead zones, RapidOCR boxes, GFX Marker ROIs & drag-to-draw ROI."""

    draft_roi_changed = pyqtSignal(object)  # Optional[VideoNormRect]

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(240)
        self._pixmap: Optional[QPixmap] = None
        self._active_profile: Optional[str] = None
        self._ocr_boxes: List[OCRTextBox] = []
        self._markers: List[GFXMarker] = []
        self._draft_roi: Optional[VideoNormRect] = None
        self._is_drawing_roi: bool = False
        self._drag_start: Optional[QPointF] = None
        self._drag_curr: Optional[QPointF] = None

    def set_frame(self, pm: Optional[QPixmap]) -> None:
        self._pixmap = pm
        self.update()

    def set_overlays(
        self,
        profile: Optional[str],
        ocr_boxes: List[OCRTextBox],
        markers: List[GFXMarker],
        draft_roi: Optional[VideoNormRect],
        is_drawing_roi: bool,
    ) -> None:
        self._active_profile = profile
        self._ocr_boxes = ocr_boxes
        self._markers = markers
        self._draft_roi = draft_roi
        self._is_drawing_roi = is_drawing_roi
        self.setCursor(Qt.CursorShape.CrossCursor if is_drawing_roi else Qt.CursorShape.ArrowCursor)
        self.update()

    def _fit_rect(self) -> QRectF:
        cw, ch = float(self.width()), float(self.height())
        if not self._pixmap or self._pixmap.isNull():
            return QRectF(0, 0, cw, ch)
        pw, ph = float(self._pixmap.width()), float(self._pixmap.height())
        scale = min(cw / max(pw, 1.0), ch / max(ph, 1.0))
        w, h = pw * scale, ph * scale
        return QRectF((cw - w) * 0.5, (ch - h) * 0.5, w, h)

    def _norm_pt(self, pt: QPointF, vr: QRectF) -> Tuple[float, float]:
        nx = max(0.0, min(1.0, (pt.x() - vr.left()) / max(vr.width(), 1.0)))
        ny = max(0.0, min(1.0, (pt.y() - vr.top()) / max(vr.height(), 1.0)))
        return nx, ny

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._is_drawing_roi and event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position()
            self._drag_curr = event.position()
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._is_drawing_roi and self._drag_start is not None:
            self._drag_curr = event.position()
            vr = self._fit_rect()
            x1, y1 = self._norm_pt(self._drag_start, vr)
            x2, y2 = self._norm_pt(self._drag_curr, vr)
            rw, rh = abs(x2 - x1), abs(y2 - y1)
            if rw >= 0.015 and rh >= 0.015:
                self._draft_roi = VideoNormRect(min(x1, x2), min(y1, y2), rw, rh)
                self.draft_roi_changed.emit(self._draft_roi)
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._is_drawing_roi and event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = None
            self._drag_curr = None
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#08090D"))

        if not self._pixmap or self._pixmap.isNull():
            p.setPen(QColor(DarkroomPalette.TEXT_MUTED))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Select a video deliverable to scrub frames")
            return

        vr = self._fit_rect()
        p.drawPixmap(vr.toRect(), self._pixmap)

        # Safe-Zone Forbidden Regions
        if self._active_profile:
            regions = SafeZoneService.forbidden_regions(self._active_profile)
            fill_col = QColor(236, 61, 147, 58 if self._active_profile == "9:16 TikTok Social UI" else 40)
            stroke_pen = QPen(QColor(DarkroomPalette.SAFE_ZONE_PINK), 1.0, Qt.PenStyle.DashLine)
            for _, reg in regions:
                rr = QRectF(vr.left() + reg.x * vr.width(), vr.top() + reg.y * vr.height(), reg.width * vr.width(), reg.height * vr.height())
                p.fillRect(rr, fill_col)
                p.setPen(stroke_pen)
                p.drawRect(rr)

        # RapidOCR Text Boxes
        for box in self._ocr_boxes:
            breached = False
            if self._active_profile and box.rect.area > 0:
                breached = any(
                    (box.rect.intersection_area(reg) / box.rect.area) >= 0.08
                    for _, reg in SafeZoneService.forbidden_regions(self._active_profile)
                )
            col = QColor(DarkroomPalette.FAIL if breached else DarkroomPalette.MINT)
            p.setPen(QPen(col, 2.0 if breached else 1.2))
            p.drawRect(QRectF(vr.left() + box.rect.x * vr.width(), vr.top() + box.rect.y * vr.height(), box.rect.width * vr.width(), box.rect.height * vr.height()))

        # Saved GFX Marker ROI Boxes
        for mk in self._markers:
            if not mk.roi:
                continue
            mr = QRectF(vr.left() + mk.roi.x * vr.width(), vr.top() + mk.roi.y * vr.height(), mk.roi.width * vr.width(), mk.roi.height * vr.height())
            p.fillRect(mr, QColor(34, 211, 238, 35))
            p.setPen(QPen(QColor("#22D3EE"), 1.8))
            p.drawRect(mr)
            p.drawText(mr.topLeft() + QPointF(4, -3), f"{mk.column_letter}: {mk.column_header}")

        # Interactive Draft ROI Box
        if self._draft_roi:
            dr = QRectF(
                vr.left() + self._draft_roi.x * vr.width(),
                vr.top() + self._draft_roi.y * vr.height(),
                self._draft_roi.width * vr.width(),
                self._draft_roi.height * vr.height(),
            )
            p.fillRect(dr, QColor(250, 204, 21, 45))
            p.setPen(QPen(QColor(DarkroomPalette.CENTER_GOLD), 2.0, Qt.PenStyle.DashLine))
            p.drawRect(dr)
            p.drawText(dr.topLeft() + QPointF(4, -3), f"ROI {int(self._draft_roi.width*100)}%×{int(self._draft_roi.height*100)}%")


class VideoScrubberWidget(QWidget):
    """Darkroom #0B0C10 frame-accurate video scrubber with safe-zone selector, transport bar & ROI drawing."""

    playhead_changed = pyqtSignal(float)
    draft_roi_changed = pyqtSignal(object)

    GUIDE_MODES = [
        ("Auto", "Auto"),
        ("TikTok UI", "9:16 TikTok Social UI"),
        ("Std 9:16", "Standard 9:16 Safe Zone"),
        ("1:1 Safe", "1:1 Square Safe Zone (95% Bottom)"),
        ("Title 90%", "Broadcast Title Safe (90%)"),
        ("Off", None),
    ]

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._video_path: Optional[str] = None
        self._cap = None
        self._fps: float = 24.0
        self._duration: float = 0.0
        self._current_time: float = 0.0
        self._width: int = 0
        self._height: int = 0
        self._default_sz_profile: str = "Auto (Filename & Aspect Ratio)"
        self._ocr_timeline: List[OCRFrameSegment] = []
        self._active_markers: List[GFXMarker] = []
        self._draft_roi: Optional[VideoNormRect] = None
        self._is_drawing_roi: bool = False
        self._guide_mode_key: str = "Auto"

        self._play_timer = QTimer(self)
        self._play_timer.setInterval(42)
        self._play_timer.timeout.connect(self._on_play_tick)

        self._build_ui()

    def _build_ui(self) -> None:
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)

        # Top Floating Guide & Overlay Bar
        top = QHBoxLayout()
        top.setSpacing(4)
        self.guide_buttons = {}
        for label, _ in self.GUIDE_MODES:
            b = QPushButton(label)
            b.clicked.connect(lambda checked=False, k=label: self._set_guide_mode(k))
            self.guide_buttons[label] = b
            top.addWidget(b)
        top.addStretch(1)

        self.chk_ocr = QCheckBox("OCR Boxes")
        self.chk_ocr.setChecked(True)
        self.chk_ocr.toggled.connect(self._refresh_overlays)
        self.chk_rois = QCheckBox("ROIs")
        self.chk_rois.setChecked(True)
        self.chk_rois.toggled.connect(self._refresh_overlays)
        self.lbl_profile_tag = make_tag_label("Auto", DarkroomPalette.SAFE_ZONE_PINK)
        top.addWidget(self.chk_ocr)
        top.addWidget(self.chk_rois)
        top.addWidget(self.lbl_profile_tag)
        v.addLayout(top)

        # Video Stage Canvas
        self.canvas = _VideoFrameCanvas()
        self.canvas.draft_roi_changed.connect(self._on_canvas_draft_roi)
        v.addWidget(self.canvas, 1)

        # Darkroom Transport Bar
        tbar = QFrame()
        tbar.setStyleSheet(
            f"background-color: {DarkroomPalette.SURFACE}; border: 1px solid #272B38; border-radius: 8px;"
        )
        th = QHBoxLayout(tbar)
        th.setContentsMargins(10, 5, 10, 5)
        th.setSpacing(7)

        self.btn_play = QPushButton("▶")
        self.btn_play.setFixedWidth(30)
        self.btn_play.clicked.connect(self.toggle_play)

        self.btn_prev = QPushButton("◀|")
        self.btn_prev.setFixedWidth(30)
        self.btn_prev.setToolTip("Step Back 1 Frame")
        self.btn_prev.clicked.connect(lambda: self.step_frames(-1))

        self.btn_next = QPushButton("|▶")
        self.btn_next.setFixedWidth(30)
        self.btn_next.setToolTip("Step Forward 1 Frame")
        self.btn_next.clicked.connect(lambda: self.step_frames(1))

        self.lbl_cur_tc = QLabel("00:00.0")
        self.lbl_cur_tc.setStyleSheet("font-family: Consolas, monospace; font-weight: 700; background: transparent;")
        self.lbl_cur_tc.setFixedWidth(62)

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.sliderMoved.connect(self._on_slider_moved)

        self.lbl_dur_tc = QLabel("00:00.0")
        self.lbl_dur_tc.setStyleSheet(f"font-family: Consolas, monospace; color: {DarkroomPalette.TEXT_MUTED}; background: transparent;")
        self.lbl_dur_tc.setFixedWidth(62)

        th.addWidget(self.btn_play)
        th.addWidget(self.btn_prev)
        th.addWidget(self.btn_next)
        th.addWidget(self.lbl_cur_tc)
        th.addWidget(self.slider, 1)
        th.addWidget(self.lbl_dur_tc)
        v.addWidget(tbar)

        self._set_guide_mode("Auto")

    def load_video(
        self,
        video_path: Optional[str],
        width: int,
        height: int,
        default_sz_profile: str,
        ocr_timeline: List[OCRFrameSegment],
        active_markers: List[GFXMarker],
    ) -> None:
        self._play_timer.stop()
        self.btn_play.setText("▶")
        self._default_sz_profile = default_sz_profile
        self._ocr_timeline = ocr_timeline
        self._active_markers = active_markers
        self._draft_roi = None

        if video_path != self._video_path:
            if self._cap is not None:
                self._cap.release()
                self._cap = None
            self._video_path = video_path
            self._current_time = 0.0
            self._duration = 0.0
            self._width = width
            self._height = height
            if video_path and cv2 is not None and Path(video_path).is_file():
                cap = cv2.VideoCapture(video_path)
                if cap.isOpened():
                    self._cap = cap
                    self._fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
                    fc = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0
                    self._duration = (fc / self._fps) if (self._fps > 0 and fc > 0) else 0.0
                    self._width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or width)
                    self._height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or height)

        self.lbl_dur_tc.setText(format_timecode(self._duration))
        self.seek_to(0.0)

    def set_drawing_roi(self, active: bool) -> None:
        self._is_drawing_roi = active
        self._refresh_overlays()

    def clear_draft_roi(self) -> None:
        self._draft_roi = None
        self.draft_roi_changed.emit(None)
        self._refresh_overlays()

    def _on_canvas_draft_roi(self, rect) -> None:
        self._draft_roi = rect
        self.draft_roi_changed.emit(rect)

    def toggle_play(self) -> None:
        if self._play_timer.isActive():
            self._play_timer.stop()
            self.btn_play.setText("▶")
        else:
            if self._duration > 0 and self._current_time >= self._duration - 0.05:
                self.seek_to(0.0)
            self._play_timer.start()
            self.btn_play.setText("❚❚")

    def _on_play_tick(self) -> None:
        nxt = self._current_time + 0.042
        if self._duration > 0 and nxt >= self._duration:
            self._play_timer.stop()
            self.btn_play.setText("▶")
            self.seek_to(self._duration)
            return
        self.seek_to(nxt)

    def step_frames(self, delta: int) -> None:
        self._play_timer.stop()
        self.btn_play.setText("▶")
        step_sec = delta / max(self._fps, 1.0)
        self.seek_to(self._current_time + step_sec)

    def seek_to(self, seconds: float) -> None:
        clamped = max(0.0, min(seconds, self._duration) if self._duration > 0 else seconds)
        self._current_time = clamped
        self.lbl_cur_tc.setText(format_timecode(clamped))
        self.slider.blockSignals(True)
        if self._duration > 0:
            self.slider.setValue(int(round((clamped / self._duration) * 1000)))
        else:
            self.slider.setValue(0)
        self.slider.blockSignals(False)

        if self._cap is not None and cv2 is not None:
            self._cap.set(cv2.CAP_PROP_POS_MSEC, clamped * 1000.0)
            ok, frame = self._cap.read()
            if ok and frame is not None:
                rgb = frame[:, :, ::-1].copy()
                h, w, ch = rgb.shape
                qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888)
                self.canvas.set_frame(QPixmap.fromImage(qimg))
        else:
            self.canvas.set_frame(None)

        self._refresh_overlays()
        self.playhead_changed.emit(clamped)

    def _on_slider_moved(self, val: int) -> None:
        self._play_timer.stop()
        self.btn_play.setText("▶")
        if self._duration > 0:
            self.seek_to((val / 1000.0) * self._duration)

    def _set_guide_mode(self, key: str) -> None:
        self._guide_mode_key = key
        for k, b in self.guide_buttons.items():
            b.setProperty("accent", k == key)
            b.style().polish(b)
        self._refresh_overlays()

    def _resolved_profile(self) -> Optional[str]:
        mapped = dict(self.GUIDE_MODES).get(self._guide_mode_key, "Auto")
        if mapped is None:
            return None
        if mapped == "Auto":
            fn = Path(self._video_path).name if self._video_path else ""
            return resolve_safe_zone_profile(self._default_sz_profile, self._width, self._height, fn)
        return mapped

    def _refresh_overlays(self) -> None:
        prof = self._resolved_profile()
        self.lbl_profile_tag.setText(safe_zone_short_label(prof) if prof else "Off")

        boxes: List[OCRTextBox] = []
        if self.chk_ocr.isChecked() and self._ocr_timeline:
            cands = [s for s in self._ocr_timeline if s.boxes and abs(s.timestamp - self._current_time) <= 0.6]
            if cands:
                boxes = min(cands, key=lambda s: abs(s.timestamp - self._current_time)).boxes

        vis_markers: List[GFXMarker] = []
        if self.chk_rois.isChecked() and self._active_markers:
            vis_markers = [
                m for m in self._active_markers
                if m.roi and abs(m.timestamp - self._current_time) <= max(0.6, m.window_seconds + 0.35)
            ]

        self.canvas.set_overlays(prof, boxes, vis_markers, self._draft_roi, self._is_drawing_roi)
