"""只读视频元数据测量时长（HTTP Range，不下载整片）。

原理
----
mp4 的时长写在 ``moov.mvhd`` 里，一共只有两个整数：``timescale`` 和 ``duration``，
时长 = duration / timescale。这段元数据要么在文件头（faststart），要么在文件尾，
所以只需要取头/尾几十 KB。

飞书媒体下载接口支持 HTTP Range（返回 206 与 Content-Range），因此可以只取那一段。
多维表格附件必须带 ``extra={"bitablePerm":{"tableId":...}}``，否则返回 400。

前提
----
需要环境变量 ``LARKSUITE_CLI_USER_ACCESS_TOKEN``（由飞书插件注入）。
脱离该环境时抛 ``TokenMissing``，没有退回到整包下载的路径。
"""

from __future__ import annotations

import http.client
import json
import os
import struct
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_HOST = "https://open.feishu.cn"
HEAD_BYTES = 128 * 1024
TAIL_SPANS = (512 * 1024, 2 * 1024 * 1024)
TIMEOUT = 120
# 合理的视频时长区间（秒）：用来排除 mdat 里偶然出现的 "mvhd" 字样
MIN_PLAUSIBLE = 0.1
MAX_PLAUSIBLE = 24 * 3600


class TokenMissing(RuntimeError):
    """缺少用户访问令牌，无法直接请求媒体地址。"""


class MediaError(RuntimeError):
    """媒体请求失败。"""


def access_token() -> str:
    token = (os.environ.get("LARKSUITE_CLI_USER_ACCESS_TOKEN") or "").strip()
    if not token:
        raise TokenMissing(
            "缺少环境变量 LARKSUITE_CLI_USER_ACCESS_TOKEN。\n"
            "它由飞书插件在宿主环境里注入；纯命令行下请先完成 lark-cli 授权，"
            "该令牌不支持手工拼接，也没有退回到整包下载的路径。"
        )
    return token


def _extra(table_id: str) -> str:
    payload = json.dumps({"bitablePerm": {"tableId": table_id}}, separators=(",", ":"))
    return urllib.parse.quote(payload)


def partial_read(
    file_token: str,
    table_id: str,
    start: int,
    end: int,
    timeout: int = TIMEOUT,
    host: str = DEFAULT_HOST,
) -> bytes:
    """读取 [start, end] 闭区间的字节。

    只接受 206（分段响应）。若服务端/代理忽略 Range 返回 200，立刻报错而不是把整片读进内存。
    """
    base = (host or DEFAULT_HOST).rstrip("/")
    url = f"{base}/open-apis/drive/v1/medias/{file_token}/download?extra={_extra(table_id)}"
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {access_token()}",
            "Range": f"bytes={start}-{end}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.getcode()
            if status != 206:
                raise MediaError(
                    f"服务端忽略了 Range（HTTP {status}），已中止以免整包下载（{file_token}）"
                )
            return response.read()
    except urllib.error.HTTPError as exc:
        raise MediaError(f"HTTP {exc.code}（{file_token}）") from exc
    except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
        # 连接被重置、读到一半断开等都可能发生，统一转成 MediaError 便于单条失败不影响整批
        raise MediaError(f"请求失败：{exc}") from exc


def parse_mvhd(buffer: bytes) -> tuple[int, int] | None:
    """在字节流里找 mvhd，返回 (timescale, duration)；找不到返回 None。"""
    position = 0
    while True:
        index = buffer.find(b"mvhd", position)
        if index < 0:
            return None
        body = index + 4
        if body + 1 > len(buffer):
            return None
        version = buffer[body]
        need = 32 if version == 1 else 20
        if body + need > len(buffer):
            return None
        try:
            if version == 1:
                timescale = struct.unpack(">I", buffer[body + 20 : body + 24])[0]
                duration = struct.unpack(">Q", buffer[body + 24 : body + 32])[0]
            else:
                timescale = struct.unpack(">I", buffer[body + 12 : body + 16])[0]
                duration = struct.unpack(">I", buffer[body + 16 : body + 20])[0]
        except struct.error:
            return None
        if timescale > 0 and duration not in (0, 0xFFFFFFFF):
            seconds = duration / timescale
            # 只在合理区间内采信，避免把 mdat 里的随机字节当成 mvhd
            if MIN_PLAUSIBLE <= seconds <= MAX_PLAUSIBLE:
                return timescale, duration
        position = index + 4


def duration_seconds(
    file_token: str, table_id: str, size: int, host: str = DEFAULT_HOST
) -> tuple[float | None, str]:
    """返回 (时长秒, 命中位置说明)。失败时时长为 None。

    host 用于国际版 Lark（open.larksuite.com），由配置或环境变量传入。
    """
    if size <= 0:
        return None, "缺少体积"

    try:
        head = partial_read(file_token, table_id, 0, HEAD_BYTES - 1, host=host)
    except MediaError as exc:
        return None, str(exc)
    hit = parse_mvhd(head)
    if hit:
        return round(hit[1] / hit[0], 2), "头部"

    for span in TAIL_SPANS:
        start = max(0, size - span)
        try:
            tail = partial_read(file_token, table_id, start, size - 1, host=host)
        except MediaError:
            continue
        hit = parse_mvhd(tail)
        if hit:
            return round(hit[1] / hit[0], 2), f"尾部{span // 1024}KB"
    return None, "未找到 mvhd"
