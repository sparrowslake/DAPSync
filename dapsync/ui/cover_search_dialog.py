# -*- coding: utf-8 -*-
"""Keyword-based cover art search dialog with a thumbnail grid."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from dapsync.core.scraper import CoverCandidate, download_cover, search_cover_candidates

# Keep running workers alive even when the dialog is closed mid-search.
_ACTIVE_WORKERS: set["CoverSearchWorker"] = set()


class CoverSearchWorker(QThread):
    results_ready = Signal(object)  # list[tuple[CoverCandidate, bytes]]
    failed = Signal(str)

    def __init__(
        self,
        keyword: str,
        regions: Optional[list[str]] = None,
        proxies: Optional[dict[str, str]] = None,
    ):
        super().__init__()
        self.keyword = keyword
        self.regions = regions
        self.proxies = proxies

    def run(self) -> None:
        try:
            candidates = search_cover_candidates(
                self.keyword, regions=self.regions, proxies=self.proxies
            )
            results: list[tuple[CoverCandidate, bytes]] = []
            for cand in candidates:
                thumb = download_cover(cand.thumb_url, proxies=self.proxies)
                if thumb:
                    results.append((cand, thumb))
            self.results_ready.emit(results)
        except Exception as exc:
            self.failed.emit(str(exc))


class CoverSearchDialog(QDialog):
    """Search iTunes by keyword and pick a cover from downloaded thumbnails."""

    def __init__(
        self,
        initial_query: str = "",
        regions: Optional[list[str]] = None,
        proxies: Optional[dict[str, str]] = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("在线搜索封面 — DAPSync")
        self.resize(720, 520)
        self._regions = regions
        self._proxies = proxies
        self._worker: Optional[CoverSearchWorker] = None
        self._selected: Optional[CoverCandidate] = None
        self._build_ui(initial_query)

    def _build_ui(self, initial_query: str) -> None:
        layout = QVBoxLayout(self)

        row = QHBoxLayout()
        self.ed_keyword = QLineEdit(initial_query)
        self.ed_keyword.setPlaceholderText("输入歌手 / 专辑关键词，例如：宇多田ヒカル BADモード")
        self.ed_keyword.returnPressed.connect(self._start_search)
        self.btn_search = QPushButton("搜索")
        self.btn_search.clicked.connect(self._start_search)
        row.addWidget(self.ed_keyword, 1)
        row.addWidget(self.btn_search)
        layout.addLayout(row)

        self.lbl_status = QLabel("输入关键词后点击搜索。")
        self.lbl_status.setStyleSheet("color: #8b949e; font-size: 12px;")
        layout.addWidget(self.lbl_status)

        self.grid = QListWidget()
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setIconSize(QSize(120, 120))
        self.grid.setGridSize(QSize(150, 175))
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setMovement(QListView.Static)
        self.grid.setWordWrap(True)
        self.grid.currentItemChanged.connect(self._on_current_changed)
        self.grid.itemDoubleClicked.connect(lambda _item: self._accept_selection())
        layout.addWidget(self.grid, 1)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText("使用此封面")
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(False)
        self.buttons.accepted.connect(self._accept_selection)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

    def _start_search(self) -> None:
        keyword = self.ed_keyword.text().strip()
        if not keyword:
            return
        self.btn_search.setEnabled(False)
        self.lbl_status.setText("正在搜索并下载缩略图…")
        self.grid.clear()
        self._selected = None
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(False)

        worker = CoverSearchWorker(keyword, regions=self._regions, proxies=self._proxies)
        self._worker = worker
        _ACTIVE_WORKERS.add(worker)
        worker.results_ready.connect(self._apply_results)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        worker.start()

    def _cleanup_worker(self, worker: "CoverSearchWorker") -> None:
        _ACTIVE_WORKERS.discard(worker)
        worker.deleteLater()

    def _on_failed(self, message: str) -> None:
        self.btn_search.setEnabled(True)
        self.lbl_status.setText(f"搜索失败: {message}")

    def _apply_results(self, results) -> None:
        self.btn_search.setEnabled(True)
        self.grid.clear()
        for cand, thumb in results:
            pix = QPixmap()
            if not pix.loadFromData(thumb):
                continue
            item = QListWidgetItem(QIcon(pix), cand.label or "未知专辑")
            item.setData(Qt.UserRole, cand)
            item.setToolTip(cand.label)
            self.grid.addItem(item)
        count = self.grid.count()
        if count:
            self.lbl_status.setText(f"找到 {count} 个封面，双击或选中后点击「使用此封面」。")
        else:
            self.lbl_status.setText("未找到可用封面，请换个关键词。")

    def _on_current_changed(self, current: QListWidgetItem, _previous) -> None:
        self._selected = current.data(Qt.UserRole) if current else None
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(self._selected is not None)

    def _accept_selection(self) -> None:
        if self._selected is not None:
            self.accept()

    def selected_candidate(self) -> Optional[CoverCandidate]:
        return self._selected
