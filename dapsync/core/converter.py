# -*- coding: utf-8 -*-
"""Multi-format audio converter powered by FFmpeg + Windows Media Foundation.

Features:
  - Preserves source sample rate, bit depth, and channel count for lossless targets
    when not explicitly overridden.
  - Supports cooperative cancellation by terminating active FFmpeg subprocesses.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Optional

from mutagen import File as MutagenFile

from dapsync.core.wma_lossless import encode_wav_to_wma_lossless, is_wma_lossless_available
from dapsync.presets import SUPPORTED_OUTPUT_FORMATS

WMAL_SUPPORTED_SAMPLE_RATES = (44100, 48000, 88200, 96000)


class ConversionCancelledError(RuntimeError):
    """Raised when an audio conversion is cancelled by the user."""


def resolve_ffmpeg_executable(custom_path: str = "") -> str:
    """Locate ffmpeg binary from custom path, system PATH, or imageio-ffmpeg bundle."""
    if custom_path and Path(custom_path).is_file():
        return custom_path

    found = shutil.which("ffmpeg")
    if found:
        return found

    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass

    raise FileNotFoundError(
        "FFmpeg not found. Install FFmpeg to PATH, set its path in Settings, "
        "or install the `imageio-ffmpeg` Python package."
    )


def probe_source_audio_params(source_path: Path) -> tuple[Optional[int], Optional[int], Optional[int]]:
    """Inspect (sample_rate, bits_per_sample, channels) from source audio via mutagen."""
    try:
        audio = MutagenFile(str(source_path))
        if audio is not None and getattr(audio, "info", None) is not None:
            info = audio.info
            sr = getattr(info, "sample_rate", None)
            bps = getattr(info, "bits_per_sample", None)
            ch = getattr(info, "channels", None)
            return (
                int(sr) if sr else None,
                int(bps) if bps else None,
                int(ch) if ch else None,
            )
    except Exception:
        pass
    return None, None, None


def _run_ffmpeg(cmd: list[str], cancel_event: Optional[threading.Event] = None) -> None:
    creationflags = 0
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        creationflags = subprocess.CREATE_NO_WINDOW

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=creationflags,
    )
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise ConversionCancelledError("Conversion cancelled by user")
            try:
                _stdout, stderr = proc.communicate(timeout=0.15)
                break
            except subprocess.TimeoutExpired:
                continue
    except ConversionCancelledError:
        raise
    except Exception:
        proc.kill()
        raise

    if proc.returncode != 0:
        err = (stderr or b"").decode("utf-8", errors="replace")
        raise RuntimeError(f"FFmpeg failed (code {proc.returncode}): {err[-600:]}")


def verify_audio_integrity(audio_path: Path, ffmpeg_path: str = "") -> tuple[bool, str]:
    """Decode exported audio stream to null sink via FFmpeg to verify zero corruption."""
    try:
        ffmpeg = resolve_ffmpeg_executable(ffmpeg_path)
    except Exception as exc:
        return False, str(exc)

    creationflags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(audio_path), "-f", "null", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=creationflags,
    )
    err = proc.stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0 or err:
        return False, err[-400:] or f"FFmpeg exited with code {proc.returncode}"
    return True, "OK"


def convert_audio(
    source_path: Path,
    dest_path: Path,
    target_format: str,
    sample_rate: Optional[int] = None,
    bit_depth: Optional[int] = None,
    ffmpeg_path: str = "",
    cancel_event: Optional[threading.Event] = None,
    start_sec: Optional[float] = None,
    end_sec: Optional[float] = None,
) -> Path:
    """Convert `source_path` (or a CUE slice [start_sec, end_sec]) to `dest_path`.

    Returns the final written Path.
    """
    if target_format not in SUPPORTED_OUTPUT_FORMATS:
        raise ValueError(f"Unsupported target format: {target_format}")

    if cancel_event is not None and cancel_event.is_set():
        raise ConversionCancelledError("Conversion cancelled by user")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    is_sliced = start_sec is not None

    # Copy mode: no re-encoding (not allowed when slicing a CUE album image)
    if target_format == "copy" and not is_sliced:
        if source_path.resolve() != dest_path.resolve():
            shutil.copy2(source_path, dest_path)
        return dest_path

    if target_format == "copy" and is_sliced:
        # Slicing a CUE track in copy mode defaults to FLAC to stay lossless
        target_format = "flac"

    ffmpeg = resolve_ffmpeg_executable(ffmpeg_path)
    src_sr, src_bps, src_ch = probe_source_audio_params(source_path)

    slice_args: list[str] = []
    if start_sec is not None:
        slice_args += ["-ss", f"{start_sec:.6f}"]
    if end_sec is not None and end_sec > (start_sec or 0.0):
        slice_args += ["-to", f"{end_sec:.6f}"]

    # Native Windows Media Foundation path for WMA Lossless
    if target_format == "wmalossless":
        if not is_wma_lossless_available():
            raise RuntimeError(
                "WMA Lossless encoding requires Windows Media Foundation (Windows OS)."
            )
        # Preserve source parameters when not explicitly overridden by preset
        eff_sr = sample_rate or (src_sr if src_sr in WMAL_SUPPORTED_SAMPLE_RATES else 44100)
        eff_bd = bit_depth or (24 if src_bps and src_bps >= 24 else 16)
        eff_bd = 24 if eff_bd >= 24 else 16
        eff_ch = src_ch if src_ch in (1, 2) else 2
        pcm_codec = "pcm_s24le" if eff_bd == 24 else "pcm_s16le"

        with tempfile.TemporaryDirectory(prefix="dapsync_wmal_") as tmpdir:
            tmp_wav = Path(tmpdir) / "temp.wav"
            cmd = [
                ffmpeg, "-y", "-i", str(source_path),
                *slice_args,
                "-vn", "-map_metadata", "-1",
                "-c:a", pcm_codec,
                "-ar", str(eff_sr),
                "-ac", str(eff_ch),
                str(tmp_wav),
            ]
            _run_ffmpeg(cmd, cancel_event=cancel_event)
            if cancel_event is not None and cancel_event.is_set():
                raise ConversionCancelledError("Conversion cancelled by user")
            encode_wav_to_wma_lossless(tmp_wav, dest_path)
        return dest_path

    # Standard FFmpeg conversion paths
    cmd = [ffmpeg, "-y", "-i", str(source_path), *slice_args, "-vn", "-map_metadata", "-1"]

    if sample_rate:
        cmd += ["-ar", str(sample_rate)]

    if target_format == "flac":
        cmd += ["-c:a", "flac", "-compression_level", "5"]
        if bit_depth == 16:
            cmd += ["-sample_fmt", "s16"]
        elif bit_depth == 24:
            cmd += ["-sample_fmt", "s32"]
    elif target_format == "alac":
        cmd += ["-c:a", "alac"]
        if bit_depth == 16:
            cmd += ["-sample_fmt", "s16p"]
    elif target_format == "wav":
        eff_bd = bit_depth or (24 if src_bps and src_bps >= 24 else 16)
        pcm_codec = "pcm_s24le" if eff_bd >= 24 else "pcm_s16le"
        cmd += ["-c:a", pcm_codec]
    elif target_format == "aiff":
        eff_bd = bit_depth or (24 if src_bps and src_bps >= 24 else 16)
        pcm_codec = "pcm_s24be" if eff_bd >= 24 else "pcm_s16be"
        cmd += ["-c:a", pcm_codec]
    elif target_format == "mp3_320":
        cmd += ["-c:a", "libmp3lame", "-b:a", "320k"]
    elif target_format == "mp3_v0":
        cmd += ["-c:a", "libmp3lame", "-q:a", "0"]
    elif target_format == "aac_256":
        cmd += ["-c:a", "aac", "-b:a", "256k"]
    elif target_format == "wma_std":
        cmd += ["-c:a", "wmav2", "-b:a", "192k"]
    elif target_format == "ogg_q8":
        cmd += ["-c:a", "libvorbis", "-q:a", "8"]
    elif target_format == "opus_192":
        cmd += ["-c:a", "libopus", "-b:a", "192k"]
    else:
        raise ValueError(f"Unhandled target format: {target_format}")

    cmd.append(str(dest_path))
    _run_ffmpeg(cmd, cancel_event=cancel_event)
    return dest_path
