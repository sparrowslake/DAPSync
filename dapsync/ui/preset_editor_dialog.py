# -*- coding: utf-8 -*-
"""Editor dialog for user-defined device presets."""

from __future__ import annotations

from uuid import uuid4

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from dapsync.config import AppConfig
from dapsync.presets import (
    SUPPORTED_OUTPUT_FORMATS,
    normalize_custom_presets,
    preset_from_dict,
)

DEFAULT_FOLDER_TEMPLATE = "{artist}/{album}/{track:02d} - {title}"


class PresetEditorDialog(QDialog):
    """Create/edit/remove custom device presets stored in AppConfig.custom_presets."""

    def __init__(self, config: AppConfig, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("自定义设备预设 — DAPSync")
        self.resize(680, 560)
        self.config = config
        self._presets: list[dict] = [
            dict(entry) for entry in normalize_custom_presets(config.custom_presets)
        ]
        self._current_idx = -1
        self._loading = False
        self._build_ui()
        self._reload_list()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        split = QHBoxLayout()

        left = QVBoxLayout()
        left.addWidget(QLabel("已保存的自定义预设:"))
        self.lst = QListWidget()
        self.lst.currentRowChanged.connect(self._on_row_changed)
        left.addWidget(self.lst, 1)
        btn_row = QHBoxLayout()
        self.btn_add = QPushButton("新增")
        self.btn_add.clicked.connect(self._add_preset)
        self.btn_remove = QPushButton("删除")
        self.btn_remove.clicked.connect(self._remove_preset)
        btn_row.addWidget(self.btn_add)
        btn_row.addWidget(self.btn_remove)
        left.addLayout(btn_row)
        split.addLayout(left, 2)

        self.form_box = QWidget()
        form = QFormLayout(self.form_box)

        self.ed_name = QLineEdit()
        self.ed_desc = QLineEdit()
        self.combo_format = QComboBox()
        for fmt_key, info in SUPPORTED_OUTPUT_FORMATS.items():
            self.combo_format.addItem(info["label"], fmt_key)
        self.chk_keep_lossy = QCheckBox("目标为无损时，设备兼容的有损文件直接保留不重压")
        self.combo_fallback = QComboBox()
        for fmt_key, info in SUPPORTED_OUTPUT_FORMATS.items():
            self.combo_fallback.addItem(info["label"], fmt_key)
        self.combo_sr = QComboBox()
        self.combo_sr.addItem("保持原采样率", None)
        for sr in (44100, 48000, 88200, 96000, 176400, 192000):
            self.combo_sr.addItem(f"{sr} Hz", sr)
        self.combo_bd = QComboBox()
        self.combo_bd.addItem("保持原位深", None)
        for bd in (16, 24, 32):
            self.combo_bd.addItem(f"{bd} bit", bd)
        self.combo_id3 = QComboBox()
        self.combo_id3.addItem("ID3v2.3（老设备兼容）", 3)
        self.combo_id3.addItem("ID3v2.4（现代播放器）", 4)
        self.spin_cover_size = QSpinBox()
        self.spin_cover_size.setRange(100, 3000)
        self.spin_cover_size.setSuffix(" px")
        self.spin_cover_kb = QSpinBox()
        self.spin_cover_kb.setRange(50, 10000)
        self.spin_cover_kb.setSuffix(" KB")
        self.chk_baseline = QCheckBox("强制 Baseline JPEG 封面")
        self.chk_lrc = QCheckBox("同时导出 .lrc 歌词文件")
        self.chk_embed = QCheckBox("歌词内嵌到音频标签")
        self.ed_template = QLineEdit()

        form.addRow("名称:", self.ed_name)
        form.addRow("描述:", self.ed_desc)
        form.addRow("目标格式:", self.combo_format)
        form.addRow("", self.chk_keep_lossy)
        form.addRow("有损回退格式:", self.combo_fallback)
        form.addRow("采样率:", self.combo_sr)
        form.addRow("位深:", self.combo_bd)
        form.addRow("ID3 版本:", self.combo_id3)
        form.addRow("封面最大边长:", self.spin_cover_size)
        form.addRow("封面最大体积:", self.spin_cover_kb)
        form.addRow("", self.chk_baseline)
        form.addRow("", self.chk_lrc)
        form.addRow("", self.chk_embed)
        form.addRow("目录命名模板:", self.ed_template)
        split.addWidget(self.form_box, 3)
        layout.addLayout(split, 1)

        tip = QLabel(
            "提示：自定义预设的 ID 会自动生成，不会覆盖内置预设；保存后可在主界面的「设备预设」下拉框中选择。"
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #8b949e; font-size: 11px;")
        layout.addWidget(tip)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # --- List / form sync ---
    def _reload_list(self, select: int = 0) -> None:
        self._loading = True
        try:
            self.lst.clear()
            for entry in self._presets:
                self.lst.addItem(entry.get("name") or entry.get("id"))
        finally:
            self._loading = False
        if not self._presets:
            self._current_idx = -1
            self.form_box.setEnabled(False)
            return
        idx = max(0, min(select, len(self._presets) - 1))
        self._loading = True
        self.lst.setCurrentRow(idx)
        self._loading = False
        self._current_idx = idx
        self._load_form(self._presets[idx])
        self.form_box.setEnabled(True)

    def _on_row_changed(self, row: int) -> None:
        if self._loading:
            return
        if 0 <= self._current_idx < len(self._presets):
            self._save_form_to_current()
        if 0 <= row < len(self._presets):
            self._load_form(self._presets[row])
            self._current_idx = row
            self.form_box.setEnabled(True)

    def _load_form(self, entry: dict) -> None:
        self.ed_name.setText(str(entry.get("name", "")))
        self.ed_desc.setText(str(entry.get("description", "")))
        self.combo_format.setCurrentIndex(
            max(0, self.combo_format.findData(entry.get("target_format", "flac")))
        )
        self.chk_keep_lossy.setChecked(bool(entry.get("keep_lossy_as_is", True)))
        self.combo_fallback.setCurrentIndex(
            max(0, self.combo_fallback.findData(entry.get("lossy_fallback_format", "mp3_320")))
        )
        self.combo_sr.setCurrentIndex(max(0, self.combo_sr.findData(entry.get("sample_rate"))))
        self.combo_bd.setCurrentIndex(max(0, self.combo_bd.findData(entry.get("bit_depth"))))
        self.combo_id3.setCurrentIndex(
            max(0, self.combo_id3.findData(int(entry.get("id3_version", 3) or 3)))
        )
        self.spin_cover_size.setValue(int(entry.get("cover_max_size", 600) or 600))
        self.spin_cover_kb.setValue(int(entry.get("cover_max_kb", 500) or 500))
        self.chk_baseline.setChecked(bool(entry.get("baseline_jpeg", True)))
        self.chk_lrc.setChecked(bool(entry.get("save_lrc_file", False)))
        self.chk_embed.setChecked(bool(entry.get("embed_lyrics", True)))
        self.ed_template.setText(str(entry.get("folder_template") or DEFAULT_FOLDER_TEMPLATE))

    def _save_form_to_current(self) -> None:
        if not (0 <= self._current_idx < len(self._presets)):
            return
        entry = self._presets[self._current_idx]
        entry["name"] = self.ed_name.text().strip()
        entry["description"] = self.ed_desc.text().strip()
        entry["target_format"] = self.combo_format.currentData() or "flac"
        entry["keep_lossy_as_is"] = self.chk_keep_lossy.isChecked()
        entry["lossy_fallback_format"] = self.combo_fallback.currentData() or "mp3_320"
        entry["sample_rate"] = self.combo_sr.currentData()
        entry["bit_depth"] = self.combo_bd.currentData()
        entry["id3_version"] = int(self.combo_id3.currentData() or 3)
        entry["cover_max_size"] = self.spin_cover_size.value()
        entry["cover_max_kb"] = self.spin_cover_kb.value()
        entry["baseline_jpeg"] = self.chk_baseline.isChecked()
        entry["save_lrc_file"] = self.chk_lrc.isChecked()
        entry["embed_lyrics"] = self.chk_embed.isChecked()
        entry["folder_template"] = (
            self.ed_template.text().strip() or DEFAULT_FOLDER_TEMPLATE
        )

    def _add_preset(self) -> None:
        self._save_form_to_current()
        self._presets.append({
            "id": f"custom_{uuid4().hex[:8]}",
            "name": "我的预设",
            "description": "",
            "target_format": "flac",
            "keep_lossy_as_is": True,
            "compatible_lossy_exts": [".mp3", ".m4a", ".aac", ".wma"],
            "lossy_fallback_format": "mp3_320",
            "sample_rate": None,
            "bit_depth": None,
            "id3_version": 3,
            "cover_max_size": 600,
            "cover_max_kb": 500,
            "baseline_jpeg": True,
            "save_lrc_file": False,
            "embed_lyrics": True,
            "folder_template": DEFAULT_FOLDER_TEMPLATE,
        })
        self._reload_list(select=len(self._presets) - 1)

    def _remove_preset(self) -> None:
        idx = self.lst.currentRow()
        if idx < 0 or idx >= len(self._presets):
            return
        self._presets.pop(idx)
        self._current_idx = -1
        self._reload_list(select=min(idx, len(self._presets) - 1))

    def _save_and_accept(self) -> None:
        self._save_form_to_current()
        for entry in self._presets:
            if preset_from_dict(entry) is None:
                QMessageBox.warning(
                    self,
                    "预设无效",
                    f"预设「{entry.get('name') or entry.get('id')}」缺少有效名称或目标格式，请修正后再保存。",
                )
                return
        self.config.custom_presets = normalize_custom_presets(self._presets)
        self.config.save()
        self.accept()
