---
name: feishu-video-pick
display_name: 飞书视频附件挑选
description: "飞书多维表格视频附件挑选助手——筛出标注为空的记录、用 HTTP Range 只读元数据测出视频时长（不下载视频）、按时长排序，并按指定条数把本人写入「标注员」人员字段。当用户提到飞书多维表格、视频附件、挑选短视频任务、认领任务、按时长排序时使用。"
license: MIT
metadata:
  version: 0.7.5
---

# 飞书视频附件挑选

把「翻共享表格找短视频任务 → 回填名字」变成一次对话。所有操作只针对**标注者为空的行**，不新增字段、不改视图。

## 依赖与授权（用前必读）

这个技能不是纯离线脚本：它要靠**飞书官方插件**拿到 `lark-cli` 和媒体读取令牌。缺任何一项都会在读表或测时长时失败。

### 0. 先安装

仓库自带安装脚本，只复制文件并自检，可重复执行：

- Windows：`powershell -ExecutionPolicy Bypass -File install.ps1`（默认装成技能包），
  加 `-Plugin` 装成本地插件；也可双击 `install.cmd`；
- macOS / Linux：`./install.sh`（默认技能包），加 `--plugin` 装成插件。

装完重启客户端，让技能列表重新扫描。之后每人仍需自己做两件事：授权飞书插件、用自己的表格地址跑一次 `init`。

### 1. 必需的组件

| 组件 | 用途 | 检查方式 |
|---|---|---|
| Trae（或支持 `SKILL.md` 的客户端） | 技能宿主，负责把自然语言转成命令 | 能加载本技能 |
| **飞书 / Lark 官方插件**（Trae 内置 `trae-remote-official:lark`） | 提供 `lark-cli` 可执行文件、凭证托管、注入 `LARKSUITE_CLI_USER_ACCESS_TOKEN` | `probe` 打印出 `lark-cli：<路径>`；无则先启用该插件 |
| Python 3.9+ | 运行脚本（只用标准库，无需 pip） | `python --version` |
| 目标多维表格的访问权限 | 读记录、写「标注员」人员字段 | 能打开表格且可编辑 |

### 2. 怎么授权

- **在 Trae 里（推荐）**：首次调用飞书能力时客户端会弹授权，也可让 AI 通过连接器发起授权请求。
  授权后凭证由客户端托管，`lark-cli auth status` 会返回
  `"credentials are provided externally"`——**这是正常现象**，表示"凭证由宿主提供、不支持命令行登录"，不是未授权。
  `probe` 会把这种情况显示为「由宿主托管」，可以继续用。
- **独立命令行（没有 Trae）**：`lark-cli config init` 扫码登录，身份等于你本人账号。

### 3. 需要的权限（scope）

| 能力 | 什么时候需要 | scope |
|---|---|---|
| 读取知识库节点 | 表格地址是 `/wiki/` 链接时解析出 base_token | `wiki:node:retrieve` |
| 读取多维表格字段 | `init` 校验列名、`probe` 体检 | `base:field:read` |
| 读取多维表格记录 | `durations`、写前复核 | `base:record:read` |
| 更新多维表格记录 | `claim` 写入、`rollback` 撤回 | `base:record:update` |
| 读取表格附件（媒体下载） | `durations` 用 Range 读视频头尾 | 随 `base:record:read` 一并授予 |

只做「看看视频多长」时不需要 `base:record:update`，写入类动作才需要。

### 4. 媒体读取令牌

`LARKSUITE_CLI_USER_ACCESS_TOKEN` 是 Range 读视频元数据的关键，由飞书插件注入：

- `probe` 会显示「已注入 / 未注入」；
- 未注入时 `durations`、`claim` 会明确报「缺少访问令牌」，**不会**退回去下载整片；
- 修复：在 Trae 里启用并授权飞书插件后重跑（纯命令行下无法替代）。

### 5. 配置

`~/.feishu-video-claim/config.json` 需要 `base_token`、`table_id`、三个字段名、`claim_name`。
不用手改：跑 `init` 粘贴表格地址和姓名即可，授权可用时还会校验列名。
配置缺失时所有动作都会直接提示缺哪几项。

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
| **只看第 100 行到第 5000 行** | **`durations --row-start 100 --row-end 5000`** |
| 只看第 500 行之后的 | `durations --row-start 500` |
| 只看前 300 行的（在区间里再限 10 秒） | `durations --row-end 300 --max 10` |
| 顺便算上「标注时间/状态非空」的 | `durations --any-state` |
| 重新测一遍时长 | `durations --refresh` |
| 帮我配置 / 绑定这张表 / 我叫某某 | `init --url <表格地址> --name <姓名>` |
| 体检 / 检查配置 / 能不能用 | `probe` |
| 抢最短的 5 条 | `claim --count 5`（先预演，确认后加 `--yes`） |
| 抢 10 秒内的 3 条 | `claim --count 3 --max 10` |
| 只在前 300 行里抢 | `claim --count 3 --row-end 300`（先预演） |
| 直接抢 / 确认写入 | 同上加 `--yes` |
| 帮我盯着，有新任务就抢 | `claim --count N --yes --watch 120` |
| 撤回昨天抢错的 | `rollback`，必要时 `rollback --log <路径> --yes` |
| 以后只看 10 秒内的 | `init --max 10`（沿用已配置的表格，`claim`/`durations` 默认生效；`--max 0` 取消） |
| Lark 国际版 / 域名不同 | `init --host https://open.larksuite.com` |
| 列名不是默认的 | `init --video … --annotator … --time … --status … --id …` |

## 执行规程

1. **先体检**：首次使用或用户说"能不能用"时先跑 `probe`，字段或授权异常时直接说明差在哪，不要绕过。
2. **先说数据再动手**：用户只提到"看看""多少条"时，只跑 `durations`，报条数、时长分布、最短几条。绝不写表。
3. **写表前必须确认条数**：`claim --count N` 不带 `--yes` 只打印待写入清单（含姓名与 open_id），
   把清单给用户，等其确认条数和内容后再加 `--yes` 重跑。用户明确说"直接抢"时才可跳过确认。
   写入的是**人员字段**，值为 `[{"id": "<open_id>"}]`，不会写错人名。
4. **报结果**：写入后必须**分两块逐条列出**——「已写入」哪几条、「没写进去」哪几条及原因
   （已被占用 / 读不到 / 撞车 / 其他失败），并说明「实际写入 N 条、原计划 M 条，没有自动补位」。
   出现**撞车**（写入后回读发现该行已被改成别人）时必须单独说明：哪几行、当前归属谁、建议换一条重领；
   不要只说「失败 N 条」把撞车混过去。
5. **时长未知的不要猜**：这类记录不参与排序，只在结果里提示"有 N 条读不出时长"。

## 安全红线

- 只处理「标注员 / 标注时间 / 标注状态」全空的记录（`--any-state` 时只看标注员），写入前重新回读，任一非空即跳过。
- 写入后轮询回读，按 `open_id` 确认归属，否则记为失败并说明。
- 多维表格没有条件更新，写前复核与批量写入之间隔着一次接口调用（通常 1 秒左右）；保护目标是
  「低概率 + 可核对 + 可撤回」，向用户说明时不要承诺绝对不覆盖。
- 单轮写入条数受 `--count` 与 `max_claims_per_run` 约束，不要擅自调大；`--count`、`--watch` 必须是正整数。
- 不修改字段、视图、表结构；不删除他人内容。
- 撤回只清「当前值仍是本人」的单元格。

## 常用参数

| 参数 | 含义 |
|---|---|
| `--count N` | 要写几条（按时长升序取前 N 条，必须 > 0） |
| `--max N` | 只考虑 N 秒以内的；不传时用配置里的 `max_seconds`（`0` 表示不限） |
| `--row-start N` | 只看第 N 行起（1 起，含该行） |
| `--row-end M` | 只看第 M 行止（含该行）；可与 `--row-start` 组成区间 |
| `--yes` | 真正写入；不加即预演 |
| `--refresh` | 忽略缓存重新探测时长 |
| `--any-state` | 放宽为只按标注员为空筛选 |
| `--watch N` | 每 N 秒重复一轮（守候新任务） |
| `--limit N` | 仅 `durations`：只测体积最小的 N 条，其余不读（省流量） |

## 行范围怎么算（--row-start / --row-end）

- 行号从 **1** 起，**含两端**：`--row-start 100 --row-end 5000` 就是第 100–5000 行。
- 按**数据表当前顺序**计数，等价于「未排序视图从左侧数第几行」；如果表里手动排过序或筛过，
  界面行号会和这个序号不一致，先取消排序/筛选再核对。
- 只给 `--row-start` 表示从该行到末尾，只给 `--row-end` 表示从第 1 行到该行。
- 指定区间时脚本会先读到区间末尾（`--row-end 5000` 只取前 5000 条，不拉全表），再在区间内判空；
  只给 `--row-start` 仍要翻到该行之后。
- 区间只是缩小搜索范围，**不改变**「只处理三字段全空记录」这条红线。
- 输出首行会打印实际区间，例如 `行范围：第 100–5000 条（全表 13449 条）`，据此复核；
  起始行超出总行数会直接提示，不会静默返回 0 条。
- `--row-start` 大于 `--row-end` 等写反的参数会先被拦下。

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
- 只接受 HTTP 206（分段响应）；服务端忽略 Range 返回 200 时立刻中止，不把整片读进内存；
- 多条记录**并行测**（默认 6 路），逐条打印进度，比串行快数倍；
- 结果按 `记录ID:file_token` 缓存，重跑不重复读；**失败不缓存**，下次自动重试；
- 未测出的会汇总原因；默认域名 `open.feishu.cn`，Lark 国际版用 `init --host https://open.larksuite.com`。

## 常见问题

- **一条都没命中**：先跑 `durations` 看真实时长分布，再用 `--max` 放宽或提高 `--count`。
- **`claim` 比以前少了很多条**：多半是配置里 `max_seconds` 在生效（默认 60，`init --max` 设置过会保留）。
  用 `claim --max 0` 或 `init --max 0` 取消上限。
- **大量"时长未知"**：附件可能不是 mp4/mov，或 `moov` 超出尾 512KB 范围（脚本会扩大到 2MB）；
  结果末尾会按原因归类（HTTP 错误 / 未找到 mvhd / 缺少访问令牌 / 服务端忽略 Range）。
  这些记录不会进缓存，下次运行会重新尝试。
- **Lark 国际版报 404 / 401**：媒体域名要用 `init --host https://open.larksuite.com`（或设环境变量
  `FEISHU_VIDEO_PICK_HOST`）。
- **抓不到时长且报令牌缺失**：`LARKSUITE_CLI_USER_ACCESS_TOKEN` 没注入。在 Trae 里启用并授权
  飞书插件，再跑 `probe` 确认（该行应显示「已注入」）。
- **`probe` 说授权异常但能读到字段**：Trae 下凭证由宿主托管，`lark-cli auth status` 会报
  `credentials are provided externally`，属正常；`probe` 已把它识别为「由宿主托管」。
- **独立命令行授权失效**：重新 `lark-cli config init` 扫码。
- **写不进去（批量写入失败）**：多半是缺 `base:record:update` 权限或对该表只有只读权限，
  确认后重新授权再试。
- **看到「撞车提示」**：说明同一行在你写入前后被同事同时认领，当前归属对方（`claim` 会打印「撞车提示」
  并列出具体行与当前值，日志里 `kind=conflict`）。不要重复写同一行，换一条重新认领即可；
  想确认自己写过什么，跑 `rollback` 预演看日志。
