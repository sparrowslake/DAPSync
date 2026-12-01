# -*- coding: utf-8 -*-
"""Dry-run export preview dialog showing planned actions, collisions, and disk space."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from dapsync.core.pipeline import DryRunEntry
from dapsync.core.sync import get_disk_space


class DryRunPreviewDialog(QDialog):
    def __init__(self, plan: list[DryRunEntry], output_dir: Path, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("导出预览 (Dry-run) — 确认操作与磁盘空间")
        self.resize(960, 520)
        self.confirmed_export = False

        layout = QVBoxLayout(self)

        table = QTableWidget(len(plan), 5)
        table.setHorizontalHeaderLabels(["源文件", "计划动作", "说明 / 冲突", "预计体积", "目标导出路径"])
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        hdr = table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.Interactive)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.Stretch)

        action_labels = {
            "transcode": "转码",
            "copy": "直拷",
            "update": "刷新已有",
            "skip_unchanged": "增量跳过",
        }

        total_bytes = 0
        collisions = 0
        skips = 0

        for r, entry in enumerate(plan):
            total_bytes += entry.estimated_bytes
            if entry.collision_renamed:
                collisions += 1
            if entry.action == "skip_unchanged":
                skips += 1

            mb = entry.estimated_bytes / (1024 * 1024)
            row_items = [
                QTableWidgetItem(entry.item.filename),
                QTableWidgetItem(action_labels.get(entry.action, entry.action)),
                QTableWidgetItem(entry.reason),
                QTableWidgetItem(f"{mb:.1f} MB" if entry.estimated_bytes > 0 else "-"),
                QTableWidgetItem(str(entry.dest_path)),
            ]
            for c, cell in enumerate(row_items):
                if entry.collision_renamed:
                    cell.setForeground(QColor("#f0883e"))
                elif entry.action == "update":
                    cell.setForeground(QColor("#58a6ff"))
                elif entry.action == "skip_unchanged":
                    cell.setForeground(QColor("#8b949e"))
                table.setItem(r, c, cell)

        layout.addWidget(table, 1)

        total_mb = total_bytes / (1024 * 1024)
        space = get_disk_space(output_dir)
        space_warn = ""
        if space is not None:
            free_mb = space.free_bytes / (1024 * 1024)
            if total_bytes > space.free_bytes:
                space_warn = f"  ⚠ 警告：目标盘可用空间不足 ({free_mb:.0f} MB)！"
            else:
                space_warn = f"  |  目标盘剩余空间: {space.free_gb:.2f} GB"

        summary = QLabel(
            f"共 {len(plan)} 首（跳过未变动 {skips} 首，重名自动编号 {collisions} 首）  |  "
            f"预计写入: {total_mb:.1f} MB{space_warn}"
        )
        summary.setStyleSheet("font-weight: 600; padding: 4px 0;")
        layout.addWidget(summary)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("关闭")
        btn_cancel.clicked.connect(self.reject)
        btn_go = QPushButton("确认无误，立即开始导出")
        btn_go.setObjectName("AccentButton")
        btn_go.clicked.connect(self._confirm)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_go)
        layout.addLayout(btn_row)

    def _confirm(self) -> None:
        self.confirmed_export = True
        self.accept()
