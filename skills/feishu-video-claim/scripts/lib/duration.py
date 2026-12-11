"""视频时长解析。

优先用纯 Python 解析 mp4/mov 的 ``moov.mvhd``（零依赖、不发网络请求），
解析不出来再回落 ffprobe；两者都失败返回 None，由调用方记为「时长未知」。
"""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
from pathlib import Path

MP4_SUFFIXES = {".mp4", ".mov", ".m4v", ".f4v"}


def probe_duration(path: str | Path) -> float | None:
    file_path = Path(path)
    if not file_path.is_file():
        return None
    if file_path.suffix.lower() in MP4_SUFFIXES:
        seconds = _mp4_duration(file_path)
        if seconds:
            return seconds
    return _ffprobe_duration(file_path)


def _iter_boxes(handle, end: int):
    """遍历 [当前位置, end) 内的 box，产出 (类型, 负载起点, box 结束位置)。"""
    while handle.tell() + 8 <= end:
        start = handle.tell()
        header = handle.read(8)
        if len(header) < 8:
            return
        size, box_type = struct.unpack(">I4s", header)
        label = box_type.decode("latin-1")
        if size == 1:
            large = handle.read(8)
            if len(large) < 8:
                return
            size = struct.unpack(">Q", large)[0]
            payload = start + 16
        elif size == 0:
            size = end - start
            payload = start + 8
        else:
            payload = start + 8
        if size < 8:
            return
        yield label, payload, start + size
        handle.seek(start + size)


def _mp4_duration(path: Path) -> float | None:
    try:
        file_size = path.stat().st_size
        with path.open("rb") as handle:
            for box_type, payload, box_end in _iter_boxes(handle, file_size):
                if box_type != "moov":
                    continue
                handle.seek(payload)
                for inner_type, inner_payload, _ in _iter_boxes(handle, box_end):
                    if inner_type != "mvhd":
                        continue
                    handle.seek(inner_payload)
                    head = handle.read(32)
                    if len(head) < 20:
                        return None
                    version = head[0]
                    if version == 1:
                        timescale = struct.unpack(">I", head[20:24])[0]
                        duration = struct.unpack(">Q", head[24:32])[0]
                    else:
                        timescale = struct.unpack(">I", head[12:16])[0]
                        duration = struct.unpack(">I", head[16:20])[0]
                    if timescale <= 0 or duration in (0, 0xFFFFFFFF):
                        return None
                    return duration / timescale
    except OSError:
        return None
    return None


def _ffprobe_duration(path: Path) -> float | None:
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [
                exe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout or "{}")
        value = (data.get("format") or {}).get("duration")
        return float(value) if value else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
