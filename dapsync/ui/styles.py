# -*- coding: utf-8 -*-
"""Modern Dark and Light stylesheets for DAPSync."""

DARK_STYLESHEET = """
QMainWindow, QDialog, QWidget {
    background-color: #16181d;
    color: #e6e8ee;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}

QGroupBox {
    border: 1px solid #2a2f3a;
    border-radius: 8px;
    margin-top: 10px;
    padding: 10px 10px 8px 10px;
    font-weight: 600;
    color: #b7c0d0;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
}

QPushButton {
    background-color: #262b36;
    color: #e6e8ee;
    border: 1px solid #343b4a;
    border-radius: 6px;
    padding: 6px 12px;
    font-weight: 500;
}

QPushButton:hover {
    background-color: #303746;
    border-color: #4c5870;
}

QPushButton:pressed {
    background-color: #1f242d;
}

QPushButton:disabled {
    background-color: #1e2128;
    color: #666e7d;
    border-color: #252932;
}

QPushButton#PrimaryButton {
    background-color: #2f6feb;
    border-color: #388bfd;
    color: #ffffff;
    font-weight: 600;
}

QPushButton#PrimaryButton:hover { background-color: #388bfd; }

QPushButton#TagButton {
    background-color: #6e40c9;
    border-color: #8957e5;
    color: #ffffff;
    font-weight: 600;
}

QPushButton#TagButton:hover { background-color: #8957e5; }

QPushButton#AccentButton {
    background-color: #238636;
    border-color: #2ea043;
    color: #ffffff;
    font-weight: 600;
}

QPushButton#AccentButton:hover { background-color: #2ea043; }

QLineEdit, QComboBox, QPlainTextEdit, QSpinBox, QDoubleSpinBox {
    background-color: #1e222b;
    color: #e6e8ee;
    border: 1px solid #303644;
    border-radius: 6px;
    padding: 5px 8px;
}

QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus {
    border-color: #388bfd;
}

QComboBox::drop-down { border: none; width: 22px; }

QTableWidget {
    background-color: #1b1f27;
    alternate-background-color: #20242e;
    border: 1px solid #2a2f3a;
    border-radius: 8px;
    gridline-color: #262b36;
    selection-background-color: #243b5e;
    selection-color: #ffffff;
}

QHeaderView::section {
    background-color: #222630;
    color: #a9b3c6;
    padding: 6px 8px;
    border: none;
    border-bottom: 1px solid #2e3440;
    font-weight: 600;
}

QProgressBar {
    background-color: #1e222b;
    border: 1px solid #2e3440;
    border-radius: 6px;
    text-align: center;
    height: 18px;
    color: #e6e8ee;
}

QProgressBar::chunk {
    background-color: #2f6feb;
    border-radius: 5px;
}

QCheckBox { spacing: 6px; color: #d4d9e3; }

QLabel#CoverPreview {
    background-color: #111318;
    border: 1px dashed #3a4252;
    border-radius: 8px;
    color: #7c8596;
}

QMenu {
    background-color: #1f242e;
    border: 1px solid #343b4a;
    color: #e6e8ee;
}
QMenu::item:selected { background-color: #2f6feb; }
"""

LIGHT_STYLESHEET = """
QMainWindow, QDialog, QWidget {
    background-color: #f5f7fa;
    color: #1f2328;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}

QGroupBox {
    border: 1px solid #d0d7de;
    border-radius: 8px;
    margin-top: 10px;
    padding: 10px 10px 8px 10px;
    font-weight: 600;
    color: #3c4654;
    background-color: #ffffff;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
}

QPushButton {
    background-color: #ffffff;
    color: #1f2328;
    border: 1px solid #c9d1d9;
    border-radius: 6px;
    padding: 6px 12px;
    font-weight: 500;
}

QPushButton:hover {
    background-color: #eef2f7;
    border-color: #8c959f;
}

QPushButton:disabled {
    background-color: #f0f2f5;
    color: #9aa2ac;
    border-color: #dce1e6;
}

QPushButton#PrimaryButton {
    background-color: #0969da;
    border-color: #0969da;
    color: #ffffff;
    font-weight: 600;
}

QPushButton#PrimaryButton:hover { background-color: #0550ae; }

QPushButton#TagButton {
    background-color: #8250df;
    border-color: #8250df;
    color: #ffffff;
    font-weight: 600;
}

QPushButton#TagButton:hover { background-color: #6639ba; }

QPushButton#AccentButton {
    background-color: #1a7f37;
    border-color: #1a7f37;
    color: #ffffff;
    font-weight: 600;
}

QPushButton#AccentButton:hover { background-color: #116329; }

QLineEdit, QComboBox, QPlainTextEdit, QSpinBox, QDoubleSpinBox {
    background-color: #ffffff;
    color: #1f2328;
    border: 1px solid #c9d1d9;
    border-radius: 6px;
    padding: 5px 8px;
}

QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus {
    border-color: #0969da;
}

QTableWidget {
    background-color: #ffffff;
    alternate-background-color: #f6f8fa;
    border: 1px solid #d0d7de;
    border-radius: 8px;
    gridline-color: #eaeef2;
    selection-background-color: #ddf4ff;
    selection-color: #0969da;
}

QHeaderView::section {
    background-color: #f0f3f6;
    color: #424a53;
    padding: 6px 8px;
    border: none;
    border-bottom: 1px solid #d0d7de;
    font-weight: 600;
}

QProgressBar {
    background-color: #eaeef2;
    border: 1px solid #d0d7de;
    border-radius: 6px;
    text-align: center;
    height: 18px;
    color: #1f2328;
}

QProgressBar::chunk {
    background-color: #0969da;
    border-radius: 5px;
}

QCheckBox { spacing: 6px; color: #24292f; }

QLabel#CoverPreview {
    background-color: #f0f3f6;
    border: 1px dashed #afb8c1;
    border-radius: 8px;
    color: #6e7781;
}
"""

APP_STYLESHEET = DARK_STYLESHEET


def get_stylesheet(theme: str = "dark") -> str:
    return LIGHT_STYLESHEET if theme == "light" else DARK_STYLESHEET
