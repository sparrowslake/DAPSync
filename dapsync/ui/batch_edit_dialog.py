# -*- coding: utf-8 -*-
"""Batch metadata field editor for multiple selected queue rows."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)


class BatchEditDialog(QDialog):
    """Edit a shared subset of metadata fields across multiple tracks."""

    def __init__(self, row_count: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("批量编辑字段 — DAPSync")
        self.resize(480, 400)
        self._edits: dict[str, tuple[QCheckBox, QLineEdit, bool]] = {}
        self._values: dict = {}
        self._build_ui(row_count)

    def _add_field(
        self,
        form: QFormLayout,
        attr: str,
        label: str,
        placeholder: str,
        numeric: bool = False,
    ) -> None:
        chk = QCheckBox(label)
        edit = QLineEdit()
        edit.setPlaceholderText(placeholder)
        edit.setEnabled(False)
        chk.toggled.connect(edit.setEnabled)
        form.addRow(chk, edit)
        self._edits[attr] = (chk, edit, numeric)

    def _build_ui(self, row_count: int) -> None:
        layout = QVBoxLayout(self)
        hint = QLabel(
            f"已选中 {row_count} 首曲目。请勾选要修改的字段并填写新值；未勾选或留空的字段保持不变。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()
        self._add_field(form, "album", "专辑", "留空则不改")
        self._add_field(form, "album_artist", "专辑艺人", "留空则不改")
        self._add_field(form, "year", "年份", "例如 2024")
        self._add_field(form, "genre", "流派", "例如 J-Pop")
        self._add_field(form, "disc_number", "碟号", "正整数", numeric=True)
        self._add_field(form, "comment", "注释", "留空则不改")
        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def collect_values(self) -> dict | None:
        """Return {attr: value} for checked, non-empty fields; None on invalid input."""
        values: dict = {}
        for attr, (chk, edit, numeric) in self._edits.items():
            if not chk.isChecked():
                continue
            text = edit.text().strip()
            if not text:
                continue
            if numeric:
                try:
                    number = int(text)
                except ValueError:
                    number = 0
                if number < 1:
                    QMessageBox.warning(self, "输入无效", f"「{chk.text()}」需要填写正整数。")
                    return None
                values[attr] = number
            else:
                values[attr] = text
        return values

    def _validate_and_accept(self) -> None:
        values = self.collect_values()
        if values is None:
            return
        if not values:
            QMessageBox.information(self, "未选择字段", "请至少勾选一个字段并填写新值。")
            return
        self._values = values
        self.accept()

    def values(self) -> dict:
        return self._values
