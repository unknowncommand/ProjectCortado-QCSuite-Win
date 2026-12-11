from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.core.ocr_engine import RapidOCREngine
from app.core.theme import DARKROOM_QSS, DarkroomPalette
from .evaluators import ImageTechInspector, SafeZoneEvaluator
from .models import (
    CopyColumnCheck,
    LockupCenteringSettings,
    NormRect,
    ParsedWorkbook,
    QCAssetResult,
    SafeZoneGuide,
    SafeZoneSettings,
    SourceReference,
    SourceROIRegion,
    SpecialInstructionRule,
)
from .xlsx_parser import default_copy_column_checks


class CopyColumnsDialog(QDialog):
    """Configure extra Excel copy columns (Taglines, PRE CTA, POST CTA, Pedigree) from Work Order or MTT - CTA."""

    def __init__(self, workbook: Optional[ParsedWorkbook], checks: List[CopyColumnCheck], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Excel Copy Columns to Verify")
        self.resize(900, 580)
        self.setStyleSheet(DARKROOM_QSS)
        self.workbook = workbook
        self.checks = list(checks)

        root = QVBoxLayout(self)
        hdr = QHBoxLayout()
        title_box = QVBoxLayout()
        t = QLabel("Excel Copy Columns to Verify")
        t.setStyleSheet("font-size: 16px; font-weight: 700;")
        s = QLabel("Choose which Work Order or MTT - CTA columns are verified on All, PRE, POST, or FINAL deliverables.")
        s.setStyleSheet(f"color: {DarkroomPalette.TEXT_SECONDARY}; font-size: 11px;")
        title_box.addWidget(t)
        title_box.addWidget(s)
        hdr.addLayout(title_box, 1)

        btn_auto = QPushButton("Auto-Detect Columns")
        btn_auto.setEnabled(workbook is not None)
        btn_auto.clicked.connect(self._auto_detect)
        hdr.addWidget(btn_auto)
        root.addLayout(hdr)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left pane: configured checks
        left = QWidget()
        lv = QVBoxLayout(left)
        top_row = QHBoxLayout()
        self.lbl_count = QLabel()
        self.lbl_count.setStyleSheet("font-weight: 700;")
        top_row.addWidget(self.lbl_count)
        top_row.addStretch(1)
        b_on = QPushButton("All On")
        b_off = QPushButton("All Off")
        b_del = QPushButton("Remove Selected")
        b_on.clicked.connect(lambda: self._set_all(True))
        b_off.clicked.connect(lambda: self._set_all(False))
        b_del.clicked.connect(self._delete_selected)
        top_row.addWidget(b_on)
        top_row.addWidget(b_off)
        top_row.addWidget(b_del)
        lv.addLayout(top_row)

        self.list_widget = QListWidget()
        self.list_widget.itemChanged.connect(self._on_item_checked)
        lv.addWidget(self.list_widget, 1)
        splitter.addWidget(left)

        # Right pane: add new column check
        right = QGroupBox("Add Excel Column Check")
        rf = QFormLayout(right)

        self.cb_tab = QComboBox()
        self.cb_tab.addItems(["Work Order Tab", "MTT - CTA Tab"])
        self.cb_tab.currentTextChanged.connect(self._reload_columns)

        self.cb_col = QComboBox()
        self.cb_col.currentTextChanged.connect(self._infer_defaults)

        self.ed_label = QLineEdit()
        self.cb_role = QComboBox()
        self.cb_role.addItems(["Tagline", "CTA", "Main Title", "Pedigree / Talent", "Custom Copy"])
        self.cb_phase = QComboBox()
        self.cb_phase.addItems(["Any Phase", "PRE Only", "POST Only", "FINAL Only"])
        self.cb_sev = QComboBox()
        self.cb_sev.addItems(["WARN", "FAIL", "INFO"])
        self.chk_pipe = QCheckBox("Split on '|' divider (recommended for CTAs)")
        self.chk_pipe.setChecked(True)

        rf.addRow("Source Tab:", self.cb_tab)
        rf.addRow("Excel Column:", self.cb_col)
        rf.addRow("Display Label:", self.ed_label)
        rf.addRow("Copy Role:", self.cb_role)
        rf.addRow("Campaign Phase:", self.cb_phase)
        rf.addRow("Severity:", self.cb_sev)
        rf.addRow("", self.chk_pipe)

        btn_add = QPushButton("Add Column Check")
        btn_add.setProperty("accent", True)
        btn_add.setEnabled(workbook is not None)
        btn_add.clicked.connect(self._add_check)
        rf.addRow(btn_add)

        splitter.addWidget(right)
        splitter.setSizes([520, 360])
        root.addWidget(splitter, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        btn_done = QPushButton("Done")
        btn_done.setProperty("accent", True)
        btn_done.clicked.connect(self.accept)
        footer.addWidget(btn_done)
        root.addLayout(footer)

        self._reload_columns()
        self._refresh_list()

    def _reload_columns(self) -> None:
        self.cb_col.clear()
        if not self.workbook:
            return
        cols = self.workbook.work_order_column_headers if self.cb_tab.currentText() == "Work Order Tab" else self.workbook.mtt_column_headers
        self.cb_col.addItems(cols)

    def _infer_defaults(self, col: str) -> None:
        self.ed_label.setText(col)
        low = col.lower()
        if "tagline" in low:
            self.cb_role.setCurrentText("Tagline")
            self.cb_phase.setCurrentText("Any Phase")
            self.chk_pipe.setChecked(False)
        elif "cta" in low and "pre" in low:
            self.cb_role.setCurrentText("CTA")
            self.cb_phase.setCurrentText("PRE Only")
            self.chk_pipe.setChecked(True)
        elif "cta" in low and "post" in low:
            self.cb_role.setCurrentText("CTA")
            self.cb_phase.setCurrentText("POST Only")
            self.chk_pipe.setChecked(True)
        elif "cta" in low:
            self.cb_role.setCurrentText("CTA")
            self.cb_phase.setCurrentText("Any Phase")
            self.chk_pipe.setChecked(True)
        elif "pedigree" in low or "talent" in low or "actor" in low:
            self.cb_role.setCurrentText("Pedigree / Talent")
            self.cb_phase.setCurrentText("Any Phase")
            self.chk_pipe.setChecked(True)

    def _refresh_list(self) -> None:
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        active = sum(1 for c in self.checks if c.is_enabled)
        self.lbl_count.setText(f"Configured Copy Checks ({active}/{len(self.checks)} Active)")
        for chk in self.checks:
            txt = f"{chk.label}  [{chk.source_tab} • {chk.column_name}]  —  {chk.role} | {chk.campaign_phase} | {chk.violation_severity}"
            item = QListWidgetItem(txt)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if chk.is_enabled else Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, chk.id)
            self.list_widget.addItem(item)
        self.list_widget.blockSignals(False)

    def _on_item_checked(self, item: QListWidgetItem) -> None:
        cid = item.data(Qt.ItemDataRole.UserRole)
        for chk in self.checks:
            if chk.id == cid:
                chk.is_enabled = (item.checkState() == Qt.CheckState.Checked)
        active = sum(1 for c in self.checks if c.is_enabled)
        self.lbl_count.setText(f"Configured Copy Checks ({active}/{len(self.checks)} Active)")

    def _set_all(self, val: bool) -> None:
        for c in self.checks:
            c.is_enabled = val
        self._refresh_list()

    def _delete_selected(self) -> None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self.checks):
            self.checks.pop(row)
            self._refresh_list()

    def _auto_detect(self) -> None:
        if self.workbook:
            self.checks = default_copy_column_checks(self.workbook)
            self._refresh_list()

    def _add_check(self) -> None:
        col = self.cb_col.currentText().strip()
        if not col:
            return
        lbl = self.ed_label.text().strip() or col
        self.checks.append(
            CopyColumnCheck(
                label=lbl,
                source_tab=self.cb_tab.currentText(),
                column_name=col,
                role=self.cb_role.currentText(),
                campaign_phase=self.cb_phase.currentText(),
                violation_severity=self.cb_sev.currentText(),
                split_on_pipe=self.chk_pipe.isChecked(),
                is_enabled=True,
            )
        )
        self._refresh_list()


class SafeZoneManagerDialog(QDialog):
    """Manage Safe Zone Guides + Bottom CTA Lockup Centering (Non-16:9)."""

    def __init__(
        self,
        guides: List[SafeZoneGuide],
        sz_settings: SafeZoneSettings,
        ctr_settings: LockupCenteringSettings,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Layout, Safe Zones & CTA Lockup Centering")
        self.resize(840, 580)
        self.setStyleSheet(DARKROOM_QSS)
        self.guides = list(guides)
        self.sz_settings = SafeZoneSettings(sz_settings.is_enabled, sz_settings.violation_severity, sz_settings.tolerance_px)
        self.ctr_settings = LockupCenteringSettings(
            ctr_settings.is_enabled,
            ctr_settings.skip_sixteen_by_nine,
            ctr_settings.violation_severity,
            ctr_settings.tolerance_px,
            ctr_settings.bottom_band_fraction,
            ctr_settings.expand_with_pixel_ink,
        )

        root = QVBoxLayout(self)
        tabs = QTabWidget()

        # Tab 1: Safe Zones
        sz_tab = QWidget()
        sv = QVBoxLayout(sz_tab)
        top = QHBoxLayout()
        self.chk_sz_en = QCheckBox("Enable Safe Zone Check")
        self.chk_sz_en.setChecked(self.sz_settings.is_enabled)
        self.cb_sz_sev = QComboBox()
        self.cb_sz_sev.addItems(["FAIL", "WARN", "INFO"])
        self.cb_sz_sev.setCurrentText(self.sz_settings.violation_severity)
        self.sp_sz_tol = QSpinBox()
        self.sp_sz_tol.setRange(0, 20)
        self.sp_sz_tol.setValue(self.sz_settings.tolerance_px)
        self.sp_sz_tol.setSuffix(" px tol")

        btn_imp = QPushButton("Import Guide Image…")
        btn_imp.setProperty("accent", True)
        btn_imp.clicked.connect(self._import_guide)
        btn_del = QPushButton("Remove Custom")
        btn_del.clicked.connect(self._remove_guide)

        top.addWidget(self.chk_sz_en)
        top.addWidget(QLabel("Severity:"))
        top.addWidget(self.cb_sz_sev)
        top.addWidget(self.sp_sz_tol)
        top.addStretch(1)
        top.addWidget(btn_imp)
        top.addWidget(btn_del)
        sv.addLayout(top)

        self.guide_list = QListWidget()
        self.guide_list.itemChanged.connect(self._on_guide_toggled)
        sv.addWidget(self.guide_list, 1)
        tabs.addTab(sz_tab, "Safe Zone Guides")

        # Tab 2: CTA Lockup Centering
        ctr_tab = QWidget()
        cf = QFormLayout(ctr_tab)
        self.chk_ctr_en = QCheckBox("Enable Bottom CTA Lockup Horizontal Centering Check")
        self.chk_ctr_en.setChecked(self.ctr_settings.is_enabled)
        self.chk_ctr_skip169 = QCheckBox("Skip 16:9 Aspect Ratio Assets (width/height >= 1.70 or '16x9')")
        self.chk_ctr_skip169.setChecked(self.ctr_settings.skip_sixteen_by_nine)
        self.cb_ctr_sev = QComboBox()
        self.cb_ctr_sev.addItems(["WARN", "FAIL", "INFO"])
        self.cb_ctr_sev.setCurrentText(self.ctr_settings.violation_severity)
        self.sp_ctr_tol = QSpinBox()
        self.sp_ctr_tol.setRange(1, 60)
        self.sp_ctr_tol.setValue(self.ctr_settings.tolerance_px)
        self.sp_ctr_tol.setSuffix(" px")
        self.sp_ctr_band = QSpinBox()
        self.sp_ctr_band.setRange(12, 38)
        self.sp_ctr_band.setValue(int(round(self.ctr_settings.bottom_band_fraction * 100)))
        self.sp_ctr_band.setSuffix("% bottom")
        self.chk_ctr_ink = QCheckBox("Expand JPEG/PNG OCR Bounds with Pixel-Ink Clustering (Prime Logo & Non-Latin)")
        self.chk_ctr_ink.setChecked(self.ctr_settings.expand_with_pixel_ink)

        cf.addRow(self.chk_ctr_en)
        cf.addRow(self.chk_ctr_skip169)
        cf.addRow("Violation Severity:", self.cb_ctr_sev)
        cf.addRow("Horizontal Tolerance:", self.sp_ctr_tol)
        cf.addRow("Bottom Search Band:", self.sp_ctr_band)
        cf.addRow(self.chk_ctr_ink)
        tabs.addTab(ctr_tab, "CTA Lockup Centering")

        root.addWidget(tabs, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        btn_done = QPushButton("Done")
        btn_done.setProperty("accent", True)
        btn_done.clicked.connect(self._save_and_accept)
        footer.addWidget(btn_done)
        root.addLayout(footer)

        self._refresh_guides()

    def _refresh_guides(self) -> None:
        self.guide_list.blockSignals(True)
        self.guide_list.clear()
        for g in self.guides:
            tag = "Built-In" if g.is_built_in else "Custom"
            kw = f" • Keyword: {g.filename_keyword}" if g.filename_keyword else ""
            it = QListWidgetItem(f"{g.name}  [{g.resolution_key}]  —  {g.margin_summary} ({tag}{kw})")
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if g.is_enabled else Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, g.id)
            self.guide_list.addItem(it)
        self.guide_list.blockSignals(False)

    def _on_guide_toggled(self, item: QListWidgetItem) -> None:
        gid = item.data(Qt.ItemDataRole.UserRole)
        for g in self.guides:
            if g.id == gid:
                g.is_enabled = (item.checkState() == Qt.CheckState.Checked)

    def _import_guide(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Select Custom Safe Zone Guide Image(s)", "", "Images (*.jpg *.jpeg *.png *.tif *.tiff *.psd)"
        )
        added = 0
        for p in paths:
            g = SafeZoneEvaluator.analyze_custom_guide_image(p)
            if g:
                self.guides.append(g)
                added += 1
        if added:
            self._refresh_guides()

    def _remove_guide(self) -> None:
        row = self.guide_list.currentRow()
        if 0 <= row < len(self.guides) and not self.guides[row].is_built_in:
            self.guides.pop(row)
            self._refresh_guides()

    def _save_and_accept(self) -> None:
        self.sz_settings.is_enabled = self.chk_sz_en.isChecked()
        self.sz_settings.violation_severity = self.cb_sz_sev.currentText()
        self.sz_settings.tolerance_px = self.sp_sz_tol.value()

        self.ctr_settings.is_enabled = self.chk_ctr_en.isChecked()
        self.ctr_settings.skip_sixteen_by_nine = self.chk_ctr_skip169.isChecked()
        self.ctr_settings.violation_severity = self.cb_ctr_sev.currentText()
        self.ctr_settings.tolerance_px = self.sp_ctr_tol.value()
        self.ctr_settings.bottom_band_fraction = self.sp_ctr_band.value() / 100.0
        self.ctr_settings.expand_with_pixel_ink = self.chk_ctr_ink.isChecked()
        self.accept()


class _ROIDrawCanvas(QWidget):
    """Interactive drag-to-draw ROI canvas for Source Reference JPEGs."""

    roi_created = pyqtSignal(object)  # NormRect

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumSize(500, 400)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._pixmap: Optional[QPixmap] = None
        self._rois: List[SourceROIRegion] = []
        self._drag_start: Optional[QPointF] = None
        self._drag_curr: Optional[QPointF] = None

    def set_data(self, pixmap: Optional[QPixmap], rois: List[SourceROIRegion]) -> None:
        self._pixmap = pixmap
        self._rois = list(rois)
        self.update()

    def _fit_rect(self) -> QRectF:
        if not self._pixmap or self._pixmap.isNull():
            return QRectF(0, 0, self.width(), self.height())
        pw, ph = float(self._pixmap.width()), float(self._pixmap.height())
        cw, ch = float(self.width()), float(self.height())
        scale = min(cw / max(pw, 1.0), ch / max(ph, 1.0))
        w, h = pw * scale, ph * scale
        return QRectF((cw - w) * 0.5, (ch - h) * 0.5, w, h)

    def _norm_pt(self, pt: QPointF, img_rect: QRectF) -> Tuple[float, float]:
        nx = max(0.0, min(1.0, (pt.x() - img_rect.left()) / max(img_rect.width(), 1.0)))
        ny = max(0.0, min(1.0, (pt.y() - img_rect.top()) / max(img_rect.height(), 1.0)))
        return nx, ny

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._pixmap:
            self._drag_start = event.position()
            self._drag_curr = event.position()
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_start is not None:
            self._drag_curr = event.position()
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_start and self._drag_curr and self._pixmap:
            ir = self._fit_rect()
            x1, y1 = self._norm_pt(self._drag_start, ir)
            x2, y2 = self._norm_pt(self._drag_curr, ir)
            self._drag_start = None
            self._drag_curr = None
            rx, ry = min(x1, x2), min(y1, y2)
            rw, rh = abs(x2 - x1), abs(y2 - y1)
            if rw >= 0.02 and rh >= 0.02:
                self.roi_created.emit(NormRect(rx, ry, rw, rh))
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#07080C"))
        if not self._pixmap or self._pixmap.isNull():
            p.setPen(QColor(DarkroomPalette.TEXT_MUTED))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Load Source Reference JPEGs first.")
            return

        ir = self._fit_rect()
        p.drawPixmap(ir.toRect(), self._pixmap)

        role_colors = {
            "Main Title": QColor("#22D3EE"),
            "Branding": QColor("#F6A725"),
            "CTA / Copy": QColor("#30D170"),
            "Custom": QColor("#B06AF9"),
        }
        for roi in self._rois:
            col = role_colors.get(roi.role, QColor("#22D3EE"))
            box = QRectF(
                ir.left() + roi.rect.x * ir.width(),
                ir.top() + roi.rect.y * ir.height(),
                roi.rect.width * ir.width(),
                roi.rect.height * ir.height(),
            )
            fill = QColor(col)
            fill.setAlpha(38)
            p.fillRect(box, fill)
            p.setPen(QPen(col, 2.0))
            p.drawRect(box)
            p.drawText(box.topLeft() + QPointF(4, -3), roi.label)

        if self._drag_start and self._drag_curr:
            x1, y1 = self._norm_pt(self._drag_start, ir)
            x2, y2 = self._norm_pt(self._drag_curr, ir)
            draft = QRectF(
                ir.left() + min(x1, x2) * ir.width(),
                ir.top() + min(y1, y2) * ir.height(),
                abs(x2 - x1) * ir.width(),
                abs(y2 - y1) * ir.height(),
            )
            pen = QPen(QColor(DarkroomPalette.CENTER_GOLD), 2.0, Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawRect(draft)


class SourceROIEditorDialog(QDialog):
    """Draw reusable Title, Branding, CTA, and Custom OCR ROIs on Source Reference JPEGs."""

    def __init__(self, sources: List[SourceReference], initial_source_id: Optional[str] = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Source Reference OCR Regions (ROIs)")
        self.resize(940, 640)
        self.setStyleSheet(DARKROOM_QSS)
        self.sources = sources

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        self.cb_src = QComboBox()
        for idx, s in enumerate(self.sources):
            self.cb_src.addItem(f"{s.filename} ({s.dimension_label})", s.id)
            if s.id == initial_source_id:
                self.cb_src.setCurrentIndex(idx)
        self.cb_src.currentIndexChanged.connect(self._load_current_source)

        self.cb_role = QComboBox()
        self.cb_role.addItems(["Main Title", "Branding", "CTA / Copy", "Custom"])
        self.ed_custom = QLineEdit()
        self.ed_custom.setPlaceholderText("Custom ROI label…")
        self.ed_custom.setFixedWidth(150)

        top.addWidget(QLabel("Source:"))
        top.addWidget(self.cb_src, 1)
        top.addWidget(QLabel("Draw Role:"))
        top.addWidget(self.cb_role)
        top.addWidget(self.ed_custom)
        root.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.canvas = _ROIDrawCanvas()
        self.canvas.roi_created.connect(self._on_roi_created)
        splitter.addWidget(self.canvas)

        side = QWidget()
        sv = QVBoxLayout(side)
        btn_test = QPushButton("Test RapidOCR on Source ROIs")
        btn_test.setProperty("accent", True)
        btn_test.clicked.connect(self._test_ocr)
        sv.addWidget(btn_test)

        self.roi_list = QListWidget()
        sv.addWidget(self.roi_list, 1)

        row_btns = QHBoxLayout()
        b_del = QPushButton("Delete Selected")
        b_clr = QPushButton("Clear All")
        b_del.clicked.connect(self._delete_roi)
        b_clr.clicked.connect(self._clear_rois)
        row_btns.addWidget(b_del)
        row_btns.addWidget(b_clr)
        sv.addLayout(row_btns)
        splitter.addWidget(side)
        splitter.setSizes([620, 300])
        root.addWidget(splitter, 1)

        footer = QHBoxLayout()
        footer.addWidget(QLabel("Drag on the Source JPEG to isolate Title, Branding, or CTA regions."))
        footer.addStretch(1)
        btn_done = QPushButton("Done")
        btn_done.setProperty("accent", True)
        btn_done.clicked.connect(self.accept)
        footer.addWidget(btn_done)
        root.addLayout(footer)

        self._ocr_notes: Dict[str, str] = {}
        self._load_current_source()

    def _current_source(self) -> Optional[SourceReference]:
        sid = self.cb_src.currentData()
        return next((s for s in self.sources if s.id == sid), None)

    def _load_current_source(self) -> None:
        src = self._current_source()
        if not src:
            self.canvas.set_data(None, [])
            self.roi_list.clear()
            return
        pix = QPixmap(src.path)
        self.canvas.set_data(pix, src.roi_regions)
        self._refresh_roi_list()

    def _refresh_roi_list(self) -> None:
        self.roi_list.clear()
        src = self._current_source()
        if not src:
            return
        for r in src.roi_regions:
            ocr_s = f"  ->  OCR: {self._ocr_notes[r.id]}" if r.id in self._ocr_notes else ""
            txt = f"{r.label} ({int(r.rect.width*100)}%×{int(r.rect.height*100)}%){ocr_s}"
            self.roi_list.addItem(txt)

    def _on_roi_created(self, rect: NormRect) -> None:
        src = self._current_source()
        if not src:
            return
        role = self.cb_role.currentText()
        lbl = self.ed_custom.text().strip() if role == "Custom" and self.ed_custom.text().strip() else role
        src.roi_regions.append(SourceROIRegion(role=role, label=lbl, rect=rect))
        self.canvas.set_data(QPixmap(src.path), src.roi_regions)
        self._refresh_roi_list()

    def _delete_roi(self) -> None:
        src = self._current_source()
        row = self.roi_list.currentRow()
        if src and 0 <= row < len(src.roi_regions):
            src.roi_regions.pop(row)
            self.canvas.set_data(QPixmap(src.path), src.roi_regions)
            self._refresh_roi_list()

    def _clear_rois(self) -> None:
        src = self._current_source()
        if src:
            src.roi_regions.clear()
            self.canvas.set_data(QPixmap(src.path), [])
            self._refresh_roi_list()

    def _test_ocr(self) -> None:
        src = self._current_source()
        if not src or not src.roi_regions:
            return
        bgr = ImageTechInspector.load_bgr(src.path, max_pixel_size=2600)
        if bgr is None:
            return
        eng = RapidOCREngine.shared()
        for roi in src.roi_regions:
            boxes = eng.recognize_bgr(bgr, roi_top_left=(roi.rect.x, roi.rect.y, roi.rect.width, roi.rect.height))
            if not boxes:
                boxes = eng.recognize_bgr(eng.make_high_contrast_luma(bgr), roi_top_left=(roi.rect.x, roi.rect.y, roi.rect.width, roi.rect.height))
            self._ocr_notes[roi.id] = " | ".join(b.text for b in boxes) if boxes else "(no text)"
        self._refresh_roi_list()


class InstructionEditorDialog(QDialog):
    """Add or edit a Special Instruction targeting & automated OCR/file-size rule."""

    def __init__(self, existing: Optional[SpecialInstructionRule] = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Special Instruction Rule" if existing else "Add Special Instruction Rule")
        self.resize(560, 600)
        self.setStyleSheet(DARKROOM_QSS)
        self.existing = existing

        root = QVBoxLayout(self)
        form = QFormLayout()

        self.ed_title = QLineEdit(existing.title if existing else "")
        self.cb_scope = QComboBox()
        self.cb_scope.addItems(["Static / General", "Branding / Copy", "AV / Video Scope", "Social / Off-Platform", "Draper / On-Platform"])
        if existing:
            self.cb_scope.setCurrentText(existing.scope)

        self.cb_sev = QComboBox()
        self.cb_sev.addItems(["WARN", "FAIL", "INFO"])
        if existing:
            self.cb_sev.setCurrentText(existing.violation_severity)

        self.chk_manual = QCheckBox("Require Manual Visual Review (flags matching assets as Needs Review)")
        self.chk_manual.setChecked(existing.require_manual_review if existing else True)

        self.ed_body = QTextEdit()
        self.ed_body.setFixedHeight(70)
        if existing:
            self.ed_body.setPlainText("\n".join(existing.body_lines))

        self.ed_inc_loc = QLineEdit(", ".join(existing.target_locale_codes) if existing else "")
        self.ed_inc_loc.setPlaceholderText("blank = All; e.g. ja-JP, es, en-IN")
        self.ed_exc_loc = QLineEdit(", ".join(existing.excluded_locale_codes) if existing else "")

        self.cb_phase = QComboBox()
        self.cb_phase.addItems(["Any Phase", "PRE Only", "POST Only", "FINAL Only"])
        if existing:
            self.cb_phase.setCurrentText(existing.campaign_phase)

        self.cb_ftype = QComboBox()
        self.cb_ftype.addItems(["Any File Type", "Raster (JPG/PNG/TIF)", "JPG / JPEG Only", "PNG Only", "PSD / PSB Only"])
        if existing:
            self.cb_ftype.setCurrentText(existing.file_type_filter)

        self.ed_inc_kw = QLineEdit(", ".join(existing.include_asset_keywords) if existing else "")
        self.ed_exc_kw = QLineEdit(", ".join(existing.exclude_asset_keywords) if existing else "")
        self.ed_pattern = QLineEdit(existing.filename_pattern if existing else "")

        self.ed_brand = QLineEdit(existing.branding_override if existing else "")
        self.ed_brand.setPlaceholderText("e.g. PRIME VIDEO or AMAZON PRIME")
        self.sp_max_mb = QDoubleSpinBox()
        self.sp_max_mb.setRange(0.0, 500.0)
        self.sp_max_mb.setSingleStep(0.5)
        self.sp_max_mb.setSpecialValueText("No limit")
        self.sp_max_mb.setValue(existing.max_file_size_mb if (existing and existing.max_file_size_mb) else 0.0)

        self.ed_req_terms = QLineEdit(", ".join(existing.required_terms) if existing else "")
        self.chk_req_all = QCheckBox("Match ALL required terms (unchecked = Match ANY)")
        self.chk_req_all.setChecked(existing.require_all_terms if existing else True)
        self.ed_forb_terms = QLineEdit(", ".join(existing.forbidden_terms) if existing else "")

        form.addRow("Rule Title:", self.ed_title)
        form.addRow("Scope:", self.cb_scope)
        form.addRow("Severity:", self.cb_sev)
        form.addRow("", self.chk_manual)
        form.addRow("Notes:", self.ed_body)
        form.addRow("Include Locales:", self.ed_inc_loc)
        form.addRow("Exclude Locales:", self.ed_exc_loc)
        form.addRow("Campaign Phase:", self.cb_phase)
        form.addRow("File Type:", self.cb_ftype)
        form.addRow("Asset Keywords:", self.ed_inc_kw)
        form.addRow("Exclude Keywords:", self.ed_exc_kw)
        form.addRow("Filename Regex:", self.ed_pattern)
        form.addRow("Branding Override:", self.ed_brand)
        form.addRow("Max File Size (MB):", self.sp_max_mb)
        form.addRow("Required OCR Terms:", self.ed_req_terms)
        form.addRow("", self.chk_req_all)
        form.addRow("Forbidden OCR Terms:", self.ed_forb_terms)
        root.addLayout(form, 1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("Cancel")
        b_save = QPushButton("Save Rule")
        b_save.setProperty("accent", True)
        b_cancel.clicked.connect(self.reject)
        b_save.clicked.connect(self._on_save)
        btns.addWidget(b_cancel)
        btns.addWidget(b_save)
        root.addLayout(btns)

    def _on_save(self) -> None:
        if not self.ed_title.text().strip():
            QMessageBox.warning(self, "Missing Title", "Please enter a rule title.")
            return
        self.accept()

    def build_rule(self) -> SpecialInstructionRule:
        def split_csv(s: str, lower: bool = False) -> List[str]:
            parts = [p.strip() for p in s.replace(";", ",").split(",") if p.strip()]
            return [p.lower() for p in parts] if lower else parts

        max_mb = self.sp_max_mb.value() if self.sp_max_mb.value() > 0 else None
        return SpecialInstructionRule(
            id=self.existing.id if self.existing else SpecialInstructionRule(title="").id,
            title=self.ed_title.text().strip(),
            body_lines=[l.strip() for l in self.ed_body.toPlainText().splitlines() if l.strip()],
            target_locale_codes=split_csv(self.ed_inc_loc.text(), True),
            excluded_locale_codes=split_csv(self.ed_exc_loc.text(), True),
            campaign_phase=self.cb_phase.currentText(),
            include_asset_keywords=split_csv(self.ed_inc_kw.text(), True),
            exclude_asset_keywords=split_csv(self.ed_exc_kw.text(), True),
            file_type_filter=self.cb_ftype.currentText(),
            filename_pattern=self.ed_pattern.text().strip(),
            scope=self.cb_scope.currentText(),
            violation_severity=self.cb_sev.currentText(),
            require_manual_review=self.chk_manual.isChecked(),
            required_terms=split_csv(self.ed_req_terms.text(), False),
            require_all_terms=self.chk_req_all.isChecked(),
            forbidden_terms=split_csv(self.ed_forb_terms.text(), False),
            branding_override=self.ed_brand.text().strip(),
            max_file_size_mb=max_mb,
            is_enabled=self.existing.is_enabled if self.existing else True,
            is_custom=True,
        )


class KickbackPackageDialog(QDialog):
    """Options dialog for Vendor Kickback Package (.zip) export."""

    def __init__(self, results: List[QCAssetResult], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export Vendor Kickback Package (.zip)")
        self.resize(460, 340)
        self.setStyleSheet(DARKROOM_QSS)

        failed_c = sum(1 for r in results if r.automated_status == "Fail" or r.sign_off == "Kickback")
        miss_c = sum(1 for r in results if r.automated_status == "Missing")

        root = QVBoxLayout(self)
        t = QLabel("Export Vendor Kickback Package (.zip)")
        t.setStyleSheet("font-size: 15px; font-weight: 700;")
        s = QLabel("Bundles a filtered HTML report, CSV manifest, plain-text email summary, and failed assets.")
        s.setStyleSheet(f"color: {DarkroomPalette.TEXT_SECONDARY}; font-size: 11px;")
        root.addWidget(t)
        root.addWidget(s)

        gb = QGroupBox("Package Options")
        gv = QVBoxLayout(gb)
        gv.addWidget(QLabel(f"Failed / Kickback Assets: {failed_c}    •    Missing Assets: {miss_c}"))
        self.chk_missing = QCheckBox("Include Missing assets in Kickback HTML, CSV & Email summary")
        self.chk_missing.setChecked(True)
        self.chk_rasters = QCheckBox("Include Failed Raster Files (.jpg, .png, .tif) in Failed_Assets/")
        self.chk_rasters.setChecked(True)
        self.chk_psds = QCheckBox("Include Failed Photoshop Files (.psd, .psb) in Failed_Assets/")
        self.chk_psds.setChecked(False)
        gv.addWidget(self.chk_missing)
        gv.addWidget(self.chk_rasters)
        gv.addWidget(self.chk_psds)
        root.addWidget(gb)

        root.addStretch(1)
        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("Cancel")
        b_exp = QPushButton("Export Kickback ZIP…")
        b_exp.setProperty("accent", True)
        b_exp.setEnabled((failed_c + miss_c) > 0)
        b_cancel.clicked.connect(self.reject)
        b_exp.clicked.connect(self.accept)
        btns.addWidget(b_cancel)
        btns.addWidget(b_exp)
        root.addLayout(btns)
