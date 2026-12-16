#!/usr/bin/env python3
"""飞书视频附件挑选工具。

动作：
    init       用表格地址生成配置
    probe      字段与授权体检（只读）
    durations  列出三字段全空的记录并测时长（只读，不下载视频）
    claim      按时长取前 N 条写入标注员（默认只预演）
    rollback   按日志撤回本人写入

时长一律通过 HTTP Range 只读元数据获得：飞书媒体下载接口支持分段请求，
只需取文件头 128KB 或尾 512KB 解析 mp4 的 moov.mvhd，不下载完整视频。

安全约束：
    - 只处理「标注员/标注时间/标注状态」全空的记录；
    - 写入前复核三字段仍为空，写入后轮询回读，任一不通过就跳过；
    - 时长未知的记录不参与排序。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import config, lark, media  # noqa: E402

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


def row_range_problem(row_start: int | None, row_end: int | None) -> str | None:
    """校验行区间参数；有问题返回一句人话，没问题返回 None。"""
    if row_start is not None and row_start < 1:
        return f"--row-start 从 1 开始，你给的是 {row_start}"
    if row_end is not None and row_end < 1:
        return f"--row-end 从 1 开始，你给的是 {row_end}"
    if row_start is not None and row_end is not None and row_start > row_end:
        return f"行范围写反了：--row-start {row_start} 大于 --row-end {row_end}"
    return None


def resolve_open_id(cfg: dict, announce: bool = True) -> str:
    """取当前用户的 open_id，并与配置缓存比对；不一致就刷新并提示。

    每次都问一次接口（一次调用），避免换了账号还拿旧 open_id 把别人写进去；
    接口暂时取不到时退回配置里的值，保证只读动作不会因此卡住。
    """
    cached = str(cfg.get("open_id") or "").strip()
    try:
        info = lark.current_user()
    except lark.LarkError as exc:
        if cached:
            if announce:
                say(f"提醒：暂时取不到当前账号（{lark.brief_error(exc)}），沿用配置里的 open_id {cached}。")
            return cached
        raise
    state = sync_open_id(cfg, info)
    if announce and state["changed"]:
        if state["cached"]:
            say(
                f"提醒：配置里的 open_id 与当前飞书账号不一致，已更新为 {state['open_id']}"
                "（可能换了账号登录）。"
            )
        else:
            say(f"已记录当前飞书账号 open_id：{state['open_id']}")
    if announce:
        note = claim_name_note(cfg, state["name"])
        if note:
            say(f"提醒：{note}")
    return state["open_id"]


def sync_open_id(cfg: dict, info: dict) -> dict:
    """把 current_user() 的结果与配置缓存对齐，返回比对结果。

    ``changed`` 表示缓存需要刷新（已顺手 save）；``cached`` 是刷新前的值，
    方便调用方区分「首次记录」和「换了账号」。
    """
    cached = str(cfg.get("open_id") or "").strip()
    fetched = str(info.get("open_id") or "").strip()
    name = str(info.get("name") or "").strip()
    if not fetched:
        return {"open_id": cached, "name": name, "cached": cached, "changed": False}
    changed = fetched != cached
    if changed:
        cfg["open_id"] = fetched
        config.save(cfg)
    return {"open_id": fetched, "name": name, "cached": cached, "changed": changed}


def claim_name_note(cfg: dict, actual_name: str) -> str | None:
    """配置姓名与飞书账号姓名不一致时给一句提醒（只提示，不阻断）。"""
    claim = str(cfg.get("claim_name") or "").strip()
    if claim and actual_name and claim != actual_name:
        return (
            f"配置里的姓名「{claim}」与当前飞书账号「{actual_name}」不一致；"
            "写入的是人员字段（按 open_id），姓名只用于显示，请确认没有换错账号。"
        )
    return None


def media_host(cfg: dict) -> str:
    """媒体接口域名：配置 > 环境变量 > 飞书默认。国际版 Lark 用 open.larksuite.com。"""
    raw = str(cfg.get("media_host") or "").strip()
    raw = raw or (os.environ.get("FEISHU_VIDEO_PICK_HOST") or "").strip()
    return raw.rstrip("/") or media.DEFAULT_HOST


def effective_max_seconds(cfg: dict, value: float | None) -> float | None:
    """时长上限：命令行优先，没给就用配置；<=0 表示不限。"""
    raw = cfg.get("max_seconds") if value is None else value
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def positive_problem(label: str, value: int | None) -> str | None:
    if value is not None and value <= 0:
        return f"{label} 必须大于 0，你给的是 {value}"
    return None


def max_seconds_problem(value: float | None) -> str | None:
    """--max 只允许 >= 0 的有限数；负数、nan、inf 都报错，不要静默放行。"""
    if value is None:
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return f"--max 不是有效数字，你给的是 {value!r}（0 表示不限）"
    if value < 0:
        return f"--max 不能为负，你给的是 {value:g}（0 表示不限）"
    return None


def effective_claim_count(cfg: dict, requested: int | None) -> tuple[int, bool]:
    """本轮实际写入条数：--count 与配置上限取较小值。

    返回 (条数, 是否被 max_claims_per_run 截断)。
    """
    cap = int(cfg["max_claims_per_run"])
    if requested is None:
        return cap, False
    return min(requested, cap), requested > cap


def person_ids(value) -> set[str]:
    """人员字段里的 open_id 集合（回读偶尔只给 id、不给显示名）。"""
    items = value if isinstance(value, list) else [value]
    return {
        str(item.get("id"))
        for item in items
        if isinstance(item, dict) and item.get("id")
    }


def has_person_id(value) -> bool:
    """人员字段是否已填人（回读偶尔只给 id、不给显示名）。

    注意：cell_text 对只有 id 的人员值会返回空串，所以判空不能只看文本。
    """
    return bool(person_ids(value))


def is_blank(cell) -> bool:
    """单元格是否为空：文本为空且不含人员 id。

    判空只有这一个口径：apply_claims 的写前复核、行区间的本地筛选、
    rollback 的归属判定都走这里，避免三处各写一份后慢慢漂移。
    """
    return not (lark.cell_text(cell) or has_person_id(cell))


def guard_fields_for(cfg: dict, any_state: bool = False) -> list[str]:
    """判空要看哪些列：默认「标注员/标注时间/标注状态」，any_state 只看标注员。

    服务端筛选条件（conditions）与写前复核（guard_fields）都从这里取，
    保证「列表里出现的行」和「允许写入的行」是同一个口径。
    """
    fields = [cfg["field_annotator"]]
    if not any_state:
        fields += [name for name in (cfg.get("field_time"), cfg.get("field_status")) if name]
    return fields


# --------------------------------------------------------------------------- init


INIT_EXAMPLE = (
    'init --url "https://xxx.feishu.cn/base/bascnxxxx?table=tblxxxx" --name "你的名字"'
)


def cmd_init(args: argparse.Namespace) -> int:
    """用一条表格地址生成配置，少一步手改 JSON。

    不做交互式提问：这个动作通常由 AI 代跑，没有可输入的终端，缺参数时直接给出可复制的命令。
    """
    cfg = config.load()
    problem = max_seconds_problem(args.max_seconds) or positive_problem("--limit", args.limit)
    if problem:
        say(problem)
        return 1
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
    if args.time:
        cfg["field_time"] = args.time
    if args.status:
        cfg["field_status"] = args.status
    if args.max_seconds is not None:
        cfg["max_seconds"] = args.max_seconds
    if args.limit is not None:
        cfg["max_claims_per_run"] = args.limit
    if args.host is not None:
        cfg["media_host"] = args.host.strip()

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
    warnings = []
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
            ("field_time", "标注时间列"),
            ("field_status", "标注状态列"),
        ):
            if cfg.get(key) and cfg[key] not in names:
                problems.append(f"{label}「{cfg[key]}」不在字段清单里")
        # 任务标识列只用于显示，缺了不影响功能，降级为提醒
        if cfg.get("field_id") and cfg["field_id"] not in names:
            warnings.append(
                f"任务标识列「{cfg['field_id']}」不在字段清单里，将改用记录 ID 当标签（可用 --id <列名> 指定）"
            )

    if problems:
        say("")
        say("配置未保存，请用下面的参数改正后重试：")
        for problem in problems:
            say(f"  - {problem}")
        say(
            "  参数：--video <视频列名> --annotator <标注者列名> --time <标注时间列名> "
            "--status <标注状态列名> --id <任务标识列名>"
        )
        return 1

    if warnings:
        say("")
        for warning in warnings:
            say(f"提醒：{warning}")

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
    info = (status or {}).get("error") or {}
    message = str(info.get("message") or json.dumps(status, ensure_ascii=False)[:300])
    hosted = "provided externally" in message
    ok = isinstance(status, dict) and status.get("ok") is not False
    if hosted:
        say("授权状态：由宿主托管（Trae 飞书插件提供凭证，无需扫码登录）")
    else:
        say(f"授权状态：{'正常' if ok else '未完成或异常'}")
    if not ok and not hosted:
        say(f"  原因：{message}")
        say("  处理：在 Trae 里完成「飞书 / Lark」插件授权；独立命令行下运行 lark-cli config init 扫码。")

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
    warnings = []
    if cfg["field_video"] not in names:
        problems.append(f"没有找到视频字段「{cfg['field_video']}」")
    if cfg["field_annotator"] not in names:
        problems.append(f"没有找到标注者字段「{cfg['field_annotator']}」")
    if cfg.get("field_time") and cfg["field_time"] not in names:
        problems.append(f"没有找到标注时间字段「{cfg['field_time']}」")
    if cfg.get("field_status") and cfg["field_status"] not in names:
        problems.append(f"没有找到标注状态字段「{cfg['field_status']}」")
    if cfg.get("field_id") and cfg["field_id"] not in names:
        warnings.append(f"任务标识字段「{cfg['field_id']}」不存在，将用记录 ID 当标签")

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

    say("")
    say(f"== 环境与授权 ==")
    token_state = "已注入" if (os.environ.get("LARKSUITE_CLI_USER_ACCESS_TOKEN") or "").strip() else "未注入"
    say(f"媒体读取令牌 LARKSUITE_CLI_USER_ACCESS_TOKEN：{token_state}")
    if token_state == "未注入":
        say("  影响：durations / claim 读不出时长（会提示缺少访问令牌）。")
        say("  处理：在 Trae 里启用「飞书 / Lark」插件并完成授权后重试。")

    info: dict = {}
    try:
        info = lark.current_user()
    except lark.LarkError as exc:
        say(f"取当前用户 open_id 失败：{lark.brief_error(exc)}")
    state = sync_open_id(cfg, info)
    say(f"当前用户 open_id：{state['open_id'] or '（取不到，claim 需要它来写入人员字段）'}")
    if state["name"]:
        say(f"当前用户姓名：{state['name']}")
    if state["changed"]:
        if state["cached"]:
            say("  配置里的 open_id 与当前账号不一致，已刷新保存（换了账号时以此为准）。")
        else:
            say("  首次记录当前账号的 open_id，已保存。")
    elif state["cached"] and state["open_id"]:
        say("  与配置里缓存的 open_id 一致。")
    name_note = claim_name_note(cfg, state["name"])
    if name_note:
        say(f"提醒：{name_note}")
    cache = config.load_cache()
    say(f"时长缓存：{len(cache)} 条")
    say(f"媒体接口域名：{media_host(cfg)}")

    for warning in warnings:
        say(f"提醒：{warning}")

    if problems:
        say("")
        say("结论：配置需要修正")
        for problem in problems:
            say(f"  - {problem}")
        return 1

    say("")
    say("结论：体检通过，可以继续跑 durations。")
    return 0


# --------------------------------------------------------------------------- claim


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

    count, capped = effective_claim_count(cfg, args.count)
    problem = (
        row_range_problem(args.row_start, args.row_end)
        or max_seconds_problem(args.max_seconds)
        or positive_problem("--count", args.count)
        or positive_problem("--watch", args.watch)
    )
    if problem:
        say(problem)
        return 1
    if capped:
        say(
            f"提醒：单轮上限 {int(cfg['max_claims_per_run'])} 条（max_claims_per_run），"
            f"本次按上限处理（你要求 {args.count} 条）；要调整上限用 init --limit N。"
        )

    max_seconds = effective_max_seconds(cfg, args.max_seconds)
    limit_text = f"≤ {max_seconds:g}s" if max_seconds else "不限时长"
    condition_text = "标注员为空" if args.any_state else "标注员/标注时间/标注状态都为空"

    while True:
        say(f"正在读取记录并测时长（只读，不下载视频）…")
        candidates, empty_rows = load_candidates(
            cfg,
            any_state=args.any_state,
            refresh=args.refresh,
            row_start=args.row_start,
            row_end=args.row_end,
        )
        ok = sorted([c for c in candidates if c["duration"] is not None], key=lambda c: c["duration"])
        if max_seconds is not None:
            ok = [c for c in ok if c["duration"] <= max_seconds]
        say(
            f"{condition_text}：有视频 {len(candidates)} 条（无附件 {len(empty_rows)} 条），"
            f"{limit_text} 可排序 {len(ok)} 条"
        )

        if not ok:
            if args.watch:
                say(f"本轮没有可写入的记录，{args.watch} 秒后再看（Ctrl+C 停止）…")
                time.sleep(args.watch)
                continue
            # 有候选但被时长上限卡掉时要说清原因，否则“可排序 0 条”很费解
            over = [
                c for c in candidates if c["duration"] is not None and max_seconds and c["duration"] > max_seconds
            ]
            if over:
                shortest = min(c["duration"] for c in over)
                say(
                    f"提示：{len(over)} 条都超过 {max_seconds:g}s（最短 {shortest}s），"
                    "可用 --max 0 取消上限，或 --max <更大值> 放宽。"
                )
            say("没有可写入的记录。先跑 durations 看看分布。")
            return 0

        chosen = ok[:count]
        open_id = resolve_open_id(cfg)
        print_plan(chosen, cfg, open_id)

        if not args.yes:
            say("")
            say(f"预演结束：没有写入任何单元格。用 --count N 指定条数，确认后加 --yes 执行。")
            if args.watch:
                say("注意：--watch 要配 --yes 才会循环守候，预演只输出一次。")
            return 0

        if not open_id:
            say("取不到你的 open_id，无法写入人员字段。请先跑一次 probe 或检查授权。")
            return 1

        result = apply_claims(cfg, chosen, open_id, any_state=args.any_state)
        occupied = [row for row in result["skipped"] if row.get("kind") == "occupied"]
        unreadable = [row for row in result["skipped"] if row.get("kind") != "occupied"]
        conflicts = [row for row in result["failed"] if row.get("kind") == "conflict"]
        unconfirmed = [row for row in result["failed"] if row.get("kind") == "unconfirmed"]
        # 未确认单独成块，不再混进「其他失败」，避免同一行被列两次
        others = [
            row
            for row in result["failed"]
            if row.get("kind") not in ("conflict", "unconfirmed")
        ]
        tail = f"、未确认 {len(unconfirmed)}" if unconfirmed else ""
        say("")
        say(
            f"成功 {result['ok']} 条｜跳过 {len(result['skipped'])} 条"
            f"（已被占用 {len(occupied)}、读不到 {len(unreadable)}）｜"
            f"失败 {len(result['failed'])} 条（撞车 {len(conflicts)}、其他 {len(others)}{tail}）"
        )
        if result["written"]:
            say("")
            say(f"== 已写入（{result['ok']} 条）==")
            for row in result["written"]:
                say(f"  {row['label']}：{row['duration']}s")
            if result.get("batch_error"):
                say("  说明：批量写入接口报错，以上是事后回读确认已写入的条目。")
        if result["skipped"] or result["failed"]:
            say("")
            say("== 没写进去 ==")
            for row in result["skipped"]:
                say(f"  {row['label']}：{row['reason']}")
            for row in others:
                say(f"  {row['label']}：{row['reason']}")
            # 明确“不补位”，避免用户以为还会凑够条数
            say(
                f"  本次实际写入 {result['ok']} 条（原计划 {len(chosen)} 条），"
                "没有自动换人补位；想换别的条目就重新跑 durations / claim。"
            )

        # 撞车是被动发现的重要信息，单独提示，避免淹没在“失败”里
        if conflicts:
            say("")
            say("== 撞车提示 ==")
            for row in conflicts:
                say(f"  {row['label']}：写入后已被改成「{row.get('current') or '未知'}」")
            say(
                "  说明：这一行在你写入前后被同事同时认领，当前归属对方。"
                "建议换一条重新认领，不要重复写同一行。"
            )
        if occupied:
            say("")
            say(f"  提示：{len(occupied)} 条是被别人先认领（写前复核就发现），不是写入失败。")
        # 批量写入整体失败时，回读也看不到名字的行：既不能说成功，也不能说没写
        if unconfirmed:
            say("")
            say(f"== 状态未确认（{len(unconfirmed)} 条）==")
            for row in unconfirmed:
                say(f"  {row['label']}｜{row['record_id']}")
            say(
                "  说明：批量写入接口报错，回读也没看到你的名字——可能没写进去，也可能还没生效。"
                "请到表里核对这几行再决定是否重跑，不要直接重跑 claim（可能重复写入）。"
            )
        say(f"日志：{result['log']}")

        if not args.watch:
            return 0
        say("")
        say(f"{args.watch} 秒后继续下一轮（Ctrl+C 停止）…")
        time.sleep(args.watch)


def apply_claims(cfg: dict, chosen: list[dict], open_id: str, any_state: bool = False) -> dict:
    base_token, table_id = cfg["base_token"], cfg["table_id"]
    field = cfg["field_annotator"]
    name = cfg["claim_name"]
    # 与筛选口径保持一致：两处都从 guard_fields_for 取，避免「列表里有、写入时又说占用」
    guard_fields = guard_fields_for(cfg, any_state)

    current = lark.get_records(base_token, table_id, [row["record_id"] for row in chosen], guard_fields)
    by_id = {row["record_id"]: row for row in chosen}

    updates: dict[str, dict] = {}
    skipped: list[dict] = []
    for row in chosen:
        cells = current.get(row["record_id"])
        if cells is None:
            skipped.append({**row, "kind": "unreadable", "reason": "回读不到该记录"})
            log_event(
                {
                    "ts": now_iso(),
                    "action": "skip",
                    "kind": "unreadable",
                    "record_id": row["record_id"],
                    "label": row["label"],
                    "duration": row["duration"],
                    "reason": "回读不到该记录",
                }
            )
            continue

        # 复核口径与筛选一致（默认三字段、any_state 只看标注员）：任一非空都视为已被处理
        occupied = []
        for key in guard_fields:
            if not is_blank(cells.get(key)):
                occupied.append(f"{key}={lark.cell_text(cells.get(key)) or '已填写'}")
        if occupied:
            reason = "已被占用：" + "／".join(occupied)
            skipped.append({**row, "kind": "occupied", "reason": reason})
            log_event(
                {
                    "ts": now_iso(),
                    "action": "skip",
                    "kind": "occupied",
                    "record_id": row["record_id"],
                    "label": row["label"],
                    "duration": row["duration"],
                    "reason": reason,
                }
            )
            continue
        updates[row["record_id"]] = {field: [{"id": open_id}]}

    failed: list[dict] = []
    ok_count = 0
    written: list[dict] = []
    if updates:
        try:
            lark.update_records(base_token, table_id, updates)
        except lark.LarkError as exc:
            brief = lark.brief_error(exc)
            say(f"批量写入失败：{brief}")
            # 批量接口整体失败时不知道哪些已落库，补一次只读回读再下结论：
            # 回读到本人 open_id 的记为「已写入」，其余记为「未确认」
            after: dict[str, dict] = {}
            try:
                after = lark.get_records(base_token, table_id, list(updates), [field])
            except lark.LarkError as read_exc:
                say(f"回读也失败（{lark.brief_error(read_exc)}），以下记录状态全部未确认。")
            for record_id in updates:
                row = by_id[record_id]
                if open_id in person_ids((after.get(record_id) or {}).get(field)):
                    ok_count += 1
                    written.append(row)
                    log_event(
                        {
                            "ts": now_iso(),
                            "action": "claim",
                            "kind": "confirmed_after_error",
                            "record_id": record_id,
                            "label": row["label"],
                            "duration": row["duration"],
                            "name": name,
                            "open_id": open_id,
                            "verified": True,
                            "note": "批量写入接口报错，但回读确认已写入",
                        }
                    )
                else:
                    failed.append(
                        {**row, "kind": "unconfirmed", "reason": "批量写入失败，回读未确认"}
                    )
                    log_event(
                        {
                            "ts": now_iso(),
                            "action": "fail",
                            "kind": "unconfirmed",
                            "record_id": record_id,
                            "label": row["label"],
                            "duration": row["duration"],
                            "name": name,
                            "reason": "批量写入失败，回读未确认",
                        }
                    )
            return {
                "ok": ok_count,
                "written": written,
                "skipped": skipped,
                "failed": failed,
                "log": config.ensure_dirs()["logs"] / f"claim_{today()}.log",
                "batch_error": brief,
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
            if person_ids(raw):
                # 只要回读到具体的人，就说明写入了（是自己还是别人在下面判定）
                verified[record_id] = page[record_id]
                pending.remove(record_id)

    for record_id in updates:
        row = by_id[record_id]
        raw = (verified.get(record_id) or {}).get(field)
        actual_ids = person_ids(raw)
        if open_id in actual_ids:
            ok_count += 1
            written.append(row)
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
            # 回读里有别人 → 撞车；完全为空 → 异步还没生效或写入被拒
            conflict = not is_blank(raw)
            actual = lark.cell_text(raw) or ("他人" if conflict else "（空）")
            reason = f"回读不一致：{actual}" if conflict else "写入后仍未生效（回读为空）"
            failed.append(
                {**row, "kind": "conflict" if conflict else "not_effective", "reason": reason, "current": actual}
            )
            log_event(
                {
                    "ts": now_iso(),
                    "action": "fail",
                    "kind": "conflict" if conflict else "not_effective",
                    "record_id": record_id,
                    "label": row["label"],
                    "duration": row["duration"],
                    "name": name,
                    "reason": reason,
                }
            )

    return {
        "ok": ok_count,
        "written": written,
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

    wanted = [str(item).strip() for item in (args.records or []) if str(item).strip()]
    missing: list[str] = []
    # 有请求的 record_id 不在日志里时，能撤的继续撤，但最终要返回非 0 提醒核对
    exit_code = 0
    if wanted:
        known = {entry["record_id"] for entry in entries}
        missing = [record_id for record_id in dict.fromkeys(wanted) if record_id not in known]
        entries = [entry for entry in entries if entry["record_id"] in set(wanted)]
        if missing:
            exit_code = 1
            say(
                f"日志 {path.name} 里没有这些记录：{', '.join(missing)}"
                "（已跳过，其余继续处理）"
            )
        say(f"已按 --record 收窄到 {len(entries)} 条。")

    if not entries:
        if wanted:
            return 1
        say(f"{path.name} 里没有认领记录，无需撤回。")
        others = [
            item.name
            for item in sorted(config.ensure_dirs()["logs"].glob("claim_*.log"))
            if item != path
        ]
        if others:
            say(f"其它日志：{', '.join(others)}（用 --log 指定日期后重跑）")
        return 0

    field = cfg["field_annotator"]
    name = cfg["claim_name"]
    open_id = resolve_open_id(cfg)
    say(f"日志：{path}")
    say(f"认领记录：{len(entries)} 条，姓名「{name}」　open_id {open_id or '（未取到）'}")

    current = lark.get_records(
        cfg["base_token"], cfg["table_id"], [e["record_id"] for e in entries], [field]
    )

    updates: dict[str, dict] = {}
    keep: list[dict] = []
    for entry in entries:
        raw = (current.get(entry["record_id"]) or {}).get(field)
        if is_blank(raw):
            keep.append({**entry, "actual": ""})
        elif open_id and open_id in person_ids(raw):
            updates[entry["record_id"]] = {field: None}
        else:
            # 人员字段可能只回 id 不回名字：cell_text 为空但确实被占用
            keep.append({**entry, "actual": lark.cell_text(raw) or "他人"})

    for row in keep:
        label = row.get("label") or row["record_id"]
        actual = row.get("actual") or ""
        if not actual:
            say(f"  跳过 {label}：当前为空，无需撤回")
        else:
            say(f"  保留 {label}：当前值「{actual}」不是你的账号")

    if not updates:
        say("没有可撤回的记录。")
        return exit_code

    say(f"可撤回：{len(updates)} 条")
    entry_by_id = {entry["record_id"]: entry for entry in entries}
    for record_id in updates:
        entry = entry_by_id.get(record_id) or {}
        duration = entry.get("duration")
        tail = f"｜{duration}s" if duration is not None else ""
        say(f"  {entry.get('label') or record_id}｜{record_id}{tail}")
    if not args.yes:
        say("预演结束：加 --yes 执行撤回。")
        return exit_code

    lark.update_records(cfg["base_token"], cfg["table_id"], updates)

    # 撤回也要回读确认：更新是异步生效的，没读回空就不能说「已撤回」。
    # 回读本身失败时不能说撤回失败——请求已经发出去了，只是确认不了。
    pending = list(updates)
    verify_error = ""
    for attempt in range(6):
        if not pending:
            break
        if attempt:
            time.sleep(2.5)
        try:
            page = lark.get_records(cfg["base_token"], cfg["table_id"], pending, [field])
        except lark.LarkError as exc:
            verify_error = lark.brief_error(exc)
            break
        for record_id in list(pending):
            # 必须确认读到了这一行，才敢判定它已清空
            if record_id in page and is_blank(page[record_id].get(field)):
                pending.remove(record_id)

    cleared = [record_id for record_id in updates if record_id not in pending]
    doubtful = list(pending)
    labels = {
        record_id: (entry_by_id.get(record_id) or {}).get("label") or record_id
        for record_id in updates
    }
    for record_id in cleared:
        log_event(
            {
                "ts": now_iso(),
                "action": "rollback",
                "record_id": record_id,
                "name": name,
                "verified": True,
            }
        )
    for record_id in doubtful:
        log_event(
            {
                "ts": now_iso(),
                "action": "rollback",
                "record_id": record_id,
                "name": name,
                "verified": False,
                "reason": (
                    f"回读确认失败：{verify_error}"
                    if verify_error
                    else "回读仍不是空，是否生效未确认"
                ),
            }
        )

    say(f"已撤回 {len(cleared)} 条。")
    if verify_error:
        say(
            f"撤回请求已发出（{len(updates)} 条），但回读确认失败：{verify_error}"
        )
        say(f"其中 {len(doubtful)} 条状态未确认，请稍候到表里核对：")
        for record_id in doubtful:
            say(f"  {labels.get(record_id, record_id)}｜{record_id}")
        say("  已记入日志（verified=false），确认后再决定是否重跑 rollback。")
    elif doubtful:
        say(f"有 {len(doubtful)} 条回读仍不是空，可能还没生效：")
        for record_id in doubtful:
            say(f"  {labels.get(record_id, record_id)}｜{record_id}")
        say("  请稍候到表里核对，确认后再决定是否重跑 rollback（日志里 verified=false）。")
    return exit_code


def measure_items(
    items: list[dict], table_id: str, cache: dict, host: str, workers: int = 6
) -> None:
    """并行测时长（只读头尾元数据）。只缓存成功结果，失败下次会重试。"""
    if not items:
        return
    total = len(items)
    try:
        media.access_token()
    except media.TokenMissing as exc:
        say(str(exc))
        for item in items:
            item["duration"] = None
            item["how"] = "缺少访问令牌"
        return

    say(f"测时长：{total} 条（并行 {workers}，只读头尾元数据）…")
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(media.duration_seconds, item["file_token"], table_id, item["size"], host): item
            for item in items
        }
        for future in as_completed(futures):
            item = futures[future]
            try:
                seconds, how = future.result()
            except (media.TokenMissing, media.MediaError) as exc:
                seconds, how = None, str(exc)
            except Exception as exc:  # noqa: BLE001 单条异常不应中断整批
                seconds, how = None, f"{type(exc).__name__}: {exc}"[:120]
            item["duration"] = seconds
            item["how"] = how
            # 失败不落缓存：网络抖动、限流都可能在下次恢复正常
            if seconds is not None:
                cache[item["_key"]] = {"duration": seconds, "how": how, "name": item["label"]}
            done += 1
            shown = f"{seconds}s" if seconds is not None else "—"
            say(f"  [{done:>2}/{total}] {shown:>8}  {item['label']}")


def load_candidates(
    cfg: dict,
    any_state: bool = False,
    refresh: bool = False,
    row_start: int | None = None,
    row_end: int | None = None,
    measure_limit: int | None = None,
) -> tuple[list[dict], list[str]]:
    """筛出目标记录并测时长（Range 只读，不下载视频）。返回 (候选列表, 无附件标识列表)。

    row_start / row_end 按**数据表当前顺序**的第 N–M 条截取（1 起，含两端）。
    飞书接口不返回界面行号，这里用服务端返回顺序，等价于「未排序视图的左侧行号」。
    指定区间时只读到区间末尾（不拉全表）再本地判空，未指定时走服务端筛选（更快）。
    measure_limit 只对体积最小的 N 条真正发请求，其余留空并标注原因。
    """
    base_token, table_id = cfg["base_token"], cfg["table_id"]
    annotator = cfg["field_annotator"]
    time_field = cfg.get("field_time")
    status_field = cfg.get("field_status")
    id_field = cfg.get("field_id") or ""

    # 服务端筛选与写前复核共用同一份字段清单，避免两处口径不一致
    guard = guard_fields_for(cfg, any_state)
    conditions = [[name, "empty"] for name in guard]

    wanted = [cfg["field_video"], annotator]
    for extra in (id_field, time_field, status_field):
        if extra and extra not in wanted:
            wanted.append(extra)

    if row_start or row_end:
        # 只拉到区间末尾即可，不必取全表
        all_rows = lark.list_records(base_token, table_id, wanted, max_records=row_end)
        start = max(0, (row_start or 1) - 1)
        end = row_end if row_end else len(all_rows)
        capped = bool(row_end) and len(all_rows) >= (row_end or 0)
        scope = f"已读取前 {len(all_rows)} 条" if capped else f"全表 {len(all_rows)} 条"
        if start >= len(all_rows):
            say(f"行范围起点超出可读取范围：第 {start + 1} 条（{scope}）")
            return [], []
        window = all_rows[start:end]
        say(f"行范围：第 {start + 1}–{min(end, len(all_rows))} 条（{scope}）")

        rows = []
        for row in window:
            fields = row["fields"]
            # 判空统一走 is_blank：人员字段只回 id 时 cell_text 为空串，但确实已被占用
            if any(not is_blank(fields.get(name)) for name in guard):
                continue
            rows.append(row)
    else:
        rows = lark.list_records(
            base_token, table_id, wanted, filter_json={"logic": "and", "conditions": conditions}
        )

    cache = config.load_cache()
    candidates: list[dict] = []
    empty_rows: list[str] = []
    todo: list[dict] = []
    for row in rows:
        fields = row["fields"]
        files = lark.attachments(fields.get(cfg["field_video"]))
        label = (lark.cell_text(fields.get(id_field)) if id_field else "") or row["record_id"]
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
            "_key": f"{row['record_id']}:{files[0]['file_token']}",
        }

        # 只有测出过时长才算命中缓存；失败的记录下次会重试
        cached = cache.get(item["_key"])
        if cached and cached.get("duration") is not None and not refresh:
            item["duration"] = cached.get("duration")
            item["how"] = cached.get("how", "缓存")
        else:
            todo.append(item)
        candidates.append(item)

    # 只测体积最小的 N 条时，先按体积预筛再发请求，避免白读
    if measure_limit and len(todo) > measure_limit:
        todo.sort(key=lambda item: item["size"])
        skipped = todo[measure_limit:]
        todo = todo[:measure_limit]
        for item in skipped:
            item["how"] = f"未测（超出体积前 {measure_limit} 条）"

    measure_items(todo, table_id, cache, media_host(cfg))
    # 顺手清掉历史遗留的失败条目（0.7.2 之前会把 duration=None 也写进缓存）
    config.save_cache({key: value for key, value in cache.items() if value.get("duration") is not None})
    for item in candidates:
        item.pop("_key", None)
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
    problem = (
        row_range_problem(args.row_start, args.row_end)
        or max_seconds_problem(args.max_seconds)
        or positive_problem("--limit", args.limit)
    )
    if problem:
        say(problem)
        return 1
    max_seconds = effective_max_seconds(cfg, args.max_seconds)
    say("正在读取记录并测时长（只读，不下载视频）…")
    candidates, empty_rows = load_candidates(
        cfg,
        any_state=args.any_state,
        refresh=args.refresh,
        row_start=args.row_start,
        row_end=args.row_end,
        measure_limit=args.limit,
    )
    say(f"{condition_text}：有视频附件 {len(candidates)} 条｜无附件 {len(empty_rows)} 条")

    if not candidates:
        say("没有符合条件的记录，未生成报表。")
        return 0

    ok = sorted([i for i in candidates if i["duration"] is not None], key=lambda i: i["duration"])
    missing = [i for i in candidates if i["duration"] is None]
    report = config.ensure_dirs()["reports"] / "durations.csv"
    with report.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["序号", "时长(秒)", "体积(MB)", "任务标识", "记录ID", "读取方式"])
        for index, item in enumerate(ok, start=1):
            writer.writerow(
                [index, item["duration"], item["size_mb"], item["label"], item["record_id"], item["how"]]
            )

    say("")
    say(f"== 按时长升序（{len(ok)}/{len(candidates)} 条测出）==")
    for index, item in enumerate(ok, start=1):
        say(f"  {index:>2}. {item['duration']:>6}s  {item['size_mb']:>7}MB  {item['label']}")
    say("")
    say(f"明细：{report}")
    if empty_rows:
        say(f"另有 {len(empty_rows)} 条没有附件，未计入")
    if missing:
        # 「未测」是被 --limit 主动跳过的，不算失败，分开报免得误解
        unmeasured = [item for item in missing if (item["how"] or "").startswith("未测（")]
        failures = [item for item in missing if item not in unmeasured]
        if failures:
            reasons = Counter(item["how"] or "未知原因" for item in failures)
            say(f"未测出 {len(failures)} 条：")
            for reason, num in reasons.most_common(5):
                say(f"  {num} 条｜{reason[:80]}")
        if unmeasured:
            say(f"另有 {len(unmeasured)} 条未测（受 --limit 限制，只测体积最小的那几条）")

    if max_seconds is not None:
        chosen = [i for i in ok if i["duration"] <= max_seconds]
        if len(chosen) == len(ok):
            say(f"全部 {len(ok)} 条都在 ≤ {max_seconds:g}s 内")
        else:
            say(f"时长 ≤ {max_seconds:g}s：{len(chosen)} 条")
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
    init.add_argument("--name", help="写入标注员列的姓名")
    init.add_argument("--video", help="视频附件列名")
    init.add_argument("--annotator", help="标注员列名")
    init.add_argument("--time", help="标注时间列名")
    init.add_argument("--status", help="标注状态列名")
    init.add_argument("--id", dest="id_field", help="任务标识列名（仅用于显示，可留空）")
    init.add_argument("--max", dest="max_seconds", type=float, help="默认只考虑 N 秒以内的（0 表示不限）")
    init.add_argument("--limit", type=int, help="单轮最多写几条")
    init.add_argument("--host", help="媒体接口域名，Lark 国际版填 https://open.larksuite.com")
    init.set_defaults(func=cmd_init)

    durations = sub.add_parser("durations", help="列出三字段全空的记录并测时长（只读，不下载视频）")
    durations.add_argument("--any-state", action="store_true", help="只按标注员为空筛选")
    durations.add_argument("--row-start", type=int, help="只看第 N 条起（按数据表顺序，1 起）")
    durations.add_argument("--row-end", type=int, help="只看第 M 条止（含）")
    durations.add_argument("--limit", type=int, help="只测体积最小的 N 条")
    durations.add_argument("--max", dest="max_seconds", type=float, help="额外列出 N 秒内的（默认用配置值，0 表示不看）")
    durations.add_argument("--refresh", action="store_true", help="忽略缓存重新读取")
    durations.set_defaults(func=cmd_durations)

    probe = sub.add_parser("probe", help="字段与授权体检（只读）")
    probe.set_defaults(func=cmd_probe)

    claim = sub.add_parser("claim", help="按时长取前 N 条写入人员字段（默认只预演）")
    claim.add_argument("--count", type=int, help="要写几条（按升序取前 N 条）")
    claim.add_argument("--max", dest="max_seconds", type=float, help="只考虑 N 秒以内的（默认用配置值，0 表示不限）")
    claim.add_argument("--any-state", action="store_true", help="放宽为只按标注员为空筛选")
    claim.add_argument("--row-start", type=int, help="只看第 N 条起（按数据表顺序，1 起）")
    claim.add_argument("--row-end", type=int, help="只看第 M 条止（含）")
    claim.add_argument("--yes", action="store_true", help="真正写入（不加则只预演）")
    claim.add_argument("--refresh", action="store_true", help="忽略缓存重新读取时长")
    claim.add_argument("--watch", type=int, help="每 N 秒重复一轮；本轮没有可写记录也会继续等")
    claim.set_defaults(func=cmd_claim)

    rollback = sub.add_parser("rollback", help="按日志撤回自己写过的内容")
    rollback.add_argument("--log", help="日志路径，默认取最新一份")
    rollback.add_argument(
        "--record",
        dest="records",
        action="append",
        metavar="RECORD_ID",
        help="只撤回指定记录，可重复多次（默认整份日志）",
    )
    rollback.add_argument("--yes", action="store_true", help="真正撤回（不加则只预演）")
    rollback.set_defaults(func=cmd_rollback)

    return parser


def main(argv: list[str] | None = None) -> int:
    setup_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except config.ConfigError as exc:
        say(str(exc))
        return 1
    except lark.LarkError as exc:
        say(f"调用飞书接口失败：{lark.brief_error(exc)}")
        return 1
    except KeyboardInterrupt:
        say("已中断。")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
