"""lark-cli 调用封装。

只负责「安全地调命令 + 把返回规范化成 Python 结构」，业务判断放在 main.py。

约定：
- 一律以用户身份调用（``--as user``），权限等于当前登录人，不需要企业管理员审批；
- 任何失败抛 ``LarkError``，并把 stderr 原文带出来，便于直接判断是授权问题还是字段问题。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Iterable


class LarkError(RuntimeError):
    """lark-cli 调用失败。"""


def _binary() -> str:
    exe = shutil.which("lark-cli")
    if not exe:
        raise LarkError(
            "未找到 lark-cli。请先安装并启用飞书/Lark 插件，或把 lark-cli 加入 PATH。"
        )
    return exe


def run(args: list[str], timeout: int = 300, cwd: str | None = None) -> str:
    env = os.environ.copy()
    env["TERM"] = "dumb"
    env["PAGER"] = ""
    try:
        proc = subprocess.run(
            [_binary(), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=cwd,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise LarkError(f"lark-cli 超时（>{timeout}s）：{' '.join(args[:4])}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise LarkError(f"lark-cli 失败：{' '.join(args[:4])}\n{detail}")
    return proc.stdout


def run_json(args: list[str], timeout: int = 300, cwd: str | None = None) -> Any:
    out = run(args, timeout=timeout, cwd=cwd).strip()
    if not out:
        return None
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"raw": out}


def auth_status() -> Any:
    """读取 lark-cli 授权状态；未配置时也会返回结构化结果而不是抛错。"""
    try:
        return run_json(["auth", "status"])
    except LarkError as exc:
        return {"ok": False, "error": {"message": str(exc)}}


def _pick_list(node: Any, keys: Iterable[str]) -> list[Any] | None:
    """在返回结构里找到目标列表，兼容 ``data.items`` / 直接数组等多种形状。"""
    if isinstance(node, dict):
        for key in keys:
            value = node.get(key)
            if isinstance(value, list):
                return value
        for value in node.values():
            found = _pick_list(value, keys)
            if found is not None:
                return found
    elif isinstance(node, list):
        return node
    return None


def list_fields(base_token: str, table_id: str) -> list[dict[str, Any]]:
    data = run_json(
        [
            "base",
            "+field-list",
            "--base-token",
            base_token,
            "--table-id",
            table_id,
            "--format",
            "json",
            "--as",
            "user",
        ]
    )
    items = _pick_list(data, ("items",)) or []
    return [item for item in items if isinstance(item, dict)]


def _normalize_record(obj: Any) -> dict[str, Any] | None:
    if not isinstance(obj, dict):
        return None
    record_id = obj.get("record_id") or obj.get("recordId") or obj.get("id")
    if not isinstance(record_id, str) or not record_id:
        return None
    fields = obj.get("fields")
    if not isinstance(fields, dict):
        fields = {
            key: value
            for key, value in obj.items()
            if key not in ("record_id", "recordId", "id", "fields")
        }
    return {"record_id": record_id, "fields": fields}


def list_records(
    base_token: str,
    table_id: str,
    field_names: list[str],
    limit: int = 2000,
) -> list[dict[str, Any]]:
    """拉取记录。ndjson 输出到临时文件，避免长文本占满对话上下文。"""
    work_dir = Path(tempfile.mkdtemp(prefix="lvc_"))
    records: list[dict[str, Any]] = []
    offset = 0
    for _ in range(50):  # 极端情况下防止死循环
        out_name = f"records_{offset}.ndjson"
        args = [
            "base",
            "+record-list",
            "--base-token",
            base_token,
            "--table-id",
            table_id,
            "--format",
            "ndjson",
            "--limit",
            str(limit),
            "--offset",
            str(offset),
            "--output",
            out_name,
            "--overwrite",
            "--as",
            "user",
        ]
        for name in field_names:
            args.extend(["--field-id", name])
        stdout = run(args, cwd=str(work_dir))

        target = work_dir / out_name
        if not target.exists():
            candidates = sorted(work_dir.glob("*.ndjson"))
            if not candidates:
                raise LarkError(f"未生成记录文件，lark-cli 输出：{stdout[:400]}")
            target = candidates[-1]

        page: list[dict[str, Any]] = []
        for line in target.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            normalized = _normalize_record(parsed)
            if normalized:
                page.append(normalized)
        records.extend(page)

        more = '"has_more":true' in stdout.replace(" ", "") or '"has_more": true' in stdout
        if not more or not page:
            break
        offset += len(page)

    return records


def get_records(
    base_token: str, table_id: str, record_ids: list[str], field_names: list[str]
) -> dict[str, dict[str, Any]]:
    """按记录 ID 回读指定字段。"""
    if not record_ids:
        return {}
    work_dir = Path(tempfile.mkdtemp(prefix="lvc_get_"))
    args = [
        "base",
        "+record-get",
        "--base-token",
        base_token,
        "--table-id",
        table_id,
        "--format",
        "ndjson",
        "--output",
        "get.ndjson",
        "--overwrite",
        "--as",
        "user",
    ]
    for record_id in record_ids:
        args.extend(["--record-id", record_id])
    for name in field_names:
        args.extend(["--field-id", name])
    run(args, cwd=str(work_dir))

    result: dict[str, dict[str, Any]] = {}
    target = work_dir / "get.ndjson"
    if not target.exists():
        candidates = sorted(work_dir.glob("*.ndjson"))
        if not candidates:
            return result
        target = candidates[-1]
    for line in target.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        normalized = _normalize_record(parsed)
        if normalized:
            result[normalized["record_id"]] = normalized["fields"]
    return result


def update_records(
    base_token: str, table_id: str, updates: dict[str, dict[str, Any]]
) -> None:
    """批量更新；单次上限 200 条，这里自动分批。"""
    items = list(updates.items())
    for start in range(0, len(items), 200):
        chunk = dict(items[start : start + 200])
        payload = json.dumps({"update_records": chunk}, ensure_ascii=False)
        run(
            [
                "base",
                "+record-batch-update",
                "--base-token",
                base_token,
                "--table-id",
                table_id,
                "--json",
                payload,
                "--as",
                "user",
            ]
        )


def download_attachment(
    base_token: str, table_id: str, record_id: str, file_token: str, out_dir: Path
) -> Path | None:
    """下载单条记录的附件，返回本地文件路径；拿不到就返回 None。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    before = {p.name for p in out_dir.iterdir() if p.is_file()}
    data = run_json(
        [
            "base",
            "+record-download-attachment",
            "--base-token",
            base_token,
            "--table-id",
            table_id,
            "--record-id",
            record_id,
            "--file-token",
            file_token,
            "--output",
            str(out_dir),
            "--overwrite",
            "--as",
            "user",
        ],
        timeout=600,
    )

    for key in ("path", "file_path", "saved_to", "local_path", "output"):
        value = _deep_find(data, key)
        if isinstance(value, str) and Path(value).is_file():
            return Path(value)

    new_files = [p for p in out_dir.iterdir() if p.is_file() and p.name not in before]
    if new_files:
        return max(new_files, key=lambda p: p.stat().st_mtime)
    return None


def _deep_find(node: Any, key: str) -> Any:
    if isinstance(node, dict):
        if key in node:
            return node[key]
        for value in node.values():
            found = _deep_find(value, key)
            if found is not None:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _deep_find(value, key)
            if found is not None:
                return found
    return None


def cell_text(value: Any) -> str:
    """把各种单元格取值统一成纯文本。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "true" if value else ""
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        parts = [cell_text(item) for item in value]
        return " ".join(part for part in parts if part).strip()
    if isinstance(value, dict):
        for key in ("text", "name", "value", "link", "en_name"):
            if value.get(key) not in (None, "", []):
                return cell_text(value[key])
        return ""
    return str(value).strip()


def attachments(value: Any) -> list[dict[str, str]]:
    """从附件字段取值里提取 (file_token, name)。"""
    result: list[dict[str, str]] = []
    items = value if isinstance(value, list) else [value]
    for item in items:
        if not isinstance(item, dict):
            continue
        token = item.get("file_token") or item.get("fileToken") or item.get("token")
        if not isinstance(token, str) or not token:
            continue
        name = item.get("name") or item.get("file_name") or token
        result.append({"file_token": token, "name": str(name)})
    return result
