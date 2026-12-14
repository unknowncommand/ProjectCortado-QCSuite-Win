import json
import os
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set

from PyQt6.QtCore import QPointF, QRectF, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.core.paths import app_data_dir, open_externally, reveal_in_file_manager
from app.core.theme import (
    DarkroomCard,
    DarkroomPalette,
    DropInputSlot,
    ModeSwitcherWidget,
    SidebarConfigButton,
    make_section_header,
    make_status_pill,
    make_tag_label,
)
from .dialogs import (
    CopyColumnsDialog,
    InstructionEditorDialog,
    KickbackPackageDialog,
    SafeZoneManagerDialog,
    SourceROIEditorDialog,
)
from .engine import SUPPORTED_STATIC_EXTS, StaticQCEngine
from .evaluators import ImageTechInspector, SafeZoneEvaluator
from .models import (
    AUDIT_CHECKLIST_ITEMS,
    DEFAULT_KICKBACK_TEMPLATES,
    CopyCheckOutcome,
    CopyColumnCheck,
    ExtraFolderFile,
    LockupCenteringReport,
    LockupCenteringSettings,
    LockupPhaseCenteringResult,
    MTTEntry,
    NormRect,
    PSDAllCTAsSummary,
    PSDInspectionReport,
    PSDLayerInfo,
    ParsedWorkbook,
    QCAssetResult,
    QCIssue,
    SafeZoneGuide,
    SafeZoneReport,
    SafeZoneSettings,
    SafeZoneViolation,
    ScanDiagnostics,
    SourceReference,
    SourceROIRegion,
    SpecialInstructionRule,
    TechMetadata,
    VisionReport,
    WorkOrderItem,
)
from .xlsx_parser import default_copy_column_checks, parse_static_workbook


class _StaticScanWorker(QThread):
    progress_sig = pyqtSignal(float, str)
    finished_sig = pyqtSignal(list, list, object)
    error_sig = pyqtSignal(str)

    def __init__(self, is_rescan: bool, include_missing: bool, kwargs: dict) -> None:
        super().__init__()
        self.is_rescan = is_rescan
        self.include_missing = include_missing
        self.kwargs = kwargs

    def run(self) -> None:
        try:
            if self.is_rescan:
                res, ex, diag = StaticQCEngine.rescan_failed(
                    include_missing=self.include_missing,
                    progress_cb=lambda p, m: self.progress_sig.emit(p, m),
                    **self.kwargs,
                )
            else:
                res, ex, diag = StaticQCEngine.run_qc(
                    progress_cb=lambda p, m: self.progress_sig.emit(p, m),
                    **self.kwargs,
                )
            self.finished_sig.emit(res, ex, diag)
        except Exception as exc:
            self.error_sig.emit(str(exc))


class ArtworkStageCanvas(QWidget):
    """Paints Source or Final artwork with Safe Zone bands, 50% Centerline, CTA Lockup bounds, ROIs, and OCR boxes."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(230)
        self._pixmap: Optional[QPixmap] = None
        self._wipe_pixmap: Optional[QPixmap] = None
        self._wipe_fraction: float = 0.5
        self._mode: str = "single"  # "single" or "wipe"
        self._safe_guide: Optional[SafeZoneGuide] = None
        self._sz_violations: List[SafeZoneViolation] = []
        self._center_report: Optional[LockupCenteringReport] = None
        self._rois: List[SourceROIRegion] = []
        self._ocr_boxes: List[dict] = []
        self._show_sz = True
        self._show_ctr = True
        self._show_rois = True
        self._show_ocr = False

    def set_content(
        self,
        pixmap: Optional[QPixmap],
        wipe_pixmap: Optional[QPixmap] = None,
        mode: str = "single",
        wipe_fraction: float = 0.5,
        safe_guide: Optional[SafeZoneGuide] = None,
        sz_violations: Optional[List[SafeZoneViolation]] = None,
        center_report: Optional[LockupCenteringReport] = None,
        rois: Optional[List[SourceROIRegion]] = None,
        ocr_boxes: Optional[List[dict]] = None,
        show_sz: bool = True,
        show_ctr: bool = True,
        show_rois: bool = True,
        show_ocr: bool = False,
    ) -> None:
        self._pixmap = pixmap
        self._wipe_pixmap = wipe_pixmap
        self._mode = mode
        self._wipe_fraction = wipe_fraction
        self._safe_guide = safe_guide
        self._sz_violations = sz_violations or []
        self._center_report = center_report
        self._rois = rois or []
        self._ocr_boxes = ocr_boxes or []
        self._show_sz = show_sz
        self._show_ctr = show_ctr
        self._show_rois = show_rois
        self._show_ocr = show_ocr
        self.update()

    def _fit_rect(self, pm: QPixmap) -> QRectF:
        pw, ph = float(pm.width()), float(pm.height())
        cw, ch = float(self.width()), float(self.height())
        scale = min(cw / max(pw, 1.0), ch / max(ph, 1.0))
        w, h = pw * scale, ph * scale
        return QRectF((cw - w) * 0.5, (ch - h) * 0.5, w, h)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#08090D"))

        if not self._pixmap or self._pixmap.isNull():
            p.setPen(QColor(DarkroomPalette.TEXT_MUTED))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No preview available")
            return

        ir = self._fit_rect(self._pixmap)
        p.drawPixmap(ir.toRect(), self._pixmap)

        if self._mode == "wipe" and self._wipe_pixmap and not self._wipe_pixmap.isNull():
            split_x = ir.left() + ir.width() * self._wipe_fraction
            p.save()
            p.setClipRect(QRectF(ir.left(), ir.top(), ir.width() * self._wipe_fraction, ir.height()))
            p.drawPixmap(ir.toRect(), self._wipe_pixmap)
            p.restore()
            p.setPen(QPen(QColor(DarkroomPalette.ACCENT), 2.0))
            p.drawLine(QPointF(split_x, ir.top()), QPointF(split_x, ir.bottom()))
            return

        # Safe-Zone Overlay
        if self._show_sz and self._safe_guide:
            g = self._safe_guide
            gw, gh = float(max(g.width, 1)), float(max(g.height, 1))
            l = ir.width() * (g.left_px / gw)
            r = ir.width() * (g.right_px / gw)
            t = ir.height() * (g.top_px / gh)
            b = ir.height() * (g.bottom_px / gh)
            band = QColor(199, 20, 122, 105)
            p.fillRect(QRectF(ir.left(), ir.top(), ir.width(), t), band)
            p.fillRect(QRectF(ir.left(), ir.bottom() - b, ir.width(), b), band)
            p.fillRect(QRectF(ir.left(), ir.top() + t, l, max(0.0, ir.height() - t - b)), band)
            p.fillRect(QRectF(ir.right() - r, ir.top() + t, r, max(0.0, ir.height() - t - b)), band)
            p.setPen(QPen(QColor(DarkroomPalette.SAFE_ZONE_PINK), 1.5))
            p.drawRect(QRectF(ir.left() + l, ir.top() + t, max(0.0, ir.width() - l - r), max(0.0, ir.height() - t - b)))

        # ROIs
        if self._show_rois:
            pen = QPen(QColor("#22D3EE"), 1.5, Qt.PenStyle.DashLine)
            p.setPen(pen)
            for roi in self._rois:
                p.drawRect(QRectF(ir.left() + roi.rect.x * ir.width(), ir.top() + roi.rect.y * ir.height(), roi.rect.width * ir.width(), roi.rect.height * ir.height()))

        # OCR Boxes
        if self._show_ocr:
            for box in self._ocr_boxes:
                bx = ir.left() + box["x"] * ir.width()
                by = ir.top() + box["y"] * ir.height()
                bw = box["width"] * ir.width()
                bh = box["height"] * ir.height()
                breached = any(abs(v.rect.x - box["x"]) < 0.01 and abs(v.rect.y - box["y"]) < 0.01 for v in self._sz_violations)
                col = QColor(DarkroomPalette.FAIL if breached else DarkroomPalette.MINT)
                p.setPen(QPen(col, 2.0 if breached else 1.2))
                p.drawRect(QRectF(bx, by, bw, bh))

        # 50% Centerline + CTA Lockup Bounds
        if self._show_ctr and self._center_report and not self._center_report.is_skipped:
            mid_x = ir.left() + ir.width() * 0.5
            p.setPen(QPen(QColor(DarkroomPalette.CENTER_GOLD), 1.3, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(mid_x, ir.top()), QPointF(mid_x, ir.bottom()))
            for pr in self._center_report.phase_results:
                b = pr.bounds
                col = QColor(DarkroomPalette.WARNING if pr.needs_manual_verify else (DarkroomPalette.PASS if pr.passed else DarkroomPalette.FAIL))
                rect = QRectF(ir.left() + b.x * ir.width(), ir.top() + b.y * ir.height(), b.width * ir.width(), b.height * ir.height())
                p.setPen(QPen(col, 2.0))
                p.drawRect(rect)
                cx = rect.center().x()
                p.drawLine(QPointF(cx, rect.top() - 5), QPointF(cx, rect.bottom() + 5))


class StaticWorkspaceWidget(QWidget):
    """Unified Darkroom Studio Static Asset QC workspace (PyQt6)."""

    state_changed = pyqtSignal()

    def __init__(self, mode_switcher: ModeSwitcherWidget, parent=None) -> None:
        super().__init__(parent)
        self.mode_switcher = mode_switcher

        # State
        self.workbook: Optional[ParsedWorkbook] = None
        self.sources: List[SourceReference] = []
        self.deliv_src_map: Dict[str, str] = {}
        self.final_folder: Optional[str] = None
        self.instructions: List[SpecialInstructionRule] = []
        self.copy_checks: List[CopyColumnCheck] = []
        self.safe_guides: List[SafeZoneGuide] = SafeZoneEvaluator.built_in_guides()
        self.sz_settings = SafeZoneSettings()
        self.ctr_settings = LockupCenteringSettings()
        self.run_ocr: bool = True

        self.results: List[QCAssetResult] = []
        self.extras: List[ExtraFolderFile] = []
        self.last_diag: Optional[ScanDiagnostics] = None
        self.selected_result_id: Optional[str] = None
        self.status_filter: str = "All"
        self.view_mode: str = "table"  # "table" or "grid"
        self.compare_mode: str = "Side-by-Side"  # "Side-by-Side", "Wipe", "Final"
        self.is_scanning: bool = False
        self._worker: Optional[_StaticScanWorker] = None
        self._pixmap_cache: Dict[str, QPixmap] = {}

        self._build_ui()
        self._refresh_all()

    def _build_ui(self) -> None:
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # 1. Left Darkroom Sidebar (250px)
        sidebar = QWidget()
        sidebar.setMinimumWidth(235)
        sidebar.setMaximumWidth(275)
        sidebar.setStyleSheet(f"background-color: {DarkroomPalette.SIDEBAR_BG};")
        sb_layout = QVBoxLayout(sidebar)
        sb_layout.setContentsMargins(0, 0, 0, 0)
        sb_layout.setSpacing(0)

        sb_layout.addWidget(self.mode_switcher)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        sb_body = QWidget()
        sb_v = QVBoxLayout(sb_body)
        sb_v.setContentsMargins(12, 8, 12, 12)
        sb_v.setSpacing(14)

        # Project Inputs Card
        sb_v.addWidget(make_section_header("Project Inputs"))
        inputs_card = DarkroomCard()
        inputs_card.vbox.setContentsMargins(7, 7, 7, 7)
        inputs_card.vbox.setSpacing(6)

        self.slot_workbook = DropInputSlot("Work Order (.xlsx)", "Drop or click to select")
        self.slot_workbook.clicked.connect(self.pick_workbook)
        self.slot_workbook.files_dropped.connect(self._handle_workbook_drop)

        self.slot_sources = DropInputSlot("Source JPEGs", "Drop or click to add")
        self.slot_sources.clicked.connect(self.pick_sources)
        self.slot_sources.files_dropped.connect(self._handle_sources_drop)

        self.btn_pair_sources = QPushButton("Pair Sources to Sizes…")
        self.btn_pair_sources.setVisible(False)
        self.btn_pair_sources.clicked.connect(self.open_source_pairing_dialog)

        self.slot_final = DropInputSlot("Final Folder", "Drop or click to select")
        self.slot_final.clicked.connect(self.pick_final_folder)
        self.slot_final.files_dropped.connect(self._handle_final_drop)

        inputs_card.vbox.addWidget(self.slot_workbook)
        inputs_card.vbox.addWidget(self.slot_sources)
        inputs_card.vbox.addWidget(self.btn_pair_sources)
        inputs_card.vbox.addWidget(self.slot_final)
        sb_v.addWidget(inputs_card)

        # Workspace Navigation
        sb_v.addWidget(make_section_header("Workspace"))
        self.nav_deliverables = SidebarConfigButton("Deliverables", "0")
        self.nav_extras = SidebarConfigButton("Extra / Misnamed", "0")
        self.nav_mtt = SidebarConfigButton("MTT - CTA Table", "0")
        self.nav_rules = SidebarConfigButton("Instructions", "0/0")

        self.nav_deliverables.clicked.connect(lambda: self._switch_workspace_tab(0))
        self.nav_extras.clicked.connect(lambda: self._switch_workspace_tab(1))
        self.nav_mtt.clicked.connect(lambda: self._switch_workspace_tab(2))
        self.nav_rules.clicked.connect(lambda: self._switch_workspace_tab(3))

        sb_v.addWidget(self.nav_deliverables)
        sb_v.addWidget(self.nav_extras)
        sb_v.addWidget(self.nav_mtt)
        sb_v.addWidget(self.nav_rules)

        # QC Configuration
        sb_v.addWidget(make_section_header("QC Configuration"))
        self.cfg_copy_cols = SidebarConfigButton("Copy Columns", "0 active")
        self.cfg_safe_zones = SidebarConfigButton("Safe Zones & Center", "5 guides")
        self.cfg_rois = SidebarConfigButton("Source OCR ROIs", "0 boxes")

        self.cfg_copy_cols.clicked.connect(self.open_copy_columns_dialog)
        self.cfg_safe_zones.clicked.connect(self.open_safe_zones_dialog)
        self.cfg_rois.clicked.connect(self.open_roi_editor_dialog)

        sb_v.addWidget(self.cfg_copy_cols)
        sb_v.addWidget(self.cfg_safe_zones)
        sb_v.addWidget(self.cfg_rois)

        self.chk_offline_ocr = QCheckBox("Offline RapidOCR")
        self.chk_offline_ocr.setChecked(True)
        self.chk_offline_ocr.toggled.connect(self._on_ocr_toggled)
        sb_v.addWidget(self.chk_offline_ocr)

        sb_v.addStretch(1)
        scroll.setWidget(sb_body)
        sb_layout.addWidget(scroll, 1)

        # Pinned Status Footer
        footer_box = QFrame()
        footer_box.setStyleSheet(f"background-color: {DarkroomPalette.SURFACE}; border-top: 1px solid #252935;")
        fv = QVBoxLayout(footer_box)
        fv.setContentsMargins(12, 8, 12, 10)
        fv.setSpacing(5)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setVisible(False)
        self.lbl_status = QLabel("Load an Excel Work Order (.xlsx), Source JPEGs, and Final Folder.")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet(f"color: {DarkroomPalette.TEXT_SECONDARY}; font-size: 10.5px;")
        fv.addWidget(self.progress_bar)
        fv.addWidget(self.lbl_status)
        sb_layout.addWidget(footer_box)

        splitter.addWidget(sidebar)

        # 2. Main Stack: Onboarding Empty Canvas OR Active Workspace Tabs
        self.main_stack = QStackedWidget()
        self.main_stack.addWidget(self._build_onboarding_canvas())
        self.main_stack.addWidget(self._build_active_workspace())
        splitter.addWidget(self.main_stack)

        splitter.setSizes([250, 1150])
        outer.addWidget(splitter)

    def _build_onboarding_canvas(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet(f"background-color: {DarkroomPalette.CANVAS_BG};")
        v = QVBoxLayout(page)
        v.addStretch(1)

        title = QLabel("Project Cortado - QC Suite — Static Assets")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 22px; font-weight: 800;")
        sub = QLabel("100% offline localization QC with RapidOCR, binary PSD/ALLCTAS inspection, safe zones & CTA centering.")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setStyleSheet(f"color: {DarkroomPalette.TEXT_SECONDARY}; font-size: 13px;")
        v.addWidget(title)
        v.addWidget(sub)
        v.addSpacing(18)

        cards_row = QHBoxLayout()
        cards_row.addStretch(1)
        for step, heading, desc, fn in [
            ("STEP 1", "Excel Work Order", "Open a .xlsx Work Order or saved .staticqc review.", self.pick_workbook),
            ("STEP 2", "Source JPEGs", "Add OV / EN source artwork to compare visually & draw ROIs.", self.pick_sources),
            ("STEP 3", "Final Folder", "Choose the deliverables folder (subfolders & _R1/_R2 supported).", self.pick_final_folder),
        ]:
            card = DarkroomCard(step)
            card.setFixedSize(240, 130)
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            h = QLabel(heading)
            h.setStyleSheet("font-size: 14px; font-weight: 700; background: transparent;")
            d = QLabel(desc)
            d.setWordWrap(True)
            d.setStyleSheet(f"color: {DarkroomPalette.TEXT_SECONDARY}; font-size: 11px; background: transparent;")
            card.vbox.addWidget(h)
            card.vbox.addWidget(d)
            card.vbox.addStretch(1)
            card.mousePressEvent = lambda e, cb=fn: cb()
            cards_row.addWidget(card)
        cards_row.addStretch(1)
        v.addLayout(cards_row)
        v.addSpacing(18)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        b_open = QPushButton("Open Excel Work Order…")
        b_open.setProperty("accent", True)
        b_open.clicked.connect(self.pick_workbook)
        b_load = QPushButton("Load Saved Review (.staticqc)…")
        b_load.clicked.connect(self.load_review)
        btn_row.addWidget(b_open)
        btn_row.addWidget(b_load)
        btn_row.addStretch(1)
        v.addLayout(btn_row)
        v.addStretch(1)
        return page

    def _build_active_workspace(self) -> QWidget:
        self.workspace_stack = QStackedWidget()

        # Page 0: Deliverables Split (Center List/Grid + Right Pinned Darkroom Inspector)
        deliv_split = QSplitter(Qt.Orientation.Horizontal)

        # Center Pane
        center = QWidget()
        cv = QVBoxLayout(center)
        cv.setContentsMargins(10, 10, 10, 8)
        cv.setSpacing(8)

        # Clickable KPI Filter Strip
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(5)
        self.kpi_buttons: Dict[str, QPushButton] = {}
        for key in ["All", "Pass", "Needs Review", "Fail", "Missing", "Kickback", "Pending"]:
            btn = QPushButton(f"{key} 0")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda checked=False, k=key: self._set_status_filter(k))
            self.kpi_buttons[key] = btn
            kpi_row.addWidget(btn)
        kpi_row.addStretch(1)
        self.lbl_discovered = make_tag_label("Discovered: 0", DarkroomPalette.ACCENT)
        kpi_row.addWidget(self.lbl_discovered)
        cv.addLayout(kpi_row)

        # Search + Size/Type Filters + Table/Grid Switcher
        frow = QHBoxLayout()
        frow.setSpacing(6)
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Filter filename, locale, title, or notes…")
        self.ed_search.textChanged.connect(self._populate_deliverables_views)

        self.cb_deliv_filter = QComboBox()
        self.cb_deliv_filter.addItem("All Sizes")
        self.cb_deliv_filter.currentTextChanged.connect(self._populate_deliverables_views)

        self.cb_type_filter = QComboBox()
        self.cb_type_filter.addItem("All Types")
        self.cb_type_filter.currentTextChanged.connect(self._populate_deliverables_views)

        self.btn_view_table = QPushButton("Table")
        self.btn_view_grid = QPushButton("Grid")
        self.btn_view_table.clicked.connect(lambda: self._set_view_mode("table"))
        self.btn_view_grid.clicked.connect(lambda: self._set_view_mode("grid"))

        frow.addWidget(self.ed_search, 1)
        frow.addWidget(self.cb_deliv_filter)
        frow.addWidget(self.cb_type_filter)
        frow.addWidget(self.btn_view_table)
        frow.addWidget(self.btn_view_grid)
        cv.addLayout(frow)

        # Table + Contact Sheet Stack
        self.views_stack = QStackedWidget()

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Status", "Locale", "Type", "Filename", "Dims", "Audit", "Sign-Off"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for col_i, w in [(0, 96), (1, 66), (2, 46), (4, 82), (5, 48), (6, 74)]:
            self.table.setColumnWidth(col_i, w)
        self.table.itemSelectionChanged.connect(self._on_table_selection)
        self.views_stack.addWidget(self.table)

        # Contact Sheet Grid View
        grid_scroll = QScrollArea()
        grid_scroll.setWidgetResizable(True)
        self.grid_container = QWidget()
        self.grid_layout = QGridLayout(self.grid_container)
        self.grid_layout.setSpacing(10)
        grid_scroll.setWidget(self.grid_container)
        self.views_stack.addWidget(grid_scroll)

        cv.addWidget(self.views_stack, 1)
        deliv_split.addWidget(center)

        # Right Pinned Darkroom Inspector
        deliv_split.addWidget(self._build_right_inspector())
        deliv_split.setSizes([540, 620])
        self.workspace_stack.addWidget(deliv_split)

        # Page 1: Extra / Misnamed Files
        self.extra_table = QTableWidget(0, 3)
        self.extra_table.setHorizontalHeaderLabels(["Discovered Filename", "Relative Path", "Possible Work Order Match"])
        self.extra_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.extra_table.verticalHeader().setVisible(False)
        self.workspace_stack.addWidget(self.extra_table)

        # Page 2: MTT - CTA Table
        self.mtt_table = QTableWidget(0, 5)
        self.mtt_table.setHorizontalHeaderLabels(["Locale", "Language", "Main Title Translation", "Branding", "CTA / Tagline"])
        self.mtt_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.mtt_table.verticalHeader().setVisible(False)
        self.workspace_stack.addWidget(self.mtt_table)

        # Page 3: Special Instructions
        self.workspace_stack.addWidget(self._build_instructions_page())

        return self.workspace_stack

    def _build_right_inspector(self) -> QWidget:
        panel = QWidget()
        panel.setStyleSheet(f"background-color: {DarkroomPalette.CANVAS_BG};")
        pv = QVBoxLayout(panel)
        pv.setContentsMargins(0, 0, 0, 0)
        pv.setSpacing(0)

        # Compact Asset Header
        hdr_bar = QFrame()
        hdr_bar.setStyleSheet(f"background-color: {DarkroomPalette.SURFACE}; border-bottom: 1px solid #262A36;")
        hh = QHBoxLayout(hdr_bar)
        hh.setContentsMargins(14, 9, 14, 9)
        h_left = QVBoxLayout()
        h_left.setSpacing(2)
        self.lbl_insp_filename = QLabel("Select a Deliverable to Inspect")
        self.lbl_insp_filename.setStyleSheet("font-size: 13px; font-weight: 700;")
        self.lbl_insp_meta = QLabel("Click any row or contact-sheet card to inspect artwork, safe zones, PSD layers & copy.")
        self.lbl_insp_meta.setStyleSheet(f"color: {DarkroomPalette.TEXT_SECONDARY}; font-size: 11px;")
        h_left.addWidget(self.lbl_insp_filename)
        h_left.addWidget(self.lbl_insp_meta)
        hh.addLayout(h_left, 1)
        self.insp_status_slot = QHBoxLayout()
        hh.addLayout(self.insp_status_slot)
        pv.addWidget(hdr_bar)

        # Pinned Color-Neutral Darkroom Stage
        stage_box = QFrame()
        stage_box.setStyleSheet(f"background-color: {DarkroomPalette.STAGE_BG}; border-bottom: 1px solid #262A36;")
        sv = QVBoxLayout(stage_box)
        sv.setContentsMargins(12, 8, 12, 8)
        sv.setSpacing(7)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(5)
        self.cmp_buttons: Dict[str, QPushButton] = {}
        for m in ["Side-by-Side", "Wipe", "Final"]:
            b = QPushButton(m)
            b.clicked.connect(lambda checked=False, mode=m: self._set_compare_mode(mode))
            self.cmp_buttons[m] = b
            ctrl_row.addWidget(b)
        ctrl_row.addStretch(1)

        self.chk_stage_sz = QCheckBox("Safe Zone")
        self.chk_stage_sz.setChecked(True)
        self.chk_stage_sz.toggled.connect(self._render_inspector_stage)
        self.chk_stage_ctr = QCheckBox("Center")
        self.chk_stage_ctr.setChecked(True)
        self.chk_stage_ctr.toggled.connect(self._render_inspector_stage)
        self.chk_stage_rois = QCheckBox("ROIs")
        self.chk_stage_rois.setChecked(True)
        self.chk_stage_rois.toggled.connect(self._render_inspector_stage)
        self.chk_stage_ocr = QCheckBox("OCR")
        self.chk_stage_ocr.setChecked(False)
        self.chk_stage_ocr.toggled.connect(self._render_inspector_stage)
        for c in (self.chk_stage_sz, self.chk_stage_ctr, self.chk_stage_rois, self.chk_stage_ocr):
            ctrl_row.addWidget(c)
        sv.addLayout(ctrl_row)

        canvases_row = QHBoxLayout()
        canvases_row.setSpacing(8)
        self.source_canvas = ArtworkStageCanvas()
        self.final_canvas = ArtworkStageCanvas()
        canvases_row.addWidget(self.source_canvas, 1)
        canvases_row.addWidget(self.final_canvas, 1)
        sv.addLayout(canvases_row)

        self.wipe_slider = QSlider(Qt.Orientation.Horizontal)
        self.wipe_slider.setRange(0, 100)
        self.wipe_slider.setValue(50)
        self.wipe_slider.setVisible(False)
        self.wipe_slider.valueChanged.connect(self._render_inspector_stage)
        sv.addWidget(self.wipe_slider)

        pv.addWidget(stage_box)

        # 4-Tab Lower Detail Panel
        self.detail_tabs = QTabWidget()

        # Tab 1: Summary & Copy
        t1_scroll = QScrollArea()
        t1_scroll.setWidgetResizable(True)
        self.t1_body = QWidget()
        self.t1_layout = QVBoxLayout(self.t1_body)
        self.t1_layout.setContentsMargins(12, 12, 12, 12)
        self.t1_layout.setSpacing(10)
        t1_scroll.setWidget(self.t1_body)
        self.detail_tabs.addTab(t1_scroll, "Summary & Copy")

        # Tab 2: PSD Layers
        t2_scroll = QScrollArea()
        t2_scroll.setWidgetResizable(True)
        self.t2_body = QWidget()
        self.t2_layout = QVBoxLayout(self.t2_body)
        self.t2_layout.setContentsMargins(12, 12, 12, 12)
        self.t2_layout.setSpacing(10)
        t2_scroll.setWidget(self.t2_body)
        self.detail_tabs.addTab(t2_scroll, "PSD Layers")

        # Tab 3: Checklist & Notes
        t3_scroll = QScrollArea()
        t3_scroll.setWidgetResizable(True)
        t3_body = QWidget()
        t3_v = QVBoxLayout(t3_body)
        t3_v.setContentsMargins(12, 12, 12, 12)
        t3_v.setSpacing(10)

        chk_card = DarkroomCard("Per-Locale Visual Audit Checklist")
        self.audit_checks: Dict[str, QCheckBox] = {}
        grid_chk = QGridLayout()
        for idx, label in enumerate(AUDIT_CHECKLIST_ITEMS):
            cb = QCheckBox(label)
            cb.toggled.connect(lambda val, item_lbl=label: self._on_audit_toggled(item_lbl, val))
            self.audit_checks[label] = cb
            grid_chk.addWidget(cb, idx // 2, idx % 2)
        chk_card.vbox.addLayout(grid_chk)
        t3_v.addWidget(chk_card)

        notes_card = DarkroomCard("QC Operator Notes & Kickback Templates")
        tpl_row = QHBoxLayout()
        tpl_row.setSpacing(4)
        for short_lbl, full_body in DEFAULT_KICKBACK_TEMPLATES[:5]:
            b = QPushButton(f"+ {short_lbl}")
            b.clicked.connect(lambda checked=False, txt=full_body: self._append_note_template(txt))
            tpl_row.addWidget(b)
        notes_card.vbox.addLayout(tpl_row)

        self.ed_notes = QTextEdit()
        self.ed_notes.setFixedHeight(95)
        self.ed_notes.textChanged.connect(self._on_notes_edited)
        notes_card.vbox.addWidget(self.ed_notes)
        t3_v.addWidget(notes_card)
        t3_v.addStretch(1)
        t3_scroll.setWidget(t3_body)
        self.detail_tabs.addTab(t3_scroll, "Checklist & Notes")

        # Tab 4: OCR & Rules
        t4_scroll = QScrollArea()
        t4_scroll.setWidgetResizable(True)
        self.t4_body = QWidget()
        self.t4_layout = QVBoxLayout(self.t4_body)
        self.t4_layout.setContentsMargins(12, 12, 12, 12)
        self.t4_layout.setSpacing(10)
        t4_scroll.setWidget(self.t4_body)
        self.detail_tabs.addTab(t4_scroll, "OCR & Rules")

        pv.addWidget(self.detail_tabs, 1)

        # Pinned Sign-Off Footer
        sign_bar = QFrame()
        sign_bar.setStyleSheet(f"background-color: {DarkroomPalette.SURFACE}; border-top: 1px solid #262A36;")
        sh = QHBoxLayout(sign_bar)
        sh.setContentsMargins(14, 9, 14, 9)
        sh.setSpacing(8)

        self.btn_approve = QPushButton("✓ Approve → Pass")
        self.btn_approve.setProperty("passBtn", True)
        self.btn_approve.clicked.connect(lambda: self._set_sign_off("Approved"))

        self.btn_kickback = QPushButton("✕ Kickback → Fail")
        self.btn_kickback.setProperty("failBtn", True)
        self.btn_kickback.clicked.connect(lambda: self._set_sign_off("Kickback"))

        self.btn_reset_sign = QPushButton("Reset")
        self.btn_reset_sign.clicked.connect(lambda: self._set_sign_off("Pending"))

        self.btn_reveal = QPushButton("Reveal in Explorer")
        self.btn_reveal.clicked.connect(self._reveal_selected)

        sh.addWidget(self.btn_approve)
        sh.addWidget(self.btn_kickback)
        sh.addWidget(self.btn_reset_sign)
        sh.addStretch(1)
        sh.addWidget(self.btn_reveal)
        pv.addWidget(sign_bar)

        self._set_compare_mode("Side-by-Side")
        return panel

    def _build_instructions_page(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(14, 14, 14, 14)
        v.setSpacing(10)

        top = QHBoxLayout()
        self.lbl_rules_hdr = QLabel("Special Instructions (0/0 Enabled)")
        self.lbl_rules_hdr.setStyleSheet("font-size: 15px; font-weight: 700;")
        top.addWidget(self.lbl_rules_hdr)
        top.addStretch(1)

        b_add = QPushButton("+ Add Rule")
        b_add.setProperty("accent", True)
        b_add.clicked.connect(self.open_add_rule_dialog)

        b_edit = QPushButton("Edit Selected")
        b_edit.clicked.connect(self.open_edit_rule_dialog)

        b_on = QPushButton("All On")
        b_off = QPushButton("All Off")
        b_on.clicked.connect(lambda: self._toggle_all_rules(True))
        b_off.clicked.connect(lambda: self._toggle_all_rules(False))

        top.addWidget(b_add)
        top.addWidget(b_edit)
        top.addWidget(b_on)
        top.addWidget(b_off)
        v.addLayout(top)

        self.rules_list = QListWidget()
        self.rules_list.itemChanged.connect(self._on_rule_checked)
        v.addWidget(self.rules_list, 1)
        return page

    # MARK: - Actions & Pickers

    def pick_workbook(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select Excel Work Order (.xlsx)", "", "Excel Workbook (*.xlsx)")
        if path:
            self.load_workbook(path)

    def load_workbook(self, path: str) -> None:
        try:
            wb = parse_static_workbook(path)
            self.workbook = wb
            custom = [r for r in self.instructions if r.is_custom]
            self.instructions = wb.special_instructions + custom
            self.copy_checks = default_copy_column_checks(wb)

            active_rules = [r for r in self.instructions if r.is_enabled]
            self.results = [
                QCAssetResult(
                    work_order_item=it,
                    mtt_entry=wb.mtt_entries.get(it.normalized_locale_code),
                    applicable_instructions=[r for r in active_rules if r.applies(it)],
                )
                for it in wb.work_order_items
            ]
            self.extras = []
            self.last_diag = None
            self.selected_result_id = self.results[0].id if self.results else None
            self._auto_pair_sources()
            self._refresh_filter_combos()
            self.lbl_status.setText(f"Loaded '{wb.work_order_sheet_name}' ({len(self.results)} deliverables).")
            self._refresh_all()
        except Exception as exc:
            QMessageBox.critical(self, "Workbook Error", str(exc))

    def _handle_workbook_drop(self, paths: List[str]) -> None:
        for p in paths:
            if p.lower().endswith(".staticqc"):
                self.load_review_from_path(p)
                return
            if p.lower().endswith(".xlsx"):
                self.load_workbook(p)
                return

    def pick_sources(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Select Source Reference JPEGs", "", "Images (*.jpg *.jpeg *.png *.psd *.psb *.tif *.tiff *.webp)"
        )
        if paths:
            self.add_sources(paths)

    def _handle_sources_drop(self, paths: List[str]) -> None:
        imgs: List[str] = []
        for p in paths:
            if os.path.isdir(p):
                for fn in os.listdir(p):
                    if Path(fn).suffix.lstrip(".").lower() in SUPPORTED_STATIC_EXTS:
                        imgs.append(str(Path(p) / fn))
            elif Path(p).suffix.lstrip(".").lower() in SUPPORTED_STATIC_EXTS:
                imgs.append(p)
        if imgs:
            self.add_sources(imgs)

    def add_sources(self, paths: List[str]) -> None:
        existing = {s.path for s in self.sources}
        for p in paths:
            if p in existing:
                continue
            tech = ImageTechInspector.inspect(p)
            w, h = tech.width or 1, tech.height or 1
            self.sources.append(SourceReference(p, Path(p).name, w, h, w / float(max(h, 1))))
        self._auto_pair_sources()
        self._refresh_all()

    def _auto_pair_sources(self) -> None:
        if not self.workbook or not self.sources:
            return
        auto = StaticQCEngine.auto_pair_sources(self.workbook.work_order_items, self.sources)
        valid_ids = {s.id for s in self.sources}
        for deliv, sid in auto.items():
            if self.deliv_src_map.get(deliv) not in valid_ids:
                self.deliv_src_map[deliv] = sid

    def pick_final_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Final Deliverables Folder")
        if folder:
            self.final_folder = folder
            self.lbl_status.setText(f"Final folder: {Path(folder).name}")
            self._refresh_all()

    def _handle_final_drop(self, paths: List[str]) -> None:
        for p in paths:
            if os.path.isdir(p):
                self.final_folder = p
                self.lbl_status.setText(f"Final folder: {Path(p).name}")
                self._refresh_all()
                return

    def start_full_scan(self) -> None:
        self._launch_scan(is_rescan=False, include_missing=False)

    def rescan_failed(self, include_missing: bool = False) -> None:
        self._launch_scan(is_rescan=True, include_missing=include_missing)

    def _launch_scan(self, is_rescan: bool, include_missing: bool) -> None:
        if self.is_scanning or not self.workbook or not self.final_folder:
            return
        self.is_scanning = True
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(2)
        self.state_changed.emit()

        kwargs = dict(
            workbook=self.workbook,
            final_folder=self.final_folder,
            sources=self.sources,
            deliverable_source_map=dict(self.deliv_src_map),
            active_rules=[r for r in self.instructions if r.is_enabled],
            copy_checks=[c for c in self.copy_checks if c.is_enabled],
            safe_guides=self.safe_guides,
            safe_settings=self.sz_settings,
            centering_settings=self.ctr_settings,
            run_ocr=self.run_ocr,
        )
        if is_rescan:
            kwargs["existing_results"] = list(self.results)

        self._worker = _StaticScanWorker(is_rescan, include_missing, kwargs)
        self._worker.progress_sig.connect(self._on_scan_progress)
        self._worker.finished_sig.connect(self._on_scan_finished)
        self._worker.error_sig.connect(self._on_scan_error)
        self._worker.start()

    def _on_scan_progress(self, pct: float, msg: str) -> None:
        self.progress_bar.setValue(int(pct * 100))
        self.lbl_status.setText(msg)

    def _on_scan_finished(self, results: list, extras: list, diag: ScanDiagnostics) -> None:
        self.is_scanning = False
        self.progress_bar.setVisible(False)
        self.results = results
        self.extras = extras
        self.last_diag = diag
        if not any(r.id == self.selected_result_id for r in self.results):
            self.selected_result_id = self.results[0].id if self.results else None
        p_c = sum(1 for r in results if r.automated_status == "Pass")
        w_c = sum(1 for r in results if r.automated_status == "Needs Review")
        f_c = sum(1 for r in results if r.automated_status == "Fail")
        m_c = sum(1 for r in results if r.automated_status == "Missing")
        self.lbl_status.setText(f"Scan complete ({diag.supported_files_discovered} files): {p_c} Pass, {w_c} Review, {f_c} Fail, {m_c} Missing.")
        self._refresh_all()

    def _on_scan_error(self, err: str) -> None:
        self.is_scanning = False
        self.progress_bar.setVisible(False)
        QMessageBox.critical(self, "Scan Error", err)
        self.state_changed.emit()

    # MARK: - Dialog Launchers & Exports

    def open_copy_columns_dialog(self) -> None:
        dlg = CopyColumnsDialog(self.workbook, self.copy_checks, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.copy_checks = dlg.checks
            self._refresh_all()

    def open_safe_zones_dialog(self) -> None:
        dlg = SafeZoneManagerDialog(self.safe_guides, self.sz_settings, self.ctr_settings, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.safe_guides = dlg.guides
            self.sz_settings = dlg.sz_settings
            self.ctr_settings = dlg.ctr_settings
            self._refresh_all()

    def open_roi_editor_dialog(self) -> None:
        if not self.sources:
            QMessageBox.information(self, "No Sources", "Load Source Reference JPEGs first.")
            return
        cur = self._selected_result()
        init_sid = (self.deliv_src_map.get(cur.deliverable) or cur.matched_source_id) if cur else None
        dlg = SourceROIEditorDialog(self.sources, init_sid, self)
        dlg.exec()
        self._refresh_all()

    def open_source_pairing_dialog(self) -> None:
        if not self.workbook or not self.sources:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Pair Deliverable Sizes to Source JPEGs")
        dlg.resize(460, 340)
        v = QVBoxLayout(dlg)
        delivs = sorted({it.deliverable for it in self.workbook.work_order_items if it.deliverable})
        combos: Dict[str, QComboBox] = {}
        for d in delivs:
            row = QHBoxLayout()
            row.addWidget(QLabel(d), 1)
            cb = QComboBox()
            cb.addItem("None", None)
            for idx, s in enumerate(self.sources):
                cb.addItem(f"{s.filename} ({s.dimension_label})", s.id)
                if self.deliv_src_map.get(d) == s.id:
                    cb.setCurrentIndex(idx + 1)
            combos[d] = cb
            row.addWidget(cb, 2)
            v.addLayout(row)
        v.addStretch(1)
        b_ok = QPushButton("Done")
        b_ok.setProperty("accent", True)
        b_ok.clicked.connect(dlg.accept)
        v.addWidget(b_ok)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            for d, cb in combos.items():
                self.deliv_src_map[d] = cb.currentData()
            self._render_selected_inspector()

    def open_add_rule_dialog(self) -> None:
        dlg = InstructionEditorDialog(None, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.instructions.append(dlg.build_rule())
            self._refresh_all()

    def open_edit_rule_dialog(self) -> None:
        row = self.rules_list.currentRow()
        if 0 <= row < len(self.instructions):
            dlg = InstructionEditorDialog(self.instructions[row], self)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self.instructions[row] = dlg.build_rule()
                self._refresh_all()

    def export_html_report(self) -> None:
        if not self.results:
            return
        base = Path(self.workbook.file_path).stem if self.workbook else "ProjectCortado_StaticQC"
        dest, _ = QFileDialog.getSaveFileName(self, "Export Interactive HTML Report", f"{base}_QC_Report.html", "HTML Report (*.html)")
        if dest:
            data = StaticQCEngine.generate_html_bytes(self.workbook, self.results, self.extras, self.sources, self.deliv_src_map)
            Path(dest).write_bytes(data)
            self.lbl_status.setText(f"Exported HTML report to {Path(dest).name}")
            open_externally(dest)

    def export_csv_report(self) -> None:
        if not self.results:
            return
        base = Path(self.workbook.file_path).stem if self.workbook else "ProjectCortado_StaticQC"
        dest, _ = QFileDialog.getSaveFileName(self, "Export CSV Report", f"{base}_QC_Report.csv", "CSV Spreadsheet (*.csv)")
        if dest:
            Path(dest).write_bytes(StaticQCEngine.generate_csv_bytes(self.results, self.extras))
            self.lbl_status.setText(f"Exported CSV report to {Path(dest).name}")

    def export_kickback_package(self) -> None:
        if not self.results:
            return
        dlg = KickbackPackageDialog(self.results, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        base = Path(self.workbook.file_path).stem if self.workbook else "ProjectCortado_StaticQC"
        dest, _ = QFileDialog.getSaveFileName(self, "Export Vendor Kickback Package (.zip)", f"{base}_Kickback_Package.zip", "ZIP Archive (*.zip)")
        if not dest:
            return
        try:
            cnt = StaticQCEngine.export_kickback_zip(
                dest,
                self.workbook,
                self.results,
                self.sources,
                self.deliv_src_map,
                include_missing=dlg.chk_missing.isChecked(),
                include_rasters=dlg.chk_rasters.isChecked(),
                include_psds=dlg.chk_psds.isChecked(),
            )
            self.lbl_status.setText(f"Exported Vendor Kickback Package ({cnt} assets) to {Path(dest).name}")
            reveal_in_file_manager(dest)
        except Exception as exc:
            QMessageBox.critical(self, "Kickback Package Error", str(exc))

    def save_review(self) -> None:
        if not self.workbook:
            return
        base = Path(self.workbook.file_path).stem
        dest, _ = QFileDialog.getSaveFileName(self, "Save Static QC Review (.staticqc)", f"{base}_Review.staticqc", "Static QC Review (*.staticqc)")
        if not dest:
            return
        payload = {
            "schemaVersion": 5,
            "savedAt": datetime.now().isoformat(),
            "workbook": asdict(self.workbook),
            "sources": [asdict(s) for s in self.sources],
            "delivSrcMap": self.deliv_src_map,
            "finalFolder": self.final_folder,
            "instructions": [asdict(r) for r in self.instructions],
            "copyChecks": [asdict(c) for c in self.copy_checks],
            "results": [asdict(r) for r in self.results],
            "extras": [asdict(e) for e in self.extras],
        }
        Path(dest).write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        self.lbl_status.setText(f"Saved review to {Path(dest).name}")

    def load_review(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Load Saved Static QC Review", "", "Static QC Review (*.staticqc *.json)")
        if path:
            self.load_review_from_path(path)

    def load_review_from_path(self, path: str) -> None:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            wb_raw = data["workbook"]
            wo_items = [WorkOrderItem(**it) for it in wb_raw["work_order_items"]]
            mtt_list = [MTTEntry(**m) for m in wb_raw.get("mtt_list", [])]
            si_list = [SpecialInstructionRule(**r) for r in wb_raw.get("special_instructions", [])]
            self.workbook = ParsedWorkbook(
                file_path=wb_raw["file_path"],
                sheet_names=wb_raw.get("sheet_names", []),
                work_order_sheet_name=wb_raw.get("work_order_sheet_name", "Work Order"),
                special_instructions_sheet_name=wb_raw.get("special_instructions_sheet_name"),
                mtt_sheet_name=wb_raw.get("mtt_sheet_name"),
                work_order_column_headers=wb_raw.get("work_order_column_headers", []),
                mtt_column_headers=wb_raw.get("mtt_column_headers", []),
                work_order_items=wo_items,
                special_instructions=si_list,
                mtt_entries={m.normalized_locale_code: m for m in mtt_list},
                mtt_list=mtt_list,
            )
            self.sources = [
                SourceReference(
                    path=s["path"],
                    filename=s["filename"],
                    width=s["width"],
                    height=s["height"],
                    aspect_ratio=s["aspect_ratio"],
                    id=s["id"],
                    extracted_tokens=s.get("extracted_tokens", []),
                    roi_regions=[SourceROIRegion(r["role"], r["label"], NormRect(**r["rect"]), r["id"]) for r in s.get("roi_regions", [])],
                )
                for s in data.get("sources", [])
            ]
            self.deliv_src_map = data.get("delivSrcMap", {})
            self.final_folder = data.get("finalFolder")
            self.instructions = [SpecialInstructionRule(**r) for r in data.get("instructions", [])]
            self.copy_checks = [CopyColumnCheck(**c) for c in data.get("copyChecks", [])]

            loaded_res: List[QCAssetResult] = []
            for rr in data.get("results", []):
                wo = WorkOrderItem(**rr["work_order_item"])
                mtt = MTTEntry(**rr["mtt_entry"]) if rr.get("mtt_entry") else None
                tech = TechMetadata(**rr["tech_metadata"]) if rr.get("tech_metadata") else None
                vis = VisionReport(**rr["vision_report"]) if rr.get("vision_report") else None
                issues = [QCIssue(**i) for i in rr.get("issues", [])]
                loaded_res.append(
                    QCAssetResult(
                        work_order_item=wo,
                        mtt_entry=mtt,
                        applicable_instructions=[SpecialInstructionRule(**x) for x in rr.get("applicable_instructions", [])],
                        matched_file_path=rr.get("matched_file_path"),
                        matched_revision_tag=rr.get("matched_revision_tag"),
                        matched_via_all_ctas_fallback=rr.get("matched_via_all_ctas_fallback", False),
                        matched_source_id=rr.get("matched_source_id"),
                        tech_metadata=tech,
                        vision_report=vis,
                        issues=issues,
                        automated_status=rr.get("automated_status", "Pending"),
                        base_automated_status=rr.get("base_automated_status", "Pending"),
                        sign_off=rr.get("sign_off", "Pending"),
                        completed_checklist=rr.get("completed_checklist", []),
                        operator_notes=rr.get("operator_notes", ""),
                        id=rr["id"],
                    )
                )
            self.results = loaded_res
            self.extras = [ExtraFolderFile(**e) for e in data.get("extras", [])]
            self.selected_result_id = self.results[0].id if self.results else None
            self._refresh_filter_combos()
            self.lbl_status.setText(f"Loaded review '{Path(path).name}' ({len(self.results)} assets).")
            self._refresh_all()
        except Exception as exc:
            QMessageBox.critical(self, "Load Review Error", str(exc))

    # MARK: - Internal UI Refresh & Helpers

    def _on_ocr_toggled(self, val: bool) -> None:
        self.run_ocr = val

    def _switch_workspace_tab(self, index: int) -> None:
        self.workspace_stack.setCurrentIndex(index)
        for idx, btn in enumerate([self.nav_deliverables, self.nav_extras, self.nav_mtt, self.nav_rules]):
            btn.set_selected(idx == index)

    def _set_status_filter(self, key: str) -> None:
        self.status_filter = key
        self._refresh_kpi_pills()
        self._populate_deliverables_views()

    def _set_view_mode(self, mode: str) -> None:
        self.view_mode = mode
        self.views_stack.setCurrentIndex(0 if mode == "table" else 1)
        self.btn_view_table.setProperty("accent", mode == "table")
        self.btn_view_grid.setProperty("accent", mode == "grid")
        self.btn_view_table.style().polish(self.btn_view_table)
        self.btn_view_grid.style().polish(self.btn_view_grid)
        self._populate_deliverables_views()

    def _set_compare_mode(self, mode: str) -> None:
        self.compare_mode = mode
        for m, b in self.cmp_buttons.items():
            b.setProperty("accent", m == mode)
            b.style().polish(b)
        self.source_canvas.setVisible(mode == "Side-by-Side")
        self.wipe_slider.setVisible(mode == "Wipe")
        self._render_inspector_stage()

    def _refresh_filter_combos(self) -> None:
        self.cb_deliv_filter.blockSignals(True)
        self.cb_type_filter.blockSignals(True)
        self.cb_deliv_filter.clear()
        self.cb_deliv_filter.addItem("All Sizes")
        self.cb_type_filter.clear()
        self.cb_type_filter.addItem("All Types")
        if self.workbook:
            for d in sorted({it.deliverable for it in self.workbook.work_order_items if it.deliverable}):
                self.cb_deliv_filter.addItem(d)
            for t in sorted({it.file_type for it in self.workbook.work_order_items if it.file_type}):
                self.cb_type_filter.addItem(t)
        self.cb_deliv_filter.blockSignals(False)
        self.cb_type_filter.blockSignals(False)

    def _filtered_results(self) -> List[QCAssetResult]:
        q = self.ed_search.text().strip().lower()
        d_f = self.cb_deliv_filter.currentText()
        t_f = self.cb_type_filter.currentText()
        out: List[QCAssetResult] = []
        for r in self.results:
            if d_f and d_f != "All Sizes" and r.deliverable != d_f:
                continue
            if t_f and t_f != "All Types" and r.file_type != t_f:
                continue
            if self.status_filter == "Pass" and r.automated_status != "Pass":
                continue
            if self.status_filter == "Needs Review" and r.automated_status != "Needs Review":
                continue
            if self.status_filter == "Fail" and r.automated_status != "Fail":
                continue
            if self.status_filter == "Missing" and r.automated_status != "Missing":
                continue
            if self.status_filter == "Kickback" and r.sign_off != "Kickback":
                continue
            if self.status_filter == "Pending" and r.sign_off != "Pending":
                continue
            if q:
                hay = f"{r.filename} {r.actual_filename} {r.locale_code} {r.work_order_item.localized_main_title} {r.operator_notes}".lower()
                if q not in hay:
                    continue
            out.append(r)
        return out

    def _refresh_all(self) -> None:
        self.main_stack.setCurrentIndex(0 if self.workbook is None else 1)

        # Sidebar slots
        self.slot_workbook.set_state(
            Path(self.workbook.file_path).name if self.workbook else "Drop or click to select",
            self.workbook is not None,
        )
        self.slot_sources.set_state(
            f"{len(self.sources)} file(s) • {len(self.deliv_src_map)} paired" if self.sources else "Drop or click to add",
            bool(self.sources),
        )
        self.btn_pair_sources.setVisible(bool(self.sources))
        self.slot_final.set_state(
            Path(self.final_folder).name if self.final_folder else "Drop or click to select",
            self.final_folder is not None,
        )

        # Sidebar badges
        self.nav_deliverables.set_badge(str(len(self.results)))
        self.nav_extras.set_badge(str(len(self.extras)), DarkroomPalette.WARNING if self.extras else None)
        self.nav_mtt.set_badge(str(len(self.workbook.mtt_list) if self.workbook else 0))
        en_rules = sum(1 for r in self.instructions if r.is_enabled)
        self.nav_rules.set_badge(f"{en_rules}/{len(self.instructions)}")

        en_cols = sum(1 for c in self.copy_checks if c.is_enabled)
        self.cfg_copy_cols.set_badge(f"{en_cols} active")
        en_guides = sum(1 for g in self.safe_guides if g.is_enabled)
        self.cfg_safe_zones.set_badge(f"{en_guides} guides" if self.sz_settings.is_enabled else "Off")
        roi_tot = sum(len(s.roi_regions) for s in self.sources)
        self.cfg_rois.set_badge(f"{roi_tot} boxes")

        self._refresh_kpi_pills()
        self._populate_deliverables_views()
        self._populate_secondary_tables()
        self._render_selected_inspector()
        self.state_changed.emit()

    def _refresh_kpi_pills(self) -> None:
        counts = {
            "All": len(self.results),
            "Pass": sum(1 for r in self.results if r.automated_status == "Pass"),
            "Needs Review": sum(1 for r in self.results if r.automated_status == "Needs Review"),
            "Fail": sum(1 for r in self.results if r.automated_status == "Fail"),
            "Missing": sum(1 for r in self.results if r.automated_status == "Missing"),
            "Kickback": sum(1 for r in self.results if r.sign_off == "Kickback"),
            "Pending": sum(1 for r in self.results if r.sign_off == "Pending"),
        }
        for key, btn in self.kpi_buttons.items():
            short = "Review" if key == "Needs Review" else key
            btn.setText(f"{short} {counts[key]}")
            btn.setProperty("accent", self.status_filter == key)
            btn.style().polish(btn)
        disc = self.last_diag.supported_files_discovered if self.last_diag else 0
        self.lbl_discovered.setText(f"Discovered: {disc}")

    def _status_hex(self, status: str) -> str:
        return {
            "Pass": DarkroomPalette.PASS,
            "Needs Review": DarkroomPalette.WARNING,
            "Fail": DarkroomPalette.FAIL,
            "Missing": DarkroomPalette.MISSING,
        }.get(status, DarkroomPalette.TEXT_SECONDARY)

    def _populate_deliverables_views(self) -> None:
        filtered = self._filtered_results()

        # Table View
        self.table.blockSignals(True)
        self.table.setRowCount(len(filtered))
        selected_row = -1
        for row_idx, r in enumerate(filtered):
            if r.id == self.selected_result_id:
                selected_row = row_idx
            col = self._status_hex(r.automated_status)
            st_item = QTableWidgetItem(f"● {r.automated_status}")
            st_item.setForeground(QColor(col))
            st_item.setData(Qt.ItemDataRole.UserRole, r.id)
            self.table.setItem(row_idx, 0, st_item)
            self.table.setItem(row_idx, 1, QTableWidgetItem(r.locale_code))
            self.table.setItem(row_idx, 2, QTableWidgetItem(r.file_type))

            tags = []
            if (r.psd_report and r.psd_report.all_ctas.is_all_ctas) or r.matched_via_all_ctas_fallback:
                tags.append("[ALLCTAS]")
            if r.safe_zone_report and not r.safe_zone_report.passed:
                tags.append("[SZ]")
            if r.lockup_centering_report and r.lockup_centering_report.has_failure:
                tags.append("[CTR]")
            if r.matched_revision_tag:
                tags.append(f"[{r.matched_revision_tag}]")
            fn_disp = f"{r.filename}  {' '.join(tags)}".strip()
            self.table.setItem(row_idx, 3, QTableWidgetItem(fn_disp))

            dims = r.tech_metadata.dimension_string if r.tech_metadata else "—"
            d_item = QTableWidgetItem(dims)
            if r.tech_metadata and dims != r.work_order_item.dimension_string:
                d_item.setForeground(QColor(DarkroomPalette.FAIL))
            self.table.setItem(row_idx, 4, d_item)
            self.table.setItem(row_idx, 5, QTableWidgetItem(r.audit_progress_label))
            self.table.setItem(row_idx, 6, QTableWidgetItem(r.sign_off))

        if selected_row >= 0:
            self.table.selectRow(selected_row)
        self.table.blockSignals(False)

        # Contact Sheet Grid View (populate when active)
        while self.grid_layout.count():
            child = self.grid_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        if self.view_mode == "grid":
            cols = 3
            for idx, r in enumerate(filtered[:180]):
                card = DarkroomCard()
                card.setCursor(Qt.CursorShape.PointingHandCursor)
                if r.id == self.selected_result_id:
                    card.setStyleSheet(
                        f"#DarkroomCard {{ background-color: {DarkroomPalette.SURFACE}; "
                        f"border: 2px solid {DarkroomPalette.ACCENT}; border-radius: 10px; }}"
                    )
                thumb_lbl = QLabel()
                thumb_lbl.setFixedHeight(130)
                thumb_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                thumb_lbl.setStyleSheet(f"background: {DarkroomPalette.STAGE_BG}; border-radius: 6px;")
                pm = self._get_pixmap(r.matched_file_path, 300)
                if pm:
                    thumb_lbl.setPixmap(pm.scaled(220, 124, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                else:
                    thumb_lbl.setText("Missing / No Preview")
                card.vbox.addWidget(thumb_lbl)

                top_h = QHBoxLayout()
                loc_l = QLabel(f"{r.locale_code} • {r.file_type}")
                loc_l.setStyleSheet("font-weight: 700; font-size: 11px; background: transparent;")
                top_h.addWidget(loc_l)
                top_h.addStretch(1)
                top_h.addWidget(make_status_pill(r.automated_status, self._status_hex(r.automated_status)))
                card.vbox.addLayout(top_h)

                fn_l = QLabel(r.filename)
                fn_l.setStyleSheet(f"color: {DarkroomPalette.TEXT_SECONDARY}; font-size: 10px; background: transparent;")
                card.vbox.addWidget(fn_l)
                card.mousePressEvent = lambda e, rid=r.id: self._select_result_by_id(rid)
                self.grid_layout.addWidget(card, idx // cols, idx % cols)

    def _populate_secondary_tables(self) -> None:
        self.extra_table.setRowCount(len(self.extras))
        for i, ex in enumerate(self.extras):
            self.extra_table.setItem(i, 0, QTableWidgetItem(ex.filename))
            self.extra_table.setItem(i, 1, QTableWidgetItem(ex.relative_path))
            self.extra_table.setItem(i, 2, QTableWidgetItem(ex.suggested_work_order_filename or "No close match"))

        mtt_list = self.workbook.mtt_list if self.workbook else []
        self.mtt_table.setRowCount(len(mtt_list))
        for i, e in enumerate(mtt_list):
            self.mtt_table.setItem(i, 0, QTableWidgetItem(e.target_language_code))
            self.mtt_table.setItem(i, 1, QTableWidgetItem(e.target_language_name))
            self.mtt_table.setItem(i, 2, QTableWidgetItem(e.main_title_translation.replace("\n", " / ")))
            self.mtt_table.setItem(i, 3, QTableWidgetItem(e.branding))
            self.mtt_table.setItem(i, 4, QTableWidgetItem(" | ".join(x for x in (e.cta, e.tagline) if x)))

        self.rules_list.blockSignals(True)
        self.rules_list.clear()
        en = sum(1 for r in self.instructions if r.is_enabled)
        self.lbl_rules_hdr.setText(f"Special Instructions ({en}/{len(self.instructions)} Enabled)")
        for r in self.instructions:
            item = QListWidgetItem(f"{r.title}  [{r.scope} • {r.violation_severity}]  —  {r.logic_summary}")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if r.is_enabled else Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, r.id)
            self.rules_list.addItem(item)
        self.rules_list.blockSignals(False)

    def _on_rule_checked(self, item: QListWidgetItem) -> None:
        rid = item.data(Qt.ItemDataRole.UserRole)
        for r in self.instructions:
            if r.id == rid:
                r.is_enabled = (item.checkState() == Qt.CheckState.Checked)
        self._refresh_all()

    def _toggle_all_rules(self, val: bool) -> None:
        for r in self.instructions:
            r.is_enabled = val
        self._refresh_all()

    def _on_table_selection(self) -> None:
        items = self.table.selectedItems()
        if not items:
            return
        rid = items[0].data(Qt.ItemDataRole.UserRole)
        if rid:
            self.selected_result_id = rid
            self._render_selected_inspector()

    def _select_result_by_id(self, rid: str) -> None:
        self.selected_result_id = rid
        self._populate_deliverables_views()
        self._render_selected_inspector()

    def _selected_result(self) -> Optional[QCAssetResult]:
        if not self.selected_result_id:
            return None
        return next((r for r in self.results if r.id == self.selected_result_id), None)

    def _get_pixmap(self, path: Optional[str], max_px: int = 1400) -> Optional[QPixmap]:
        if not path or not Path(path).is_file():
            return None
        key = f"{path}:{max_px}"
        if key in self._pixmap_cache:
            return self._pixmap_cache[key]
        bgr = ImageTechInspector.load_bgr(path, max_pixel_size=max_px)
        if bgr is None:
            return None
        rgb = bgr[:, :, ::-1].copy()
        h, w, ch = rgb.shape
        qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888)
        pm = QPixmap.fromImage(qimg)
        self._pixmap_cache[key] = pm
        return pm

    def _render_inspector_stage(self) -> None:
        r = self._selected_result()
        if not r:
            self.source_canvas.set_content(None)
            self.final_canvas.set_content(None)
            return

        src_id = self.deliv_src_map.get(r.deliverable) or r.matched_source_id
        src = next((s for s in self.sources if s.id == src_id), None)
        src_pm = self._get_pixmap(src.path if src else None, 1400)
        fin_pm = self._get_pixmap(r.matched_file_path, 1400)

        w = (r.tech_metadata.width if r.tech_metadata else None) or r.work_order_item.expected_width
        h = (r.tech_metadata.height if r.tech_metadata else None) or r.work_order_item.expected_height
        guide = SafeZoneEvaluator.matching_guide(w, h, r.actual_filename, r.deliverable, self.safe_guides) if (w and h) else None

        self.source_canvas.set_content(
            src_pm,
            rois=src.roi_regions if src else [],
            show_sz=False,
            show_ctr=False,
            show_rois=self.chk_stage_rois.isChecked(),
            show_ocr=False,
        )
        self.final_canvas.set_content(
            fin_pm,
            wipe_pixmap=src_pm,
            mode="wipe" if self.compare_mode == "Wipe" else "single",
            wipe_fraction=self.wipe_slider.value() / 100.0,
            safe_guide=guide,
            sz_violations=r.safe_zone_report.violations if r.safe_zone_report else [],
            center_report=r.lockup_centering_report,
            rois=src.roi_regions if src else [],
            ocr_boxes=r.vision_report.boxes if r.vision_report else [],
            show_sz=self.chk_stage_sz.isChecked(),
            show_ctr=self.chk_stage_ctr.isChecked(),
            show_rois=self.chk_stage_rois.isChecked(),
            show_ocr=self.chk_stage_ocr.isChecked(),
        )

    def _clear_layout(self, layout: QVBoxLayout) -> None:
        while layout.count():
            child = layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

    def _render_selected_inspector(self) -> None:
        while self.insp_status_slot.count():
            ch = self.insp_status_slot.takeAt(0)
            if ch.widget():
                ch.widget().deleteLater()

        r = self._selected_result()
        self._render_inspector_stage()

        if not r:
            self.lbl_insp_filename.setText("Select a Deliverable to Inspect")
            self.lbl_insp_meta.setText("Click any row or contact-sheet card to inspect artwork, safe zones, PSD layers & copy.")
            return

        self.lbl_insp_filename.setText(r.filename)
        dims = r.tech_metadata.dimension_string if r.tech_metadata else r.work_order_item.dimension_string
        size_str = r.tech_metadata.formatted_file_size if r.tech_metadata else "Missing"
        self.lbl_insp_meta.setText(f"{r.deliverable}  •  {r.work_order_item.target_language} ({r.locale_code})  •  {dims}  •  {size_str}")
        self.insp_status_slot.addWidget(make_status_pill(r.automated_status, self._status_hex(r.automated_status)))

        # Tab 1: Summary & Copy
        self._clear_layout(self.t1_layout)
        spec_card = DarkroomCard("Specs & Layout Verification")
        gt_title = (r.mtt_entry.main_title_translation if r.mtt_entry else r.work_order_item.localized_main_title).replace("\n", " ↵ ")
        rows_info = [
            ("MTT Localized Title", gt_title),
            ("Expected Branding", r.effective_expected_branding),
            ("Dimensions", f"Expected {r.work_order_item.dimension_string}  •  Actual {r.tech_metadata.dimension_string if r.tech_metadata else 'Missing'}"),
        ]
        if r.safe_zone_report:
            rows_info.append(("Safe Zone", r.safe_zone_report.summary_text))
        if r.lockup_centering_report:
            rows_info.append(("CTA Lockup Center", r.lockup_centering_report.summary_text))
        if r.vision_report:
            rows_info.append(("Visual Similarity", r.vision_report.visual_similarity_summary))
        for k, v in rows_info:
            lbl = QLabel(f"<span style='color:{DarkroomPalette.TEXT_SECONDARY};'>{k}:</span>  <strong>{v}</strong>")
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            spec_card.vbox.addWidget(lbl)
        self.t1_layout.addWidget(spec_card)

        if r.vision_report and r.vision_report.title_diff_html and r.vision_report.title_check_status != "Matched":
            diff_card = DarkroomCard("Title OCR Character Diff", f"{r.vision_report.title_diff_percent} Match", DarkroomPalette.WARNING)
            d_lbl = QLabel(r.vision_report.title_diff_html)
            d_lbl.setWordWrap(True)
            d_lbl.setStyleSheet(f"font-family: Consolas, monospace; font-size: 13px; background: {DarkroomPalette.INPUT_BG}; padding: 8px; border-radius: 6px;")
            diff_card.vbox.addWidget(d_lbl)
            self.t1_layout.addWidget(diff_card)

        if r.copy_check_outcomes:
            cc_card = DarkroomCard(f"Configured Copy Column Checks ({len(r.copy_check_outcomes)})")
            for out in r.copy_check_outcomes:
                st_col = DarkroomPalette.PASS if out.is_passed else (DarkroomPalette.FAIL if out.status == "Not Found" else DarkroomPalette.WARNING)
                line = QLabel(f"<strong>{out.label}</strong> [{out.column_name}] — <span style='color:{st_col};font-weight:700;'>{out.status_display_label}</span><br><span style='color:{DarkroomPalette.TEXT_SECONDARY};'>Expected: {out.expected_text.replace(chr(10), ' ↵ ')}</span>")
                line.setWordWrap(True)
                cc_card.vbox.addWidget(line)
            self.t1_layout.addWidget(cc_card)

        iss_card = DarkroomCard(f"Automated QC Findings ({len(r.issues)})")
        if not r.issues:
            ok_l = QLabel("✓ No automated issues detected.")
            ok_l.setStyleSheet(f"color: {DarkroomPalette.PASS}; font-weight: 700;")
            iss_card.vbox.addWidget(ok_l)
        else:
            for iss in r.issues:
                c = DarkroomPalette.FAIL if iss.severity == "FAIL" else (DarkroomPalette.WARNING if iss.severity == "WARN" else DarkroomPalette.ACCENT)
                il = QLabel(f"<span style='color:{c};font-weight:800;'>[{iss.severity}]</span> <strong>{iss.category}:</strong> {iss.message}")
                il.setWordWrap(True)
                il.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                iss_card.vbox.addWidget(il)
        self.t1_layout.addWidget(iss_card)
        self.t1_layout.addStretch(1)

        # Tab 2: PSD Layers
        self._clear_layout(self.t2_layout)
        if r.psd_report:
            psd = r.psd_report
            if psd.all_ctas.is_all_ctas:
                ac = DarkroomCard("ALLCTAS Multi-State CTA Groups", psd.all_ctas.summary_line, DarkroomPalette.INDIGO)
                if psd.all_ctas.pre_texts:
                    ac.vbox.addWidget(QLabel(f"PRE Copy: {' | '.join(psd.all_ctas.pre_texts)}"))
                if psd.all_ctas.post_texts:
                    ac.vbox.addWidget(QLabel(f"POST Copy: {' | '.join(psd.all_ctas.post_texts)}"))
                self.t2_layout.addWidget(ac)

            meta_c = DarkroomCard(
                "PSB / PSD Typography & Layers",
                f"{psd.total_layer_count} layers • {psd.text_layer_count} text • {psd.smart_object_count} smart",
            )
            meta_c.vbox.addWidget(QLabel(f"Detected Fonts: {', '.join(psd.all_fonts) if psd.all_fonts else 'None'}"))
            for lyr in psd.layers[:60]:
                if lyr.kind in ("Text", "Group", "Smart Object"):
                    vis_s = "👁" if lyr.effective_visible else "🚫"
                    txt_s = f'  →  "{lyr.text_content.replace(chr(10), " ↵ ")}"' if lyr.text_content else ""
                    ll = QLabel(f"{vis_s} [{lyr.kind}] {lyr.full_path}{txt_s}")
                    ll.setStyleSheet(f"color: {DarkroomPalette.PASS if lyr.kind == 'Text' else DarkroomPalette.TEXT_PRIMARY}; font-size: 11px;")
                    ll.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                    meta_c.vbox.addWidget(ll)
            self.t2_layout.addWidget(meta_c)
        else:
            nc = DarkroomCard("PSD / PSB Layer Inspector")
            nc.vbox.addWidget(QLabel("Select a .psd or .psb deliverable to inspect live UTF-16 text layers, fonts, and ALLCTAS groups."))
            self.t2_layout.addWidget(nc)
        self.t2_layout.addStretch(1)

        # Tab 3: Checklist & Notes
        for lbl_txt, cb in self.audit_checks.items():
            cb.blockSignals(True)
            cb.setChecked(lbl_txt in r.completed_checklist)
            cb.blockSignals(False)
        self.ed_notes.blockSignals(True)
        self.ed_notes.setPlainText(r.operator_notes)
        self.ed_notes.blockSignals(False)

        # Tab 4: OCR & Rules
        self._clear_layout(self.t4_layout)
        if r.applicable_instructions:
            rc = DarkroomCard(f"Applicable Special Instructions ({len(r.applicable_instructions)})")
            for rl in r.applicable_instructions:
                rl_lbl = QLabel(f"<strong>{rl.title}</strong> [{rl.scope}]<br><span style='color:{DarkroomPalette.TEXT_SECONDARY};'>{' • '.join(rl.body_lines)}</span>")
                rl_lbl.setWordWrap(True)
                rc.vbox.addWidget(rl_lbl)
            self.t4_layout.addWidget(rc)

        if r.vision_report:
            oc = DarkroomCard("Offline RapidOCR Transcript", f"{len(r.vision_report.passes_executed)} pass(es)")
            txt_box = QLabel(r.vision_report.full_recognized_text or "(No text recognized)")
            txt_box.setWordWrap(True)
            txt_box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            txt_box.setStyleSheet(f"font-family: Consolas, monospace; font-size: 11px; background: {DarkroomPalette.INPUT_BG}; padding: 8px; border-radius: 6px;")
            oc.vbox.addWidget(txt_box)
            self.t4_layout.addWidget(oc)
        self.t4_layout.addStretch(1)

    def _on_audit_toggled(self, item_lbl: str, checked: bool) -> None:
        r = self._selected_result()
        if not r:
            return
        if checked and item_lbl not in r.completed_checklist:
            r.completed_checklist.append(item_lbl)
        elif not checked and item_lbl in r.completed_checklist:
            r.completed_checklist.remove(item_lbl)
        self._populate_deliverables_views()

    def _append_note_template(self, text: str) -> None:
        cur = self.ed_notes.toPlainText().strip()
        if not cur:
            self.ed_notes.setPlainText(text)
        elif text not in cur:
            self.ed_notes.setPlainText(f"{cur}\n{text}")

    def _on_notes_edited(self) -> None:
        r = self._selected_result()
        if r:
            r.operator_notes = self.ed_notes.toPlainText()

    def _set_sign_off(self, state: str) -> None:
        r = self._selected_result()
        if not r:
            return
        r.sign_off = state
        if state == "Approved":
            r.automated_status = "Pass"
        elif state == "Kickback":
            r.automated_status = "Fail"
        else:
            r.automated_status = r.base_automated_status
        self._refresh_all()

    def _reveal_selected(self) -> None:
        r = self._selected_result()
        if r and r.matched_file_path:
            reveal_in_file_manager(r.matched_file_path)
