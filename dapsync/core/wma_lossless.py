# -*- coding: utf-8 -*-
"""Native Windows Media Foundation encoder for WMA Lossless (.wma).

FFmpeg does not include a native WMA Lossless encoder (decoder only).
On Windows, this module uses built-in Media Foundation APIs (mfplat.dll,
mfreadwrite.dll, and CLSID_CWMAEncMediaObject) via ctypes — requiring
zero external SDKs.
"""

from __future__ import annotations

import ctypes
import sys
import wave
from ctypes import POINTER, Structure, byref, c_int64, c_uint16, c_uint32, c_void_p, c_wchar_p
from pathlib import Path
from typing import Optional


class GUID(Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_string(cls, s: str) -> "GUID":
        import uuid
        u = uuid.UUID(s)
        b = u.bytes_le
        g = cls()
        ctypes.memmove(byref(g), b, 16)
        return g


class PROPERTYKEY(Structure):
    _fields_ = [("fmtid", GUID), ("pid", c_uint32)]


class PROPVARIANT(Structure):
    _fields_ = [
        ("vt", c_uint16),
        ("r1", c_uint16),
        ("r2", c_uint16),
        ("r3", c_uint16),
        ("val", c_int64),
        ("pad", c_int64),
    ]


# Media Foundation constants & GUIDs
MF_VERSION = 0x00020070
MFSTARTUP_NOSOCKET = 0x1
COINIT_MULTITHREADED = 0x0
CLSCTX_INPROC_SERVER = 0x1

CLSID_CWMAEncMediaObject = GUID.from_string("{70F598E9-F4AB-495A-99E2-A7C4D3D89ABF}")
IID_IMFTransform = GUID.from_string("{BF94C121-5B05-4E6F-8000-BA598961414D}")
IID_IPropertyStore = GUID.from_string("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")

MFPKEY_VBRENABLED = PROPERTYKEY(GUID.from_string("{E48D9459-6ABE-4EB5-9211-60080C1AB984}"), 20)
MFPKEY_PASSESUSED = PROPERTYKEY(GUID.from_string("{C0D912D6-14DA-4D31-8D83-D108915E8D77}"), 4)

MF_MT_MAJOR_TYPE = GUID.from_string("{48EBA18E-F8C9-4687-BF11-0A74C9F96A8F}")
MF_MT_SUBTYPE = GUID.from_string("{F7E34C9A-42E8-4714-B74B-CB29D72C35E5}")
MF_MT_AUDIO_NUM_CHANNELS = GUID.from_string("{37E48BF5-645E-4C5B-89DE-ADA9E29B696A}")
MF_MT_AUDIO_SAMPLES_PER_SECOND = GUID.from_string("{5FAEEAE7-0290-4C31-9E8A-C534F68D9DBA}")
MF_MT_AUDIO_AVG_BYTES_PER_SECOND = GUID.from_string("{1AAB75C8-CFEF-451C-AB95-AC034B8E1731}")
MF_MT_AUDIO_BLOCK_ALIGNMENT = GUID.from_string("{322DE230-9EEB-43BD-AB7A-FF412251541D}")
MF_MT_AUDIO_BITS_PER_SAMPLE = GUID.from_string("{F2DEB57F-40FA-4764-AA33-ED4F2D1FF669}")

MFMediaType_Audio = GUID.from_string("{73647561-0000-0010-8000-00AA00389B71}")
MFAudioFormat_PCM = GUID.from_string("{00000001-0000-0010-8000-00AA00389B71}")
MFAudioFormat_WMAudio_Lossless = GUID.from_string("{00000163-0000-0010-8000-00AA00389B71}")


def _check_hr(hr: int, context: str) -> None:
    if hr < 0:
        raise RuntimeError(f"Media Foundation error in {context}: HRESULT=0x{hr & 0xFFFFFFFF:08X}")


def _vtable_call(com_ptr: c_void_p, index: int, restype, argtypes, *args):
    """Invoke a COM method by vtable index."""
    vtable = ctypes.cast(com_ptr, POINTER(POINTER(c_void_p)))[0]
    func_type = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
    func = func_type(vtable[index])
    return func(com_ptr, *args)


def _release(com_ptr: Optional[c_void_p]) -> None:
    if com_ptr and com_ptr.value:
        _vtable_call(com_ptr, 2, c_uint32, [])


def is_wma_lossless_available() -> bool:
    """Return True if native Windows Media Foundation WMA Lossless encoding is available."""
    if sys.platform != "win32":
        return False
    try:
        ctypes.windll.mfplat
        ctypes.windll.mfreadwrite
        return True
    except OSError:
        return False


def encode_wav_to_wma_lossless(wav_path: Path, wma_path: Path) -> None:
    """Encode an uncompressed PCM WAV file to WMA Lossless (.wma) using Windows Media Foundation."""
    if sys.platform != "win32":
        raise RuntimeError("WMA Lossless encoding is only supported on Windows.")

    ole32 = ctypes.windll.ole32
    mfplat = ctypes.windll.mfplat
    mfreadwrite = ctypes.windll.mfreadwrite

    ole32.CoCreateInstance.argtypes = [
        POINTER(GUID), c_void_p, c_uint32, POINTER(GUID), POINTER(c_void_p)
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long

    mfplat.MFStartup.argtypes = [c_uint32, c_uint32]
    mfplat.MFStartup.restype = ctypes.c_long
    mfplat.MFShutdown.argtypes = []
    mfplat.MFShutdown.restype = ctypes.c_long
    mfplat.MFCreateMediaType.argtypes = [POINTER(c_void_p)]
    mfplat.MFCreateMediaType.restype = ctypes.c_long
    mfplat.MFCreateSample.argtypes = [POINTER(c_void_p)]
    mfplat.MFCreateSample.restype = ctypes.c_long
    mfplat.MFCreateMemoryBuffer.argtypes = [c_uint32, POINTER(c_void_p)]
    mfplat.MFCreateMemoryBuffer.restype = ctypes.c_long

    mfreadwrite.MFCreateSinkWriterFromURL.argtypes = [
        c_wchar_p, c_void_p, c_void_p, POINTER(c_void_p)
    ]
    mfreadwrite.MFCreateSinkWriterFromURL.restype = ctypes.c_long

    # Read WAV parameters
    with wave.open(str(wav_path), "rb") as wf:
        channels = wf.getnchannels()
        sample_rate = wf.getframerate()
        sampwidth = wf.getsampwidth()
        bits_per_sample = sampwidth * 8
        block_align = channels * sampwidth
        avg_bytes_per_sec = sample_rate * block_align

    if bits_per_sample not in (16, 24):
        raise ValueError(f"Unsupported PCM bit depth for WMA Lossless: {bits_per_sample}-bit")

    co_hr = ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
    co_inited = co_hr >= 0

    mf_started = False
    mft = c_void_p()
    prop_store = c_void_p()
    in_media_type = c_void_p()
    out_media_type = c_void_p()
    sink_writer = c_void_p()

    try:
        _check_hr(mfplat.MFStartup(MF_VERSION, MFSTARTUP_NOSOCKET), "MFStartup")
        mf_started = True

        # 1. Build PCM input media type
        # IMFAttributes: SetUINT32 = vtable[21], SetGUID = vtable[24]
        _check_hr(mfplat.MFCreateMediaType(byref(in_media_type)), "MFCreateMediaType(in)")
        _check_hr(
            _vtable_call(in_media_type, 24, ctypes.c_long, [POINTER(GUID), POINTER(GUID)], byref(MF_MT_MAJOR_TYPE), byref(MFMediaType_Audio)),
            "SetGUID(MAJOR_TYPE)",
        )
        _check_hr(
            _vtable_call(in_media_type, 24, ctypes.c_long, [POINTER(GUID), POINTER(GUID)], byref(MF_MT_SUBTYPE), byref(MFAudioFormat_PCM)),
            "SetGUID(SUBTYPE)",
        )
        _check_hr(
            _vtable_call(in_media_type, 21, ctypes.c_long, [POINTER(GUID), c_uint32], byref(MF_MT_AUDIO_NUM_CHANNELS), channels),
            "SetUINT32(NUM_CHANNELS)",
        )
        _check_hr(
            _vtable_call(in_media_type, 21, ctypes.c_long, [POINTER(GUID), c_uint32], byref(MF_MT_AUDIO_SAMPLES_PER_SECOND), sample_rate),
            "SetUINT32(SAMPLES_PER_SECOND)",
        )
        _check_hr(
            _vtable_call(in_media_type, 21, ctypes.c_long, [POINTER(GUID), c_uint32], byref(MF_MT_AUDIO_BITS_PER_SAMPLE), bits_per_sample),
            "SetUINT32(BITS_PER_SAMPLE)",
        )
        _check_hr(
            _vtable_call(in_media_type, 21, ctypes.c_long, [POINTER(GUID), c_uint32], byref(MF_MT_AUDIO_BLOCK_ALIGNMENT), block_align),
            "SetUINT32(BLOCK_ALIGNMENT)",
        )
        _check_hr(
            _vtable_call(in_media_type, 21, ctypes.c_long, [POINTER(GUID), c_uint32], byref(MF_MT_AUDIO_AVG_BYTES_PER_SECOND), avg_bytes_per_sec),
            "SetUINT32(AVG_BYTES_PER_SECOND)",
        )

        # 2. Query exact WMA Lossless IMFMediaType (with codec private data) from system WMA Encoder MFT
        #    WMA Lossless requires VBR mode enabled before enumerating output media types.
        _check_hr(
            ole32.CoCreateInstance(
                byref(CLSID_CWMAEncMediaObject), None, CLSCTX_INPROC_SERVER, byref(IID_IMFTransform), byref(mft)
            ),
            "CoCreateInstance(CWMAEncMediaObject)",
        )
        _check_hr(
            _vtable_call(mft, 0, ctypes.c_long, [POINTER(GUID), POINTER(c_void_p)], byref(IID_IPropertyStore), byref(prop_store)),
            "QueryInterface(IPropertyStore)",
        )
        pv_true = PROPVARIANT(vt=11, val=-1)  # VT_BOOL = 11, VARIANT_TRUE = -1
        # IPropertyStore::SetValue = vtable[6]
        _check_hr(
            _vtable_call(prop_store, 6, ctypes.c_long, [POINTER(PROPERTYKEY), POINTER(PROPVARIANT)], byref(MFPKEY_VBRENABLED), byref(pv_true)),
            "SetValue(MFPKEY_VBRENABLED)",
        )
        # IMFTransform::SetInputType = vtable[15]
        _check_hr(
            _vtable_call(mft, 15, ctypes.c_long, [c_uint32, c_void_p, c_uint32], 0, in_media_type, 0),
            "IMFTransform::SetInputType",
        )

        # IMFTransform::GetOutputAvailableType = vtable[14]
        fallback_type = c_void_p()
        for i in range(500):
            mt = c_void_p()
            hr = _vtable_call(mft, 14, ctypes.c_long, [c_uint32, c_uint32, POINTER(c_void_p)], 0, i, byref(mt))
            if hr < 0 or not mt.value:
                break
            sub = GUID()
            # IMFAttributes: GetUINT32 = vtable[7], GetGUID = vtable[10]
            _vtable_call(mt, 10, ctypes.c_long, [POINTER(GUID), POINTER(GUID)], byref(MF_MT_SUBTYPE), byref(sub))
            if bytes(sub) == bytes(MFAudioFormat_WMAudio_Lossless):
                t_ch, t_sr, t_bps = c_uint32(0), c_uint32(0), c_uint32(0)
                _vtable_call(mt, 7, ctypes.c_long, [POINTER(GUID), POINTER(c_uint32)], byref(MF_MT_AUDIO_NUM_CHANNELS), byref(t_ch))
                _vtable_call(mt, 7, ctypes.c_long, [POINTER(GUID), POINTER(c_uint32)], byref(MF_MT_AUDIO_SAMPLES_PER_SECOND), byref(t_sr))
                _vtable_call(mt, 7, ctypes.c_long, [POINTER(GUID), POINTER(c_uint32)], byref(MF_MT_AUDIO_BITS_PER_SAMPLE), byref(t_bps))
                if t_ch.value == channels and t_sr.value == sample_rate and t_bps.value == bits_per_sample:
                    out_media_type = mt
                    break
                if not fallback_type.value and t_ch.value == channels and t_sr.value == sample_rate:
                    fallback_type = mt
                    continue
            _release(mt)

        if not out_media_type.value:
            if fallback_type.value:
                out_media_type = fallback_type
            else:
                raise RuntimeError(
                    f"No matching WMA Lossless profile found for {channels}ch {sample_rate}Hz {bits_per_sample}bit"
                )
        else:
            _release(fallback_type)

        # 3. Create ASF SinkWriter and stream PCM audio
        wma_path.parent.mkdir(parents=True, exist_ok=True)
        if wma_path.exists():
            wma_path.unlink()

        _check_hr(
            mfreadwrite.MFCreateSinkWriterFromURL(str(wma_path), None, None, byref(sink_writer)),
            "MFCreateSinkWriterFromURL",
        )

        # IMFSinkWriter::AddStream = vtable[3]
        stream_index = c_uint32(0)
        _check_hr(
            _vtable_call(sink_writer, 3, ctypes.c_long, [c_void_p, POINTER(c_uint32)], out_media_type, byref(stream_index)),
            "IMFSinkWriter::AddStream",
        )

        # IMFSinkWriter::SetInputMediaType = vtable[4]
        _check_hr(
            _vtable_call(sink_writer, 4, ctypes.c_long, [c_uint32, c_void_p, c_void_p], stream_index, in_media_type, None),
            "IMFSinkWriter::SetInputMediaType",
        )

        # IMFSinkWriter::BeginWriting = vtable[5]
        _check_hr(_vtable_call(sink_writer, 5, ctypes.c_long, []), "IMFSinkWriter::BeginWriting")

        # Stream PCM frames in ~0.5s chunks
        chunk_frames = sample_rate // 2
        timestamp_100ns = 0

        with wave.open(str(wav_path), "rb") as wf:
            while True:
                pcm_data = wf.readframes(chunk_frames)
                if not pcm_data:
                    break

                n_bytes = len(pcm_data)
                n_frames = n_bytes // block_align
                duration_100ns = int(n_frames * 10_000_000 // sample_rate)

                mf_buffer = c_void_p()
                mf_sample = c_void_p()
                try:
                    _check_hr(mfplat.MFCreateMemoryBuffer(n_bytes, byref(mf_buffer)), "MFCreateMemoryBuffer")
                    # IMFMediaBuffer: Lock = vtable[3], Unlock = vtable[4], SetCurrentLength = vtable[6]
                    buf_ptr = c_void_p()
                    _check_hr(
                        _vtable_call(mf_buffer, 3, ctypes.c_long, [POINTER(c_void_p), c_void_p, c_void_p], byref(buf_ptr), None, None),
                        "IMFMediaBuffer::Lock",
                    )
                    ctypes.memmove(buf_ptr, pcm_data, n_bytes)
                    _check_hr(_vtable_call(mf_buffer, 4, ctypes.c_long, []), "IMFMediaBuffer::Unlock")
                    _check_hr(_vtable_call(mf_buffer, 6, ctypes.c_long, [c_uint32], n_bytes), "IMFMediaBuffer::SetCurrentLength")

                    _check_hr(mfplat.MFCreateSample(byref(mf_sample)), "MFCreateSample")
                    # IMFSample: SetSampleTime = vtable[36], SetSampleDuration = vtable[38], AddBuffer = vtable[42]
                    _check_hr(_vtable_call(mf_sample, 42, ctypes.c_long, [c_void_p], mf_buffer), "IMFSample::AddBuffer")
                    _check_hr(_vtable_call(mf_sample, 36, ctypes.c_long, [c_int64], timestamp_100ns), "IMFSample::SetSampleTime")
                    _check_hr(_vtable_call(mf_sample, 38, ctypes.c_long, [c_int64], duration_100ns), "IMFSample::SetSampleDuration")

                    # IMFSinkWriter::WriteSample = vtable[6]
                    _check_hr(
                        _vtable_call(sink_writer, 6, ctypes.c_long, [c_uint32, c_void_p], stream_index, mf_sample),
                        "IMFSinkWriter::WriteSample",
                    )
                finally:
                    _release(mf_sample)
                    _release(mf_buffer)

                timestamp_100ns += duration_100ns

        # IMFSinkWriter::Finalize = vtable[11]
        _check_hr(_vtable_call(sink_writer, 11, ctypes.c_long, []), "IMFSinkWriter::Finalize")

    finally:
        _release(sink_writer)
        _release(out_media_type)
        _release(in_media_type)
        _release(prop_store)
        _release(mft)
        if mf_started:
            mfplat.MFShutdown()
        if co_inited:
            ole32.CoUninitialize()
