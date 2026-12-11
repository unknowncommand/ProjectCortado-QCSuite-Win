from typing import Callable, Optional
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QDragEnterEvent, QDropEvent
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class DarkroomPalette:
    STAGE_BG = "#0B0C10"
    SIDEBAR_BG = "#111318"
    CANVAS_BG = "#15171C"
    SURFACE = "#1B1E25"
    ELEVATED = "#22252F"
    INPUT_BG = "#181A21"

    HAIRLINE = "rgba(255, 255, 255, 0.09)"
    BORDER_STRONG = "rgba(255, 255, 255, 0.16)"

    TEXT_PRIMARY = "#EEF1F6"
    TEXT_SECONDARY = "#949DAE"
    TEXT_MUTED = "#70798B"

    ACCENT = "#2D7FF9"
    PASS = "#30D170"
    WARNING = "#F6A725"
    FAIL = "#F14F52"
    MISSING = "#B06AF9"
    INDIGO = "#7A85FB"
    SAFE_ZONE_PINK = "#EC3D93"
    CENTER_GOLD = "#FACC1F"
    TEAL = "#14B8A6"
    MINT = "#2DD4BF"


DARKROOM_QSS = f"""
QMainWindow, QDialog {{
    background-color: {DarkroomPalette.CANVAS_BG};
    color: {DarkroomPalette.TEXT_PRIMARY};
    font-family: "Segoe UI", "Inter", -apple-system, sans-serif;
    font-size: 12px;
}}

QWidget {{
    color: {DarkroomPalette.TEXT_PRIMARY};
}}

QMenuBar {{
    background-color: {DarkroomPalette.SIDEBAR_BG};
    color: {DarkroomPalette.TEXT_PRIMARY};
    border-bottom: 1px solid #252934;
    padding: 2px 6px;
}}
QMenuBar::item {{
    padding: 5px 10px;
    border-radius: 5px;
}}
QMenuBar::item:selected {{
    background-color: {DarkroomPalette.ELEVATED};
}}

QMenu {{
    background-color: {DarkroomPalette.SURFACE};
    border: 1px solid #2E3342;
    border-radius: 7px;
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 22px 6px 12px;
    border-radius: 4px;
}}
QMenu::item:selected {{
    background-color: {DarkroomPalette.ACCENT};
    color: #FFFFFF;
}}
QMenu::separator {{
    height: 1px;
    background: #2C313F;
    margin: 4px 8px;
}}

QToolBar {{
    background-color: {DarkroomPalette.SURFACE};
    border-bottom: 1px solid #262A36;
    spacing: 6px;
    padding: 6px 10px;
}}

QSplitter::handle {{
    background-color: #252935;
    width: 1px;
    height: 1px;
}}

QScrollArea {{
    border: none;
    background: transparent;
}}

QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: #2D3240;
    min-height: 28px;
    border-radius: 4px;
}}
QScrollBar::handle:vertical:hover {{
    background: #3F4659;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: #2D3240;
    min-width: 28px;
    border-radius: 4px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0px;
}}

QPushButton {{
    background-color: {DarkroomPalette.ELEVATED};
    color: {DarkroomPalette.TEXT_PRIMARY};
    border: 1px solid #2F3444;
    border-radius: 6px;
    padding: 5px 11px;
    font-weight: 600;
}}
QPushButton:hover {{
    background-color: #2B3040;
    border-color: #3E455B;
}}
QPushButton:pressed {{
    background-color: #1F2330;
}}
QPushButton:disabled {{
    color: {DarkroomPalette.TEXT_MUTED};
    background-color: #1A1D24;
    border-color: #232732;
}}

QPushButton[accent="true"] {{
    background-color: {DarkroomPalette.ACCENT};
    border-color: {DarkroomPalette.ACCENT};
    color: #FFFFFF;
}}
QPushButton[accent="true"]:hover {{
    background-color: #3B89FF;
}}
QPushButton[accent="true"]:disabled {{
    background-color: #1E3860;
    border-color: #1E3860;
    color: #7D95BD;
}}

QPushButton[passBtn="true"] {{
    background-color: #1D7A44;
    border-color: #289A57;
    color: #FFFFFF;
}}
QPushButton[passBtn="true"]:hover {{
    background-color: {DarkroomPalette.PASS};
    color: #09130D;
}}

QPushButton[failBtn="true"] {{
    background-color: #9A2B2E;
    border-color: #C2393D;
    color: #FFFFFF;
}}
QPushButton[failBtn="true"]:hover {{
    background-color: {DarkroomPalette.FAIL};
}}

QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background-color: {DarkroomPalette.INPUT_BG};
    color: {DarkroomPalette.TEXT_PRIMARY};
    border: 1px solid #2C3140;
    border-radius: 6px;
    padding: 5px 8px;
    selection-background-color: {DarkroomPalette.ACCENT};
}}
QLineEdit:focus, QTextEdit:focus, QComboBox:focus {{
    border-color: {DarkroomPalette.ACCENT};
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
}}
QComboBox QAbstractItemView {{
    background-color: {DarkroomPalette.SURFACE};
    border: 1px solid #303647;
    selection-background-color: {DarkroomPalette.ACCENT};
}}

QTableWidget, QTreeWidget, QListWidget {{
    background-color: {DarkroomPalette.CANVAS_BG};
    alternate-background-color: #171A21;
    border: none;
    gridline-color: #222632;
    selection-background-color: rgba(45, 127, 249, 0.25);
    selection-color: {DarkroomPalette.TEXT_PRIMARY};
    outline: 0;
}}
QHeaderView::section {{
    background-color: {DarkroomPalette.SURFACE};
    color: {DarkroomPalette.TEXT_SECONDARY};
    border: none;
    border-bottom: 1px solid #262A36;
    border-right: 1px solid #222632;
    padding: 6px 8px;
    font-size: 11px;
    font-weight: 700;
}}
QTableWidget::item, QListWidget::item {{
    padding: 4px 6px;
}}

QTabWidget::pane {{
    border: none;
    background-color: {DarkroomPalette.CANVAS_BG};
}}
QTabBar::tab {{
    background: transparent;
    color: {DarkroomPalette.TEXT_SECONDARY};
    padding: 7px 13px;
    margin-right: 4px;
    border-radius: 6px;
    font-weight: 600;
    font-size: 11.5px;
}}
QTabBar::tab:selected {{
    background: {DarkroomPalette.ELEVATED};
    color: {DarkroomPalette.TEXT_PRIMARY};
}}
QTabBar::tab:hover:!selected {{
    background: rgba(255, 255, 255, 0.05);
}}

QProgressBar {{
    background-color: {DarkroomPalette.INPUT_BG};
    border: 1px solid #282C38;
    border-radius: 4px;
    height: 7px;
    text-align: center;
}}
QProgressBar::chunk {{
    background-color: {DarkroomPalette.ACCENT};
    border-radius: 3px;
}}

QSlider::groove:horizontal {{
    background: #292E3B;
    height: 4px;
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {DarkroomPalette.ACCENT};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background: #EEF1F6;
    width: 12px;
    height: 12px;
    margin: -4px 0;
    border-radius: 6px;
}}

QCheckBox {{
    spacing: 6px;
}}
QCheckBox::indicator {{
    width: 15px;
    height: 15px;
    border-radius: 4px;
    border: 1px solid #3A4052;
    background: {DarkroomPalette.INPUT_BG};
}}
QCheckBox::indicator:checked {{
    background: {DarkroomPalette.ACCENT};
    border-color: {DarkroomPalette.ACCENT};
}}

QGroupBox {{
    background-color: {DarkroomPalette.SURFACE};
    border: 1px solid #272B38;
    border-radius: 9px;
    margin-top: 14px;
    padding: 12px 10px 10px 10px;
    font-weight: 700;
    color: {DarkroomPalette.TEXT_SECONDARY};
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 5px;
}}
"""


def make_section_header(text: str) -> QLabel:
    lbl = QLabel(text.upper())
    lbl.setStyleSheet(
        f"color: {DarkroomPalette.TEXT_MUTED}; font-size: 9.5px; font-weight: 800; "
        f"letter-spacing: 0.8px; padding: 2px 6px;"
    )
    return lbl


def make_tag_label(text: str, hex_color: str) -> QLabel:
    c = QColor(hex_color)
    bg = f"rgba({c.red()}, {c.green()}, {c.blue()}, 0.18)"
    lbl = QLabel(text)
    lbl.setStyleSheet(
        f"background: {bg}; color: {hex_color}; font-size: 9.5px; font-weight: 800; "
        f"border-radius: 8px; padding: 2px 7px;"
    )
    lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return lbl


def make_status_pill(text: str, hex_color: str) -> QLabel:
    c = QColor(hex_color)
    bg = f"rgba({c.red()}, {c.green()}, {c.blue()}, 0.17)"
    lbl = QLabel(f"● {text}")
    lbl.setStyleSheet(
        f"background: {bg}; color: {hex_color}; font-size: 10px; font-weight: 700; "
        f"border-radius: 9px; padding: 3px 8px;"
    )
    lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return lbl


class ModeSwitcherWidget(QWidget):
    """Top-of-sidebar segmented workspace switcher (Static Assets | Video Script)."""

    mode_changed = pyqtSignal(str)  # "static" or "video"

    def __init__(self, initial_mode: str = "static", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._mode = initial_mode
        self.setStyleSheet(f"background-color: {DarkroomPalette.SIDEBAR_BG};")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 8)
        layout.setSpacing(6)
        layout.addWidget(make_section_header("QC Workspace"))

        pill_frame = QFrame()
        pill_frame.setStyleSheet(
            f"background-color: {DarkroomPalette.SURFACE}; border: 1px solid #262A36; border-radius: 9px;"
        )
        row = QHBoxLayout(pill_frame)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(4)

        self.btn_static = QPushButton("Static Assets")
        self.btn_video = QPushButton("Video Script")
        self.btn_static.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_video.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_static.clicked.connect(lambda: self._select("static", emit=True))
        self.btn_video.clicked.connect(lambda: self._select("video", emit=True))

        row.addWidget(self.btn_static, 1)
        row.addWidget(self.btn_video, 1)
        layout.addWidget(pill_frame)

        self._apply_styles()

    def set_mode(self, mode: str) -> None:
        self._select(mode, emit=False)

    def _select(self, mode: str, emit: bool) -> None:
        if mode not in ("static", "video"):
            return
        self._mode = mode
        self._apply_styles()
        if emit:
            self.mode_changed.emit(mode)

    def _apply_styles(self) -> None:
        active_css = (
            f"background-color: {DarkroomPalette.ACCENT}; color: #FFFFFF; border: none; "
            f"border-radius: 6px; padding: 6px 4px; font-size: 11px; font-weight: 700;"
        )
        idle_css = (
            f"background-color: transparent; color: {DarkroomPalette.TEXT_SECONDARY}; border: none; "
            f"border-radius: 6px; padding: 6px 4px; font-size: 11px; font-weight: 600;"
        )
        self.btn_static.setStyleSheet(active_css if self._mode == "static" else idle_css)
        self.btn_video.setStyleSheet(active_css if self._mode == "video" else idle_css)


class DarkroomCard(QFrame):
    """Elevated Darkroom Studio surface container card."""

    def __init__(
        self,
        title: Optional[str] = None,
        trailing_text: Optional[str] = None,
        trailing_color: str = DarkroomPalette.TEXT_SECONDARY,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("DarkroomCard")
        self.setStyleSheet(
            f"#DarkroomCard {{ background-color: {DarkroomPalette.SURFACE}; "
            f"border: 1px solid #272C3A; border-radius: 10px; }}"
        )
        self.vbox = QVBoxLayout(self)
        self.vbox.setContentsMargins(12, 11, 12, 11)
        self.vbox.setSpacing(8)

        if title:
            hdr = QHBoxLayout()
            hdr.setSpacing(8)
            t_lbl = QLabel(title.upper())
            t_lbl.setStyleSheet(
                f"color: {DarkroomPalette.TEXT_SECONDARY}; font-size: 10px; "
                f"font-weight: 800; letter-spacing: 0.6px; background: transparent;"
            )
            hdr.addWidget(t_lbl)
            hdr.addStretch(1)
            if trailing_text:
                tr_lbl = QLabel(trailing_text)
                tr_lbl.setStyleSheet(
                    f"color: {trailing_color}; font-size: 10.5px; font-weight: 700; background: transparent;"
                )
                hdr.addWidget(tr_lbl)
            self.vbox.addLayout(hdr)


class DropInputSlot(QFrame):
    """Clickable + Drag-and-Drop sidebar Project Input slot matching macOS Darkroom Studio."""

    clicked = pyqtSignal()
    files_dropped = pyqtSignal(list)  # list[str] file paths

    def __init__(self, title: str, subtitle: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._is_loaded = False
        self._is_hovered_drop = False

        row = QHBoxLayout(self)
        row.setContentsMargins(9, 7, 9, 7)
        row.setSpacing(8)

        text_col = QVBoxLayout()
        text_col.setSpacing(1)
        self.title_lbl = QLabel(title)
        self.title_lbl.setStyleSheet(
            f"color: {DarkroomPalette.TEXT_PRIMARY}; font-size: 11.5px; font-weight: 700; background: transparent;"
        )
        self.sub_lbl = QLabel(subtitle)
        self.sub_lbl.setStyleSheet(
            f"color: {DarkroomPalette.TEXT_MUTED}; font-size: 10px; background: transparent;"
        )
        text_col.addWidget(self.title_lbl)
        text_col.addWidget(self.sub_lbl)
        row.addLayout(text_col, 1)

        self.indicator_lbl = QLabel("+")
        self.indicator_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.indicator_lbl.setFixedSize(18, 18)
        row.addWidget(self.indicator_lbl)

        self._refresh_style()

    def set_state(self, subtitle: str, loaded: bool) -> None:
        self._is_loaded = loaded
        self.sub_lbl.setText(subtitle)
        self.sub_lbl.setToolTip(subtitle)
        self.sub_lbl.setStyleSheet(
            f"color: {DarkroomPalette.TEXT_SECONDARY if loaded else DarkroomPalette.TEXT_MUTED}; "
            f"font-size: 10px; background: transparent;"
        )
        self._refresh_style()

    def _refresh_style(self) -> None:
        bg = "rgba(45, 127, 249, 0.22)" if self._is_hovered_drop else DarkroomPalette.ELEVATED
        border = DarkroomPalette.ACCENT if self._is_hovered_drop else "#2C3140"
        self.setStyleSheet(
            f"DropInputSlot {{ background-color: {bg}; border: 1px solid {border}; border-radius: 7px; }}"
            f"DropInputSlot:hover {{ border-color: #3F475F; }}"
        )
        if self._is_loaded:
            self.indicator_lbl.setText("✓")
            self.indicator_lbl.setStyleSheet(
                f"color: {DarkroomPalette.PASS}; font-size: 12px; font-weight: 800; background: transparent;"
            )
        else:
            self.indicator_lbl.setText("+")
            self.indicator_lbl.setStyleSheet(
                f"color: {DarkroomPalette.TEXT_MUTED}; font-size: 14px; font-weight: 700; background: transparent;"
            )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            self._is_hovered_drop = True
            self._refresh_style()
            event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:
        self._is_hovered_drop = False
        self._refresh_style()

    def dropEvent(self, event: QDropEvent) -> None:
        self._is_hovered_drop = False
        self._refresh_style()
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()


class SidebarConfigButton(QFrame):
    """Compact Darkroom sidebar configuration launcher row with trailing pill badge."""

    clicked = pyqtSignal()

    def __init__(self, title: str, badge: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._selected = False

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 10, 6)
        row.setSpacing(8)

        self.title_lbl = QLabel(title)
        self.title_lbl.setStyleSheet(
            f"color: {DarkroomPalette.TEXT_PRIMARY}; font-size: 12px; font-weight: 600; background: transparent;"
        )
        row.addWidget(self.title_lbl, 1)

        self.badge_lbl = QLabel(badge)
        self.badge_lbl.setStyleSheet(
            f"background: rgba(255,255,255,0.08); color: {DarkroomPalette.TEXT_SECONDARY}; "
            f"font-size: 10px; font-weight: 700; border-radius: 8px; padding: 2px 7px;"
        )
        row.addWidget(self.badge_lbl)
        self._refresh_style()

    def set_badge(self, text: str, tint: Optional[str] = None) -> None:
        self.badge_lbl.setText(text)
        if tint:
            c = QColor(tint)
            self.badge_lbl.setStyleSheet(
                f"background: rgba({c.red()},{c.green()},{c.blue()},0.22); color: {tint}; "
                f"font-size: 10px; font-weight: 700; border-radius: 8px; padding: 2px 7px;"
            )
        else:
            self.badge_lbl.setStyleSheet(
                f"background: rgba(255,255,255,0.08); color: {DarkroomPalette.TEXT_SECONDARY}; "
                f"font-size: 10px; font-weight: 700; border-radius: 8px; padding: 2px 7px;"
            )

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._refresh_style()

    def _refresh_style(self) -> None:
        if self._selected:
            self.setStyleSheet(
                f"SidebarConfigButton {{ background: rgba(45,127,249,0.22); border-radius: 7px; }}"
            )
            self.title_lbl.setStyleSheet("color: #FFFFFF; font-size: 12px; font-weight: 700; background: transparent;")
        else:
            self.setStyleSheet(
                "SidebarConfigButton { background: transparent; border-radius: 7px; }"
                "SidebarConfigButton:hover { background: rgba(255,255,255,0.05); }"
            )
            self.title_lbl.setStyleSheet(
                f"color: {DarkroomPalette.TEXT_PRIMARY}; font-size: 12px; font-weight: 500; background: transparent;"
            )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self.clicked.emit()
        super().mousePressEvent(event)
