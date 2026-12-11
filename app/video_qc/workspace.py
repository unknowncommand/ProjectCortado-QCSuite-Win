import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.paths import open_externally, reveal_in_file_manager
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
    VideoExcelManifestDialog,
    VideoGFXScanSettingsDialog,
    VideoTechSpecsDialog,
    VideoVOSafeZonesDialog,
)
from .engine import VideoQCEngine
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
)
from .scrubber import VideoScrubberWidget
from .services import (
    EPRPresetParser,
    GFXMarkerService,
    SubtitleService,
    TextMatcher,
    VideoExcelService,
    VideoOCRService,
    VOLanguageService,
    format_timecode,
)


class _VideoBatchWorker(QThread):
    progress_sig = pyqtSignal(int, int, int, object)  # idx, completed, total, updated_item
    finished_sig = pyqtSignal(bool)

    def __init__(self, work_indices: List[int], items_snapshot: List[VideoQCItem], max_workers: int, kwargs: dict) -> None:
        super().__init__()
        self.work_indices = work_indices
        self.items_snapshot = items_snapshot
        self.max_workers = max(1, max_workers)
        self.kwargs = kwargs
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        total = len(self.work_indices)
        completed = 0
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            fut_map = {
                pool.submit(
                    VideoQCEngine.process_single_item,
                    self.items_snapshot[idx],
                    cancel_flag=lambda: self._cancelled,
                    **self.kwargs,
                ): idx
                for idx in self.work_indices
            }
            for fut in as_completed(fut_map):
                if self._cancelled:
                    break
                idx = fut_map[fut]
                try:
                    updated = fut.result()
                except Exception as exc:
                    updated = self.items_snapshot[idx]
                    updated.status_label = "ERROR"
                completed += 1
                self.progress_sig.emit(idx, completed, total, updated)
        self.finished_sig.emit(self._cancelled)


class VideoWorkspaceWidget(QWidget):
    """1:1 Darkroom Studio Video Script & Technical QC workspace (PyQt6)."""

    state_changed = pyqtSignal()

    def __init__(self, mode_switcher: ModeSwitcherWidget, parent=None) -> None:
        super().__init__(parent)
        self.mode_switcher = mode_switcher

        # Inputs & Settings
        self.excel_path: Optional[str] = None
        self.video_folder: Optional[str] = None
        self.subtitles_folder: Optional[str] = None
        self.extra_presets_folder: Optional[str] = None
        self.loaded_presets: List[EncodingPreset] = EPRPresetParser.load_bundled_presets()
        self.loaded_subtitles: List[SubtitleFile] = []

        self.sheets: List[SheetSummary] = []
        self.selected_sheet: str = ""
        self.header_row: int = 1
        self.columns: List[ExcelColumn] = []
        self.locale_col: str = ""
        self.selected_text_cols: Set[str] = set()

        self.use_manifest: bool = False
        self.manifest_sheet: str = ""
        self.manifest_header_row: int = 1
        self.manifest_columns: List[ExcelColumn] = []
        self.manifest_file_col: str = ""
        self.manifest_sub_col: str = ""
        self.manifest_vo_col: str = ""

        self.sample_interval: float = 1.0
        self.pass_threshold: float = 0.90
        self.review_threshold: float = 0.75
        self.max_workers: int = 3

        self.enable_subs: bool = True
        self.check_unexp_subs: bool = True
        self.restrict_subs_bottom: bool = True

        self.whisper_model_path: Optional[str] = VOLanguageService.find_default_model()
        self.enable_vo: bool = bool(VOLanguageService.whisper_cli_path() and self.whisper_model_path)
        self.vo_confidence: float = 0.65

        self.enable_sz: bool = True
        self.sz_profile: str = "Auto (Filename & Aspect Ratio)"
        self.fail_on_sz: bool = True

        self.enable_specs: bool = True
        self.bitrate_tol: float = 0.15
        self.enable_loudness: bool = True
        self.use_fallback_loudness: bool = False
        self.fallback_lufs: float = -23.0
        self.fallback_peak: float = -2.0

        self.use_gfx_markers: bool = True
        self.strict_marker_only: bool = True
        self.marker_fallback_full: bool = False
        self.gfx_profiles: List[GFXReferenceProfile] = []
        self.active_profile_id: Optional[str] = None

        self._rows_by_locale: Dict[str, ExpectedScriptRow] = {}
        self._expected_files: List[ExpectedFileEntry] = []

        self.items: List[VideoQCItem] = []
        self.selected_item_id: Optional[str] = None
        self.filter_key: str = "All"
        self.is_scanning: bool = False
        self._worker: Optional[_VideoBatchWorker] = None
        self._playhead_time: float = 0.0
        self._draft_roi: Optional[VideoNormRect] = None
        self._is_drawing_roi: bool = False

        self._build_ui()
        self._refresh_all()

    def _build_ui(self) -> None:
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # 1. Compact Darkroom Sidebar (Matching Static Mode)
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
        in_card = DarkroomCard()
        in_card.vbox.setContentsMargins(7, 7, 7, 7)
        in_card.vbox.setSpacing(6)

        self.slot_excel = DropInputSlot("Excel Script (.xlsx)", "Drop or click to select")
        self.slot_excel.clicked.connect(self.pick_excel)
        self.slot_excel.files_dropped.connect(self._on_excel_drop)

        self.slot_videos = DropInputSlot("Video Folder", "Drop or click to select")
        self.slot_videos.clicked.connect(self.pick_video_folder)
        self.slot_videos.files_dropped.connect(self._on_video_drop)

        self.slot_subs = DropInputSlot("Subtitles (.itt / .srt)", "Drop or click to select")
        self.slot_subs.clicked.connect(self.pick_subtitles_folder)
        self.slot_subs.files_dropped.connect(self._on_subs_drop)

        in_card.vbox.addWidget(self.slot_excel)
        in_card.vbox.addWidget(self.slot_videos)
        in_card.vbox.addWidget(self.slot_subs)
        sb_v.addWidget(in_card)

        # QC Configuration Sheets
        sb_v.addWidget(make_section_header("QC Configuration"))
        self.cfg_excel = SidebarConfigButton("Excel & Manifest", "Not set")
        self.cfg_specs = SidebarConfigButton("Tech Specs (.epr)", f"{len(self.loaded_presets)} presets")
        self.cfg_vo_sz = SidebarConfigButton("VO, Subs & Safe Zone", "Auto")
        self.cfg_gfx = SidebarConfigButton("GFX Markers & Scan", "1.0s")

        self.cfg_excel.clicked.connect(self.open_excel_manifest_dialog)
        self.cfg_specs.clicked.connect(self.open_tech_specs_dialog)
        self.cfg_vo_sz.clicked.connect(self.open_vo_sz_dialog)
        self.cfg_gfx.clicked.connect(self.open_gfx_scan_dialog)

        sb_v.addWidget(self.cfg_excel)
        sb_v.addWidget(self.cfg_specs)
        sb_v.addWidget(self.cfg_vo_sz)
        sb_v.addWidget(self.cfg_gfx)

        # Active Checks Quick Switches
        sb_v.addWidget(make_section_header("Active Checks"))
        self.chk_q_subs = QCheckBox("Subtitles Check")
        self.chk_q_subs.setChecked(self.enable_subs)
        self.chk_q_subs.toggled.connect(lambda v: self._toggle_quick("subs", v))

        self.chk_q_specs = QCheckBox("Tech Specs (.epr)")
        self.chk_q_specs.setChecked(self.enable_specs)
        self.chk_q_specs.toggled.connect(lambda v: self._toggle_quick("specs", v))

        self.chk_q_vo = QCheckBox("VO Language")
        self.chk_q_vo.setChecked(self.enable_vo)
        self.chk_q_vo.toggled.connect(lambda v: self._toggle_quick("vo", v))

        self.chk_q_sz = QCheckBox("Safe Zones")
        self.chk_q_sz.setChecked(self.enable_sz)
        self.chk_q_sz.toggled.connect(lambda v: self._toggle_quick("sz", v))

        for c in (self.chk_q_subs, self.chk_q_specs, self.chk_q_vo, self.chk_q_sz):
            sb_v.addWidget(c)

        sb_v.addStretch(1)
        scroll.setWidget(sb_body)
        sb_layout.addWidget(scroll, 1)

        # Pinned Status Footer
        f_box = QFrame()
        f_box.setStyleSheet(f"background-color: {DarkroomPalette.SURFACE}; border-top: 1px solid #252935;")
        fv = QVBoxLayout(f_box)
        fv.setContentsMargins(12, 8, 12, 10)
        fv.setSpacing(5)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setVisible(False)
        self.lbl_status = QLabel("Select an Excel script (.xlsx) and a folder of localized videos.")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet(f"color: {DarkroomPalette.TEXT_SECONDARY}; font-size: 10.5px;")
        fv.addWidget(self.progress_bar)
        fv.addWidget(self.lbl_status)
        sb_layout.addWidget(f_box)

        splitter.addWidget(sidebar)

        # 2. Main Stack: 3-Step Onboarding Canvas OR Split Queue + Pinned Video Inspector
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

        t = QLabel("Project Cortado - QC Suite — Video Script")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        t.setStyleSheet("font-size: 22px; font-weight: 800;")
        s = QLabel("100% offline video localization QC with RapidOCR, 25 bundled .epr presets, .itt/.srt cues, whisper-cpp VO ID & safe zones.")
        s.setAlignment(Qt.AlignmentFlag.AlignCenter)
        s.setStyleSheet(f"color: {DarkroomPalette.TEXT_SECONDARY}; font-size: 13px;")
        v.addWidget(t)
        v.addWidget(s)
        v.addSpacing(18)

        cards = QHBoxLayout()
        cards.addStretch(1)
        for step, head, desc, fn in [
            ("STEP 1", "Excel Script (.xlsx)", "Drop your localization grid & optional Expected Files manifest tab.", self.pick_excel),
            ("STEP 2", "Video Folder", "Select localized .mov / .mp4 deliverables (_R1/_R2 & subfolders supported).", self.pick_video_folder),
            ("STEP 3", "Subtitles Folder", "Optional .itt / .srt folder to verify burned-in cues or catch leaks.", self.pick_subtitles_folder),
        ]:
            c = DarkroomCard(step)
            c.setFixedSize(240, 130)
            c.setCursor(Qt.CursorShape.PointingHandCursor)
            hl = QLabel(head)
            hl.setStyleSheet("font-size: 14px; font-weight: 700; background: transparent;")
            dl = QLabel(desc)
            dl.setWordWrap(True)
            dl.setStyleSheet(f"color: {DarkroomPalette.TEXT_SECONDARY}; font-size: 11px; background: transparent;")
            c.vbox.addWidget(hl)
            c.vbox.addWidget(dl)
            c.vbox.addStretch(1)
            c.mousePressEvent = lambda e, cb=fn: cb()
            cards.addWidget(c)
        cards.addStretch(1)
        v.addLayout(cards)
        v.addSpacing(18)

        brow = QHBoxLayout()
        brow.addStretch(1)
        b_ex = QPushButton("Open Excel Script…")
        b_ex.setProperty("accent", True)
        b_ex.clicked.connect(self.pick_excel)
        b_vf = QPushButton("Select Video Folder…")
        b_vf.clicked.connect(self.pick_video_folder)
        b_ld = QPushButton("Load Saved Review (.vsvreview)…")
        b_ld.clicked.connect(self.load_review)
        brow.addWidget(b_ex)
        brow.addWidget(b_vf)
        brow.addWidget(b_ld)
        brow.addStretch(1)
        v.addLayout(brow)
        v.addStretch(1)
        return page

    def _build_active_workspace(self) -> QWidget:
        split = QSplitter(Qt.Orientation.Horizontal)

        # Center Queue Pane
        center = QWidget()
        cv = QVBoxLayout(center)
        cv.setContentsMargins(10, 10, 10, 8)
        cv.setSpacing(8)

        # Clickable KPI Filter Strip
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(5)
        self.kpi_buttons: Dict[str, QPushButton] = {}
        for k in ["All", "Issues", "Pass", "Missing / Extra", "Modified"]:
            b = QPushButton(f"{k} 0")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda checked=False, fk=k: self._set_filter(fk))
            self.kpi_buttons[k] = b
            kpi_row.addWidget(b)
        kpi_row.addStretch(1)
        cv.addLayout(kpi_row)

        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Filter filename, locale, preset, or notes…")
        self.ed_search.textChanged.connect(self._populate_queue)
        cv.addWidget(self.ed_search)

        self.queue_table = QTableWidget(0, 4)
        self.queue_table.setHorizontalHeaderLabels(["Status", "Locale", "Filename", "Tags / Score"])
        self.queue_table.verticalHeader().setVisible(False)
        self.queue_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.queue_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.queue_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.queue_table.setAlternatingRowColors(True)
        hdr = self.queue_table.horizontalHeader()
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for ci, w in [(0, 98), (1, 66), (3, 125)]:
            self.queue_table.setColumnWidth(ci, w)
        self.queue_table.itemSelectionChanged.connect(self._on_queue_selected)
        cv.addWidget(self.queue_table, 1)

        split.addWidget(center)

        # Right Pinned Video Inspector
        split.addWidget(self._build_right_inspector())
        split.setSizes([450, 710])
        return split

    def _build_right_inspector(self) -> QWidget:
        panel = QWidget()
        panel.setStyleSheet(f"background-color: {DarkroomPalette.CANVAS_BG};")
        pv = QVBoxLayout(panel)
        pv.setContentsMargins(0, 0, 0, 0)
        pv.setSpacing(0)

        # Compact Header
        hbar = QFrame()
        hbar.setStyleSheet(f"background-color: {DarkroomPalette.SURFACE}; border-bottom: 1px solid #262A36;")
        hh = QHBoxLayout(hbar)
        hh.setContentsMargins(14, 9, 14, 9)
        hl = QVBoxLayout()
        hl.setSpacing(2)
        self.lbl_vid_title = QLabel("Select a Video Deliverable to Inspect")
        self.lbl_vid_title.setStyleSheet("font-size: 13px; font-weight: 700;")
        self.lbl_vid_meta = QLabel("Click any video in the queue to scrub frames with safe-zone overlays & check OCR results.")
        self.lbl_vid_meta.setStyleSheet(f"color: {DarkroomPalette.TEXT_SECONDARY}; font-size: 11px;")
        hl.addWidget(self.lbl_vid_title)
        hl.addWidget(self.lbl_vid_meta)
        hh.addLayout(hl, 1)
        self.vid_status_slot = QHBoxLayout()
        hh.addLayout(self.vid_status_slot)
        pv.addWidget(hbar)

        # Pinned Video Stage + Collapsible GFX Marker Bar
        stage_box = QFrame()
        stage_box.setStyleSheet(f"background-color: {DarkroomPalette.STAGE_BG}; border-bottom: 1px solid #262A36;")
        sv = QVBoxLayout(stage_box)
        sv.setContentsMargins(12, 8, 12, 8)
        sv.setSpacing(7)

        self.scrubber = VideoScrubberWidget()
        self.scrubber.playhead_changed.connect(self._on_playhead_changed)
        self.scrubber.draft_roi_changed.connect(self._on_draft_roi_changed)
        sv.addWidget(self.scrubber)

        # Compact GFX Marker Editor Row
        mk_row = QHBoxLayout()
        mk_row.setSpacing(6)
        self.cb_mk_col = QComboBox()
        self.cb_mk_col.setFixedWidth(185)
        self.cb_mk_win = QComboBox()
        self.cb_mk_win.addItem("Exact", 0.0)
        self.cb_mk_win.addItem("±0.5s", 0.5)
        self.cb_mk_win.addItem("±1.0s", 1.0)
        self.cb_mk_win.setCurrentIndex(1)

        self.btn_draw_roi = QPushButton("Draw ROI")
        self.btn_draw_roi.setCheckable(True)
        self.btn_draw_roi.toggled.connect(self._on_draw_roi_toggled)

        self.btn_clear_roi = QPushButton("Clear ROI")
        self.btn_clear_roi.clicked.connect(self.scrubber.clear_draft_roi)

        self.btn_add_marker = QPushButton("+ Add GFX Marker")
        self.btn_add_marker.setProperty("accent", True)
        self.btn_add_marker.clicked.connect(self._add_marker_at_playhead)

        mk_row.addWidget(QLabel("GFX Marker:"))
        mk_row.addWidget(self.cb_mk_col)
        mk_row.addWidget(self.cb_mk_win)
        mk_row.addWidget(self.btn_draw_roi)
        mk_row.addWidget(self.btn_clear_roi)
        mk_row.addStretch(1)
        mk_row.addWidget(self.btn_add_marker)
        sv.addLayout(mk_row)

        pv.addWidget(stage_box)

        # 4-Tab Detail Panel
        self.detail_tabs = QTabWidget()
        self.t_gfx_layout = self._make_scroll_tab("Graphics & Copy")
        self.t_sub_layout = self._make_scroll_tab("Subtitles")
        self.t_spec_layout = self._make_scroll_tab("Specs, VO & Safe Zone")
        self.t_ocr_layout = self._make_scroll_tab("OCR Timeline")
        pv.addWidget(self.detail_tabs, 1)

        # Reviewer Note Bar
        note_bar = QFrame()
        note_bar.setStyleSheet(f"background-color: {DarkroomPalette.INPUT_BG}; border-top: 1px solid #262A36;")
        nh = QHBoxLayout(note_bar)
        nh.setContentsMargins(14, 5, 14, 5)
        nh.addWidget(QLabel("Reviewer Note:"))
        self.ed_rev_note = QLineEdit()
        self.ed_rev_note.setPlaceholderText("Optional reviewer note (saved in .vsvreview, CSV, and HTML reports)…")
        self.ed_rev_note.textChanged.connect(self._on_rev_note_changed)
        nh.addWidget(self.ed_rev_note, 1)
        pv.addWidget(note_bar)

        # Pinned Sign-Off & Action Footer
        fbar = QFrame()
        fbar.setStyleSheet(f"background-color: {DarkroomPalette.SURFACE}; border-top: 1px solid #262A36;")
        fh = QHBoxLayout(fbar)
        fh.setContentsMargins(14, 9, 14, 9)
        fh.setSpacing(8)

        self.btn_mark_pass = QPushButton("✓ Mark as Passed")
        self.btn_mark_pass.setProperty("passBtn", True)
        self.btn_mark_pass.clicked.connect(self._approve_selected_as_passed)

        self.btn_revert = QPushButton("Revert Override")
        self.btn_revert.clicked.connect(self._revert_selected_overrides)

        self.btn_rescan_one = QPushButton("Re-Scan")
        self.btn_rescan_one.clicked.connect(self._rescan_selected_video)

        self.btn_set_ref = QPushButton("Set GFX Ref")
        self.btn_set_ref.clicked.connect(self._set_selected_as_gfx_ref)

        self.btn_open_ext = QPushButton("Open")
        self.btn_open_ext.clicked.connect(self._open_selected_externally)

        self.btn_finder = QPushButton("Explorer")
        self.btn_finder.clicked.connect(self._reveal_selected_in_explorer)

        fh.addWidget(self.btn_mark_pass)
        fh.addWidget(self.btn_revert)
        fh.addWidget(self.btn_rescan_one)
        fh.addWidget(self.btn_set_ref)
        fh.addStretch(1)
        fh.addWidget(self.btn_open_ext)
        fh.addWidget(self.btn_finder)
        pv.addWidget(fbar)

        return panel

    def _make_scroll_tab(self, title: str) -> QVBoxLayout:
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        body = QWidget()
        v = QVBoxLayout(body)
        v.setContentsMargins(12, 12, 12, 12)
        v.setSpacing(10)
        sc.setWidget(body)
        self.detail_tabs.addTab(sc, title)
        return v

    # MARK: - Input Pickers & Drops

    def pick_excel(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select Excel Localization Script (.xlsx)", "", "Excel Workbook (*.xlsx)")
        if path:
            self.load_excel(path)

    def load_excel(self, path: str) -> None:
        try:
            self.excel_path = path
            self.sheets = VideoExcelService.list_sheets(path)
            self.selected_sheet = self.sheets[0].name if self.sheets else ""
            if len(self.sheets) > 1:
                other = [s for s in self.sheets if s.name != self.selected_sheet]
                guess = next((s for s in other if any(k in s.name.lower() for k in ("file", "deliver", "manifest", "asset", "list", "export"))), other[0])
                self.manifest_sheet = guess.name
            else:
                self.manifest_sheet = self.selected_sheet
                self.use_manifest = False

            self._reload_columns()
            if self.manifest_sheet:
                self._reload_manifest_columns()
            self.refresh_preflight()
        except Exception as exc:
            QMessageBox.critical(self, "Excel Error", str(exc))

    def _reload_columns(self) -> None:
        if not self.excel_path or not self.selected_sheet:
            return
        self.columns = VideoExcelService.parse_columns(self.excel_path, self.selected_sheet, self.header_row)
        guess = next((c.letter for c in self.columns if any(k in c.header.lower() for k in ("locale", "lang", "code", "territory"))), self.columns[0].letter if self.columns else "")
        self.locale_col = guess
        self.selected_text_cols = {c.letter for c in self.columns if c.letter != guess and c.header}

    def _reload_manifest_columns(self) -> None:
        if not self.excel_path or not self.manifest_sheet:
            return
        self.manifest_columns = VideoExcelService.parse_columns(self.excel_path, self.manifest_sheet, self.manifest_header_row)
        fg = next((c.letter for c in self.manifest_columns if any(k in c.header.lower() for k in ("file", "deliver", "asset", "video", "name"))), self.manifest_columns[0].letter if self.manifest_columns else "")
        sg = next((c.letter for c in self.manifest_columns if c.letter != fg and any(k in c.header.lower() for k in ("sub", "caption", "cc"))), "")
        vg = next((c.letter for c in self.manifest_columns if c.letter not in (fg, sg) and any(k in c.header.lower() for k in ("vo", "voice", "dub"))), "")
        self.manifest_file_col = fg
        self.manifest_sub_col = sg
        self.manifest_vo_col = vg

    def pick_video_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Localized Video Folder")
        if folder:
            self.video_folder = folder
            self.refresh_preflight()

    def pick_subtitles_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Subtitles Folder (.itt / .srt)")
        if folder:
            self.subtitles_folder = folder
            self.enable_subs = True
            self.refresh_preflight()

    def _on_excel_drop(self, paths: List[str]) -> None:
        for p in paths:
            if p.lower().endswith(".vsvreview"):
                self.load_review_from_path(p)
                return
            if p.lower().endswith(".xlsx"):
                self.load_excel(p)
                return

    def _on_video_drop(self, paths: List[str]) -> None:
        for p in paths:
            if os.path.isdir(p):
                self.video_folder = p
                self.refresh_preflight()
                return

    def _on_subs_drop(self, paths: List[str]) -> None:
        for p in paths:
            if os.path.isdir(p):
                self.subtitles_folder = p
                self.enable_subs = True
                self.refresh_preflight()
                return

    def _toggle_quick(self, kind: str, val: bool) -> None:
        if kind == "subs":
            self.enable_subs = val
        elif kind == "specs":
            self.enable_specs = val
        elif kind == "vo":
            self.enable_vo = val
        elif kind == "sz":
            self.enable_sz = val
        self.refresh_preflight()

    def refresh_preflight(self) -> None:
        if self.excel_path and self.selected_sheet and self.locale_col:
            self._rows_by_locale = VideoExcelService.parse_script_rows(
                self.excel_path, self.selected_sheet, self.header_row, self.locale_col, list(self.selected_text_cols), self.columns
            )
        else:
            self._rows_by_locale = {}

        if self.subtitles_folder and Path(self.subtitles_folder).is_dir():
            self.loaded_subtitles = SubtitleService.load_subtitles(self.subtitles_folder, list(self._rows_by_locale.keys()))
        else:
            self.loaded_subtitles = []

        if self.use_manifest and self.excel_path and self.manifest_sheet and self.manifest_file_col:
            self._expected_files = VideoExcelService.parse_expected_files(
                self.excel_path, self.manifest_sheet, self.manifest_header_row, self.manifest_file_col, self.manifest_sub_col, self.manifest_vo_col
            )
        else:
            self._expected_files = []

        self.items, status_msg = VideoQCEngine.build_preflight_queue(
            video_folder=self.video_folder,
            rows_by_locale=self._rows_by_locale,
            expected_files=self._expected_files,
            use_manifest=self.use_manifest,
            has_manifest_vo_col=bool(self.manifest_vo_col),
            presets=self.loaded_presets,
            subtitles=self.loaded_subtitles,
            enable_specs=self.enable_specs,
            enable_subs=self.enable_subs,
            check_unexp_subs=self.check_unexp_subs,
            enable_vo=self.enable_vo,
            enable_sz=self.enable_sz,
        )
        self.selected_item_id = self.items[0].id if self.items else None
        self.lbl_status.setText(status_msg)
        self._refresh_all()

    # MARK: - Batch Execution & Re-Scan

    def can_run_scan(self) -> bool:
        return (not self.is_scanning) and any(it.video_path and it.status_label not in ("NOT IN LIST", "ORPHAN FILE") for it in self.items)

    def start_batch_scan(self) -> None:
        indices = [i for i, it in enumerate(self.items) if it.video_path and it.status_label not in ("NOT IN LIST", "ORPHAN FILE")]
        self._run_scan_indices(indices, "Scanning")

    def rescan_issues_only(self) -> None:
        indices = [i for i, it in enumerate(self.items) if (it.is_issue or it.is_file_modified_on_disk) and it.video_path and it.status_label != "NOT IN LIST"]
        self._run_scan_indices(indices, "Re-scanning issues")

    def _rescan_selected_video(self) -> None:
        it = self._selected_item()
        if not it or not it.video_path:
            return
        idx = next((i for i, x in enumerate(self.items) if x.id == it.id), None)
        if idx is not None:
            self._run_scan_indices([idx], "Re-scanning")

    def _run_scan_indices(self, indices: List[int], label: str) -> None:
        if self.is_scanning or not indices:
            return
        self.is_scanning = True
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        for i in indices:
            self.items[i].status_label = "SCANNING"
        self._populate_queue()
        self.state_changed.emit()

        kwargs = dict(
            all_rows=dict(self._rows_by_locale),
            all_subtitles=list(self.loaded_subtitles),
            sample_interval=self.sample_interval,
            pass_threshold=self.pass_threshold,
            review_threshold=self.review_threshold,
            run_specs=self.enable_specs,
            bitrate_tol=self.bitrate_tol,
            run_subs=self.enable_subs,
            run_unexp_subs=self.check_unexp_subs,
            restrict_subs_bottom=self.restrict_subs_bottom,
            run_vo=self.enable_vo,
            whisper_model_path=self.whisper_model_path,
            vo_min_conf=self.vo_confidence,
            run_sz=self.enable_sz,
            sz_profile=self.sz_profile,
            fail_on_sz=self.fail_on_sz,
            run_loudness=self.enable_loudness,
            fallback_lufs=self.fallback_lufs if self.use_fallback_loudness else None,
            fallback_peak=self.fallback_peak if self.use_fallback_loudness else None,
            marker_profiles=list(self.gfx_profiles) if self.use_gfx_markers else [],
            strict_marker_only=self.strict_marker_only,
            marker_fallback_full=self.marker_fallback_full,
        )
        self._worker = _VideoBatchWorker(indices, list(self.items), self.max_workers, kwargs)
        self._worker.progress_sig.connect(self._on_item_done)
        self._worker.finished_sig.connect(self._on_batch_done)
        self._worker.start()

    def cancel_scan(self) -> None:
        if self._worker:
            self._worker.cancel()

    def _on_item_done(self, idx: int, completed: int, total: int, updated: VideoQCItem) -> None:
        self.items[idx] = updated
        self.progress_bar.setValue(int((completed / float(max(total, 1))) * 100))
        self.lbl_status.setText(f"Scanning {completed} / {total} video(s)…")
        self._refresh_kpi_pills()
        self._populate_queue()
        if updated.id == self.selected_item_id:
            self._render_selected_inspector()

    def _on_batch_done(self, cancelled: bool) -> None:
        self.is_scanning = False
        self.progress_bar.setVisible(False)
        pass_c = sum(1 for i in self.items if i.status_label == "PASS")
        iss_c = sum(1 for i in self.items if i.is_issue)
        self.lbl_status.setText("Scan cancelled." if cancelled else f"Complete: {pass_c} PASS · {iss_c} issues across {len(self.items)} items.")
        self._refresh_all()

    # MARK: - Dialogs & Exports

    def open_excel_manifest_dialog(self) -> None:
        dlg = VideoExcelManifestDialog(
            self.excel_path,
            self.sheets,
            self.selected_sheet,
            self.header_row,
            self.columns,
            self.locale_col,
            self.selected_text_cols,
            self.use_manifest,
            self.manifest_sheet,
            self.manifest_header_row,
            self.manifest_columns,
            self.manifest_file_col,
            self.manifest_sub_col,
            self.manifest_vo_col,
            self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.excel_path = dlg.excel_path
            self.sheets = dlg.sheets
            self.selected_sheet = dlg.cb_sheet.currentText()
            self.header_row = dlg.sp_hdr.value()
            self.columns = dlg.columns
            self.locale_col = dlg.cb_loc.currentData() or ""
            self.selected_text_cols = dlg.selected_text_cols
            self.use_manifest = dlg.chk_man.isChecked()
            self.manifest_sheet = dlg.cb_msheet.currentText()
            self.manifest_header_row = dlg.sp_mhdr.value()
            self.manifest_columns = dlg.manifest_columns
            self.manifest_file_col = dlg.cb_mfile.currentData() or ""
            self.manifest_sub_col = dlg.cb_msub.currentData() or ""
            self.manifest_vo_col = dlg.cb_mvo.currentData() or ""
            self.refresh_preflight()

    def open_tech_specs_dialog(self) -> None:
        dlg = VideoTechSpecsDialog(
            self.enable_specs,
            self.loaded_presets,
            self.extra_presets_folder,
            self.bitrate_tol,
            self.enable_loudness,
            self.use_fallback_loudness,
            self.fallback_lufs,
            self.fallback_peak,
            self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.enable_specs = dlg.chk_en.isChecked()
            self.chk_q_specs.setChecked(self.enable_specs)
            self.bitrate_tol = dlg.sp_tol.value() / 100.0
            self.enable_loudness = dlg.chk_loud.isChecked()
            self.use_fallback_loudness = dlg.chk_fb.isChecked()
            self.fallback_lufs = dlg.cb_lufs.currentData()
            self.fallback_peak = dlg.cb_peak.currentData()
            if dlg.extra_folder != self.extra_presets_folder:
                self.extra_presets_folder = dlg.extra_folder
                combined = EPRPresetParser.load_bundled_presets()
                if self.extra_presets_folder:
                    seen = {p.id.lower() for p in combined}
                    for p in EPRPresetParser.load_presets(self.extra_presets_folder, False):
                        if p.id.lower() not in seen:
                            combined.append(p)
                self.loaded_presets = combined
            self.refresh_preflight()

    def open_vo_sz_dialog(self) -> None:
        dlg = VideoVOSafeZonesDialog(
            self.enable_vo,
            self.whisper_model_path,
            self.vo_confidence,
            self.enable_sz,
            self.sz_profile,
            self.fail_on_sz,
            self.enable_subs,
            self.check_unexp_subs,
            self.restrict_subs_bottom,
            self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.enable_vo = dlg.chk_vo.isChecked()
            self.whisper_model_path = dlg.whisper_model_path
            self.vo_confidence = dlg.sp_conf.value() / 100.0
            self.enable_sz = dlg.chk_sz.isChecked()
            self.sz_profile = dlg.cb_prof.currentText()
            self.fail_on_sz = dlg.chk_sz_fail.isChecked()
            self.enable_subs = dlg.chk_sub.isChecked()
            self.check_unexp_subs = dlg.chk_unexp.isChecked()
            self.restrict_subs_bottom = dlg.chk_bot.isChecked()
            self.chk_q_vo.setChecked(self.enable_vo)
            self.chk_q_sz.setChecked(self.enable_sz)
            self.chk_q_subs.setChecked(self.enable_subs)
            self.refresh_preflight()

    def open_gfx_scan_dialog(self) -> None:
        dlg = VideoGFXScanSettingsDialog(
            self.use_gfx_markers,
            self.strict_marker_only,
            self.marker_fallback_full,
            self.gfx_profiles,
            self.sample_interval,
            self.pass_threshold,
            self.max_workers,
            self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.use_gfx_markers = dlg.chk_use.isChecked()
            self.strict_marker_only = dlg.chk_strict.isChecked()
            self.marker_fallback_full = dlg.chk_fb.isChecked()
            self.gfx_profiles = dlg.profiles
            self.sample_interval = dlg.cb_rate.currentData()
            self.pass_threshold = dlg.sp_pass.value() / 100.0
            self.max_workers = dlg.sp_workers.value()
            self._refresh_all()

    def export_html_report(self) -> None:
        if not self.items:
            return
        dest, _ = QFileDialog.getSaveFileName(self, "Export Video HTML Report", "ProjectCortado_QCSuite_VideoReport.html", "HTML Report (*.html)")
        if dest:
            data = VideoQCEngine.generate_html_bytes(
                self.items,
                Path(self.excel_path).name if self.excel_path else None,
                Path(self.video_folder).name if self.video_folder else None,
            )
            Path(dest).write_bytes(data)
            self.lbl_status.setText(f"Exported visual HTML report to {Path(dest).name}")
            open_externally(dest)

    def export_csv_report(self) -> None:
        if not self.items:
            return
        dest, _ = QFileDialog.getSaveFileName(self, "Export Video CSV Report", "ProjectCortado_QCSuite_VideoReport.csv", "CSV Spreadsheet (*.csv)")
        if dest:
            Path(dest).write_bytes(VideoQCEngine.generate_csv_bytes(self.items))
            self.lbl_status.setText(f"Exported CSV report to {Path(dest).name}")

    def save_review(self) -> None:
        if not self.items:
            return
        dest, _ = QFileDialog.getSaveFileName(self, "Save Video Review (.vsvreview)", "ProjectCortado_QCSuite_VideoReview.vsvreview", "Video QC Review (*.vsvreview)")
        if not dest:
            return
        payload = {
            "schemaVersion": 3,
            "savedAt": datetime.now().isoformat(),
            "excelPath": self.excel_path,
            "videoFolderPath": self.video_folder,
            "subtitleFolderPath": self.subtitles_folder,
            "selectedSheet": self.selected_sheet,
            "headerRow": self.header_row,
            "localeCol": self.locale_col,
            "selectedTextCols": list(self.selected_text_cols),
            "items": [asdict(it) for it in self.items],
        }
        Path(dest).write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        self.lbl_status.setText(f"Saved review to {Path(dest).name}")

    def load_review(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Load Video Review (.vsvreview)", "", "Video QC Review (*.vsvreview *.json)")
        if path:
            self.load_review_from_path(path)

    def load_review_from_path(self, path: str) -> None:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            self.excel_path = data.get("excelPath")
            self.video_folder = data.get("videoFolderPath")
            self.subtitles_folder = data.get("subtitleFolderPath")
            loaded: List[VideoQCItem] = []
            for raw in data.get("items", []):
                f_res = [FieldVerificationResult(**f) for f in raw.get("field_results", [])]
                s_res = [SubtitleCueResult(**c) for c in raw.get("subtitle_results", [])]
                sp_res = [SpecCheckResult(**s) for s in raw.get("spec_results", [])]
                vo_r = VOLanguageResult(**raw["vo_result"]) if raw.get("vo_result") else None
                loaded.append(
                    VideoQCItem(
                        locale_code=raw.get("locale_code"),
                        video_path=raw.get("video_path"),
                        filename=raw.get("filename", ""),
                        status_label=raw.get("status_label", "PENDING"),
                        field_results=f_res,
                        subtitle_results=s_res,
                        spec_results=sp_res,
                        vo_result=vo_r,
                        overall_score=raw.get("overall_score", 0.0),
                        duration_seconds=raw.get("duration_seconds", 0.0),
                        video_width=raw.get("video_width", 0),
                        video_height=raw.get("video_height", 0),
                        is_manually_approved=raw.get("is_manually_approved", False),
                        manual_approval_note=raw.get("manual_approval_note", ""),
                        id=raw.get("id", ""),
                    )
                )
            self.items = loaded
            self.selected_item_id = self.items[0].id if self.items else None
            self.lbl_status.setText(f"Loaded {Path(path).name} ({len(self.items)} items).")
            self._refresh_all()
        except Exception as exc:
            QMessageBox.critical(self, "Load Review Error", str(exc))

    # MARK: - Internal UI Refresh & Inspector Rendering

    def _set_filter(self, key: str) -> None:
        self.filter_key = key
        self._refresh_kpi_pills()
        self._populate_queue()

    def _filtered_items(self) -> List[VideoQCItem]:
        q = self.ed_search.text().strip().lower()
        out: List[VideoQCItem] = []
        for it in self.items:
            if self.filter_key == "Issues" and not it.is_issue:
                continue
            if self.filter_key == "Pass" and it.status_label != "PASS":
                continue
            if self.filter_key == "Missing / Extra" and it.status_label not in ("MISSING FILE", "ORPHAN FILE", "NOT IN LIST"):
                continue
            if self.filter_key == "Modified" and not it.is_file_modified_on_disk:
                continue
            if q:
                hay = f"{it.filename} {it.locale_code or ''} {it.matched_preset.id if it.matched_preset else ''} {it.status_label}".lower()
                if q not in hay:
                    continue
            out.append(it)
        return out

    def _refresh_all(self) -> None:
        is_empty = (self.excel_path is None and self.video_folder is None and not self.items)
        self.main_stack.setCurrentIndex(0 if is_empty else 1)

        self.slot_excel.set_state(Path(self.excel_path).name if self.excel_path else "Drop or click to select", self.excel_path is not None)
        self.slot_videos.set_state(
            f"{Path(self.video_folder).name} • {len(self.items)} item(s)" if self.video_folder else "Drop or click to select",
            self.video_folder is not None,
        )
        self.slot_subs.set_state(
            f"{Path(self.subtitles_folder).name} • {len(self.loaded_subtitles)} file(s)" if self.subtitles_folder else "Drop or click to select",
            self.subtitles_folder is not None,
        )

        self.cfg_excel.set_badge(f"{len(self.selected_text_cols)} cols" if self.excel_path else "Not set")
        self.cfg_specs.set_badge(f"{len(self.loaded_presets)} presets" if self.enable_specs else "Off")
        from .models import safe_zone_short_label
        self.cfg_vo_sz.set_badge(safe_zone_short_label(self.sz_profile))
        mk_tot = sum(len(p.markers) for p in self.gfx_profiles)
        self.cfg_gfx.set_badge(f"{mk_tot} markers" if mk_tot > 0 else f"{self.sample_interval:.1f}s")

        self._refresh_kpi_pills()
        self._populate_queue()
        self._render_selected_inspector()
        self.state_changed.emit()

    def _refresh_kpi_pills(self) -> None:
        counts = {
            "All": len(self.items),
            "Issues": sum(1 for i in self.items if i.is_issue),
            "Pass": sum(1 for i in self.items if i.status_label == "PASS"),
            "Missing / Extra": sum(1 for i in self.items if i.status_label in ("MISSING FILE", "ORPHAN FILE", "NOT IN LIST")),
            "Modified": sum(1 for i in self.items if i.is_file_modified_on_disk),
        }
        for k, b in self.kpi_buttons.items():
            b.setText(f"{k} {counts[k]}")
            b.setVisible(k != "Modified" or counts["Modified"] > 0)
            b.setProperty("accent", self.filter_key == k)
            b.style().polish(b)

    def _status_hex(self, label: str) -> str:
        if label == "PASS":
            return DarkroomPalette.PASS
        if label in ("REVIEW", "MANUAL QC"):
            return DarkroomPalette.WARNING
        if label in ("MISSING FILE", "ORPHAN FILE", "NOT IN LIST"):
            return DarkroomPalette.MISSING
        if label in ("PENDING", "SCANNING"):
            return DarkroomPalette.TEXT_SECONDARY
        return DarkroomPalette.FAIL

    def _populate_queue(self) -> None:
        filtered = self._filtered_items()
        self.queue_table.blockSignals(True)
        self.queue_table.setRowCount(len(filtered))
        sel_row = -1
        for idx, it in enumerate(filtered):
            if it.id == self.selected_item_id:
                sel_row = idx
            col = self._status_hex(it.status_label)
            st_it = QTableWidgetItem(f"● {it.status_label}")
            st_it.setForeground(QColor(col))
            st_it.setData(Qt.ItemDataRole.UserRole, it.id)
            self.queue_table.setItem(idx, 0, st_it)
            self.queue_table.setItem(idx, 1, QTableWidgetItem(it.locale_code or "—"))
            self.queue_table.setItem(idx, 2, QTableWidgetItem(it.filename))

            tags: List[str] = []
            if it.expects_vo:
                tags.append(f"VO:{it.vo_result.detected_language.upper()}" if (it.vo_result and it.vo_result.detected_language) else "VO")
            if it.expects_subtitles:
                tags.append("SUBS")
            if it.active_safe_zone_violations_count > 0:
                tags.append(f"SZ:{it.active_safe_zone_violations_count}")
            if it.matched_preset:
                tags.append(it.matched_preset.id)
            if it.overall_score > 0:
                tags.append(f"{int(round(it.overall_score*100))}%")
            self.queue_table.setItem(idx, 3, QTableWidgetItem(" · ".join(tags)))
        if sel_row >= 0:
            self.queue_table.selectRow(sel_row)
        self.queue_table.blockSignals(False)

    def _on_queue_selected(self) -> None:
        sel = self.queue_table.selectedItems()
        if not sel:
            return
        iid = sel[0].data(Qt.ItemDataRole.UserRole)
        if iid:
            self.selected_item_id = iid
            self._render_selected_inspector()

    def _selected_item(self) -> Optional[VideoQCItem]:
        if not self.selected_item_id:
            return None
        return next((i for i in self.items if i.id == self.selected_item_id), None)

    def _active_profile_for(self, item: VideoQCItem) -> Optional[GFXReferenceProfile]:
        if item.video_path:
            exact = next((p for p in self.gfx_profiles if p.reference_video_path == item.video_path), None)
            if exact:
                return exact
        m = GFXMarkerService.match_profile(item.video_width, item.video_height, item.duration_seconds, item.matched_preset.id if item.matched_preset else None, self.gfx_profiles)
        if m:
            return m[0]
        return self.gfx_profiles[0] if self.gfx_profiles else None

    def _clear_layout(self, layout: QVBoxLayout) -> None:
        while layout.count():
            ch = layout.takeAt(0)
            if ch.widget():
                ch.widget().deleteLater()

    def _render_selected_inspector(self) -> None:
        while self.vid_status_slot.count():
            ch = self.vid_status_slot.takeAt(0)
            if ch.widget():
                ch.widget().deleteLater()

        # Populate GFX Marker column selector
        self.cb_mk_col.clear()
        for c in self.columns:
            if c.letter != self.locale_col:
                self.cb_mk_col.addItem(c.display_name, c.letter)

        it = self._selected_item()
        if not it:
            self.lbl_vid_title.setText("Select a Video Deliverable to Inspect")
            self.lbl_vid_meta.setText("Click any video in the queue to scrub frames & inspect results.")
            self.scrubber.load_video(None, 0, 0, self.sz_profile, [], [])
            return

        self.lbl_vid_title.setText(it.filename)
        meta_parts = [p for p in [
            it.locale_code,
            f"{it.video_width}×{it.video_height}" if (it.video_width and it.video_height) else None,
            it.matched_preset.id if it.matched_preset else None,
            f"VO {it.vo_result.detected_language.upper()} {int(it.vo_result.confidence*100)}%" if (it.vo_result and it.vo_result.detected_language) else None,
            f"{it.processing_time:.1f}s" if it.processing_time > 0 else None,
        ] if p]
        self.lbl_vid_meta.setText("  •  ".join(meta_parts))
        self.vid_status_slot.addWidget(make_status_pill(it.status_label, self._status_hex(it.status_label)))

        prof = self._active_profile_for(it)
        self.scrubber.load_video(
            it.video_path,
            it.video_width,
            it.video_height,
            it.safe_zone_profile_used or self.sz_profile,
            it.ocr_timeline,
            prof.markers if prof else [],
        )

        # Tab 1: Graphics & Copy
        self._clear_layout(self.t_gfx_layout)
        if it.field_results:
            for f in it.field_results:
                fc = DarkroomCard(f.column_header, f"{int(round(f.score*100))}%", DarkroomPalette.PASS if f.status == "PASS" else DarkroomPalette.FAIL)
                exp_h, det_h = TextMatcher.build_diff_html(f.expected_text, f.best_ocr_match)
                ts_s = f" @ {format_timecode(f.timestamp)}" if f.timestamp is not None else ""
                lbl = QLabel(f"<small style='color:{DarkroomPalette.TEXT_MUTED};'>EXPECTED{ts_s}:</small><br>{exp_h or f.expected_text}<br><br><small style='color:{DarkroomPalette.TEXT_MUTED};'>DETECTED (RAPIDOCR):</small><br>{det_h or f.best_ocr_match or '— No match —'}")
                lbl.setWordWrap(True)
                lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                fc.vbox.addWidget(lbl)
                self.t_gfx_layout.addWidget(fc)
        else:
            nc = DarkroomCard("Script Line Verification (Graphics)")
            nc.vbox.addWidget(QLabel("Load an Excel localization script and run Batch QC to verify on-screen graphics."))
            self.t_gfx_layout.addWidget(nc)
        self.t_gfx_layout.addStretch(1)

        # Tab 2: Subtitles
        self._clear_layout(self.t_sub_layout)
        if it.unexpected_subtitle_hits:
            uc = DarkroomCard("Unexpected Burned-In Subtitles", f"{len(it.unexpected_subtitle_hits)} hit(s)", DarkroomPalette.FAIL)
            for c in it.unexpected_subtitle_hits:
                uc.vbox.addWidget(QLabel(f"Cue #{c.cue_index} ({int(c.score*100)}%): {c.expected_text}"))
            self.t_sub_layout.addWidget(uc)
        if it.subtitle_results:
            sc_card = DarkroomCard(
                "Subtitle Cue Verification",
                f"{it.subtitle_pass_count}/{len(it.subtitle_results)} passed",
                DarkroomPalette.PASS if it.subtitle_fail_count == 0 else DarkroomPalette.FAIL,
            )
            for c in it.subtitle_results[:50]:
                col = DarkroomPalette.PASS if c.status == "PASS" else DarkroomPalette.FAIL
                sl = QLabel(f"<span style='color:{col};font-weight:700;'>[{c.status} {int(c.score*100)}%]</span> #{c.cue_index} ({format_timecode(c.start_time)}): {c.expected_text}")
                sl.setWordWrap(True)
                sc_card.vbox.addWidget(sl)
            self.t_sub_layout.addWidget(sc_card)
        if not it.unexpected_subtitle_hits and not it.subtitle_results:
            ec = DarkroomCard("Burned-In Subtitle Verification")
            ec.vbox.addWidget(QLabel("No burned-in subtitle cues checked or detected for this deliverable."))
            self.t_sub_layout.addWidget(ec)
        self.t_sub_layout.addStretch(1)

        # Tab 3: Specs, VO & Safe Zone
        self._clear_layout(self.t_spec_layout)
        if it.vo_result:
            vo = it.vo_result
            vc = DarkroomCard("Voiceover Audio Language Check", vo.status, DarkroomPalette.PASS if vo.status == "PASS" else DarkroomPalette.FAIL)
            vc.vbox.addWidget(QLabel(f"Expected: {vo.expected_locale}  •  Detected: {vo.detected_language or 'None'} ({int(vo.confidence*100)}%)  •  {vo.audio_mode} [{vo.window_used}]"))
            if vo.detail:
                vc.vbox.addWidget(QLabel(vo.detail))
            self.t_spec_layout.addWidget(vc)

        if it.safe_zone_violations:
            szc = DarkroomCard("Safe-Zone & Social UI Obstructions", f"{len(it.safe_zone_violations)} breach(es)", DarkroomPalette.FAIL)
            for v in it.safe_zone_violations:
                szc.vbox.addWidget(QLabel(f"• {v.zone_name} @ {format_timecode(v.timestamp)} ({int(v.overlap_percent*100)}% in zone): {v.text}"))
            self.t_spec_layout.addWidget(szc)
        elif it.safe_zone_profile_used:
            szok = DarkroomCard("Safe-Zone & Social UI Check", "Pass", DarkroomPalette.PASS)
            szok.vbox.addWidget(QLabel(f"✓ No text obstructions detected against {it.safe_zone_profile_used}."))
            self.t_spec_layout.addWidget(szok)

        if it.spec_results:
            spc = DarkroomCard("Technical Specification Check", it.matched_preset.name if it.matched_preset else None)
            for s in it.spec_results:
                col = DarkroomPalette.PASS if s.status == "PASS" else (DarkroomPalette.FAIL if s.status == "FAIL" else DarkroomPalette.TEXT_SECONDARY)
                spc.vbox.addWidget(QLabel(f"<strong>{s.parameter}:</strong> Expected {s.expected} • Actual <strong>{s.actual}</strong>  <span style='color:{col};font-weight:700;'>[{s.status}]</span>"))
            self.t_spec_layout.addWidget(spc)
        self.t_spec_layout.addStretch(1)

        # Tab 4: OCR Timeline
        self._clear_layout(self.t_ocr_layout)
        oc = DarkroomCard("Raw RapidOCR Timeline", f"{len(it.ocr_timeline)} frames • {it.frames_scanned} scanned / {it.frames_skipped} skipped")
        for seg in it.ocr_timeline[:120]:
            b = QPushButton(f"@ {format_timecode(seg.timestamp)}   {seg.full_text}")
            b.setStyleSheet("text-align: left; padding: 4px 8px;")
            b.clicked.connect(lambda checked=False, t=seg.timestamp: self.scrubber.seek_to(t))
            oc.vbox.addWidget(b)
        self.t_ocr_layout.addWidget(oc)
        self.t_ocr_layout.addStretch(1)

        self.ed_rev_note.blockSignals(True)
        self.ed_rev_note.setText(it.manual_approval_note)
        self.ed_rev_note.blockSignals(False)

    # MARK: - Scrubber, GFX Markers & Reviewer Actions

    def _on_playhead_changed(self, sec: float) -> None:
        self._playhead_time = sec
        self.btn_add_marker.setText(f"+ Add GFX Marker @ {format_timecode(sec)}")

    def _on_draft_roi_changed(self, rect) -> None:
        self._draft_roi = rect

    def _on_draw_roi_toggled(self, active: bool) -> None:
        self._is_drawing_roi = active
        self.scrubber.set_drawing_roi(active)

    def _set_selected_as_gfx_ref(self) -> None:
        it = self._selected_item()
        if not it or not it.video_path:
            return
        if any(p.reference_video_path == it.video_path for p in self.gfx_profiles):
            return
        prof = GFXReferenceProfile(
            name=Path(it.video_path).stem,
            reference_video_path=it.video_path,
            reference_filename=Path(it.video_path).name,
            video_width=it.video_width,
            video_height=it.video_height,
            duration_seconds=it.duration_seconds,
            preset_id=it.matched_preset.id if it.matched_preset else None,
        )
        self.gfx_profiles.append(prof)
        self.active_profile_id = prof.id
        self.use_gfx_markers = True
        self.lbl_status.setText(f"Added GFX reference profile: {prof.reference_filename}")
        self._refresh_all()

    def _add_marker_at_playhead(self) -> None:
        it = self._selected_item()
        if not it:
            return
        prof = self._active_profile_for(it)
        if not prof:
            self._set_selected_as_gfx_ref()
            prof = self._active_profile_for(it)
        if not prof:
            return
        col_ltr = self.cb_mk_col.currentData()
        if not col_ltr:
            return
        hdr = next((c.header for c in self.columns if c.letter == col_ltr), col_ltr)
        prof.markers.append(GFXMarker(col_ltr, hdr or col_ltr, self._playhead_time, self.cb_mk_win.currentData(), self._draft_roi))
        prof.markers.sort(key=lambda m: m.timestamp)
        self.scrubber.clear_draft_roi()
        self.btn_draw_roi.setChecked(False)
        self.lbl_status.setText(f"Marked {hdr} @ {format_timecode(self._playhead_time)}")
        self._refresh_all()

    def _approve_selected_as_passed(self) -> None:
        it = self._selected_item()
        if not it:
            return
        if not it.pre_override_status_label and it.status_label != "PASS":
            it.pre_override_status_label = it.status_label
        it.is_manually_approved = True
        it.status_label = "PASS"
        self._refresh_all()

    def _revert_selected_overrides(self) -> None:
        it = self._selected_item()
        if not it:
            return
        it.is_manually_approved = False
        if it.pre_override_status_label:
            it.status_label = it.pre_override_status_label
            it.pre_override_status_label = None
        self._refresh_all()

    def _on_rev_note_changed(self, txt: str) -> None:
        it = self._selected_item()
        if it:
            it.manual_approval_note = txt

    def _open_selected_externally(self) -> None:
        it = self._selected_item()
        if it and it.video_path:
            open_externally(it.video_path)

    def _reveal_selected_in_explorer(self) -> None:
        it = self._selected_item()
        if it and it.video_path:
            reveal_in_file_manager(it.video_path)
