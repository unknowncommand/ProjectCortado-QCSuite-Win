from pathlib import Path
from typing import List, Optional, Set

from PyQt6.QtCore import Qt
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
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from app.core.theme import DARKROOM_QSS, DarkroomPalette
from .models import (
    SAFE_ZONE_PROFILES,
    EncodingPreset,
    ExcelColumn,
    GFXReferenceProfile,
    SheetSummary,
)
from .services import VideoExcelService, VOLanguageService


class VideoExcelManifestDialog(QDialog):
    """Configure Excel Script tab, Locale column, OCR Text columns & Expected Files Manifest tab."""

    def __init__(
        self,
        excel_path: Optional[str],
        sheets: List[SheetSummary],
        selected_sheet: str,
        header_row: int,
        columns: List[ExcelColumn],
        locale_col: str,
        selected_text_cols: Set[str],
        use_manifest: bool,
        manifest_sheet: str,
        manifest_header_row: int,
        manifest_columns: List[ExcelColumn],
        manifest_file_col: str,
        manifest_sub_col: str,
        manifest_vo_col: str,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Excel Script & Expected Files Manifest")
        self.resize(660, 620)
        self.setStyleSheet(DARKROOM_QSS)

        self.excel_path = excel_path
        self.sheets = list(sheets)
        self.columns = list(columns)
        self.selected_text_cols = set(selected_text_cols)
        self.manifest_columns = list(manifest_columns)

        root = QVBoxLayout(self)
        hdr = QHBoxLayout()
        t = QLabel("Excel Script & Expected Files Manifest")
        t.setStyleSheet("font-size: 16px; font-weight: 700;")
        hdr.addWidget(t, 1)
        b_pick = QPushButton("Choose .xlsx…")
        b_pick.clicked.connect(self._pick_xlsx)
        hdr.addWidget(b_pick)
        root.addLayout(hdr)

        # 1. Script Grid
        g1 = QGroupBox("1. Excel Localization Grid")
        f1 = QFormLayout(g1)
        self.lbl_wb = QLabel(Path(excel_path).name if excel_path else "None loaded")
        self.cb_sheet = QComboBox()
        self.sp_hdr = QSpinBox()
        self.sp_hdr.setRange(1, 20)
        self.sp_hdr.setValue(max(1, header_row))
        self.cb_loc = QComboBox()

        f1.addRow("Workbook:", self.lbl_wb)
        f1.addRow("Script Tab:", self.cb_sheet)
        f1.addRow("Header Row:", self.sp_hdr)
        f1.addRow("Locale Column:", self.cb_loc)
        root.addWidget(g1)

        # 2. Text Columns
        g2 = QGroupBox("2. Text Columns to Verify")
        v2 = QVBoxLayout(g2)
        b_row = QHBoxLayout()
        b_all = QPushButton("Select All")
        b_clr = QPushButton("Clear")
        b_all.clicked.connect(lambda: self._set_all_cols(True))
        b_clr.clicked.connect(lambda: self._set_all_cols(False))
        b_row.addStretch(1)
        b_row.addWidget(b_all)
        b_row.addWidget(b_clr)
        v2.addLayout(b_row)
        self.col_list = QListWidget()
        self.col_list.itemChanged.connect(self._on_col_toggled)
        v2.addWidget(self.col_list)
        root.addWidget(g2, 1)

        # 3. Manifest Tab
        g3 = QGroupBox("3. Expected Files Tab (Manifest)")
        f3 = QFormLayout(g3)
        self.chk_man = QCheckBox("Verify Expected File List")
        self.chk_man.setChecked(use_manifest)
        self.cb_msheet = QComboBox()
        self.sp_mhdr = QSpinBox()
        self.sp_mhdr.setRange(1, 20)
        self.sp_mhdr.setValue(max(1, manifest_header_row))
        self.cb_mfile = QComboBox()
        self.cb_msub = QComboBox()
        self.cb_mvo = QComboBox()

        f3.addRow("", self.chk_man)
        f3.addRow("Files Tab:", self.cb_msheet)
        f3.addRow("Header Row:", self.sp_mhdr)
        f3.addRow("Filename Column:", self.cb_mfile)
        f3.addRow("Subtitle Flag Col:", self.cb_msub)
        f3.addRow("VO Flag Col:", self.cb_mvo)
        root.addWidget(g3)

        btns = QHBoxLayout()
        btns.addStretch(1)
        b_done = QPushButton("Done")
        b_done.setProperty("accent", True)
        b_done.clicked.connect(self.accept)
        btns.addWidget(b_done)
        root.addLayout(btns)

        self._populate_controls(selected_sheet, locale_col, manifest_sheet, manifest_file_col, manifest_sub_col, manifest_vo_col)
        self.cb_sheet.currentTextChanged.connect(self._reload_script_cols)
        self.sp_hdr.valueChanged.connect(self._reload_script_cols)
        self.cb_msheet.currentTextChanged.connect(self._reload_manifest_cols)
        self.sp_mhdr.valueChanged.connect(self._reload_manifest_cols)

    def _populate_controls(self, sel_sheet: str, loc_col: str, m_sheet: str, m_file: str, m_sub: str, m_vo: str) -> None:
        self.cb_sheet.blockSignals(True)
        self.cb_msheet.blockSignals(True)
        self.cb_sheet.clear()
        self.cb_msheet.clear()
        for s in self.sheets:
            self.cb_sheet.addItem(s.name)
            self.cb_msheet.addItem(s.name)
        if sel_sheet:
            self.cb_sheet.setCurrentText(sel_sheet)
        if m_sheet:
            self.cb_msheet.setCurrentText(m_sheet)
        self.cb_sheet.blockSignals(False)
        self.cb_msheet.blockSignals(False)

        self._fill_script_cols(loc_col)
        self._fill_manifest_cols(m_file, m_sub, m_vo)

    def _fill_script_cols(self, loc_col: str) -> None:
        self.cb_loc.clear()
        for c in self.columns:
            self.cb_loc.addItem(c.display_name, c.letter)
            if c.letter == loc_col:
                self.cb_loc.setCurrentIndex(self.cb_loc.count() - 1)
        self._refresh_col_list()

    def _fill_manifest_cols(self, m_file: str, m_sub: str, m_vo: str) -> None:
        self.cb_mfile.clear()
        self.cb_msub.clear()
        self.cb_mvo.clear()
        self.cb_msub.addItem("None", "")
        self.cb_mvo.addItem("None (Check All)", "")
        for c in self.manifest_columns:
            self.cb_mfile.addItem(c.display_name, c.letter)
            if c.letter == m_file:
                self.cb_mfile.setCurrentIndex(self.cb_mfile.count() - 1)
            self.cb_msub.addItem(c.display_name, c.letter)
            if c.letter == m_sub:
                self.cb_msub.setCurrentIndex(self.cb_msub.count() - 1)
            self.cb_mvo.addItem(c.display_name, c.letter)
            if c.letter == m_vo:
                self.cb_mvo.setCurrentIndex(self.cb_mvo.count() - 1)

    def _refresh_col_list(self) -> None:
        self.col_list.blockSignals(True)
        self.col_list.clear()
        cur_loc = self.cb_loc.currentData()
        for c in self.columns:
            if c.letter == cur_loc:
                continue
            it = QListWidgetItem(c.display_name)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if c.letter in self.selected_text_cols else Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, c.letter)
            self.col_list.addItem(it)
        self.col_list.blockSignals(False)

    def _on_col_toggled(self, item: QListWidgetItem) -> None:
        ltr = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            self.selected_text_cols.add(ltr)
        else:
            self.selected_text_cols.discard(ltr)

    def _set_all_cols(self, val: bool) -> None:
        cur_loc = self.cb_loc.currentData()
        self.selected_text_cols = {c.letter for c in self.columns if c.letter != cur_loc} if val else set()
        self._refresh_col_list()

    def _pick_xlsx(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select Excel Script (.xlsx)", "", "Excel Workbook (*.xlsx)")
        if not path:
            return
        self.excel_path = path
        self.lbl_wb.setText(Path(path).name)
        self.sheets = VideoExcelService.list_sheets(path)
        sel = self.sheets[0].name if self.sheets else ""
        msel = self.sheets[1].name if len(self.sheets) > 1 else sel
        self._populate_controls(sel, "", msel, "", "", "")
        self._reload_script_cols()
        self._reload_manifest_cols()

    def _reload_script_cols(self) -> None:
        if not self.excel_path or not self.cb_sheet.currentText():
            return
        self.columns = VideoExcelService.parse_columns(self.excel_path, self.cb_sheet.currentText(), self.sp_hdr.value())
        guess = next((c.letter for c in self.columns if any(k in c.header.lower() for k in ("locale", "lang", "code", "territory"))), self.columns[0].letter if self.columns else "")
        self.selected_text_cols = {c.letter for c in self.columns if c.letter != guess and c.header}
        self._fill_script_cols(guess)

    def _reload_manifest_cols(self) -> None:
        if not self.excel_path or not self.cb_msheet.currentText():
            return
        self.manifest_columns = VideoExcelService.parse_columns(self.excel_path, self.cb_msheet.currentText(), self.sp_mhdr.value())
        f_guess = next((c.letter for c in self.manifest_columns if any(k in c.header.lower() for k in ("file", "deliver", "asset", "video", "name"))), self.manifest_columns[0].letter if self.manifest_columns else "")
        s_guess = next((c.letter for c in self.manifest_columns if c.letter != f_guess and any(k in c.header.lower() for k in ("sub", "caption", "cc"))), "")
        v_guess = next((c.letter for c in self.manifest_columns if c.letter not in (f_guess, s_guess) and any(k in c.header.lower() for k in ("vo", "voice", "dub"))), "")
        self._fill_manifest_cols(f_guess, s_guess, v_guess)


class VideoTechSpecsDialog(QDialog):
    """Technical Specs & Media Encoder (.epr) Presets dialog."""

    def __init__(
        self,
        enable_specs: bool,
        presets: List[EncodingPreset],
        extra_folder: Optional[str],
        bitrate_tol: float,
        enable_loudness: bool,
        use_fallback_loudness: bool,
        fallback_lufs: float,
        fallback_peak: float,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Technical Specs & .epr Presets")
        self.resize(650, 560)
        self.setStyleSheet(DARKROOM_QSS)
        self.extra_folder = extra_folder

        root = QVBoxLayout(self)
        hdr = QHBoxLayout()
        t = QLabel("Technical Specs & Media Encoder (.epr) Presets")
        t.setStyleSheet("font-size: 16px; font-weight: 700;")
        hdr.addWidget(t, 1)
        b_extra = QPushButton(Path(extra_folder).name if extra_folder else "Add Extra .epr Folder…")
        b_extra.clicked.connect(self._pick_extra)
        hdr.addWidget(b_extra)
        root.addLayout(hdr)

        form = QFormLayout()
        self.chk_en = QCheckBox("Verify Deliverables Against .epr Presets")
        self.chk_en.setChecked(enable_specs)
        self.sp_tol = QSpinBox()
        self.sp_tol.setRange(0, 50)
        self.sp_tol.setSingleStep(5)
        self.sp_tol.setValue(int(round(bitrate_tol * 100)))
        self.sp_tol.setPrefix("-")
        self.sp_tol.setSuffix("% VBR tolerance")

        self.chk_loud = QCheckBox("Check Audio Loudness (EBU R128 via ffmpeg)")
        self.chk_loud.setChecked(enable_loudness)
        self.chk_fb = QCheckBox("Fallback Loudness If Preset Unset")
        self.chk_fb.setChecked(use_fallback_loudness)

        self.cb_lufs = QComboBox()
        for val, lbl in [(-24.0, "-24.0 LUFS (ATSC / Amazon)"), (-23.0, "-23.0 LUFS (EBU R128)"), (-16.0, "-16.0 LUFS (Social / Web)"), (-14.0, "-14.0 LUFS (Loud Social)")]:
            self.cb_lufs.addItem(lbl, val)
            if abs(val - fallback_lufs) < 0.1:
                self.cb_lufs.setCurrentIndex(self.cb_lufs.count() - 1)

        self.cb_peak = QComboBox()
        for val, lbl in [(-2.0, "-2.0 dBTP"), (-1.0, "-1.0 dBTP")]:
            self.cb_peak.addItem(lbl, val)
            if abs(val - fallback_peak) < 0.1:
                self.cb_peak.setCurrentIndex(self.cb_peak.count() - 1)

        form.addRow("", self.chk_en)
        form.addRow("Bitrate Lower Tolerance:", self.sp_tol)
        form.addRow("", self.chk_loud)
        form.addRow("", self.chk_fb)
        form.addRow("Fallback Target LUFS:", self.cb_lufs)
        form.addRow("Fallback Max True Peak:", self.cb_peak)
        root.addLayout(form)

        gb = QGroupBox(f"Loaded Media Encoder Presets ({len(presets)})")
        gv = QVBoxLayout(gb)
        plist = QListWidget()
        for pr in presets:
            tag = "[BUILT-IN] " if pr.is_bundled else ""
            plist.addItem(f"{tag}{pr.id}  —  {pr.summary_line}")
        gv.addWidget(plist)
        root.addWidget(gb, 1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        b_done = QPushButton("Done")
        b_done.setProperty("accent", True)
        b_done.clicked.connect(self.accept)
        btns.addWidget(b_done)
        root.addLayout(btns)

    def _pick_extra(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Extra .epr Presets Folder")
        if folder:
            self.extra_folder = folder


class VideoVOSafeZonesDialog(QDialog):
    """Voiceover Language (whisper-cpp), Burned-In Subtitles & Safe-Zone Checks dialog."""

    def __init__(
        self,
        enable_vo: bool,
        whisper_model_path: Optional[str],
        vo_conf: float,
        enable_sz: bool,
        sz_profile: str,
        fail_on_sz: bool,
        enable_subs: bool,
        check_unexp_subs: bool,
        restrict_subs_bottom: bool,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Voiceover, Burned-In Subtitles & Safe Zones")
        self.resize(620, 500)
        self.setStyleSheet(DARKROOM_QSS)
        self.whisper_model_path = whisper_model_path

        root = QVBoxLayout(self)

        # VO Group
        g_vo = QGroupBox("Voiceover Audio Language Detection (whisper-cli)")
        f_vo = QFormLayout(g_vo)
        self.chk_vo = QCheckBox("Detect Voiceover Audio Language")
        self.chk_vo.setChecked(enable_vo)
        cli = VOLanguageService.whisper_cli_path()
        lbl_cli = QLabel(f"✓ Found: {cli}" if cli else "✕ whisper-cli not found (place whisper-cli.exe in bin/)")
        lbl_cli.setStyleSheet(f"color: {DarkroomPalette.PASS if cli else DarkroomPalette.FAIL};")

        m_row = QHBoxLayout()
        self.lbl_model = QLabel(Path(whisper_model_path).name if whisper_model_path else "None selected")
        b_mod = QPushButton("Choose .bin…")
        b_mod.clicked.connect(self._pick_model)
        m_row.addWidget(self.lbl_model, 1)
        m_row.addWidget(b_mod)

        self.sp_conf = QSpinBox()
        self.sp_conf.setRange(40, 95)
        self.sp_conf.setValue(int(round(vo_conf * 100)))
        self.sp_conf.setSuffix("%")

        f_vo.addRow("", self.chk_vo)
        f_vo.addRow("Whisper CLI:", lbl_cli)
        f_vo.addRow("GGML Model:", m_row)
        f_vo.addRow("Min Confidence:", self.sp_conf)
        root.addWidget(g_vo)

        # Safe Zone Group
        g_sz = QGroupBox("Safe-Zone & Social UI Checks")
        f_sz = QFormLayout(g_sz)
        self.chk_sz = QCheckBox("Check Text Safe-Zone Obstructions")
        self.chk_sz.setChecked(enable_sz)
        self.cb_prof = QComboBox()
        self.cb_prof.addItems(SAFE_ZONE_PROFILES)
        self.cb_prof.setCurrentText(sz_profile)
        self.chk_sz_fail = QCheckBox("Mark Safe-Zone Breaches as FAIL (otherwise Review)")
        self.chk_sz_fail.setChecked(fail_on_sz)
        f_sz.addRow("", self.chk_sz)
        f_sz.addRow("Guide Profile:", self.cb_prof)
        f_sz.addRow("", self.chk_sz_fail)
        root.addWidget(g_sz)

        # Subtitles Group
        g_sub = QGroupBox("Burned-In Subtitles (.itt / .srt)")
        f_sub = QFormLayout(g_sub)
        self.chk_sub = QCheckBox("Verify Burned-In Subtitles")
        self.chk_sub.setChecked(enable_subs)
        self.chk_unexp = QCheckBox("Flag Unexpected Burned-In Subs on Clean Files")
        self.chk_unexp.setChecked(check_unexp_subs)
        self.chk_bot = QCheckBox("Focus Subtitle OCR on Bottom Band (35% + auto top rescue)")
        self.chk_bot.setChecked(restrict_subs_bottom)
        f_sub.addRow("", self.chk_sub)
        f_sub.addRow("", self.chk_unexp)
        f_sub.addRow("", self.chk_bot)
        root.addWidget(g_sub)

        btns = QHBoxLayout()
        btns.addStretch(1)
        b_done = QPushButton("Done")
        b_done.setProperty("accent", True)
        b_done.clicked.connect(self.accept)
        btns.addWidget(b_done)
        root.addLayout(btns)

    def _pick_model(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select Multilingual GGML Whisper Model (.bin)", "", "GGML Model (*.bin)")
        if path:
            self.whisper_model_path = path
            self.lbl_model.setText(Path(path).name)
            self.chk_vo.setChecked(True)


class VideoGFXScanSettingsDialog(QDialog):
    """GFX Reference Markers & RapidOCR Scan Performance settings dialog."""

    def __init__(
        self,
        use_markers: bool,
        strict_marker_only: bool,
        fallback_full: bool,
        profiles: List[GFXReferenceProfile],
        sample_interval: float,
        pass_threshold: float,
        max_workers: int,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("GFX Reference Markers & Scan Settings")
        self.resize(620, 500)
        self.setStyleSheet(DARKROOM_QSS)
        self.profiles = list(profiles)

        root = QVBoxLayout(self)

        g1 = QGroupBox("GFX Reference Markers")
        v1 = QVBoxLayout(g1)
        self.chk_use = QCheckBox("Use Reference Markers for Targeted Graphics OCR")
        self.chk_use.setChecked(use_markers)
        self.chk_strict = QCheckBox("Marker-Only GFX (Scan Rest of Video for Subtitles Only)")
        self.chk_strict.setChecked(strict_marker_only)
        self.chk_fb = QCheckBox("Fallback to Full-Video Scan If Marker Missed")
        self.chk_fb.setChecked(fallback_full)
        v1.addWidget(self.chk_use)
        v1.addWidget(self.chk_strict)
        v1.addWidget(self.chk_fb)

        self.prof_list = QListWidget()
        for pr in self.profiles:
            self.prof_list.addItem(f"{pr.name}  —  {pr.summary_line}")
        v1.addWidget(self.prof_list)

        b_del = QPushButton("Remove Selected Profile")
        b_del.clicked.connect(self._del_profile)
        v1.addWidget(b_del)
        root.addWidget(g1, 1)

        g2 = QGroupBox("RapidOCR Scan Settings")
        f2 = QFormLayout(g2)
        self.cb_rate = QComboBox()
        for val, lbl in [(0.5, "Every 0.5s (High Accuracy)"), (1.0, "Every 1.0s (Balanced)"), (2.0, "Every 2.0s (Fast)")]:
            self.cb_rate.addItem(lbl, val)
            if abs(val - sample_interval) < 0.05:
                self.cb_rate.setCurrentIndex(self.cb_rate.count() - 1)

        self.sp_pass = QSpinBox()
        self.sp_pass.setRange(70, 100)
        self.sp_pass.setValue(int(round(pass_threshold * 100)))
        self.sp_pass.setSuffix("%")

        self.sp_workers = QSpinBox()
        self.sp_workers.setRange(1, 6)
        self.sp_workers.setValue(max_workers)

        f2.addRow("Frame Sample Rate:", self.cb_rate)
        f2.addRow("OCR Pass Threshold:", self.sp_pass)
        f2.addRow("Parallel Videos:", self.sp_workers)
        root.addWidget(g2)

        btns = QHBoxLayout()
        btns.addStretch(1)
        b_done = QPushButton("Done")
        b_done.setProperty("accent", True)
        b_done.clicked.connect(self.accept)
        btns.addWidget(b_done)
        root.addLayout(btns)

    def _del_profile(self) -> None:
        row = self.prof_list.currentRow()
        if 0 <= row < len(self.profiles):
            self.profiles.pop(row)
            self.prof_list.takeItem(row)
