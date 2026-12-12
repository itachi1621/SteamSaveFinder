"""Modern Windows 11 Fluent-inspired dark stylesheet for the PySide6 UI."""

from __future__ import annotations

STYLESHEET = """
QMainWindow, QDialog {
    background-color: #1c1d22;
    color: #f0f2f7;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 13px;
}

QWidget {
    color: #f0f2f7;
}

QSplitter::handle {
    background-color: #2b2d36;
    width: 1px;
}

/* Sidebar */
#sidebar {
    background-color: #17181d;
    border-right: 1px solid #2a2c35;
}

#appTitle {
    font-size: 15px;
    font-weight: 700;
    color: #ffffff;
}

/* Inputs & Dropdowns */
QLineEdit, QComboBox {
    background-color: #24262f;
    border: 1px solid #353846;
    border-radius: 8px;
    padding: 6px 10px;
    color: #f0f2f7;
    selection-background-color: #3584e4;
}

QLineEdit:focus, QComboBox:focus {
    border: 1px solid #4c9aff;
    background-color: #282b36;
}

QComboBox::drop-down {
    border: none;
    width: 24px;
}

QComboBox QAbstractItemView {
    background-color: #24262f;
    border: 1px solid #3c4050;
    selection-background-color: #3584e4;
    color: #f0f2f7;
    outline: none;
}

/* Buttons */
QPushButton {
    background-color: #292c36;
    border: 1px solid #3a3e4d;
    border-radius: 8px;
    padding: 6px 12px;
    font-weight: 600;
    color: #edf0f7;
}

QPushButton:hover {
    background-color: #343846;
    border-color: #4a4f63;
}

QPushButton:pressed {
    background-color: #23252e;
}

QPushButton:disabled {
    background-color: #21232b;
    color: #6b7085;
    border-color: #2b2d36;
}

QPushButton[primary="true"] {
    background-color: #2d7ff9;
    border: 1px solid #4590ff;
    color: #ffffff;
}

QPushButton[primary="true"]:hover {
    background-color: #3e8bff;
}

QPushButton[primary="true"]:pressed {
    background-color: #206ee3;
}

QPushButton[danger="true"] {
    background-color: #9e2a2b;
    border: 1px solid #c0392b;
    color: #ffffff;
}

QPushButton[danger="true"]:hover {
    background-color: #b83233;
}

QPushButton[flat="true"] {
    background-color: transparent;
    border: 1px solid transparent;
    padding: 4px 8px;
}

QPushButton[flat="true"]:hover {
    background-color: #2c2f3b;
}

QPushButton[chip="true"] {
    border-radius: 14px;
    padding: 4px 12px;
    font-size: 12px;
    background-color: #24262f;
    border: 1px solid #343746;
}

QPushButton[chip="true"]:checked {
    background-color: #2d7ff9;
    border-color: #4c9aff;
    color: #ffffff;
}

/* Game List */
QListWidget#gameList {
    background-color: transparent;
    border: none;
    outline: none;
    padding: 4px 6px;
}

QListWidget#gameList::item {
    border-radius: 10px;
    margin: 2px 0px;
    padding: 0px;
}

QListWidget#gameList::item:selected {
    background-color: #273752;
    border: 1px solid #3d6399;
}

QListWidget#gameList::item:hover:!selected {
    background-color: #22242d;
}

/* Cards */
QFrame[card="true"] {
    background-color: #23252e;
    border: 1px solid #323542;
    border-radius: 12px;
}

QFrame[callout="true"] {
    background-color: #1f2b3d;
    border: 1px solid #35588a;
    border-radius: 12px;
}

QFrame[warningCard="true"] {
    background-color: #332a18;
    border: 1px solid #7a5c1e;
    border-radius: 10px;
}

/* Labels */
QLabel[eyebrow="true"] {
    font-size: 11px;
    font-weight: 800;
    letter-spacing: 1px;
    color: #9ba3ba;
}

QLabel[heading="true"] {
    font-size: 15px;
    font-weight: 700;
    color: #ffffff;
}

QLabel[dim="true"] {
    color: #9aa1b8;
    font-size: 12px;
}

QLabel[mono="true"] {
    font-family: "Cascadia Code", "Consolas", "Courier New", monospace;
    font-size: 12px;
    color: #dfe6f5;
}

/* Badges */
QLabel[badge="steam"] {
    background-color: rgba(53, 132, 228, 0.22);
    color: #6cb0ff;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
}

QLabel[badge="remote"] {
    background-color: rgba(0, 180, 216, 0.22);
    color: #48cae4;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
}

QLabel[badge="nonsteam"] {
    background-color: rgba(230, 97, 0, 0.22);
    color: #ff9a4d;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
}

QLabel[badge="windows"] {
    background-color: rgba(0, 164, 239, 0.20);
    color: #5bc8ff;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
}

QLabel[badge="proton"] {
    background-color: rgba(145, 65, 172, 0.24);
    color: #d28be8;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
}

QLabel[badge="native"] {
    background-color: rgba(46, 194, 126, 0.20);
    color: #57e389;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
}

QLabel[badge="success"] {
    background-color: rgba(46, 194, 126, 0.20);
    color: #57e389;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
}

QLabel[badge="warning"] {
    background-color: rgba(229, 165, 10, 0.22);
    color: #f8d060;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
}

QLabel[badge="neutral"] {
    background-color: rgba(255, 255, 255, 0.09);
    color: #c5cbe0;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
}

/* ScrollAreas & ScrollBars */
QScrollArea {
    background-color: transparent;
    border: none;
}

QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 2px 0;
}

QScrollBar::handle:vertical {
    background: #3c4052;
    border-radius: 4px;
    min-height: 28px;
}

QScrollBar::handle:vertical:hover {
    background: #525770;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

/* ProgressBar */
QProgressBar {
    background-color: #262934;
    border: none;
    border-radius: 4px;
    height: 6px;
    text-align: center;
}

QProgressBar::chunk {
    background-color: #2d7ff9;
    border-radius: 4px;
}

/* Status Toast */
#toastBar {
    background-color: #2b3242;
    border-top: 1px solid #3c465e;
    padding: 6px 14px;
    color: #e6ecfa;
    font-size: 12px;
}

QCheckBox {
    spacing: 8px;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #4e5368;
    background-color: #24262f;
}

QCheckBox::indicator:checked {
    background-color: #2d7ff9;
    border-color: #4c9aff;
}

QMenu {
    background-color: #24262f;
    border: 1px solid #3b3f50;
    border-radius: 8px;
    padding: 4px;
}

QMenu::item {
    padding: 6px 18px;
    border-radius: 5px;
}

QMenu::item:selected {
    background-color: #2d7ff9;
    color: #ffffff;
}
"""

GRADIENT_COLORS = [
    ("#3584e4", "#613583"),
    ("#2ec27e", "#1a5fb4"),
    ("#e66100", "#a51d2d"),
    ("#ed333b", "#613583"),
    ("#c061cb", "#1c71d8"),
    ("#865e3c", "#3d3846"),
    ("#33d17a", "#1a5fb4"),
    ("#ff7800", "#a51d2d"),
]
