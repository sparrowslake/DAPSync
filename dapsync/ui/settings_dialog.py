# -*- coding: utf-8 -*-
"""Advanced settings dialog exposing FFmpeg, proxy, template preview, cover, lyrics & sync options."""

from __future__ import annotations

from pathlib import Path
import subprocess

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from dapsync.config import AppConfig
from dapsync.core.converter import resolve_ffmpeg_executable
from dapsync.core.pipeline import build_output_path
from dapsync.models import TrackMetadata


class SettingsDialog(QDialog):
    def __init__(self, config: AppConfig, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("高级设置 — DAPSync")
        self.resize(620, 480)
        self.config = config
        self._build_ui()
        self._populate()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        tabs = QTabWidget()

        # --- Tab 1: Scraping & Network ---
        tab_net = QWidget()
        form_net = QFormLayout(tab_net)

        self.ed_proxy = QLineEdit()
        self.ed_proxy.setPlaceholderText("例如 http://127.0.0.1:7890 （留空使用系统直连）")
        form_net.addRow("HTTP/HTTPS 代理:", self.ed_proxy)

        self.ed_regions = QLineEdit()
        self.ed_regions.setPlaceholderText("jp,us,cn")
        form_net.addRow("iTunes 抓取区域顺序:", self.ed_regions)

        self.chk_mb = QCheckBox("启用 MusicBrainz 兜底搜索")
        form_net.addRow("", self.chk_mb)

        self.spin_min_score = QDoubleSpinBox()
        self.spin_min_score.setRange(0.0, 1.0)
        self.spin_min_score.setSingleStep(0.05)
        self.spin_min_score.setDecimals(2)
        form_net.addRow("自动匹配最低置信度:", self.spin_min_score)

        self.chk_skip_complete = QCheckBox("本地元数据已完整时跳过在线搜索（未勾选覆盖时）")
        form_net.addRow("", self.chk_skip_complete)

        self.combo_lrc_enc = QComboBox()
        self.combo_lrc_enc.addItem("UTF-8（推荐，通用）", "utf-8")
        self.combo_lrc_enc.addItem("UTF-8 with BOM（部分老 Walkman 兼容）", "utf-8-sig")
        self.combo_lrc_enc.addItem("GB18030（早期国产 MP3）", "gb18030")
        form_net.addRow("导出 .lrc 编码:", self.combo_lrc_enc)

        tabs.addTab(tab_net, "抓取与网络")

        # --- Tab 2: Tags, Cover & Folder Template ---
        tab_tag = QWidget()
        form_tag = QFormLayout(tab_tag)

        self.combo_id3 = QComboBox()
        self.combo_id3.addItem("ID3v2.3（推荐：Zune / Walkman / 老 MP3 最佳兼容）", 3)
        self.combo_id3.addItem("ID3v2.4（现代播放器）", 4)
        form_tag.addRow("MP3/WAV ID3 版本:", self.combo_id3)

        self.spin_cov_size = QSpinBox()
        self.spin_cov_size.setRange(100, 3000)
        self.spin_cov_size.setSuffix(" px")
        form_tag.addRow("封面最大边长:", self.spin_cov_size)

        self.spin_cov_kb = QSpinBox()
        self.spin_cov_kb.setRange(50, 5000)
        self.spin_cov_kb.setSuffix(" KB")
        form_tag.addRow("封面最大体积:", self.spin_cov_kb)

        self.chk_baseline = QCheckBox("强制转换为 Baseline JPEG（防止 Walkman/Zune 不显示封面）")
        form_tag.addRow("", self.chk_baseline)

        self.ed_template = QLineEdit()
        self.ed_template.textChanged.connect(self._update_template_preview)
        form_tag.addRow("目录命名模板:", self.ed_template)

        hint = QLabel("可用变量: {artist} {album_artist} {track_artist} {album} {title} {track:02d} {track_total} {disc} {year}")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #8b949e; font-size: 11px;")
        form_tag.addRow("", hint)

        self.lbl_tpl_preview = QLabel("")
        self.lbl_tpl_preview.setWordWrap(True)
        self.lbl_tpl_preview.setStyleSheet("color: #58a6ff; font-size: 12px;")
        form_tag.addRow("实时路径预览:", self.lbl_tpl_preview)

        tabs.addTab(tab_tag, "标签与目录模板")

        # --- Tab 3: Sync, Engine & Appearance ---
        tab_sys = QWidget()
        form_sys = QFormLayout(tab_sys)

        ff_row = QHBoxLayout()
        self.ed_ffmpeg = QLineEdit()
        self.ed_ffmpeg.setPlaceholderText("留空自动使用内置 imageio-ffmpeg 或系统 PATH")
        btn_ff_browse = QPushButton("浏览...")
        btn_ff_browse.clicked.connect(self._browse_ffmpeg)
        btn_ff_test = QPushButton("检测")
        btn_ff_test.clicked.connect(self._test_ffmpeg)
        ff_row.addWidget(self.ed_ffmpeg, 1)
        ff_row.addWidget(btn_ff_browse)
        ff_row.addWidget(btn_ff_test)
        form_sys.addRow("FFmpeg 路径:", ff_row)

        self.chk_incremental = QCheckBox("启用增量同步清单（源文件与配置未变时自动跳过）")
        form_sys.addRow("", self.chk_incremental)

        self.chk_verify = QCheckBox("无损导出后自动解码校验完整性（稍慢但最安全）")
        form_sys.addRow("", self.chk_verify)

        self.chk_rg = QCheckBox("自动计算并写入 ReplayGain 响度均衡标签 (EBU R128)")
        form_sys.addRow("", self.chk_rg)

        self.chk_bak = QCheckBox("原地写入元数据前默认创建 .bak 备份")
        form_sys.addRow("", self.chk_bak)

        self.chk_trash = QCheckBox("覆盖/重命名导出时把旧文件移入导出目录下的 .dapsync_trash 回收站")
        form_sys.addRow("", self.chk_trash)

        self.spin_trash_days = QSpinBox()
        self.spin_trash_days.setRange(0, 365)
        self.spin_trash_days.setSuffix(" 天")
        self.spin_trash_days.setSpecialValueText("不自动清理")
        form_sys.addRow("回收站保留:", self.spin_trash_days)

        self.combo_theme = QComboBox()
        self.combo_theme.addItem("深色主题 (Dark)", "dark")
        self.combo_theme.addItem("浅色主题 (Light)", "light")
        form_sys.addRow("界面主题:", self.combo_theme)

        tabs.addTab(tab_sys, "同步与引擎")

        layout.addWidget(tabs)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._apply_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _populate(self) -> None:
        c = self.config
        self.ed_proxy.setText(c.http_proxy)
        self.ed_regions.setText(",".join(c.scraper_regions))
        self.chk_mb.setChecked(c.enable_musicbrainz)
        self.spin_min_score.setValue(c.min_match_score)
        self.chk_skip_complete.setChecked(c.skip_complete_metadata)
        self.combo_lrc_enc.setCurrentIndex(max(0, self.combo_lrc_enc.findData(c.lrc_encoding)))

        self.combo_id3.setCurrentIndex(max(0, self.combo_id3.findData(c.id3_version)))
        self.spin_cov_size.setValue(c.cover_max_size)
        self.spin_cov_kb.setValue(c.cover_max_kb)
        self.chk_baseline.setChecked(c.baseline_jpeg)
        self.ed_template.setText(c.folder_template)
        self._update_template_preview()

        self.ed_ffmpeg.setText(c.ffmpeg_path)
        self.chk_incremental.setChecked(c.incremental_sync)
        self.chk_verify.setChecked(c.verify_lossless_output)
        self.chk_rg.setChecked(c.write_replaygain)
        self.chk_bak.setChecked(c.backup_before_inplace_tag)
        self.chk_trash.setChecked(c.export_trash)
        self.spin_trash_days.setValue(c.trash_retention_days)
        self.combo_theme.setCurrentIndex(max(0, self.combo_theme.findData(c.theme)))

    def _update_template_preview(self) -> None:
        sample = TrackMetadata(
            title="One Last Kiss",
            artist="宇多田ヒカル",
            album_artist="宇多田ヒカル",
            album="BADモード",
            year="2022",
            track_number=2,
            track_total=10,
            disc_number=1,
        )
        p = build_output_path(
            Path("E:/MUSIC"),
            sample,
            Path("sample.flac"),
            self.config.target_format,
            self.ed_template.text().strip() or "{artist}/{album}/{track:02d} - {title}",
        )
        self.lbl_tpl_preview.setText(str(p))

    def _browse_ffmpeg(self) -> None:
        fp, _ = QFileDialog.getOpenFileName(self, "选择 ffmpeg 可执行文件", "", "Executable (*.exe);;All Files (*)")
        if fp:
            self.ed_ffmpeg.setText(fp)

    def _test_ffmpeg(self) -> None:
        try:
            exe = resolve_ffmpeg_executable(self.ed_ffmpeg.text().strip())
            flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
            out = subprocess.check_output([exe, "-version"], stderr=subprocess.STDOUT, creationflags=flags)
            first_line = out.decode("utf-8", errors="replace").splitlines()[0]
            QMessageBox.information(self, "FFmpeg 检测成功", f"路径: {exe}\n\n{first_line}")
        except Exception as exc:
            QMessageBox.warning(self, "FFmpeg 检测失败", str(exc))

    def _apply_and_accept(self) -> None:
        c = self.config
        c.http_proxy = self.ed_proxy.text().strip()
        regions = [r.strip().lower() for r in self.ed_regions.text().split(",") if r.strip()]
        c.scraper_regions = regions or ["jp", "us", "cn"]
        c.enable_musicbrainz = self.chk_mb.isChecked()
        c.min_match_score = round(self.spin_min_score.value(), 2)
        c.skip_complete_metadata = self.chk_skip_complete.isChecked()
        c.lrc_encoding = self.combo_lrc_enc.currentData() or "utf-8"

        c.id3_version = int(self.combo_id3.currentData() or 3)
        c.cover_max_size = self.spin_cov_size.value()
        c.cover_max_kb = self.spin_cov_kb.value()
        c.baseline_jpeg = self.chk_baseline.isChecked()
        c.folder_template = self.ed_template.text().strip() or "{artist}/{album}/{track:02d} - {title}"

        c.ffmpeg_path = self.ed_ffmpeg.text().strip()
        c.incremental_sync = self.chk_incremental.isChecked()
        c.verify_lossless_output = self.chk_verify.isChecked()
        c.write_replaygain = self.chk_rg.isChecked()
        c.backup_before_inplace_tag = self.chk_bak.isChecked()
        c.export_trash = self.chk_trash.isChecked()
        c.trash_retention_days = self.spin_trash_days.value()
        c.theme = self.combo_theme.currentData() or "dark"
        c.save()
        self.accept()
