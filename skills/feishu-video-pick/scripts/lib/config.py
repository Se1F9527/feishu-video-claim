"""配置与数据目录管理。

真实配置放在用户目录 ``~/.feishu-video-claim/``，不随仓库分发：
一是避免升级覆盖，二是避免表格 ID、姓名、附件信息进入公开仓库。
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import sys
import tempfile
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
    "open_id": "",
    "media_host": "",
    "max_seconds": 60,
    "max_claims_per_run": 10,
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


class ConfigError(ValueError):
    """配置文件读不出来（不是合法 JSON 等），消息本身可直接给用户看。"""


def _text_value(key: str, value: Any, notes: list[str]) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    notes.append(f"{key} 应为字符串，已按默认值 {DEFAULT_CONFIG[key]!r} 处理（原值 {value!r}）")
    return str(DEFAULT_CONFIG[key])


def _int_value(key: str, value: Any, default: int, notes: list[str]) -> int:
    """把 "10" / 10.0 这类值转成正整数；转不了或 <=0 就退回默认值。"""
    number: int | None = None
    if isinstance(value, bool):
        number = None
    elif isinstance(value, int):
        number = value
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    elif isinstance(value, str):
        text = value.strip()
        try:
            number = int(text)
        except ValueError:
            try:
                number = int(float(text))
            except ValueError:
                number = None
    if number is None or number <= 0:
        notes.append(f"{key} 应为正整数，已按默认值 {default} 处理（原值 {value!r}）")
        return default
    return number


def _seconds_value(key: str, value: Any, default: float, notes: list[str]) -> float:
    """时长上限：接受 "10" / 10.0；负数按 0（不限）处理并提醒。"""
    if isinstance(value, bool):
        notes.append(f"{key} 应为数字，已按默认值 {default:g} 处理（原值 {value!r}）")
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        notes.append(f"{key} 应为数字，已按默认值 {default:g} 处理（原值 {value!r}）")
        return default
    if number != number or number in (float("inf"), float("-inf")):
        notes.append(f"{key} 不是有效数字，已按默认值 {default:g} 处理（原值 {value!r}）")
        return default
    if number < 0:
        notes.append(f"{key} 不能为负，已按 0（不限）处理（原值 {value!r}）")
        return 0.0
    return number


def normalize(raw: Any, notes: list[str] | None = None) -> dict[str, Any]:
    """把配置值强制转成预期类型，坏值退回默认值并记一条提醒。

    手改 config.json 很容易写成 ``"max_claims_per_run": "10"`` 或漏字段，
    这里统一转换，避免下游 ``min()`` / ``float()`` 直接抛 TypeError。
    未知键原样保留，方便用户自己加备注性字段。
    """
    warnings = notes if notes is not None else []
    cfg: dict[str, Any] = dict(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        warnings.append("配置内容不是 JSON 对象，已全部按默认值处理")
        return cfg
    for key, value in raw.items():
        if key not in DEFAULT_CONFIG:
            cfg[key] = value
            continue
        if value is None:
            continue
        if key == "max_claims_per_run":
            cfg[key] = _int_value(key, value, int(DEFAULT_CONFIG[key]), warnings)
        elif key == "max_seconds":
            cfg[key] = _seconds_value(key, value, float(DEFAULT_CONFIG[key]), warnings)
        else:
            cfg[key] = _text_value(key, value, warnings)
    return cfg


def _write_json(path: pathlib.Path, data: dict[str, Any]) -> pathlib.Path:
    """原子写：先写同目录临时文件再 rename，避免写一半留下坏 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle_fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


def load(create_if_missing: bool = True) -> dict[str, Any]:
    """读取并规范化配置；缺失时按默认值生成一份空模板。

    配置损坏（不是合法 JSON）时抛 ``ConfigError``，消息可直接展示给用户，
    不会让 json 的原始 traceback 冒到终端。
    """
    path = config_path()
    if not path.exists():
        if not create_if_missing:
            raise FileNotFoundError(f"未找到配置文件：{path}")
        ensure_dirs()
        _write_json(path, DEFAULT_CONFIG)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(
            f"配置文件读不出来：{path}（{exc}）。"
            "请修正 JSON 语法，或删掉该文件后重跑 init 生成新配置。"
        ) from exc
    notes: list[str] = []
    cfg = normalize(raw, notes)
    for note in notes:
        print(f"提醒：{note}", file=sys.stderr, flush=True)
    return cfg


def save(cfg: dict[str, Any]) -> pathlib.Path:
    ensure_dirs()
    return _write_json(config_path(), cfg)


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
    _write_json(cache_path(), cache)
