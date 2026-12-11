---
name: feishu-video-pick
display_name: 飞书视频附件挑选
description: "飞书多维表格视频附件挑选助手——筛出标注为空的记录、用 HTTP Range 只读元数据测出视频时长（不下载视频）、按时长排序，并按指定条数把本人写入「标注员」人员字段。当用户提到飞书多维表格、视频附件、挑选短视频任务、认领任务、按时长排序时使用。"
license: MIT
metadata:
  version: 0.6.0
---

# 飞书视频附件挑选

把「翻共享表格找短视频任务 → 回填名字」变成一次对话。所有操作只针对**标注者为空的行**，不新增字段、不改视图。

## 前置条件

1. `lark-cli` 在 PATH 上（随飞书/Lark 能力插件提供，或单独安装；与当前宿主客户端无关）；
2. 已完成 `lark-cli config init` 扫码授权（用户身份，权限等于本人文档权限）；
3. `~/.feishu-video-claim/config.json` 里填好 `base_token`、`table_id`、三个字段名、`claim_name`；
4. Python 3.9+（仅用标准库，无需 pip 安装；ffprobe 可选，装了能兜底解析非 mp4 格式）。

配置缺失时先跑 `init`：粘贴表格地址和姓名即可生成配置，授权可用时还会校验列名。

## 脚本入口

本文件所在目录下的 `scripts/main.py`：

```bash
python "<skill_dir>/scripts/main.py" <动作> [参数]
```

PowerShell 下路径要加引号。五个动作：`init`、`probe`、`durations`、`claim`、`rollback`。

## 意图映射

| 用户说 | 执行 |
|---|---|
| **这些视频都多长 / 按时长排序任务** | **`durations`（只读，不下载视频）** |
| 只要 10 秒以内的 | `durations --max 10` |
| 顺便算上「标注时间/状态非空」的 | `durations --any-state` |
| 重新测一遍时长 | `durations --refresh` |
| 帮我配置 / 绑定这张表 / 我叫某某 | `init --url <表格地址> --name <姓名>` |
| 体检 / 检查配置 / 能不能用 | `probe` |
| 抢最短的 5 条 | `claim --count 5`（先预演，确认后加 `--yes`） |
| 抢 10 秒内的 3 条 | `claim --count 3 --max 10` |
| 直接抢 / 确认写入 | 同上加 `--yes` |
| 帮我盯着，有新任务就抢 | `claim --count N --yes --watch 120` |
| 撤回昨天抢错的 | `rollback`，必要时 `rollback --log <路径> --yes` |
| 以后只看 10 秒内的 | `init --max 10`（沿用已配置的表格） |

## 执行规程

1. **先体检**：首次使用或用户说"能不能用"时先跑 `probe`，字段或授权异常时直接说明差在哪，不要绕过。
2. **先说数据再动手**：用户只提到"看看""多少条"时，只跑 `durations`，报条数、时长分布、最短几条。绝不写表。
3. **写表前必须确认条数**：`claim --count N` 不带 `--yes` 只打印待写入清单（含姓名与 open_id），
   把清单给用户，等其确认条数和内容后再加 `--yes` 重跑。用户明确说"直接抢"时才可跳过确认。
   写入的是**人员字段**，值为 `[{"id": "<open_id>"}]`，不会写错人名。
4. **报结果**：写入后汇报成功/跳过/失败条数、原因，以及日志路径。
5. **时长未知的不要猜**：这类记录不参与排序，只在结果里提示"有 N 条读不出时长"。

## 安全红线

- 只处理「标注员 / 标注时间 / 标注状态」全空的记录；写入前重新回读，任一非空即跳过，绝不覆盖他人。
- 写入后轮询回读，按 `open_id` 确认归属，否则记为失败并说明。
- 单轮写入条数受 `--count` 与 `max_claims_per_run` 约束，不要擅自调大。
- 不修改字段、视图、表结构；不删除他人内容。
- 撤回只清「当前值仍是本人」的单元格。

## 常用参数

| 参数 | 含义 |
|---|---|
| `--count N` | 要写几条（按时长升序取前 N 条） |
| `--max N` | 只考虑 N 秒以内的（`durations --max` 则用于列出） |
| `--yes` | 真正写入；不加即预演 |
| `--refresh` | 忽略缓存重新探测时长 |
| `--any-state` | 放宽为只按标注员为空筛选 |
| `--watch N` | 每 N 秒重复一轮（守候新任务） |

## 产物位置

数据都在 `~/.feishu-video-claim/data/`：

- `reports/durations.csv`：按时长升序的明细，可直接排序核对；
- `logs/claim_YYYYMMDD.log`：JSONL 日志，`rollback` 依赖它；
- `cache.json`：已测过的时长缓存，避免重复读取。

## 时长怎么来的（durations）

不下载视频：飞书媒体下载接口支持 HTTP Range，脚本只取文件头 128KB 或尾 512KB，
解析 mp4 的 `moov.mvhd`（`duration / timescale`）得到秒数。单条约 0.5–0.6MB。

- 需要环境变量 `LARKSUITE_CLI_USER_ACCESS_TOKEN`（Trae + 飞书插件环境自动注入）；
- 缺失时脚本会明确报错，不会退回下载整片；
- 结果按 `记录ID:file_token` 缓存，重跑不重复读。

## 常见问题

- **一条都没命中**：先跑 `durations` 看真实时长分布，再用 `--max` 放宽或提高 `--count`。
- **大量"时长未知"**：附件可能不是 mp4/mov，或 `moov` 超出尾 512KB 范围（脚本会扩大到 2MB）。
- **抓不到时长且报令牌缺失**：确认是否在 Trae + 飞书插件环境中运行。
- **授权失效**：重新 `lark-cli config init` 扫码。
