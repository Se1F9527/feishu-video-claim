"""配置与数据目录管理。

真实配置放在用户目录 ``~/.feishu-video-claim/``，不随仓库分发：
一是避免升级覆盖，二是避免表格 ID、姓名、附件信息进入公开仓库。
"""

from __future__ import annotations

import json
import os
import pathlib
import re
from typing import Any

APP_DIR = pathlib.Path(
    os.environ.get("FEISHU_VIDEO_CLAIM_HOME") or (pathlib.Path.home() / ".feishu-video-claim")
)

DEFAULT_CONFIG: dict[str, Any] = {
    "base_token": "",
    "table_id": "",
    "field_video": "视频附件",
    "field_annotator": "标注员",
    "field_time": "标注时间",
    "field_status": "标注状态",
    "field_id": "文本",
    "claim_name": "",
    "mode": "range",
    "min_seconds": 8,
    "max_seconds": 12,
    "top_n": 10,
    "max_claims_per_run": 10,
    "keep_videos": False,
}

REQUIRED_KEYS = ["base_token", "table_id", "field_video", "field_annotator", "claim_name"]


def config_path() -> pathlib.Path:
    return APP_DIR / "config.json"


def ensure_dirs() -> dict[str, pathlib.Path]:
    dirs = {
        "root": APP_DIR,
        "data": APP_DIR / "data",
        "logs": APP_DIR / "data" / "logs",
        "reports": APP_DIR / "data" / "reports",
        "tmp": APP_DIR / "data" / "tmp",
    }
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    return dirs


def load(create_if_missing: bool = True) -> dict[str, Any]:
    """读取配置；缺失时按默认值生成一份空模板。"""
    path = config_path()
    if not path.exists():
        if not create_if_missing:
            raise FileNotFoundError(f"未找到配置文件：{path}")
        ensure_dirs()
        path.write_text(
            json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    raw = json.loads(path.read_text(encoding="utf-8"))
    merged = dict(DEFAULT_CONFIG)
    merged.update({k: v for k, v in raw.items() if v is not None})
    return merged


def save(cfg: dict[str, Any]) -> pathlib.Path:
    ensure_dirs()
    path = config_path()
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def missing_required(cfg: dict[str, Any]) -> list[str]:
    return [key for key in REQUIRED_KEYS if not str(cfg.get(key, "")).strip()]


class UrlError(ValueError):
    """表格地址里取不到 base_token / table_id。"""


def parse_table_url(url: str) -> tuple[str, str]:
    """从多维表格地址里取出 (base_token, table_id)。

    支持 ``https://xxx.feishu.cn/base/bascnXXX?table=tblXXX`` 这类地址；
    知识库链接（/wiki/）里不带 base_token，明确报错而不是猜。
    """
    text = url.strip()
    if "/wiki/" in text:
        raise UrlError(
            "这是知识库链接，地址里没有 base_token。请在表格里点「分享 → 复制链接」拿到 /base/ 开头的地址。"
        )
    base = re.search(r"/base/([A-Za-z0-9]+)", text)
    if not base:
        raise UrlError("地址里找不到 /base/<base_token>，请粘贴完整的多维表格地址。")
    table = re.search(r"[?&]table(?:_?id)?=([A-Za-z0-9]+)", text, flags=re.IGNORECASE)
    if not table:
        raise UrlError("地址里找不到 table=<table_id>，请先在表格里切到目标数据表再复制地址。")
    return base.group(1), table.group(1)


def cache_path() -> pathlib.Path:
    return ensure_dirs()["data"] / "cache.json"


def load_cache() -> dict[str, Any]:
    path = cache_path()
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_cache(cache: dict[str, Any]) -> None:
    cache_path().write_text(
        json.dumps(cache, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
