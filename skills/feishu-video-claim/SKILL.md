---
name: feishu-video-claim
description: "飞书多维表格视频标注任务助手——读取标注者为空的任务、下载附件测量视频时长、按秒数区间或最短优先筛选，并把姓名回写到标注者列。当用户提到飞书多维表格、视频标注任务、抢标注任务、按视频时长挑任务、认领任务时使用。"
license: MIT
metadata:
  version: 0.1.1
---

# 飞书视频任务认领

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

PowerShell 下路径要加引号。五个动作：`init`、`probe`、`stats`、`claim`、`rollback`。

## 意图映射

| 用户说 | 执行 |
|---|---|
| **这些视频都多长 / 按时长排序任务** | **`durations`（只读，不下载视频）** |
| 只要 10 秒以内的 | `durations --max 10` |
| 顺便算上「标注时间/状态非空」的 | `durations --any-state` |
| 帮我配置 / 绑定这张表 / 我叫某某 | `init --url <表格地址> --name <姓名>` |
| 体检 / 检查配置 / 能不能用 | `probe` |
| 看看空着的任务都多长 | `stats` |
| 8–12 秒的有几条 / 这个区间能中几条 | `stats --min 8 --max 12` |
| 重新测一遍时长 | `stats --refresh` |
| 抢最短的 5 条 | `claim --count 5`（先预演，确认后加 `--yes`） |
| 抢 10 秒内的 3 条 | `claim --count 3 --max 10` |
| 直接抢 / 确认写入 | 同上加 `--yes` |
| 一次最多抢 3 条 | 加 `--limit 3` |
| 帮我盯着，有新任务就抢 | `claim --yes --watch 120` |
| 撤回昨天抢错的 | `rollback`，必要时 `rollback --log <路径> --yes` |
| 以后按 6–10 秒算 | `init --mode range --min 6 --max 10`（沿用已配置的表格） |

## 执行规程

1. **先体检**：首次使用或用户说"能不能用"时先跑 `probe`，字段或授权异常时直接说明差在哪，不要绕过。
2. **先说数据再动手**：用户只提到"看看""多少条"时，只跑 `stats`，报条数、中位数、分布、最短几条、阈值命中数。绝不写表。
3. **写表前必须确认条数**：`claim --count N` 不带 `--yes` 只打印待写入清单（含姓名与 open_id），
   把清单给用户，等其确认条数和内容后再加 `--yes` 重跑。用户明确说"直接抢"时才可跳过确认。
   写入的是**人员字段**，值为 `[{"id": "<open_id>"}]`，不会写错人名。
4. **报结果**：写入后汇报成功/跳过/失败条数、原因，以及日志路径。
5. **时长未知的不要猜**：这类记录不参与筛选，只在结果里提示"有 N 条读不出时长"。

## 安全红线

- 只处理标注者为空的记录；写入前重新回读，非空一律跳过，绝不覆盖他人。
- 写入后回读校验，不一致记为失败并说明。
- 单轮写入条数受 `max_claims_per_run` 与 `--limit` 约束，不要擅自调大。
- 不修改字段、视图、表结构；不删除他人内容。
- 撤回只清「当前值仍等于我的名字」的单元格。

## 常用参数

| 参数 | 含义 |
|---|---|
| `--mode range` | 按时长区间筛（默认） |
| `--mode shortest` | 忽略上限，取最短的 `--top-n` 条；`--min` 作为地板，可排除 1–2 秒的空片 |
| `--min` / `--max` | 秒数阈值，覆盖配置文件 |
| `--top-n` | shortest 模式取几条 |
| `--limit` | 本轮最多写几条 |
| `--yes` | 真正写入；不加即预演 |
| `--refresh` | 忽略缓存重新下载测量 |
| `--watch N` | 每 N 秒重复一轮（守候新任务） |

## 产物位置

数据都在 `~/.feishu-video-claim/data/`：

- `reports/duration_stats.csv`：全部未标注记录的时长明细，可直接排序核对；
- `reports/candidates.csv`：上次预演的候选清单；
- `logs/claim_YYYYMMDD.log`：JSONL 日志，`rollback` 依赖它；
- `cache.json`：已测过的时长缓存，避免重复下载。

## 时长怎么来的（durations）

不下载视频：飞书媒体下载接口支持 HTTP Range，脚本只取文件头 128KB 或尾 512KB，
解析 mp4 的 `moov.mvhd`（`duration / timescale`）得到秒数。单条约 0.5–0.6MB。

- 需要环境变量 `LARKSUITE_CLI_USER_ACCESS_TOKEN`（Trae + 飞书插件环境自动注入）；
- 缺失时脚本会明确报错，此时改用 `stats --limit` 走下载兜底；
- 结果按 `记录ID:file_token` 缓存，重跑不重复读。

## 接口不可用时

若 `probe` 或授权阶段报「权限被组织安全策略限制」（错误码 21001），说明企业禁止第三方应用访问多维表格，
继续重试没有意义。此时告知用户改走仓库里的油猴脚本 `userscript/feishu-video-claim.user.js`，
不要反复让用户扫码。

## 常见问题

- **一条都没命中**：先 `stats` 看真实分布，再用 `--min/--max` 试算或改用 `--mode shortest`。
- **大量"时长未知"**：附件可能不是 mp4/mov，装 ffmpeg（提供 ffprobe）后可兜底解析。
- **"下载失败"**：多为该附件无下载权限，或附件已被移出。
- **授权失效**：重新 `lark-cli config init` 扫码。
