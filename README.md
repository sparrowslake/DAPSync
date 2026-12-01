# DAPSync

**All-in-one lossless audio converter, CUE splitter, metadata tagger, and incremental sync tool for Microsoft Zune, Sony Walkman, Apple iPod, and classic DAPs.**

**专为 Microsoft Zune、Sony Walkman、Apple iPod 及传统 MP3 播放器打造的一站式音频转码、CUE 整轨分轨、元数据补全与增量同步工具。**

---

## 核心特性 / Features

- **多格式无损 / 有损转换 + CUE 整轨分轨**
  - **输入**：`FLAC`, `WAV`, `AIFF`, `ALAC (M4A)`, `APE`, `WavPack (WV)`, `MP3`, `AAC`, `WMA`, `OGG`, `OPUS`，以及 **`.cue` 整轨分轨**（自动识别 UTF-8 / Shift-JIS / GB18030，日系 CD 镜像零乱码）。
  - **输出**：**WMA Lossless（Windows 原生 Media Foundation 编码）**、**FLAC**、**ALAC (`.m4a`)**、**WAV**、**AIFF**、**MP3 (320k CBR / V0 VBR)**、**AAC 256k**、**WMA Standard**、**OGG**、**OPUS**。
  - **智能防升频与保护兼容格式**：精准识别 `.m4a`（ALAC vs AAC）与 `.wma`（Lossless vs Standard）；兼容有损格式直拷不升频，已有目标格式免重编码，未覆盖采样率/位深时保留源无损参数。

- **解耦的三步流水线 & 多线程并发**
  - **`1. 匹配元数据` / `专辑统一匹配`**：并发检索 iTunes (`JP → US → CN`) + MusicBrainz + LRCLIB（支持时长校验）；**本地元数据已完整时自动跳过联网搜索**；支持 HTTP/HTTPS 代理配置与最低置信度阈值保护。
  - **`2. 写入元数据（原文件）`**：纯粹的 MusicTag 模式，仅更新已知字段，**完整保留 ReplayGain / `TXXX` / `iTunNORM` / gapless 等自定义帧**；写前弹窗确认并可选自动 `.bak` 备份。
  - **`3. 转换格式并导出` + `导出预览 (Dry-run)`**：多线程并发转码；冲突路径自动编号避免静默覆盖；可选导出后无损解码完整性校验与 ReplayGain 2.0 (EBU R128) 响度写入。

- **真正的增量同步与播放器生态**
  - **增量同步清单（`.dapsync_manifest.json`）**：未变动曲目自动跳过；支持一键清理导出目录中已移除的孤立文件（Prune）。
  - **可移动设备检测**：一键识别 Sony Walkman / U 盘盘符与剩余空间。
  - **播放列表导出**：支持导出通用 **`.m3u8`** 与 Microsoft Zune 原生 **`.zpl`** 播放列表；**按专辑自动分目录导出 M3U8**（每张专辑一个 `.m3u8`，按碟号/音轨排序）。
  - **同步报告**：一键导出 **JSON / CSV** 格式的逐曲同步报告（源文件、输出路径、标签、状态与消息，CSV 带 BOM 可直接用 Excel 打开）。
  - **队列项目管理**：支持保存/恢复 `.dapsync.json` 队列项目、仅重试失败项、状态筛选、右键菜单试听、深色/浅色双主题与持久化日志。

- **批量整理、安全保护与自定义**
  - **导出前磁盘空间硬校验**：按转码格式与采样率/位深估算所需空间并预留 5% 余量，空间不足时弹窗确认（CLI 默认拒绝，可加 `--ignore-disk-space` 强制继续）。
  - **导出回收站 `.dapsync_trash`**：覆盖/重命名导出时旧文件不再直接删除，而是按时间戳会话移入输出目录下的回收站，默认保留 7 天（可在设置中关闭或调整保留天数）。
  - **批量字段编辑**：多选曲目右键即可批量设置专辑、专辑艺术家、年份、流派、碟号、注释，仅修改勾选的字段。
  - **封面关键词在线搜索**：右键「在线搜索封面…」可按关键词检索 iTunes 专辑封面（缩略图网格预览，选中即应用）。
  - **自定义设备预设**：「设置 → 管理自定义设备预设…」可视化新增/编辑/删除预设（目标格式、采样率、位深、封面限制、LRC 等），与内置预设一同出现在预设下拉框中，并通过配置持久化与校验。

---

## 快速开始 / Quick Start

### 1. 桌面 GUI 启动

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m dapsync
# 或在 Windows 上直接双击 启动_DAPSync.bat
```

### 2. 命令行 CLI（适合自动化脚本）

```bash
# 列出内置设备预设与已连接的可移动设备
python -m dapsync presets
python -m dapsync devices

# Dry-run 预览导出计划
python -m dapsync sync "D:\Downloads\Album" -o "E:\MUSIC" --preset sony_walkman_flac --match --album-match --dry-run

# 实际增量同步 + 无损校验 + 导出 Zune .zpl 播放列表
# （--prune 默认仅清理本次输入目录内已移除或源文件已不存在的条目，不会误删其他专辑；如需全库镜像请显式加 --mirror）
python -m dapsync sync "D:\Downloads\Album" -o "D:\ZuneLibrary" --preset zune_lossless --match --verify --playlist zpl --prune

# 按专辑导出 M3U8 + 输出 JSON 同步报告（--report 以 .csv 结尾时导出 CSV）
python -m dapsync sync "D:\Downloads\Album" -o "E:\MUSIC" --preset sony_walkman_flac --album-playlists --report "E:\MUSIC\dapsync-report.json"

# 空间不足仍强制导出（默认会拒绝并返回退出码 2）
python -m dapsync sync "D:\Downloads\Album" -o "E:\MUSIC" --preset sony_walkman_flac --ignore-disk-space
```

> 提示：FFmpeg 子进程支持点击「停止任务」立即终止；Windows 原生 Media Foundation 的 WMA Lossless 编码会在当前曲目完成写入后于曲目边界停止。

### 3. 打包为独立 Windows `.exe`

```bash
pip install pyinstaller
python build_exe.py
```

### 4. 运行测试

```bash
pytest -v
```

---

## 合规声明 / Disclaimer

本工具**仅处理用户本地已有的通用音频与 CUE 文件**，不包含任何 DRM 破解、加密音频解密或受版权保护平台的下载功能。

## License

[MIT License](LICENSE)
