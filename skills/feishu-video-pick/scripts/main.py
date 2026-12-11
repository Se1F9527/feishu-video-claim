#!/usr/bin/env python3
"""飞书多维表格视频任务认领工具。

四个动作：
    probe     字段与授权体检（只读）
    stats     只读统计：所有未标注行的视频时长分布
    claim     按配置筛选并回写姓名（默认只预演，加 --yes 才真正写入）
    rollback  按日志撤回自己写过的内容

安全约束：
    - 只处理「标注者为空」的行；
    - 写入前复核、写入后回读，任一不通过就跳过；
    - 时长未知的记录不参与筛选，只进日志。
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import config, duration, lark, media  # noqa: E402

FIELD_TYPES = {
    1: "多行文本",
    2: "数字",
    3: "单选",
    4: "多选",
    5: "日期",
    7: "复选框",
    11: "人员",
    13: "电话",
    15: "超链接",
    17: "附件",
    18: "单向关联",
    19: "查找引用",
    20: "公式",
    21: "双向关联",
    22: "地理位置",
    23: "群组",
    1001: "创建时间",
    1002: "最后更新时间",
    1003: "创建人",
    1004: "修改人",
    1005: "自动编号",
}


def say(message: str = "") -> None:
    print(message, flush=True)


def today() -> str:
    return datetime.now().strftime("%Y%m%d")


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


def field_type_name(field: dict) -> str:
    raw = field.get("type")
    if isinstance(raw, str) and not raw.isdigit():
        return raw
    try:
        return FIELD_TYPES.get(int(raw), f"类型{raw}")
    except (TypeError, ValueError):
        return str(raw)


def log_event(entry: dict) -> Path:
    path = config.ensure_dirs()["logs"] / f"claim_{today()}.log"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return path


# --------------------------------------------------------------------------- init


INIT_EXAMPLE = (
    'init --url "https://xxx.feishu.cn/base/bascnxxxx?table=tblxxxx" --name "你的名字"'
)


def cmd_init(args: argparse.Namespace) -> int:
    """用一条表格地址生成配置，少一步手改 JSON。

    不做交互式提问：这个动作通常由 AI 代跑，没有可输入的终端，缺参数时直接给出可复制的命令。
    """
    cfg = config.load()
    if args.url or not (cfg.get("base_token") and cfg.get("table_id")):
        if not args.url:
            say("还没有配置表格。首次配置需要提供表格地址，例如：")
            say(f"  python main.py {INIT_EXAMPLE}")
            return 1
        try:
            base_token, table_id = config.parse_table_url(args.url)
        except config.UrlError as exc:
            # 知识库链接（/wiki/）里没有 base_token，交给服务端解析
            resolved = lark.resolve_url(args.url)
            if not resolved:
                say(str(exc))
                say("另外尝试服务端解析也没有成功，请确认链接可访问、且已授权。")
                return 1
            base_token, table_id = resolved
    else:
        # 已配置过表格，这次只是来改阈值/姓名，沿用原表格
        base_token, table_id = cfg["base_token"], cfg["table_id"]

    cfg["base_token"] = base_token
    cfg["table_id"] = table_id
    cfg["claim_name"] = (args.name or cfg["claim_name"]).strip()
    if args.video:
        cfg["field_video"] = args.video
    if args.annotator:
        cfg["field_annotator"] = args.annotator
    if args.id_field:
        cfg["field_id"] = args.id_field
    if args.max_seconds is not None:
        cfg["max_seconds"] = args.max_seconds
    if args.limit is not None:
        cfg["max_claims_per_run"] = args.limit

    say("")
    say(f"base_token：{base_token}")
    say(f"table_id：{table_id}")

    # 授权可用时顺手校验字段名，写错的当场发现；授权没做就只落配置
    fields: list[dict] = []
    try:
        fields = lark.list_fields(base_token, table_id)
    except lark.LarkError as exc:
        say(f"暂时读不到字段清单（{lark.brief_error(exc)}），跳过列名校验，授权后请跑 probe 复核。")

    problems = []
    if fields:
        names = {item.get("field_name") or item.get("name") for item in fields}
        say("")
        say(f"字段清单（共 {len(fields)} 个）：")
        for item in fields:
            name = item.get("field_name") or item.get("name") or ""
            say(f"  - {name}｜{field_type_name(item)}")
        for key, label in (
            ("field_video", "视频列"),
            ("field_annotator", "标注者列"),
            ("field_id", "任务标识列"),
        ):
            if cfg.get(key) and cfg[key] not in names:
                problems.append(f"{label}「{cfg[key]}」不在字段清单里")

    if problems:
        say("")
        say("配置未保存，请用下面的参数改正后重试：")
        for problem in problems:
            say(f"  - {problem}")
        say("  参数：--video <视频列名> --annotator <标注者列名> --id <任务标识列名>")
        return 1

    if not cfg["claim_name"]:
        say("未提供姓名。首次配置需要姓名，例如：")
        say(f"  python main.py {INIT_EXAMPLE}")
        say("已配置过表格时只需：  python main.py init --name \"你的名字\"")
        return 1

    path = config.save(cfg)
    say("")
    say(f"配置已保存：{path}")
    say("下一步：python main.py probe 做一次体检。")
    return 0


# --------------------------------------------------------------------------- probe


def cmd_probe(args: argparse.Namespace) -> int:
    cfg = config.load()
    config.ensure_dirs()

    say("== 体检 ==")
    say(f"配置文件：{config.config_path()}")
    say(f"数据目录：{config.APP_DIR / 'data'}")

    exe = shutil.which("lark-cli")
    if not exe:
        say("lark-cli：未找到。请先安装并启用飞书/Lark 插件。")
        return 2
    say(f"lark-cli：{exe}")

    status = lark.auth_status()
    ok = isinstance(status, dict) and status.get("ok") is not False
    say(f"授权状态：{'正常' if ok else '未完成或异常'}")
    if not ok:
        error = (status or {}).get("error") or {}
        message = error.get("message") or json.dumps(status, ensure_ascii=False)[:300]
        say(f"  原因：{message}")
        say("  处理：运行 lark-cli config init，按提示扫码授权后重试。")

    missing = config.missing_required(cfg)
    if missing:
        say(f"配置缺失：{', '.join(missing)}")
        return 1
    say(f"目标表格：base_token={cfg['base_token']} table_id={cfg['table_id']}")

    try:
        fields = lark.list_fields(cfg["base_token"], cfg["table_id"])
    except lark.LarkError as exc:
        say(f"读取字段失败：{exc}")
        return 1

    say("")
    say(f"字段清单（共 {len(fields)} 个）：")
    for item in fields:
        name = item.get("field_name") or item.get("name") or ""
        field_id = item.get("field_id") or item.get("id") or ""
        marker = ""
        if name == cfg["field_video"]:
            marker = "  <- 视频列"
        elif name == cfg["field_annotator"]:
            marker = "  <- 标注者列"
        elif cfg.get("field_id") and name == cfg["field_id"]:
            marker = "  <- 任务标识列"
        say(f"  - {name}｜{field_type_name(item)}｜{field_id}{marker}")

    names = {item.get("field_name") or item.get("name") for item in fields}
    problems = []
    if cfg["field_video"] not in names:
        problems.append(f"没有找到视频字段「{cfg['field_video']}」")
    if cfg["field_annotator"] not in names:
        problems.append(f"没有找到标注者字段「{cfg['field_annotator']}」")
    if cfg.get("field_id") and cfg["field_id"] not in names:
        problems.append(f"没有找到任务标识字段「{cfg['field_id']}」（可留空）")

    say("")
    try:
        sample = lark.list_records(
            cfg["base_token"],
            cfg["table_id"],
            [cfg["field_video"], cfg["field_annotator"]],
            limit=3,
            max_pages=1,
        )
    except lark.LarkError as exc:
        say(f"读取样本记录失败：{exc}")
        return 1

    if sample:
        first = sample[0]
        files = lark.attachments(first["fields"].get(cfg["field_video"]))
        annotator = lark.cell_text(first["fields"].get(cfg["field_annotator"]))
        say(f"样本记录：{first['record_id']}")
        say(f"  附件数：{len(files)}　标注者：{annotator or '（空）'}")
        if files:
            say(f"  首个附件：{files[0]['name']}｜{files[0]['file_token']}")
    else:
        say("样本记录：读取到 0 条，请确认表格是否有数据。")

    if problems:
        say("")
        say("结论：配置需要修正")
        for problem in problems:
            say(f"  - {problem}")
        return 1

    say("")
    say("结论：体检通过，可以继续跑 stats。")
    return 0


# --------------------------------------------------------------------------- collect


def collect_targets(cfg: dict, refresh: bool = False, limit: int | None = None) -> list[dict]:
    """拉取所有标注者为空的记录，并测量附件时长。"""
    base_token, table_id = cfg["base_token"], cfg["table_id"]
    wanted = [cfg["field_video"], cfg["field_annotator"]]
    if cfg.get("field_id"):
        wanted.append(cfg["field_id"])

    # 服务端先筛掉已认领的，避免把整张表拉到本地
    records = lark.list_records(
        base_token,
        table_id,
        wanted,
        filter_json={"logic": "and", "conditions": [[cfg["field_annotator"], "empty"]]},
    )
    cache = config.load_cache()
    # lark-cli 的 --output 只允许落在工作目录 / 系统临时目录 / ~/files，这里用系统临时目录
    download_dir = Path(tempfile.mkdtemp(prefix="lvc_vid_"))
    targets: list[dict] = []

    # 限流：按附件体积从小到大，只测前 N 条（体积与时长弱相关，但小体积里短片的概率更高）
    allowed: set[str] | None = None
    if limit:
        sized = []
        for record in records:
            files = lark.attachments(record["fields"].get(cfg["field_video"]))
            if files:
                sized.append((files[0].get("size", 0), record["record_id"]))
        sized.sort()
        allowed = {record_id for _, record_id in sized[:limit]}
        say(f"按体积升序只测前 {len(allowed)} 条（共 {len(sized)} 条有附件）")

    for record in records:
        fields = record["fields"]
        annotator = lark.cell_text(fields.get(cfg["field_annotator"]))
        if annotator:
            continue  # 已被认领，直接不碰

        label = lark.cell_text(fields.get(cfg["field_id"])) if cfg.get("field_id") else ""
        item = {
            "record_id": record["record_id"],
            "label": label or record["record_id"],
            "annotator": annotator,
            "attachment": "",
            "file_token": "",
            "duration": None,
            "error": "",
            "extra_files": 0,
            "size_mb": 0,
        }

        files = lark.attachments(fields.get(cfg["field_video"]))
        if not files:
            item["error"] = "无附件"
            targets.append(item)
            continue

        item["attachment"] = files[0]["name"]
        item["file_token"] = files[0]["file_token"]
        item["extra_files"] = max(0, len(files) - 1)
        item["size_mb"] = round(files[0].get("size", 0) / 1024 / 1024, 1)

        key = f"{record['record_id']}:{item['file_token']}"
        cached = cache.get(key)
        if cached and not refresh:
            item["duration"] = cached.get("duration")
            item["error"] = cached.get("error", "")
            targets.append(item)
            continue

        if allowed is not None and record["record_id"] not in allowed:
            item["error"] = "本轮未测（超出条数上限）"
            targets.append(item)
            continue

        path = lark.download_attachment(
            base_token, table_id, record["record_id"], item["file_token"], download_dir
        )
        if not path:
            item["error"] = "下载失败"
        else:
            seconds = duration.probe_duration(path)
            item["duration"] = round(seconds, 2) if seconds else None
            if item["duration"] is None:
                item["error"] = "时长未知"
            if not cfg.get("keep_videos"):
                path.unlink(missing_ok=True)

        cache[key] = {
            "duration": item["duration"],
            "error": item["error"],
            "name": item["attachment"],
        }
        targets.append(item)

    config.save_cache(cache)
    if not cfg.get("keep_videos"):
        shutil.rmtree(download_dir, ignore_errors=True)
    return targets


def write_report(targets: list[dict], filename: str) -> Path:
    path = config.ensure_dirs()["reports"] / filename
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["记录ID", "任务标识", "时长(秒)", "体积(MB)", "附件", "附件数", "读取结果"])
        for item in targets:
            writer.writerow(
                [
                    item["record_id"],
                    item["label"],
                    "" if item["duration"] is None else item["duration"],
                    item.get("size_mb", ""),
                    item["attachment"],
                    item["extra_files"] + 1 if item["attachment"] else 0,
                    item["error"] or "已读取",
                ]
            )
    return path


# --------------------------------------------------------------------------- stats


def percentile(values: list[float], ratio: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * ratio / 100
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def print_histogram(values: list[float], max_bars: int = 24) -> None:
    if not values:
        say("（没有可用样本）")
        return
    low, high = int(min(values)), int(max(values))
    width = 1
    while (high - low) // width + 1 > max_bars:
        width += 1

    buckets: dict[int, int] = {}
    for value in values:
        index = int((value - low) // width)
        buckets[index] = buckets.get(index, 0) + 1
    peak = max(buckets.values())

    for index in sorted(buckets):
        start = low + index * width
        end = start + width
        count = buckets[index]
        bar = "█" * max(1, round(count / peak * 28))
        say(f"  {start:>3}–{end:>3}s  {bar} {count}")


def cmd_stats(args: argparse.Namespace) -> int:
    cfg = config.load()
    if config.missing_required(cfg):
        say(f"配置不完整，缺少：{', '.join(config.missing_required(cfg))}")
        return 1

    say("正在读取未标注记录并测量时长（只读，不写表）…")
    targets = collect_targets(cfg, refresh=args.refresh, limit=args.limit)
    report = write_report(targets, "duration_stats.csv")

    measured = [item for item in targets if item["duration"] is not None]
    values = [item["duration"] for item in measured]
    failed = [item for item in targets if item["duration"] is None]

    say("")
    say("== 概览 ==")
    say(f"未标注记录：{len(targets)} 条")
    say(f"测出时长：{len(measured)} 条　未测出：{len(failed)} 条")
    say(f"明细已写入：{report}")

    if not values:
        say("没有可用时长，先检查附件是否可下载。")
        return 0

    say("")
    say("== 时长分布（秒）==")
    print_histogram(values)

    say("")
    say("== 统计 ==")
    say(f"最短：{min(values)}s　最长：{max(values)}s　中位数：{round(statistics.median(values), 2)}s")
    for ratio in (10, 25, 50, 75, 90):
        value = percentile(values, ratio)
        if value is not None:
            say(f"  p{ratio}：{round(value, 2)}s")

    say("")
    say("== 最短 10 条 ==")
    for item in sorted(measured, key=lambda row: row["duration"])[:10]:
        say(f"  {item['label']}｜{item['duration']}s｜{item['attachment']}")

    low = args.min_seconds if args.min_seconds is not None else cfg["min_seconds"]
    high = args.max_seconds if args.max_seconds is not None else cfg["max_seconds"]
    hits = [item for item in measured if low <= item["duration"] <= high]
    say("")
    say("== 阈值试算 ==")
    say(f"区间 {low}–{high}s：命中 {len(hits)} 条（共 {len(measured)} 条可测）")
    shortlist = select_targets(
        targets,
        "shortest",
        args.min_seconds if args.min_seconds is not None else 0,
        high,
        cfg.get("top_n", 10),
        cfg.get("max_claims_per_run", 10),
    )
    if shortlist:
        span = f"{shortlist[0]['duration']}–{shortlist[-1]['duration']}s"
        say(f"最短优先：取最短 {len(shortlist)} 条，时长 {span}")
    say("（以上均为只读结果，未写入任何单元格）")
    return 0


# --------------------------------------------------------------------------- claim


def select_targets(
    targets: list[dict], mode: str, low: float, high: float, top_n: int, cap: int
) -> list[dict]:
    measured = [item for item in targets if item["duration"] is not None]
    if mode == "shortest":
        ordered = sorted(
            [item for item in measured if item["duration"] >= low],
            key=lambda row: row["duration"],
        )
        chosen = ordered[:top_n]
    else:
        chosen = sorted(
            [item for item in measured if low <= item["duration"] <= high],
            key=lambda row: row["duration"],
        )
    return chosen[:cap]


def print_plan(chosen: list[dict], cfg: dict, open_id: str) -> None:
    say("")
    say("== 待写入清单 ==")
    for index, item in enumerate(chosen, start=1):
        say(f"  {index}. {item['duration']}s｜{item['size_mb']}MB｜{item['label']}")
    say(f"共 {len(chosen)} 条")
    say(f"姓名「{cfg['claim_name']}」　open_id {open_id or '（未取到）'}")


def cmd_claim(args: argparse.Namespace) -> int:
    """按时长取前 N 条，复核三字段仍为空后写入人员字段。默认只预演。"""
    cfg = config.load()
    if config.missing_required(cfg):
        say(f"配置不完整，缺少：{', '.join(config.missing_required(cfg))}")
        return 1

    count = args.count if args.count is not None else cfg["max_claims_per_run"]
    condition_text = "标注员为空" if args.any_state else "标注员/标注时间/标注状态都为空"

    while True:
        say(f"正在读取记录并测时长（只读，不下载视频）…")
        candidates, empty_rows = load_candidates(cfg, any_state=args.any_state, refresh=args.refresh)
        ok = sorted([c for c in candidates if c["duration"] is not None], key=lambda c: c["duration"])
        if args.max_seconds is not None:
            ok = [c for c in ok if c["duration"] <= args.max_seconds]
        say(f"{condition_text}：有视频 {len(candidates)} 条（无附件 {len(empty_rows)} 条），可排序 {len(ok)} 条")

        if not ok:
            say("没有可写入的记录。先跑 durations 看看分布。")
            return 0

        chosen = ok[:count]
        open_id = cfg.get("open_id") or lark.current_user().get("open_id", "")
        print_plan(chosen, cfg, open_id)

        if not args.yes:
            say("")
            say(f"预演结束：没有写入任何单元格。用 --count N 指定条数，确认后加 --yes 执行。")
            return 0

        if not open_id:
            say("取不到你的 open_id，无法写入人员字段。请先跑一次 probe 或检查授权。")
            return 1

        result = apply_claims(cfg, chosen, open_id)
        say("")
        say(f"成功 {result['ok']} 条，跳过 {len(result['skipped'])} 条，失败 {len(result['failed'])} 条")
        for row in result["skipped"]:
            say(f"  跳过 {row['label']}：{row['reason']}")
        for row in result["failed"]:
            say(f"  失败 {row['label']}：{row['reason']}")
        say(f"日志：{result['log']}")

        if not args.watch:
            return 0
        say("")
        say(f"{args.watch} 秒后继续下一轮（Ctrl+C 停止）…")
        time.sleep(args.watch)


def apply_claims(cfg: dict, chosen: list[dict], open_id: str) -> dict:
    base_token, table_id = cfg["base_token"], cfg["table_id"]
    field = cfg["field_annotator"]
    name = cfg["claim_name"]
    guard_fields = [f for f in (field, cfg.get("field_time"), cfg.get("field_status")) if f]

    current = lark.get_records(base_token, table_id, [row["record_id"] for row in chosen], guard_fields)

    updates: dict[str, dict] = {}
    skipped: list[dict] = []
    for row in chosen:
        cells = current.get(row["record_id"])
        if cells is None:
            skipped.append({**row, "reason": "回读不到该记录"})
            log_event(
                {
                    "ts": now_iso(),
                    "action": "skip",
                    "record_id": row["record_id"],
                    "label": row["label"],
                    "duration": row["duration"],
                    "reason": "回读不到该记录",
                }
            )
            continue

        # 三个字段任一非空都视为已被处理，绝不覆盖
        occupied = [
            f"{key}={lark.cell_text(cells.get(key))}" for key in guard_fields if lark.cell_text(cells.get(key))
        ]
        if occupied:
            reason = "已被占用：" + "／".join(occupied)
            skipped.append({**row, "reason": reason})
            log_event(
                {
                    "ts": now_iso(),
                    "action": "skip",
                    "record_id": row["record_id"],
                    "label": row["label"],
                    "duration": row["duration"],
                    "reason": reason,
                }
            )
            continue
        updates[row["record_id"]] = {field: [{"id": open_id}]}

    failed: list[dict] = []
    if updates:
        try:
            lark.update_records(base_token, table_id, updates)
        except lark.LarkError as exc:
            say(f"批量写入失败：{lark.brief_error(exc)}")
            failed = [{**row, "reason": "批量写入失败"} for row in chosen if row["record_id"] in updates]
            for row in failed:
                # 批量接口整体失败时无法确定哪些已落库，记下来供事后核对
                log_event(
                    {
                        "ts": now_iso(),
                        "action": "fail",
                        "record_id": row["record_id"],
                        "label": row["label"],
                        "duration": row["duration"],
                        "name": name,
                        "reason": "批量写入失败，是否落库未确认",
                    }
                )
            return {
                "ok": 0,
                "skipped": skipped,
                "failed": failed,
                "log": config.ensure_dirs()["logs"] / f"claim_{today()}.log",
            }

    # 多维表格的更新是异步生效的，立即回读会拿到旧值，这里轮询确认
    verified: dict[str, dict] = {}
    pending = list(updates)
    for attempt in range(6):
        if not pending:
            break
        if attempt:
            time.sleep(2.5)
        page = lark.get_records(base_token, table_id, pending, [field])
        for record_id in list(pending):
            raw = (page.get(record_id) or {}).get(field)
            ids = {
                str(item.get("id"))
                for item in (raw if isinstance(raw, list) else [])
                if isinstance(item, dict) and item.get("id")
            }
            if open_id in ids or (ids and open_id not in ids):
                verified[record_id] = page[record_id]
                pending.remove(record_id)

    ok_count = 0
    by_id = {row["record_id"]: row for row in chosen}
    for record_id in updates:
        row = by_id[record_id]
        raw = (verified.get(record_id) or {}).get(field)
        actual_ids = {
            str(item.get("id"))
            for item in (raw if isinstance(raw, list) else [])
            if isinstance(item, dict) and item.get("id")
        }
        if open_id in actual_ids:
            ok_count += 1
            log_event(
                {
                    "ts": now_iso(),
                    "action": "claim",
                    "record_id": record_id,
                    "label": row["label"],
                    "duration": row["duration"],
                    "name": name,
                    "open_id": open_id,
                    "verified": True,
                }
            )
        else:
            actual = lark.cell_text(raw) or "（空）"
            reason = f"回读不一致：{actual}" if actual != "（空）" else "写入后仍未生效（回读为空）"
            failed.append({**row, "reason": reason})
            log_event(
                {
                    "ts": now_iso(),
                    "action": "fail",
                    "record_id": record_id,
                    "label": row["label"],
                    "duration": row["duration"],
                    "name": name,
                    "reason": reason,
                }
            )

    return {
        "ok": ok_count,
        "skipped": skipped,
        "failed": failed,
        "log": config.ensure_dirs()["logs"] / f"claim_{today()}.log",
    }


# --------------------------------------------------------------------------- rollback


def latest_log() -> Path | None:
    logs = sorted(config.ensure_dirs()["logs"].glob("claim_*.log"))
    return logs[-1] if logs else None


def cmd_rollback(args: argparse.Namespace) -> int:
    cfg = config.load()
    if config.missing_required(cfg):
        say(f"配置不完整，缺少：{', '.join(config.missing_required(cfg))}")
        return 1

    path = Path(args.log) if args.log else latest_log()
    if not path or not path.exists():
        say("找不到日志文件，可用 --log 指定。")
        return 1

    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if entry.get("action") == "claim":
            entries.append(entry)

    if not entries:
        say(f"{path} 里没有认领记录，无需撤回。")
        return 0

    field = cfg["field_annotator"]
    name = cfg["claim_name"]
    open_id = cfg.get("open_id") or lark.current_user().get("open_id", "")
    say(f"日志：{path}")
    say(f"认领记录：{len(entries)} 条，姓名「{name}」　open_id {open_id or '（未取到）'}")

    current = lark.get_records(
        cfg["base_token"], cfg["table_id"], [e["record_id"] for e in entries], [field]
    )

    updates: dict[str, dict] = {}
    keep: list[dict] = []
    for entry in entries:
        raw = (current.get(entry["record_id"]) or {}).get(field)
        ids = {
            str(item.get("id"))
            for item in (raw if isinstance(raw, list) else [])
            if isinstance(item, dict) and item.get("id")
        }
        mine = bool(open_id) and open_id in ids
        if mine:
            updates[entry["record_id"]] = {field: None}
        else:
            actual = lark.cell_text(raw) or "（空）"
            keep.append({**entry, "actual": actual})

    for row in keep:
        actual = row.get("actual") or "（空）"
        if actual == "（空）":
            say(f"  跳过 {row.get('label') or row['record_id']}：当前为空，无需撤回")
        else:
            say(f"  保留 {row.get('label') or row['record_id']}：当前值「{actual}」不是你的账号")

    if not updates:
        say("没有可撤回的记录。")
        return 0

    say(f"可撤回：{len(updates)} 条")
    if not args.yes:
        say("预演结束：加 --yes 执行撤回。")
        return 0

    lark.update_records(cfg["base_token"], cfg["table_id"], updates)
    for record_id in updates:
        log_event(
            {
                "ts": now_iso(),
                "action": "rollback",
                "record_id": record_id,
                "name": name,
            }
        )
    say(f"已撤回 {len(updates)} 条。")
    return 0


def load_candidates(cfg: dict, any_state: bool = False, refresh: bool = False) -> tuple[list[dict], list[str]]:
    """筛出目标记录并测时长（Range 只读，不下载视频）。返回 (候选列表, 无附件标识列表)。"""
    base_token, table_id = cfg["base_token"], cfg["table_id"]
    annotator = cfg["field_annotator"]
    time_field = cfg.get("field_time")
    status_field = cfg.get("field_status")

    conditions = [[annotator, "empty"]]
    if not any_state:
        if time_field:
            conditions.append([time_field, "empty"])
        if status_field:
            conditions.append([status_field, "empty"])

    wanted = [cfg["field_video"], annotator, cfg["field_id"]]
    for extra in (time_field, status_field):
        if extra and extra not in wanted:
            wanted.append(extra)

    rows = lark.list_records(
        base_token, table_id, wanted, filter_json={"logic": "and", "conditions": conditions}
    )

    cache = config.load_cache()
    candidates: list[dict] = []
    empty_rows: list[str] = []
    for row in rows:
        fields = row["fields"]
        files = lark.attachments(fields.get(cfg["field_video"]))
        label = lark.cell_text(fields.get(cfg["field_id"])) or row["record_id"]
        if not files:
            empty_rows.append(label)
            continue

        item = {
            "record_id": row["record_id"],
            "label": label,
            "file_token": files[0]["file_token"],
            "size": files[0].get("size", 0),
            "size_mb": round(files[0].get("size", 0) / 1024 / 1024, 1),
            "duration": None,
            "how": "",
        }

        key = f"{item['record_id']}:{item['file_token']}"
        cached = cache.get(key)
        if cached and not refresh:
            item["duration"] = cached.get("duration")
            item["how"] = cached.get("how", "缓存")
        else:
            seconds, how = media.duration_seconds(item["file_token"], table_id, item["size"])
            item["duration"] = seconds
            item["how"] = how
            cache[key] = {"duration": seconds, "how": how, "name": item["label"]}
        candidates.append(item)

    config.save_cache(cache)
    return candidates, empty_rows


# --------------------------------------------------------------------------- durations


def cmd_durations(args: argparse.Namespace) -> int:
    """列出「标注员 / 标注时间 / 标注状态」全为空的记录，并测出视频时长。

    只读：用 HTTP Range 取文件头尾几十 KB 解析 mvhd，不下载完整视频。
    """
    cfg = config.load()
    if config.missing_required(cfg):
        say(f"配置不完整，缺少：{', '.join(config.missing_required(cfg))}")
        return 1

    condition_text = "标注员为空" if args.any_state else "标注员/标注时间/标注状态都为空"
    say("正在读取记录并测时长（只读，不下载视频）…")
    candidates, empty_rows = load_candidates(cfg, any_state=args.any_state, refresh=args.refresh)
    say(f"{condition_text}：有视频附件 {len(candidates)} 条｜无附件 {len(empty_rows)} 条")

    measured = candidates
    if args.limit:
        measured = sorted(candidates, key=lambda item: item["size"])[: args.limit]
        say(f"按体积升序只测前 {len(measured)} 条")

    for index, item in enumerate(measured, start=1):
        say(
            f"  {index:>2}/{len(measured)}  {item['size_mb']:>6}MB  "
            f"{('%.2fs' % item['duration']) if item['duration'] else '—':>8}  {item['label']}"
        )

    ok = sorted([i for i in measured if i["duration"] is not None], key=lambda i: i["duration"])
    report = config.ensure_dirs()["reports"] / "durations.csv"
    with report.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["序号", "时长(秒)", "体积(MB)", "任务标识", "记录ID", "读取方式"])
        for index, item in enumerate(ok, start=1):
            writer.writerow(
                [index, item["duration"], item["size_mb"], item["label"], item["record_id"], item["how"]]
            )

    say("")
    say(f"== 按时长升序（{len(ok)}/{len(measured)} 条测出）==")
    for index, item in enumerate(ok, start=1):
        say(f"  {index:>2}. {item['duration']:>6}s  {item['size_mb']:>7}MB  {item['label']}")
    say("")
    say(f"明细：{report}")
    if empty_rows:
        say(f"另有 {len(empty_rows)} 条没有附件，未计入")

    if args.max_seconds is not None:
        chosen = [i for i in ok if i["duration"] <= args.max_seconds]
        say(f"时长 ≤ {args.max_seconds}s：{len(chosen)} 条")
        for item in chosen:
            say(f"  {item['duration']}s  {item['label']}")
    return 0


# --------------------------------------------------------------------------- cli


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="feishu-video-pick",
        description="飞书视频附件挑选：量时长、挑短视频、写入标注员。",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="用表格地址生成配置（不写表）")
    init.add_argument("--url", help="多维表格地址，含 /base/<token>?table=<tbl>")
    init.add_argument("--name", help="写入标注者列的姓名")
    init.add_argument("--video", help="视频附件列名")
    init.add_argument("--annotator", help="标注者列名")
    init.add_argument("--id", dest="id_field", help="任务标识列名")
    init.add_argument("--max", dest="max_seconds", type=float, help="只考虑 N 秒以内的")
    init.add_argument("--limit", type=int, help="单轮最多写几条")
    init.set_defaults(func=cmd_init)

    durations = sub.add_parser("durations", help="列出三字段全空的记录并测时长（只读，不下载视频）")
    durations.add_argument("--any-state", action="store_true", help="只按标注员为空筛选")
    durations.add_argument("--limit", type=int, help="只测体积最小的 N 条")
    durations.add_argument("--max", dest="max_seconds", type=float, help="额外列出时长不超过 N 秒的")
    durations.add_argument("--refresh", action="store_true", help="忽略缓存重新读取")
    durations.set_defaults(func=cmd_durations)

    probe = sub.add_parser("probe", help="字段与授权体检（只读）")
    probe.set_defaults(func=cmd_probe)

    stats = sub.add_parser("stats", help="只读统计时长分布")
    stats.add_argument("--min", dest="min_seconds", type=float, help="试算用的最小时长（秒）")
    stats.add_argument("--max", dest="max_seconds", type=float, help="试算用的最大时长（秒）")
    stats.add_argument("--refresh", action="store_true", help="忽略缓存，重新下载测量")
    stats.add_argument("--limit", type=int, help="只测体积最小的 N 条（省流量）")
    stats.set_defaults(func=cmd_stats)

    claim = sub.add_parser("claim", help="按时长取前 N 条写入人员字段（默认只预演）")
    claim.add_argument("--count", type=int, help="要写几条（按升序取前 N 条）")
    claim.add_argument("--max", dest="max_seconds", type=float, help="只考虑 N 秒以内的")
    claim.add_argument("--any-state", action="store_true", help="放宽为只按标注员为空筛选")
    claim.add_argument("--yes", action="store_true", help="真正写入（不加则只预演）")
    claim.add_argument("--refresh", action="store_true", help="忽略缓存重新读取时长")
    claim.add_argument("--watch", type=int, help="每 N 秒重复一轮")
    claim.set_defaults(func=cmd_claim)

    rollback = sub.add_parser("rollback", help="按日志撤回自己写过的内容")
    rollback.add_argument("--log", help="日志路径，默认取最新一份")
    rollback.add_argument("--yes", action="store_true", help="真正撤回（不加则只预演）")
    rollback.set_defaults(func=cmd_rollback)

    return parser


def main(argv: list[str] | None = None) -> int:
    setup_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except lark.LarkError as exc:
        say(f"调用飞书接口失败：{lark.brief_error(exc)}")
        return 1
    except KeyboardInterrupt:
        say("已中断。")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
