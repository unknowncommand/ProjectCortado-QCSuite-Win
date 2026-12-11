import os
import sys
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction, QDragEnterEvent, QDropEvent, QKeySequence
from PyQt6.QtWidgets import (
    QApplication,
    QMainWindow,
    QMenu,
    QStackedWidget,
    QToolBar,
    QToolButton,
    QWidget,
)

from app.core.paths import APP_DISPLAY_NAME
from app.core.theme import DARKROOM_QSS, ModeSwitcherWidget
from app.static_qc.workspace import StaticWorkspaceWidget
from app.video_qc.workspace import VideoWorkspaceWidget


class UnifiedQCSuiteWindow(QMainWindow):
    """Unified Project Cortado - QC Suite window hosting both Static Assets and Video Script workspaces."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_DISPLAY_NAME} — Static Assets")
        self.resize(1400, 860)
        self.setMinimumSize(1200, 740)
        self.setAcceptDrops(True)

        self.active_mode = "static"

        # Two independent mode-switcher headers (one per workspace sidebar) kept in sync
        self.static_switcher = ModeSwitcherWidget("static")
        self.video_switcher = ModeSwitcherWidget("video")
        self.static_switcher.mode_changed.connect(self.switch_mode)
        self.video_switcher.mode_changed.connect(self.switch_mode)

        self.stack = QStackedWidget()
        self.static_workspace = StaticWorkspaceWidget(self.static_switcher)
        self.video_workspace = VideoWorkspaceWidget(self.video_switcher)
        self.stack.addWidget(self.static_workspace)
        self.stack.addWidget(self.video_workspace)
        self.setCentralWidget(self.stack)

        self.static_workspace.state_changed.connect(self._sync_toolbar_state)
        self.video_workspace.state_changed.connect(self._sync_toolbar_state)

        self._build_menus()
        self._build_toolbar()
        self.switch_mode("static")

    def _build_menus(self) -> None:
        mb = self.menuBar()

        # File Menu
        m_file = mb.addMenu("&File")
        act_open_wb = QAction("Open Work Order / Excel Script (.xlsx)…", self)
        act_open_wb.setShortcut(QKeySequence("Ctrl+O"))
        act_open_wb.triggered.connect(self._cmd_open_excel)
        m_file.addAction(act_open_wb)

        act_open_folder = QAction("Select Deliverables / Video Folder…", self)
        act_open_folder.setShortcut(QKeySequence("Ctrl+Shift+O"))
        act_open_folder.triggered.connect(self._cmd_open_folder)
        m_file.addAction(act_open_folder)

        m_file.addSeparator()

        act_save_rev = QAction("Save Review Session…", self)
        act_save_rev.setShortcut(QKeySequence("Ctrl+S"))
        act_save_rev.triggered.connect(self._cmd_save_review)
        m_file.addAction(act_save_rev)

        act_load_rev = QAction("Load Review Session…", self)
        act_load_rev.setShortcut(QKeySequence("Ctrl+L"))
        act_load_rev.triggered.connect(self._cmd_load_review)
        m_file.addAction(act_load_rev)

        m_file.addSeparator()

        act_html = QAction("Export Interactive HTML Report…", self)
        act_html.setShortcut(QKeySequence("Ctrl+E"))
        act_html.triggered.connect(self._cmd_export_html)
        m_file.addAction(act_html)

        act_csv = QAction("Export Spreadsheet Report (.csv)…", self)
        act_csv.triggered.connect(self._cmd_export_csv)
        m_file.addAction(act_csv)

        act_kb = QAction("Export Vendor Kickback Package (.zip)…", self)
        act_kb.setShortcut(QKeySequence("Ctrl+K"))
        act_kb.triggered.connect(self.static_workspace.export_kickback_package)
        m_file.addAction(act_kb)

        # Workspace Menu
        m_ws = mb.addMenu("&Workspace")
        act_m_static = QAction("Static Assets Mode", self)
        act_m_static.setShortcut(QKeySequence("Ctrl+1"))
        act_m_static.triggered.connect(lambda: self.switch_mode("static"))
        m_ws.addAction(act_m_static)

        act_m_video = QAction("Video Script Mode", self)
        act_m_video.setShortcut(QKeySequence("Ctrl+2"))
        act_m_video.triggered.connect(lambda: self.switch_mode("video"))
        m_ws.addAction(act_m_video)

        # QC Run Menu
        m_qc = mb.addMenu("&QC")
        act_run = QAction("Run Full QC Scan", self)
        act_run.setShortcut(QKeySequence("Ctrl+R"))
        act_run.triggered.connect(self._cmd_run_qc)
        m_qc.addAction(act_run)

        act_rescan = QAction("Re-Scan Failed / Issues", self)
        act_rescan.setShortcut(QKeySequence("Ctrl+Shift+R"))
        act_rescan.triggered.connect(self._cmd_rescan_issues)
        m_qc.addAction(act_rescan)

    def _build_toolbar(self) -> None:
        tb = QToolBar("Main Toolbar")
        tb.setMovable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)

        self.btn_tb_open = QToolButton()
        self.btn_tb_open.setText("Open .xlsx")
        self.btn_tb_open.clicked.connect(self._cmd_open_excel)
        tb.addWidget(self.btn_tb_open)

        self.btn_tb_folder = QToolButton()
        self.btn_tb_folder.setText("Deliverables Folder")
        self.btn_tb_folder.clicked.connect(self._cmd_open_folder)
        tb.addWidget(self.btn_tb_folder)

        tb.addSeparator()

        self.btn_tb_review = QToolButton()
        self.btn_tb_review.setText("Review ▾")
        self.btn_tb_review.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        rev_menu = QMenu(self)
        rev_menu.addAction("Save Review Session…", self._cmd_save_review)
        rev_menu.addAction("Load Review Session…", self._cmd_load_review)
        self.btn_tb_review.setMenu(rev_menu)
        tb.addWidget(self.btn_tb_review)

        spacer = QWidget()
        spacer.setSizePolicy(spacer.sizePolicy().horizontalPolicy().Expanding, spacer.sizePolicy().verticalPolicy().Preferred)
        tb.addWidget(spacer)

        self.btn_tb_run = QToolButton()
        self.btn_tb_run.setText("▶ Run QC")
        self.btn_tb_run.setStyleSheet(
            "QToolButton { background-color: #2D7FF9; color: #FFFFFF; border-radius: 6px; padding: 5px 13px; font-weight: 700; }"
            "QToolButton:disabled { background-color: #1E3860; color: #7D95BD; }"
        )
        self.btn_tb_run.clicked.connect(self._cmd_run_qc)
        tb.addWidget(self.btn_tb_run)

        self.btn_tb_rescan = QToolButton()
        self.btn_tb_rescan.setText("↻ Re-Scan Issues")
        self.btn_tb_rescan.clicked.connect(self._cmd_rescan_issues)
        tb.addWidget(self.btn_tb_rescan)

        self.btn_tb_cancel = QToolButton()
        self.btn_tb_cancel.setText("■ Cancel")
        self.btn_tb_cancel.setVisible(False)
        self.btn_tb_cancel.clicked.connect(self.video_workspace.cancel_scan)
        tb.addWidget(self.btn_tb_cancel)

        tb.addSeparator()

        self.btn_tb_export = QToolButton()
        self.btn_tb_export.setText("Export ▾")
        self.btn_tb_export.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        exp_menu = QMenu(self)
        exp_menu.addAction("Export Visual HTML Report (.html)…", self._cmd_export_html)
        exp_menu.addAction("Export Spreadsheet Report (.csv)…", self._cmd_export_csv)
        exp_menu.addSeparator()
        self.act_tb_kickback = exp_menu.addAction("Export Vendor Kickback Package (.zip)…", self.static_workspace.export_kickback_package)
        self.btn_tb_export.setMenu(exp_menu)
        tb.addWidget(self.btn_tb_export)

    def switch_mode(self, mode: str) -> None:
        self.active_mode = mode
        self.static_switcher.set_mode(mode)
        self.video_switcher.set_mode(mode)
        self.stack.setCurrentIndex(0 if mode == "static" else 1)
        self.setWindowTitle(f"{APP_DISPLAY_NAME} — {'Static Assets' if mode == 'static' else 'Video Script'}")
        self._sync_toolbar_state()

    def _sync_toolbar_state(self) -> None:
        if self.active_mode == "static":
            s = self.static_workspace
            self.btn_tb_open.setText("Work Order .xlsx")
            self.btn_tb_folder.setText("Final Folder")
            self.btn_tb_run.setText("▶ Run QC")
            self.btn_tb_run.setEnabled(bool(s.workbook and s.final_folder and not s.is_scanning))
            fail_c = sum(1 for r in s.results if r.automated_status == "Fail")
            self.btn_tb_rescan.setText(f"↻ Re-Scan Failed ({fail_c})")
            self.btn_tb_rescan.setEnabled(bool(fail_c > 0 and s.workbook and s.final_folder and not s.is_scanning))
            self.btn_tb_cancel.setVisible(False)
            self.btn_tb_export.setEnabled(bool(s.results))
            self.act_tb_kickback.setVisible(True)
        else:
            v = self.video_workspace
            self.btn_tb_open.setText("Excel Script .xlsx")
            self.btn_tb_folder.setText("Video Folder")
            self.btn_tb_run.setText("▶ Run Batch QC")
            self.btn_tb_run.setEnabled(v.can_run_scan())
            iss_c = sum(1 for i in v.items if i.is_issue)
            self.btn_tb_rescan.setText(f"↻ Re-Scan Issues ({iss_c})")
            self.btn_tb_rescan.setEnabled(bool(iss_c > 0 and not v.is_scanning))
            self.btn_tb_cancel.setVisible(v.is_scanning)
            self.btn_tb_export.setEnabled(bool(v.items))
            self.act_tb_kickback.setVisible(False)

    # Routed Commands
    def _cmd_open_excel(self) -> None:
        if self.active_mode == "static":
            self.static_workspace.pick_workbook()
        else:
            self.video_workspace.pick_excel()

    def _cmd_open_folder(self) -> None:
        if self.active_mode == "static":
            self.static_workspace.pick_final_folder()
        else:
            self.video_workspace.pick_video_folder()

    def _cmd_run_qc(self) -> None:
        if self.active_mode == "static":
            self.static_workspace.start_full_scan()
        else:
            self.video_workspace.start_batch_scan()

    def _cmd_rescan_issues(self) -> None:
        if self.active_mode == "static":
            self.static_workspace.rescan_failed(include_missing=False)
        else:
            self.video_workspace.rescan_issues_only()

    def _cmd_save_review(self) -> None:
        if self.active_mode == "static":
            self.static_workspace.save_review()
        else:
            self.video_workspace.save_review()

    def _cmd_load_review(self) -> None:
        if self.active_mode == "static":
            self.static_workspace.load_review()
        else:
            self.video_workspace.load_review()

    def _cmd_export_html(self) -> None:
        if self.active_mode == "static":
            self.static_workspace.export_html_report()
        else:
            self.video_workspace.export_html_report()

    def _cmd_export_csv(self) -> None:
        if self.active_mode == "static":
            self.static_workspace.export_csv_report()
        else:
            self.video_workspace.export_csv_report()

    # Window-level Drag & Drop
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if not paths:
            return
        for p in paths:
            low = p.lower()
            if low.endswith(".staticqc"):
                self.switch_mode("static")
                self.static_workspace.load_review_from_path(p)
                return
            if low.endswith(".vsvreview"):
                self.switch_mode("video")
                self.video_workspace.load_review_from_path(p)
                return
            if low.endswith(".xlsx"):
                if self.active_mode == "static":
                    self.static_workspace.load_workbook(p)
                else:
                    self.video_workspace.load_excel(p)
                return
            if os.path.isdir(p):
                if self.active_mode == "static":
                    self.static_workspace.final_folder = p
                    self.static_workspace._refresh_all()
                else:
                    self.video_workspace.video_folder = p
                    self.video_workspace.refresh_preflight()
                return


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_DISPLAY_NAME)
    app.setStyle("Fusion")
    app.setStyleSheet(DARKROOM_QSS)

    win = UnifiedQCSuiteWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
