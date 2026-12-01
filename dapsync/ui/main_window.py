# -*- coding: utf-8 -*-
"""Main desktop window for DAPSync."""

from __future__ import annotations

from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from datetime import datetime
import os
from pathlib import Path
import threading
from typing import Optional

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QDragEnterEvent, QDropEvent, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from dapsync import __app_name__, __version__
from dapsync.config import AppConfig, DEFAULT_LOG_PATH
from dapsync.core.devices import list_removable_devices
from dapsync.core.pipeline import (
    PathAllocator,
    build_dry_run_plan,
    check_disk_space,
    load_items_from_paths,
    match_albums_batch,
    match_track_metadata,
    process_track,
    prune_export_trash,
    scan_audio_files,
    write_track_metadata_in_place,
)
from dapsync.core.playlist import export_album_playlists, export_m3u8, export_zpl
from dapsync.core.project import load_queue_project, save_queue_project
from dapsync.core.report import export_sync_report
from dapsync.core.scraper import download_cover
from dapsync.core.sync import SyncManifest, get_disk_space
from dapsync.models import TrackItem, TrackStatus
from dapsync.presets import (
    BUILTIN_PRESETS,
    SUPPORTED_INPUT_EXTENSIONS,
    SUPPORTED_OUTPUT_FORMATS,
    all_presets,
    get_preset_by_id,
)
from dapsync.ui.batch_edit_dialog import BatchEditDialog
from dapsync.ui.cover_search_dialog import CoverSearchDialog
from dapsync.ui.preset_editor_dialog import PresetEditorDialog
from dapsync.ui.preview_dialog import DryRunPreviewDialog
from dapsync.ui.settings_dialog import SettingsDialog
from dapsync.ui.styles import get_stylesheet


BUILTIN_PRESET_IDS = {p.id for p in BUILTIN_PRESETS}


STATUS_COLORS = {
    TrackStatus.DONE: "#3fb950",
    TrackStatus.MATCHED: "#58a6ff",
    TrackStatus.PROCESSING: "#d29922",
    TrackStatus.MATCHING: "#d29922",
    TrackStatus.SKIPPED: "#8b949e",
    TrackStatus.ERROR: "#f85149",
}


class CoverFetchWorker(QThread):
    """Async single-cover downloader holding object identity safely across table edits."""

    cover_ready = Signal(object, int, bytes)

    def __init__(self, item: TrackItem, cand_idx: int, url: str, proxies: Optional[dict[str, str]] = None):
        super().__init__()
        self.item = item
        self.cand_idx = cand_idx
        self.url = url
        self.proxies = proxies

    def run(self) -> None:
        data = download_cover(self.url, proxies=self.proxies)
        if data:
            self.cover_ready.emit(self.item, self.cand_idx, data)


class BatchWorker(QThread):
    """Multithreaded background worker for batch matching, album matching, tagging, or conversion."""

    item_updated = Signal(int)
    progress_changed = Signal(int, int)
    log_message = Signal(str)
    finished_all = Signal(str, bool)  # (mode, was_cancelled)

    def __init__(
        self,
        mode: str,
        items: list[tuple[int, TrackItem]],
        config: AppConfig,
        sample_rate: Optional[int] = None,
        bit_depth: Optional[int] = None,
        create_backup: bool = True,
    ):
        super().__init__()
        self.mode = mode  # "match", "album_match", "tag", or "process"
        self.items = items
        self.config = config
        self.sample_rate = sample_rate
        self.bit_depth = bit_depth
        self.create_backup = create_backup
        self._cancel_event = threading.Event()
        self._allocator = PathAllocator()
        # Always maintain manifest during export so re-exports never create '(1)' duplicates
        self._manifest = SyncManifest(Path(config.output_dir)) if mode == "process" else None

    def cancel(self) -> None:
        self._cancel_event.set()

    def _run_one(self, idx: int, item: TrackItem) -> int:
        if self._cancel_event.is_set():
            return idx
        if self.mode == "match":
            match_track_metadata(item, self.config, log=self.log_message.emit)
        elif self.mode == "tag":
            write_track_metadata_in_place(
                item, self.config, log=self.log_message.emit, create_backup=self.create_backup
            )
        elif self.mode == "process":
            process_track(
                item,
                self.config,
                sample_rate=self.sample_rate,
                bit_depth=self.bit_depth,
                log=self.log_message.emit,
                path_allocator=self._allocator,
                cancel_event=self._cancel_event,
                manifest=self._manifest,
            )
        return idx

    def run(self) -> None:
        total = len(self.items)
        try:
            if total == 0:
                return

            if self.mode == "album_match":
                self.log_message.emit(f"[Worker] 正在执行专辑级统一匹配，共 {total} 首...")
                idx_by_obj = {id(it): idx for idx, it in self.items}
                done_counter = [0]

                def _on_done(track_obj: TrackItem) -> None:
                    done_counter[0] += 1
                    row_idx = idx_by_obj.get(id(track_obj))
                    if row_idx is not None:
                        self.item_updated.emit(row_idx)
                    self.progress_changed.emit(done_counter[0], total)

                match_albums_batch(
                    [it for _, it in self.items],
                    self.config,
                    log=self.log_message.emit,
                    cancel_event=self._cancel_event,
                    on_item_done=_on_done,
                )
                return

            base_workers = max(1, int(self.config.max_workers or 4))
            workers = min(total, base_workers * 2 if self.mode == "match" else base_workers)
            workers = min(workers, 16)
            self.log_message.emit(f"[Worker] 启动 {workers} 线程并发执行 ({self.mode})，共 {total} 首...")

            done = 0
            pool = ThreadPoolExecutor(max_workers=workers)
            try:
                futures = {
                    pool.submit(self._run_one, idx, item): idx
                    for idx, item in self.items
                }
                for fut in as_completed(futures):
                    idx = futures[fut]
                    try:
                        fut.result()
                    except CancelledError:
                        pass
                    except Exception as exc:
                        self.log_message.emit(f"[Error] Worker exception: {exc}")
                    done += 1
                    self.item_updated.emit(idx)
                    self.progress_changed.emit(done, total)
                    if self._cancel_event.is_set():
                        for pending_fut in futures:
                            pending_fut.cancel()
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
        except Exception as exc:
            self.log_message.emit(f"[Error] Batch worker failed: {exc}")
        finally:
            if self._manifest is not None:
                try:
                    self._manifest.save()
                except Exception as exc:
                    self.log_message.emit(f"[Warn] 保存增量清单失败: {exc}")
            if self.mode == "process":
                try:
                    pruned = prune_export_trash(
                        Path(self.config.output_dir), self.config.trash_retention_days
                    )
                    if pruned:
                        self.log_message.emit(f"[Trash] 已清理 {pruned} 个过期的导出回收站会话。")
                except Exception as exc:
                    self.log_message.emit(f"[Warn] 清理导出回收站失败: {exc}")
            self.finished_all.emit(self.mode, self._cancel_event.is_set())


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{__app_name__} v{__version__} — 多格式音频转换、分轨与元数据同步工具")
        self.resize(1340, 840)
        self.setAcceptDrops(True)

        self.config = AppConfig.load()
        self.setStyleSheet(get_stylesheet(self.config.theme))

        self.tracks: list[TrackItem] = []
        self.worker: Optional[BatchWorker] = None
        self._cover_workers: set[CoverFetchWorker] = set()
        self._updating_editor = False
        self._is_busy = False
        self._known_watch_files: set[Path] = set()
        self._pending_watch_sizes: dict[Path, int] = {}

        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(3000)
        self._watch_timer.timeout.connect(self._poll_watch_folder)

        self._build_menu()
        self._build_ui()
        self._load_config_into_ui()

    def _build_menu(self) -> None:
        mb = self.menuBar()

        # File menu
        m_file = mb.addMenu("文件")
        act_add_f = QAction("导入音频 / CUE...", self)
        act_add_f.triggered.connect(self._add_files_dialog)
        act_add_d = QAction("导入文件夹...", self)
        act_add_d.triggered.connect(self._add_folder_dialog)
        act_save_q = QAction("保存当前队列 (.dapsync.json)...", self)
        act_save_q.triggered.connect(self._save_queue_dialog)
        act_load_q = QAction("加载已保存队列...", self)
        act_load_q.triggered.connect(self._load_queue_dialog)
        m_file.addActions([act_add_f, act_add_d])
        m_file.addSeparator()
        m_file.addActions([act_save_q, act_load_q])

        # Sync tools menu
        m_sync = mb.addMenu("同步工具")
        act_dry = QAction("导出预览 (Dry-run)...", self)
        act_dry.triggered.connect(self._open_dry_run_preview)
        act_dev = QAction("检测可移动设备 (Walkman / U 盘)...", self)
        act_dev.triggered.connect(self._choose_removable_device)
        act_prune = QAction("清理导出目录中的孤立文件 (Prune)...", self)
        act_prune.triggered.connect(self._prune_orphans_dialog)
        act_m3u = QAction("导出 M3U8 播放列表 (Walkman / 通用)...", self)
        act_m3u.triggered.connect(lambda: self._export_playlist_dialog("m3u8"))
        act_zpl = QAction("导出 ZPL 播放列表 (Microsoft Zune)...", self)
        act_zpl.triggered.connect(lambda: self._export_playlist_dialog("zpl"))
        act_album_pl = QAction("按专辑导出 M3U8 播放列表...", self)
        act_album_pl.triggered.connect(self._export_album_playlists_dialog)
        act_report = QAction("导出同步报告 (JSON / CSV)...", self)
        act_report.triggered.connect(self._export_report_dialog)
        m_sync.addActions([act_dry, act_dev, act_prune])
        m_sync.addSeparator()
        m_sync.addActions([act_m3u, act_zpl, act_album_pl, act_report])

        # Settings menu
        m_cfg = mb.addMenu("设置")
        act_adv = QAction("高级设置（代理 / 模板 / 校验 / 主题）...", self)
        act_adv.triggered.connect(self._open_settings_dialog)
        act_presets = QAction("管理自定义设备预设...", self)
        act_presets.triggered.connect(self._open_preset_editor_dialog)
        act_theme = QAction("快速切换 深色 / 浅色 主题", self)
        act_theme.triggered.connect(self._toggle_theme)
        act_log = QAction("打开持久化日志文件", self)
        act_log.triggered.connect(self._open_log_file)
        m_cfg.addActions([act_adv, act_presets, act_theme, act_log])

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(14, 10, 14, 12)
        root_layout.setSpacing(10)

        # --- Top Configuration Bar ---
        top_group = QGroupBox("设备预设与输出配置")
        top_layout = QVBoxLayout(top_group)
        top_layout.setSpacing(8)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("设备预设:"))
        self.preset_combo = QComboBox()
        for preset in all_presets(self.config.custom_presets):
            label = preset.name if preset.id in BUILTIN_PRESET_IDS else f"自定义: {preset.name}"
            self.preset_combo.addItem(label, preset.id)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        row1.addWidget(self.preset_combo, 2)

        row1.addWidget(QLabel("目标格式:"))
        self.format_combo = QComboBox()
        for fmt_key, info in SUPPORTED_OUTPUT_FORMATS.items():
            self.format_combo.addItem(info["label"], fmt_key)
        self.format_combo.currentIndexChanged.connect(self._on_format_changed)
        row1.addWidget(self.format_combo, 2)

        row1.addWidget(QLabel("导出目录:"))
        self.output_dir_edit = QLineEdit()
        self.output_dir_edit.setPlaceholderText("选择 Zune 音乐库目录或 Sony Walkman 盘符...")
        self.output_dir_edit.editingFinished.connect(self._on_output_dir_edited)
        row1.addWidget(self.output_dir_edit, 3)

        self.btn_browse_out = QPushButton("目录")
        self.btn_browse_out.clicked.connect(self._choose_output_dir)
        row1.addWidget(self.btn_browse_out)

        self.btn_detect_dev = QPushButton("设备")
        self.btn_detect_dev.setToolTip("自动检测已连接的 Sony Walkman / MP3 / SD 卡盘符")
        self.btn_detect_dev.clicked.connect(self._choose_removable_device)
        row1.addWidget(self.btn_detect_dev)

        btn_open_out = QPushButton("打开")
        btn_open_out.clicked.connect(self._open_output_dir)
        row1.addWidget(btn_open_out)

        self.btn_settings = QPushButton("⚙ 高级设置")
        self.btn_settings.clicked.connect(self._open_settings_dialog)
        row1.addWidget(self.btn_settings)
        top_layout.addLayout(row1)

        row2 = QHBoxLayout()
        self.preset_desc_label = QLabel("")
        self.preset_desc_label.setStyleSheet("color: #93a1b8; font-size: 12px;")
        row2.addWidget(self.preset_desc_label, 3)

        self.disk_space_label = QLabel("")
        self.disk_space_label.setStyleSheet("color: #58a6ff; font-size: 12px; font-weight: 500;")
        row2.addWidget(self.disk_space_label)

        self.chk_keep_lossy = QCheckBox("保护兼容格式不重压")
        self.chk_keep_lossy.setToolTip(
            "开启后：目标为无损时，已兼容的有损(如 MP3/M4A)直接保留不升频；目标为 MP3 时，已有 MP3 直接保留不二次压缩。"
        )
        self.chk_overwrite = QCheckBox("覆盖已有标签")
        self.chk_lyrics = QCheckBox("自动获取歌词")
        self.chk_save_lrc = QCheckBox("导出 .lrc")
        self.chk_watch = QCheckBox("监听导入目录")
        self.chk_watch.toggled.connect(self._on_watch_toggled)

        for chk in (self.chk_keep_lossy, self.chk_overwrite, self.chk_lyrics, self.chk_save_lrc):
            chk.toggled.connect(self._sync_ui_to_config)
            row2.addWidget(chk)
        row2.addWidget(self.chk_watch)

        row2.addWidget(QLabel("线程:"))
        self.spin_workers = QSpinBox()
        self.spin_workers.setRange(1, 16)
        self.spin_workers.setValue(max(1, min(16, self.config.max_workers)))
        self.spin_workers.setToolTip("转码并发线程数（元数据匹配会自动使用 2x I/O 并发，上限 16）")
        self.spin_workers.valueChanged.connect(self._sync_ui_to_config)
        row2.addWidget(self.spin_workers)
        top_layout.addLayout(row2)
        root_layout.addWidget(top_group)

        # --- Middle Splitter: Track Queue + Metadata Inspector ---
        splitter = QSplitter(Qt.Horizontal)

        # Left: Track Table
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)

        action_bar = QHBoxLayout()
        self.btn_add_files = QPushButton("+ 音频 / CUE")
        self.btn_add_files.clicked.connect(self._add_files_dialog)
        self.btn_add_dir = QPushButton("+ 文件夹")
        self.btn_add_dir.clicked.connect(self._add_folder_dialog)
        self.btn_remove = QPushButton("移除")
        self.btn_remove.clicked.connect(self._remove_selected)
        self.btn_clear = QPushButton("清空")
        self.btn_clear.clicked.connect(self._clear_all)
        self.btn_retry_err = QPushButton("仅勾选失败项")
        self.btn_retry_err.clicked.connect(self._select_failed_only)

        action_bar.addWidget(self.btn_add_files)
        action_bar.addWidget(self.btn_add_dir)
        action_bar.addWidget(self.btn_remove)
        action_bar.addWidget(self.btn_clear)
        action_bar.addWidget(self.btn_retry_err)
        action_bar.addStretch()

        action_bar.addWidget(QLabel("筛选:"))
        self.filter_combo = QComboBox()
        self.filter_combo.addItem("全部", "ALL")
        self.filter_combo.addItem("待处理 (Pending)", TrackStatus.PENDING.value)
        self.filter_combo.addItem("已匹配 (Matched)", TrackStatus.MATCHED.value)
        self.filter_combo.addItem("已完成 (Done)", TrackStatus.DONE.value)
        self.filter_combo.addItem("已跳过 (Skipped)", TrackStatus.SKIPPED.value)
        self.filter_combo.addItem("出错 (Error)", TrackStatus.ERROR.value)
        self.filter_combo.currentIndexChanged.connect(self._apply_status_filter)
        action_bar.addWidget(self.filter_combo)
        left_layout.addLayout(action_bar)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["处理", "源文件", "标题", "歌手", "专辑", "状态", "详情"])
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_context_menu)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Interactive)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.Interactive)
        header.setSectionResizeMode(4, QHeaderView.Interactive)
        header.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self._on_row_selected)
        self.table.cellChanged.connect(self._on_cell_changed)
        left_layout.addWidget(self.table)
        splitter.addWidget(left_widget)

        # Right: Metadata Inspector / Editor
        self.right_group = QGroupBox("元数据预览与微调 (MusicTag 模式)")
        right_layout = QVBoxLayout(self.right_group)

        cover_row = QHBoxLayout()
        self.cover_label = QLabel("无封面")
        self.cover_label.setObjectName("CoverPreview")
        self.cover_label.setFixedSize(140, 140)
        self.cover_label.setAlignment(Qt.AlignCenter)
        cover_row.addWidget(self.cover_label)

        cover_btns = QVBoxLayout()
        cover_btns.addWidget(QLabel("在线匹配候选:"))
        self.candidate_combo = QComboBox()
        self.candidate_combo.currentIndexChanged.connect(self._on_candidate_selected)
        cover_btns.addWidget(self.candidate_combo)

        cov_btn_row = QHBoxLayout()
        btn_pick_cover = QPushButton("替换封面...")
        btn_pick_cover.clicked.connect(self._pick_local_cover)
        btn_clear_cover = QPushButton("清除封面")
        btn_clear_cover.clicked.connect(self._clear_selected_cover)
        btn_search_cover = QPushButton("在线搜索封面...")
        btn_search_cover.clicked.connect(lambda: self._search_cover_online())
        cov_btn_row.addWidget(btn_pick_cover)
        cov_btn_row.addWidget(btn_clear_cover)
        cov_btn_row.addWidget(btn_search_cover)
        cover_btns.addLayout(cov_btn_row)

        btn_rematch_one = QPushButton("重新搜索此曲目")
        btn_rematch_one.clicked.connect(self._match_single_selected)
        cover_btns.addWidget(btn_rematch_one)
        cover_btns.addStretch()
        cover_row.addLayout(cover_btns, 1)
        right_layout.addLayout(cover_row)

        form = QFormLayout()
        self.ed_title = QLineEdit()
        self.ed_artist = QLineEdit()
        self.ed_album = QLineEdit()
        self.ed_album_artist = QLineEdit()
        self.ed_year = QLineEdit()
        self.ed_genre = QLineEdit()
        self.ed_track = QLineEdit()
        self.ed_disc = QLineEdit()
        self.ed_lyrics = QPlainTextEdit()
        self.ed_lyrics.setMaximumHeight(100)

        for w in (
            self.ed_title, self.ed_artist, self.ed_album,
            self.ed_album_artist, self.ed_year, self.ed_genre, self.ed_track, self.ed_disc
        ):
            w.textEdited.connect(self._on_editor_modified)
        self.ed_lyrics.textChanged.connect(self._on_editor_modified)

        form.addRow("标题:", self.ed_title)
        form.addRow("歌手:", self.ed_artist)
        form.addRow("专辑:", self.ed_album)
        form.addRow("专辑艺人:", self.ed_album_artist)
        form.addRow("年份:", self.ed_year)
        form.addRow("流派:", self.ed_genre)
        num_row = QHBoxLayout()
        num_row.addWidget(self.ed_track)
        num_row.addWidget(QLabel("碟号:"))
        num_row.addWidget(self.ed_disc)
        form.addRow("曲目号:", num_row)
        form.addRow("歌词:", self.ed_lyrics)
        right_layout.addLayout(form)
        splitter.addWidget(self.right_group)

        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        root_layout.addWidget(splitter, 1)

        # --- Bottom Execution Bar & Log ---
        bottom_bar = QHBoxLayout()
        self.btn_match_all = QPushButton("1. 匹配元数据")
        self.btn_match_all.setObjectName("PrimaryButton")
        self.btn_match_all.setToolTip("仅在线搜索残缺曲目的标签、封面与歌词（本地已完整则自动跳过），不改本地文件")
        self.btn_match_all.clicked.connect(self._start_batch_match)

        self.btn_album_match = QPushButton("专辑统一匹配")
        self.btn_album_match.setToolTip("按专辑/文件夹成组搜索，确保同专辑曲目共用统一专辑名、年份与同一张高清封面")
        self.btn_album_match.clicked.connect(self._start_album_match)

        self.btn_write_tags = QPushButton("2. 写入元数据（原文件）")
        self.btn_write_tags.setObjectName("TagButton")
        self.btn_write_tags.setToolTip("仅将右侧确认好的元数据/封面/歌词写回原音频文件（自动保留 ReplayGain 等未知标签）")
        self.btn_write_tags.clicked.connect(self._start_batch_write_tags)

        self.btn_dry_run = QPushButton("导出预览")
        self.btn_dry_run.setToolTip("Dry-run：预览每首目标路径、重名冲突、增量跳过与预计磁盘占用")
        self.btn_dry_run.clicked.connect(self._open_dry_run_preview)

        self.btn_process_all = QPushButton("3. 转换格式并导出")
        self.btn_process_all.setObjectName("AccentButton")
        self.btn_process_all.setToolTip("按所选设备预设与目标格式多线程转换并导出（支持 CUE 分轨与增量跳过）")
        self.btn_process_all.clicked.connect(self._start_batch_process)

        self.btn_cancel = QPushButton("停止任务")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self._cancel_worker)

        bottom_bar.addWidget(self.btn_match_all)
        bottom_bar.addWidget(self.btn_album_match)
        bottom_bar.addWidget(self.btn_write_tags)
        bottom_bar.addWidget(self.btn_dry_run)
        bottom_bar.addWidget(self.btn_process_all)
        bottom_bar.addWidget(self.btn_cancel)
        bottom_bar.addStretch()
        root_layout.addLayout(bottom_bar)

        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        root_layout.addWidget(self.progress_bar)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(105)
        self.log_box.setPlaceholderText("支持直接拖拽音频文件、文件夹或 .cue 整轨分轨文件到此窗口...")
        root_layout.addWidget(self.log_box)

    # --- Config & Preset Sync ---
    def _load_config_into_ui(self) -> None:
        widgets = (
            self.preset_combo, self.format_combo, self.chk_keep_lossy,
            self.chk_overwrite, self.chk_lyrics, self.chk_save_lrc, self.spin_workers,
        )
        for w in widgets:
            w.blockSignals(True)
        try:
            idx = self.preset_combo.findData(self.config.preset_id)
            if idx >= 0:
                self.preset_combo.setCurrentIndex(idx)
            fmt_idx = self.format_combo.findData(self.config.target_format)
            if fmt_idx >= 0:
                self.format_combo.setCurrentIndex(fmt_idx)
            self.output_dir_edit.setText(self.config.output_dir)
            self.chk_keep_lossy.setChecked(self.config.keep_lossy_as_is)
            self.chk_overwrite.setChecked(self.config.overwrite_existing_tags)
            self.chk_lyrics.setChecked(self.config.auto_fetch_lyrics)
            self.chk_save_lrc.setChecked(self.config.save_lrc_file)
            self.spin_workers.setValue(max(1, min(16, self.config.max_workers)))
        finally:
            for w in widgets:
                w.blockSignals(False)
        self._update_preset_summary()
        self._refresh_disk_space_label()

    def _on_preset_changed(self) -> None:
        preset_id = self.preset_combo.currentData()
        preset = get_preset_by_id(preset_id, self.config.custom_presets)
        self.config.preset_id = preset.id

        if preset.id != "custom":
            self.config.target_format = preset.target_format
            self.config.keep_lossy_as_is = preset.keep_lossy_as_is
            self.config.id3_version = preset.id3_version
            self.config.cover_max_size = preset.cover_max_size
            self.config.cover_max_kb = preset.cover_max_kb
            self.config.baseline_jpeg = preset.baseline_jpeg
            self.config.save_lrc_file = preset.save_lrc_file
            self.config.embed_lyrics = preset.embed_lyrics
            self.config.folder_template = preset.folder_template

            fmt_idx = self.format_combo.findData(preset.target_format)
            if fmt_idx >= 0:
                self.format_combo.blockSignals(True)
                self.format_combo.setCurrentIndex(fmt_idx)
                self.format_combo.blockSignals(False)

            self.chk_keep_lossy.setChecked(preset.keep_lossy_as_is)
            self.chk_save_lrc.setChecked(preset.save_lrc_file)

        self._update_preset_summary()
        self.config.save()

    def _on_format_changed(self) -> None:
        selected_fmt = self.format_combo.currentData() or "flac"
        preset = get_preset_by_id(self.preset_combo.currentData(), self.config.custom_presets)
        if preset.id != "custom" and selected_fmt != preset.target_format:
            custom_idx = self.preset_combo.findData("custom")
            if custom_idx >= 0:
                self.preset_combo.blockSignals(True)
                self.preset_combo.setCurrentIndex(custom_idx)
                self.preset_combo.blockSignals(False)
                self.config.preset_id = "custom"
        self._sync_ui_to_config()
        self._update_preset_summary()

    def _update_preset_summary(self) -> None:
        preset = get_preset_by_id(self.config.preset_id, self.config.custom_presets)
        fmt_label = SUPPORTED_OUTPUT_FORMATS.get(self.config.target_format, {}).get("label", self.config.target_format)
        if preset.id == "custom":
            self.preset_desc_label.setText(
                f"自定义模式 — 当前目标格式：{fmt_label}（保留 ID3v2.3 与 Baseline JPEG 兼容处理）"
            )
        else:
            self.preset_desc_label.setText(preset.description)

    def _refresh_disk_space_label(self) -> None:
        out_dir = Path(self.output_dir_edit.text().strip() or self.config.output_dir)
        space = get_disk_space(out_dir)
        if space:
            self.disk_space_label.setText(f"剩余空间: {space.free_gb:.1f} GB")
        else:
            self.disk_space_label.setText("")

    def _on_output_dir_edited(self) -> None:
        self._sync_ui_to_config()
        self._refresh_disk_space_label()

    def _sync_ui_to_config(self) -> None:
        self.config.target_format = self.format_combo.currentData() or "flac"
        self.config.output_dir = self.output_dir_edit.text().strip() or self.config.output_dir
        self.config.keep_lossy_as_is = self.chk_keep_lossy.isChecked()
        self.config.overwrite_existing_tags = self.chk_overwrite.isChecked()
        self.config.auto_fetch_lyrics = self.chk_lyrics.isChecked()
        self.config.save_lrc_file = self.chk_save_lrc.isChecked()
        self.config.max_workers = self.spin_workers.value()
        self.config.save()

    def _choose_output_dir(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "选择导出目录", self.output_dir_edit.text())
        if directory:
            self.output_dir_edit.setText(directory)
            self._sync_ui_to_config()
            self._refresh_disk_space_label()

    def _open_output_dir(self) -> None:
        out = Path(self.output_dir_edit.text().strip() or self.config.output_dir)
        out.mkdir(parents=True, exist_ok=True)
        if hasattr(os, "startfile"):
            os.startfile(str(out))

    def _choose_removable_device(self) -> None:
        devices = list_removable_devices()
        if not devices:
            QMessageBox.information(self, "未检测到设备", "未发现已连接的可移动磁盘 / Sony Walkman / U 盘。")
            return
        menu = QMenu(self)
        for dev in devices:
            act = menu.addAction(f"{dev.display_name} -> {dev.suggested_music_dir}")
            act.triggered.connect(lambda _=False, d=dev: self._set_device_output(d.suggested_music_dir))
        menu.exec(self.btn_detect_dev.mapToGlobal(self.btn_detect_dev.rect().bottomLeft()))

    def _set_device_output(self, path: Path) -> None:
        self.output_dir_edit.setText(str(path))
        self._sync_ui_to_config()
        self._refresh_disk_space_label()
        self._append_log(f"[Device] 已设置导出目录为可移动设备路径: {path}")

    # --- Settings, Theme, Project Queue, Sync Tools ---
    def _open_settings_dialog(self) -> None:
        self._sync_ui_to_config()
        dlg = SettingsDialog(self.config, self)
        if dlg.exec():
            self.setStyleSheet(get_stylesheet(self.config.theme))
            self._append_log("[Settings] 高级设置已保存并生效。")

    def _open_preset_editor_dialog(self) -> None:
        previous = self.config.preset_id
        dlg = PresetEditorDialog(self.config, self)
        if dlg.exec():
            self._rebuild_preset_combo()
            if self.config.preset_id != previous:
                self._on_preset_changed()
            self._update_preset_summary()
            self._append_log("[Preset] 自定义设备预设已保存。")

    def _rebuild_preset_combo(self) -> None:
        presets = all_presets(self.config.custom_presets)
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        for preset in presets:
            label = preset.name if preset.id in BUILTIN_PRESET_IDS else f"自定义: {preset.name}"
            self.preset_combo.addItem(label, preset.id)
        idx = self.preset_combo.findData(self.config.preset_id)
        if idx < 0:
            self.config.preset_id = "zune_lossless"
            idx = self.preset_combo.findData(self.config.preset_id)
        if idx >= 0:
            self.preset_combo.setCurrentIndex(idx)
        self.preset_combo.blockSignals(False)

    def _toggle_theme(self) -> None:
        self.config.theme = "light" if self.config.theme == "dark" else "dark"
        self.config.save()
        self.setStyleSheet(get_stylesheet(self.config.theme))

    def _open_log_file(self) -> None:
        DEFAULT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        if not DEFAULT_LOG_PATH.exists():
            DEFAULT_LOG_PATH.write_text("", encoding="utf-8")
        if hasattr(os, "startfile"):
            os.startfile(str(DEFAULT_LOG_PATH))

    def _save_queue_dialog(self) -> None:
        if not self.tracks:
            QMessageBox.information(self, "提示", "当前队列为空。")
            return
        fp, _ = QFileDialog.getSaveFileName(self, "保存队列项目", "queue.dapsync.json", "DAPSync Project (*.dapsync.json)")
        if fp:
            save_queue_project(self.tracks, Path(fp))
            self._append_log(f"[Project] 已保存 {len(self.tracks)} 首曲目到 {fp}")

    def _load_queue_dialog(self) -> None:
        if self._is_busy:
            return
        fp, _ = QFileDialog.getOpenFileName(self, "加载队列项目", "", "DAPSync Project (*.dapsync.json *.json)")
        if not fp:
            return
        loaded, missing = load_queue_project(Path(fp))
        if not loaded:
            QMessageBox.warning(
                self, "队列加载为空",
                f"该项目文件中没有可用的音频条目（缺失源文件: {missing} 个），已保留当前队列。"
            )
            return
        self._clear_all()
        for item in loaded:
            self.tracks.append(item)
            self._append_table_row(item)
        msg = f"[Project] 已恢复 {len(loaded)} 首曲目自 {fp}"
        if missing:
            msg += f"（跳过 {missing} 个已不存在的源文件）"
        self._append_log(msg)

    def _open_dry_run_preview(self) -> None:
        self._sync_ui_to_config()
        targets = [t for _, t in self._checked_items()]
        if not targets:
            QMessageBox.information(self, "提示", "请先导入并勾选需要导出的音频文件。")
            return
        preset = get_preset_by_id(self.config.preset_id, self.config.custom_presets)
        plan = build_dry_run_plan(
            targets, self.config, sample_rate=preset.sample_rate, bit_depth=preset.bit_depth
        )
        dlg = DryRunPreviewDialog(plan, Path(self.config.output_dir), self)
        dlg.exec()
        if dlg.confirmed_export:
            self._start_batch_process()

    def _prune_orphans_dialog(self) -> None:
        out_dir = Path(self.output_dir_edit.text().strip() or self.config.output_dir)
        manifest = SyncManifest(out_dir)
        # Safe default: only prune entries whose original source file was deleted from disk
        orphans = manifest.find_orphans(self.tracks, scope_roots=None, mirror_all=False)
        if not orphans:
            QMessageBox.information(
                self,
                "清理孤立文件",
                "未发现源文件已被删除的孤立同步文件（为保护其他已同步专辑，默认不删除其他目录的文件）。",
            )
            return
        preview = "\n".join(str(p.name) for _, p in orphans[:12])
        if len(orphans) > 12:
            preview += f"\n... 另有 {len(orphans) - 12} 个文件"
        ans = QMessageBox.question(
            self,
            "确认安全清理孤立文件",
            f"在 {out_dir} 中发现 {len(orphans)} 个导出文件的原始源文件已不存在：\n\n{preview}\n\n确认从导出目录删除这些孤立文件吗？（其他专辑文件不会受影响）",
        )
        if ans == QMessageBox.Yes:
            removed = manifest.prune_orphans(self.tracks, scope_roots=None, mirror_all=False)
            self._append_log(f"[Sync] 已安全清理 {len(removed)} 个孤立文件。")
            self._refresh_disk_space_label()

    def _export_playlist_dialog(self, kind: str) -> None:
        items = [t for _, t in self._checked_items()]
        if not items:
            QMessageBox.information(self, "提示", "当前没有勾选任何曲目。")
            return
        exported_ready = [t for t in items if t.output_path and t.output_path.is_file()]
        if not exported_ready:
            QMessageBox.information(
                self,
                "尚无已导出曲目",
                "勾选的曲目尚未完成导出，无法生成设备可用的相对路径播放列表。请先执行「3. 转换格式并导出」。",
            )
            return
        out_dir = Path(self.output_dir_edit.text().strip() or self.config.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        default_name = f"DAPSync.{kind}"
        fp, _ = QFileDialog.getSaveFileName(self, f"导出 {kind.upper()} 播放列表", str(out_dir / default_name), f"Playlist (*.{kind})")
        if not fp:
            return
        if kind == "m3u8":
            _, inc, skip = export_m3u8(items, Path(fp), base_dir=out_dir, only_exported=True)
        else:
            _, inc, skip = export_zpl(items, Path(fp), base_dir=out_dir, only_exported=True)
        self._append_log(f"[Playlist] 已导出 {kind.upper()} 播放列表: {fp}（包含 {inc} 首，跳过未导出 {skip} 首）")

    def _export_album_playlists_dialog(self) -> None:
        items = [t for _, t in self._checked_items()]
        if not any(t.output_path and t.output_path.is_file() for t in items):
            QMessageBox.information(
                self,
                "尚无已导出曲目",
                "勾选的曲目尚未完成导出，无法生成专辑播放列表。请先执行「3. 转换格式并导出」。",
            )
            return
        playlists = export_album_playlists(items)
        total = sum(count for _, count in playlists)
        self._append_log(
            f"[Playlist] 已按专辑导出 {len(playlists)} 个 M3U8 播放列表（共 {total} 首），"
            f"位于各专辑导出目录内。"
        )

    def _export_report_dialog(self) -> None:
        items = [t for _, t in self._checked_items()]
        if not items:
            QMessageBox.information(self, "提示", "当前没有勾选任何曲目。")
            return
        out_dir = Path(self.output_dir_edit.text().strip() or self.config.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        fp, selected = QFileDialog.getSaveFileName(
            self,
            "导出同步报告",
            str(out_dir / "DAPSync_report.json"),
            "JSON (*.json);;CSV (*.csv)",
        )
        if not fp:
            return
        if selected.startswith("CSV") and not fp.lower().endswith(".csv"):
            fp += ".csv"
        elif not fp.lower().endswith((".json", ".csv")):
            fp += ".json"
        path = export_sync_report(items, Path(fp))
        self._append_log(f"[Report] 已导出同步报告: {path}（{len(items)} 首）")

    # --- Folder Watch Mode ---
    def _on_watch_toggled(self, checked: bool) -> None:
        if checked:
            watch_dir = QFileDialog.getExistingDirectory(
                self, "选择要监听的下载/转换输出目录", self.config.watch_dir
            )
            if not watch_dir:
                self.chk_watch.setChecked(False)
                return
            self.config.watch_dir = watch_dir
            self.config.save()
            out_dir = Path(self.output_dir_edit.text().strip() or self.config.output_dir)
            self._known_watch_files = set(scan_audio_files([Path(watch_dir)], exclude_dir=out_dir))
            self._watch_timer.start()
            self._append_log(f"[Watch] 开始监听目录: {watch_dir}")
        else:
            self._watch_timer.stop()
            self._append_log("[Watch] 已停止目录监听")

    def _poll_watch_folder(self) -> None:
        if not self.config.watch_dir or self._is_busy:
            return
        out_dir = Path(self.output_dir_edit.text().strip() or self.config.output_dir)
        current = set(scan_audio_files([Path(self.config.watch_dir)], exclude_dir=out_dir))
        # Prune stale size entries for files that disappeared before stabilizing
        for stale in list(self._pending_watch_sizes.keys()):
            if stale not in current:
                self._pending_watch_sizes.pop(stale, None)
        new_candidates = sorted(current - self._known_watch_files)

        stable_files: list[Path] = []
        for fp in new_candidates:
            try:
                sz = fp.stat().st_size
            except OSError:
                continue
            prev_sz = self._pending_watch_sizes.get(fp)
            if prev_sz is not None and prev_sz == sz and sz > 0:
                stable_files.append(fp)
                self._pending_watch_sizes.pop(fp, None)
            else:
                self._pending_watch_sizes[fp] = sz

        if stable_files:
            self._known_watch_files.update(stable_files)
            self._import_paths(stable_files)
            self._append_log(f"[Watch] 检测到 {len(stable_files)} 个新文件并已加入队列")

    # --- Drag & Drop / File Import ---
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if not self._is_busy and event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        if self._is_busy:
            return
        paths = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        self._import_paths(paths)

    def _add_files_dialog(self) -> None:
        exts = " ".join(f"*{e}" for e in (*SUPPORTED_INPUT_EXTENSIONS, ".cue"))
        files, _ = QFileDialog.getOpenFileNames(self, "选择音频或 CUE 文件", "", f"Audio & CUE ({exts})")
        if files:
            self._import_paths([Path(f) for f in files])

    def _add_folder_dialog(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择包含音频/CUE 的文件夹")
        if folder:
            self._import_paths([Path(folder)])

    def _import_paths(self, paths: list[Path]) -> None:
        new_items = load_items_from_paths(paths)
        existing_keys = {
            (t.source_path.resolve(), t.cue_start_sec, t.cue_end_sec)
            for t in self.tracks
        }
        added = 0
        for item in new_items:
            k = (item.source_path.resolve(), item.cue_start_sec, item.cue_end_sec)
            if k in existing_keys:
                continue
            existing_keys.add(k)
            self.tracks.append(item)
            self._append_table_row(item)
            added += 1
        if added:
            self._append_log(f"[Import] 成功导入 {added} 首曲目（含自动识别 CUE 分轨）")
            self._apply_status_filter()

    def _append_table_row(self, item: TrackItem) -> None:
        row = self.table.rowCount()
        self.table.blockSignals(True)
        self.table.insertRow(row)

        chk_item = QTableWidgetItem()
        chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        chk_item.setCheckState(Qt.Checked if item.checked else Qt.Unchecked)
        self.table.setItem(row, 0, chk_item)
        self.table.setItem(row, 1, QTableWidgetItem(item.filename))
        self.table.setItem(row, 2, QTableWidgetItem(item.target_meta.title))
        self.table.setItem(row, 3, QTableWidgetItem(item.target_meta.artist))
        self.table.setItem(row, 4, QTableWidgetItem(item.target_meta.album))
        st_item = QTableWidgetItem(item.status.value)
        if item.status in STATUS_COLORS:
            st_item.setForeground(QColor(STATUS_COLORS[item.status]))
        self.table.setItem(row, 5, st_item)
        self.table.setItem(row, 6, QTableWidgetItem(item.message))
        self.table.blockSignals(False)

    def _refresh_table_row(self, row: int) -> None:
        if row < 0 or row >= len(self.tracks):
            return
        item = self.tracks[row]
        self.table.blockSignals(True)
        self.table.item(row, 2).setText(item.target_meta.title)
        self.table.item(row, 3).setText(item.target_meta.artist)
        self.table.item(row, 4).setText(item.target_meta.album)
        st_item = self.table.item(row, 5)
        st_item.setText(item.status.value)
        if item.status in STATUS_COLORS:
            st_item.setForeground(QColor(STATUS_COLORS[item.status]))
        self.table.item(row, 6).setText(item.message)
        self.table.blockSignals(False)
        self._apply_row_visibility(row)
        if self.table.currentRow() == row:
            self._populate_inspector(item)

    def _apply_row_visibility(self, row: int) -> None:
        if 0 <= row < len(self.tracks):
            target = self.filter_combo.currentData() or "ALL"
            visible = target == "ALL" or self.tracks[row].status.value == target
            self.table.setRowHidden(row, not visible)

    def _apply_status_filter(self) -> None:
        for row in range(len(self.tracks)):
            self._apply_row_visibility(row)

    def _select_failed_only(self) -> None:
        self.table.blockSignals(True)
        count = 0
        for row, item in enumerate(self.tracks):
            is_err = item.status == TrackStatus.ERROR
            item.checked = is_err
            self.table.item(row, 0).setCheckState(Qt.Checked if is_err else Qt.Unchecked)
            if is_err:
                count += 1
        self.table.blockSignals(False)
        self._append_log(f"[Queue] 已仅勾选 {count} 首失败曲目以便重试。")

    def _show_table_context_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0 or row >= len(self.tracks) or self._is_busy:
            return
        selected = self._selected_rows()
        if row not in selected:
            self.table.selectRow(row)
            selected = [row]
        item = self.tracks[row]
        menu = QMenu(self)
        act_rematch = menu.addAction("重新在线搜索此曲目")
        act_search_cover = menu.addAction("在线搜索封面…")
        act_batch_edit = menu.addAction(f"批量编辑选中字段…（{len(selected)} 首）")
        act_play = menu.addAction("调用系统播放器试听")
        act_dir = menu.addAction("打开源文件所在目录")
        menu.addSeparator()
        act_del = menu.addAction("从队列移除")

        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen == act_rematch:
            self._match_single_selected()
        elif chosen == act_search_cover:
            self._search_cover_online(item)
        elif chosen == act_batch_edit:
            self._open_batch_edit_dialog(selected)
        elif chosen == act_play and hasattr(os, "startfile"):
            os.startfile(str(item.source_path))
        elif chosen == act_dir and hasattr(os, "startfile"):
            os.startfile(str(item.source_path.parent))
        elif chosen == act_del:
            self._remove_selected()

    def _selected_rows(self) -> list[int]:
        return sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})

    def _on_cell_changed(self, row: int, col: int) -> None:
        if col == 0 and 0 <= row < len(self.tracks):
            self.tracks[row].checked = self.table.item(row, 0).checkState() == Qt.Checked

    def _remove_selected(self) -> None:
        rows = self._selected_rows()
        if not rows:
            current = self.table.currentRow()
            rows = [current] if current >= 0 else []
        for row in sorted(rows, reverse=True):
            if 0 <= row < len(self.tracks):
                self.tracks.pop(row)
                self.table.removeRow(row)

    def _open_batch_edit_dialog(self, rows: list[int] | None = None) -> None:
        rows = self._selected_rows() if rows is None else rows
        rows = [r for r in rows if 0 <= r < len(self.tracks)]
        if not rows:
            return
        dlg = BatchEditDialog(len(rows), self)
        if dlg.exec():
            self._apply_batch_edit(rows, dlg.values())

    def _apply_batch_edit(self, rows: list[int], fields: dict) -> None:
        if not fields:
            return
        applied = 0
        for row in rows:
            if not (0 <= row < len(self.tracks)):
                continue
            meta = self.tracks[row].target_meta
            for attr, value in fields.items():
                setattr(meta, attr, value)
            self._refresh_table_row(row)
            applied += 1
        self._append_log(f"[Edit] 已批量更新 {applied} 首曲目的字段: {', '.join(sorted(fields))}")

    def _clear_all(self) -> None:
        self.tracks.clear()
        self.table.setRowCount(0)
        self.cover_label.setPixmap(QPixmap())
        self.cover_label.setText("无封面")

    # --- Inspector / Metadata Editor ---
    def _on_row_selected(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self.tracks):
            self._populate_inspector(self.tracks[row])

    def _populate_inspector(self, item: TrackItem) -> None:
        self._updating_editor = True
        m = item.target_meta
        self.ed_title.setText(m.title)
        self.ed_artist.setText(m.artist)
        self.ed_album.setText(m.album)
        self.ed_album_artist.setText(m.album_artist)
        self.ed_year.setText(m.year)
        self.ed_genre.setText(m.genre)
        self.ed_track.setText(str(m.track_number or ""))
        self.ed_disc.setText(str(m.disc_number or ""))
        self.ed_lyrics.setPlainText(m.lyrics)

        self.candidate_combo.blockSignals(True)
        self.candidate_combo.clear()
        if item.candidates:
            for idx, cand in enumerate(item.candidates):
                label = f"[{cand.source} {int(cand.score*100)}%] {cand.artist} - {cand.title} ({cand.album})"
                self.candidate_combo.addItem(label, idx)
            if 0 <= item.selected_candidate_idx < len(item.candidates):
                self.candidate_combo.setCurrentIndex(item.selected_candidate_idx)
        else:
            self.candidate_combo.addItem("（尚未在线匹配或使用本地标签）", -1)
        self.candidate_combo.blockSignals(False)

        self._render_cover(m.cover_data)
        self._updating_editor = False

    def _render_cover(self, cover_bytes: Optional[bytes]) -> None:
        if cover_bytes:
            pix = QPixmap()
            if pix.loadFromData(cover_bytes):
                self.cover_label.setPixmap(
                    pix.scaled(140, 140, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                )
                return
        self.cover_label.setPixmap(QPixmap())
        self.cover_label.setText("无封面")

    def _on_candidate_selected(self, combo_idx: int) -> None:
        row = self.table.currentRow()
        if self._updating_editor or self._is_busy or row < 0 or row >= len(self.tracks):
            return
        item = self.tracks[row]
        cand_idx = self.candidate_combo.itemData(combo_idx)
        if cand_idx is None or cand_idx < 0 or cand_idx >= len(item.candidates):
            return
        cand = item.candidates[cand_idx]
        item.selected_candidate_idx = cand_idx
        item.target_meta = item.original_meta.merge_from(
            cand, overwrite=self.config.overwrite_existing_tags
        )
        item.target_meta.cover_cleared = False
        self._refresh_table_row(row)
        if cand.cover_url and not cand.cover_data:
            cw = CoverFetchWorker(
                item, cand_idx, cand.cover_url, proxies=self.config.requests_proxies()
            )
            self._cover_workers.add(cw)
            cw.cover_ready.connect(self._on_async_cover_ready)
            cw.finished.connect(lambda w=cw: self._cleanup_cover_worker(w))
            cw.start()

    def _cleanup_cover_worker(self, cw: CoverFetchWorker) -> None:
        self._cover_workers.discard(cw)
        cw.deleteLater()

    def _on_async_cover_ready(self, item: TrackItem, cand_idx: int, data: bytes) -> None:
        if item not in self.tracks:
            return
        if 0 <= cand_idx < len(item.candidates):
            item.candidates[cand_idx].cover_data = data
            if item.selected_candidate_idx == cand_idx and not item.target_meta.cover_cleared:
                item.target_meta.cover_data = data
                row = self.tracks.index(item)
                if self.table.currentRow() == row:
                    self._render_cover(data)

    def _on_editor_modified(self) -> None:
        row = self.table.currentRow()
        if self._updating_editor or row < 0 or row >= len(self.tracks):
            return
        item = self.tracks[row]
        m = item.target_meta
        m.title = self.ed_title.text().strip()
        m.artist = self.ed_artist.text().strip()
        m.album = self.ed_album.text().strip()
        m.album_artist = self.ed_album_artist.text().strip()
        m.year = self.ed_year.text().strip()
        m.genre = self.ed_genre.text().strip()
        try:
            m.track_number = int(self.ed_track.text().strip()) if self.ed_track.text().strip() else None
        except ValueError:
            pass
        try:
            m.disc_number = int(self.ed_disc.text().strip()) if self.ed_disc.text().strip() else None
        except ValueError:
            pass
        m.lyrics = self.ed_lyrics.toPlainText()
        self.table.blockSignals(True)
        self.table.item(row, 2).setText(m.title)
        self.table.item(row, 3).setText(m.artist)
        self.table.item(row, 4).setText(m.album)
        self.table.blockSignals(False)

    def _pick_local_cover(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self.tracks):
            return
        img_path, _ = QFileDialog.getOpenFileName(self, "选择封面图片", "", "Images (*.jpg *.jpeg *.png *.webp)")
        if img_path:
            data = Path(img_path).read_bytes()
            self.tracks[row].target_meta.cover_data = data
            self.tracks[row].target_meta.cover_cleared = False
            self._render_cover(data)

    def _clear_selected_cover(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self.tracks):
            return
        meta = self.tracks[row].target_meta
        meta.cover_data = None
        meta.cover_url = ""
        meta.cover_cleared = True
        self._render_cover(None)

    def _search_cover_online(self, item: Optional[TrackItem] = None) -> None:
        if item is None:
            row = self.table.currentRow()
            if row < 0 or row >= len(self.tracks):
                return
            item = self.tracks[row]
        m = item.target_meta
        query = " ".join(part for part in (m.artist, m.album) if part).strip()
        dlg = CoverSearchDialog(
            initial_query=query,
            regions=self.config.scraper_regions,
            proxies=self.config.requests_proxies(),
            parent=self,
        )
        if not dlg.exec():
            return
        cand = dlg.selected_candidate()
        if cand is None:
            return
        cw = CoverFetchWorker(item, -1, cand.url, proxies=self.config.requests_proxies())
        self._cover_workers.add(cw)
        cw.cover_ready.connect(
            lambda it, _idx, data, url=cand.url: self._apply_online_cover(it, url, data)
        )
        cw.finished.connect(lambda w=cw: self._cleanup_cover_worker(w))
        cw.start()
        self._append_log(f"[Cover] 正在下载封面: {cand.label}")

    def _apply_online_cover(self, item: TrackItem, url: str, data: bytes) -> None:
        if item not in self.tracks:
            return
        item.target_meta.cover_data = data
        item.target_meta.cover_url = url
        item.target_meta.cover_cleared = False
        row = self.tracks.index(item)
        if self.table.currentRow() == row:
            self._render_cover(data)
        self._append_log(f"[Cover] 已应用封面: {item.filename}")

    # --- Batch Workers ---
    def _checked_items(self) -> list[tuple[int, TrackItem]]:
        return [(i, t) for i, t in enumerate(self.tracks) if t.checked]

    def _match_single_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self.tracks):
            return
        self._sync_ui_to_config()
        self._launch_worker("match", [(row, self.tracks[row])])

    def _start_batch_match(self) -> None:
        self._sync_ui_to_config()
        targets = self._checked_items()
        if not targets:
            QMessageBox.information(self, "提示", "请先导入并勾选需要处理的音频文件。")
            return
        self._launch_worker("match", targets)

    def _start_album_match(self) -> None:
        self._sync_ui_to_config()
        targets = self._checked_items()
        if not targets:
            QMessageBox.information(self, "提示", "请先导入并勾选需要按专辑统一匹配的音频文件。")
            return
        self._launch_worker("album_match", targets)

    def _start_batch_write_tags(self) -> None:
        self._sync_ui_to_config()
        targets = self._checked_items()
        if not targets:
            QMessageBox.information(self, "提示", "请先导入并勾选需要写入元数据的音频文件。")
            return

        msg = QMessageBox(self)
        msg.setWindowTitle("确认原地写入元数据")
        msg.setIcon(QMessageBox.Question)
        msg.setText(f"即将把元数据/封面直接写入 {len(targets)} 个原音频文件（不转码，且保留 ReplayGain 等未知标签）。")
        msg.setInformativeText("是否先为原文件自动创建 .bak 备份？")
        btn_bak = msg.addButton("备份后写入（推荐）", QMessageBox.AcceptRole)
        btn_direct = msg.addButton("直接写入（不备份）", QMessageBox.DestructiveRole)
        msg.addButton("取消", QMessageBox.RejectRole)
        msg.exec()

        clicked = msg.clickedButton()
        if clicked == btn_bak:
            self._launch_worker("tag", targets, create_backup=True)
        elif clicked == btn_direct:
            self._launch_worker("tag", targets, create_backup=False)

    def _start_batch_process(self) -> None:
        self._sync_ui_to_config()
        targets = self._checked_items()
        if not targets:
            QMessageBox.information(self, "提示", "请先导入并勾选需要转换导出的音频文件。")
            return

        preset = get_preset_by_id(self.config.preset_id, self.config.custom_presets)
        ok, needed, free = check_disk_space(
            [t for _, t in targets], self.config,
            sample_rate=preset.sample_rate, bit_depth=preset.bit_depth,
        )
        if not ok:
            ans = QMessageBox.question(
                self,
                "磁盘空间可能不足",
                f"预计本次导出需要约 {needed / (1024 ** 2):.1f} MB（含 5% 余量），\n"
                f"目标磁盘剩余 {free / (1024 ** 3):.2f} GB。\n\n仍要继续导出吗？",
            )
            if ans != QMessageBox.Yes:
                return
        self._launch_worker("process", targets)

    def _launch_worker(self, mode: str, items: list[tuple[int, TrackItem]], create_backup: bool = True) -> None:
        if self.worker and self.worker.isRunning():
            return
        preset = get_preset_by_id(self.config.preset_id, self.config.custom_presets)
        self.progress_bar.setMaximum(len(items))
        self.progress_bar.setValue(0)
        self._set_busy(True)

        self.worker = BatchWorker(
            mode=mode,
            items=items,
            config=self.config,
            sample_rate=preset.sample_rate,
            bit_depth=preset.bit_depth,
            create_backup=create_backup,
        )
        self.worker.item_updated.connect(self._refresh_table_row)
        self.worker.progress_changed.connect(self._on_progress_changed)
        self.worker.log_message.connect(self._append_log)
        self.worker.finished_all.connect(self._on_worker_finished)
        self.worker.start()

    def _on_progress_changed(self, done: int, total: int) -> None:
        self.progress_bar.setMaximum(max(1, total))
        self.progress_bar.setValue(done)

    def _cancel_worker(self) -> None:
        if self.worker and self.worker.isRunning():
            self.btn_cancel.setEnabled(False)
            self._append_log("[Info] 正在终止任务与子进程（若正在编码 WMA Lossless 将于本曲完成后停止）...")
            self.worker.cancel()

    def _on_worker_finished(self, mode: str, was_cancelled: bool) -> None:
        self._set_busy(False)
        self._refresh_disk_space_label()
        labels = {
            "match": "元数据匹配",
            "album_match": "专辑统一匹配",
            "tag": "元数据写入（原文件）",
            "process": "格式转换与导出",
        }
        name = labels.get(mode, mode)
        if was_cancelled:
            self._append_log(f"[Stopped] {name}已被用户停止。")
        else:
            self._append_log(f"[Done] {name}已完成。")

    def _set_busy(self, busy: bool) -> None:
        self._is_busy = busy
        self.menuBar().setEnabled(not busy)
        for w in (
            self.btn_match_all, self.btn_album_match, self.btn_write_tags,
            self.btn_dry_run, self.btn_process_all,
            self.btn_add_files, self.btn_add_dir, self.btn_remove, self.btn_clear,
            self.btn_retry_err, self.btn_settings, self.btn_detect_dev, self.btn_browse_out,
            self.preset_combo, self.format_combo, self.output_dir_edit,
            self.table, self.right_group,
        ):
            w.setEnabled(not busy)
        self.btn_cancel.setEnabled(busy)

    def _append_log(self, msg: str) -> None:
        self.log_box.appendPlainText(msg)
        try:
            DEFAULT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with DEFAULT_LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(f"[{ts}] {msg}\n")
        except OSError:
            pass
