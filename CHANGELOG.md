# CHANGELOG

## 0.7.2

### 修复（按代码审查逐条）

- **配置里的时长上限真正生效**：`claim` / `durations` 未传 `--max` 时使用 `config.max_seconds`
  （`0` 表示不限），此前 `init --max` 只是写配置、从不参与筛选。
- **`--watch` 不再提前退出**：某一轮没有可写记录时继续等待下一轮，而不是 `return 0`。
- **失败时长不再永久缓存**：只缓存测成功的记录；命中缓存也要求 `duration` 非空，
  网络抖动过的条目下次会自动重测，不必手动 `--refresh`。
- **`claim --any-state` 口径一致**：写前复核也只看「标注员」是否为空，不再因标注时间/状态非空而跳掉
  预演清单里的行。
- **Range 只接受 206**：服务端/代理忽略 Range 返回 200 时立即中止并报错，
  避免把整片视频读进内存（有单测覆盖：200 时不会读响应体）。
- **行范围提示准确**：`--row-end 5000` 只读前 5000 条时显示「已读取前 5000 条」，不再冒充「全表」。
- **分页优先用 `next_offset`**：清单里有 `next_offset` 就按它推进，取不到才按本页条数累加。
- **换表更友好**：`init` 新增 `--time` / `--status`；任务标识列不存在时只提醒（用记录 ID 当标签），
  不再拒绝保存；视频列、标注员列仍严格校验。
- **参数校验**：`--count`、`--watch`、`--limit` 必须大于 0；`--count -1` 不会再变成「除最后一条全选」。
- **可读性**：写入回读里 `if open_id in ids or (ids and open_id not in ids)` 简化为 `if ids:`。

### 新增

- **Lark 国际版支持**：`init --host https://open.larksuite.com`（或环境变量 `FEISHU_VIDEO_PICK_HOST`），
  此前媒体域名硬编码 `open.feishu.cn`，Lark 租户会 401/404。

### 文档

- 修正配置示例（去掉 0.6.0 已删除的 `mode` / `min_seconds` / `top_n` / `keep_videos`，
  字段名改回 `标注员` / `文本`），删除不存在的 `init --mode/--min` 示例。
- 安全说明改为「低概率窗口 + 失败入日志 + 可撤回」，不再承诺绝对不覆盖并发写入。
- 删除失效的 `--download` 兜底提示与死代码 `lark.download_attachment`。

## 0.7.1

### 新增

- **一键安装脚本**：`install.ps1`、`install.sh`、`install.cmd`。
  - 默认装成技能包（`~/.trae-cn/skills/feishu-video-pick`），`-Plugin` / `--plugin` 装成本地插件（按版本号建目录）；
  - 支持 `-Target` / `--target` 指定技能目录；
  - 自动检查 Python 3.9+、提示 `lark-cli` 是否在 PATH，装完运行一次 `--help` 自检；
  - 只复制文件、不删除任何东西，可重复执行。
- README 新增「方式零：一条命令安装」，说明分发给他人的步骤与接收方仍需自己完成的两件事
  （授权飞书插件、用自己的表格地址跑 `init`）。

## 0.7.0

### 新增与优化

- **并行测时长**：`durations` / `claim` 默认 6 路并发读元数据，逐条打印进度，多条目时明显更快。
- **`--limit` 真正省流量**：以前先测完全部再按体积截断；现在只对体积最小的 N 条发请求，
  其余标记「未测（超出体积前 N 条）」。
- **行区间更省事**：`--row-end 5000` 只读到第 5000 条就停，不再拉全表；
  起始行超出总行数、`--row-start` 大于 `--row-end` 都会先拦下并说明。
- **`probe` 体检更完整**：显示 `LARKSUITE_CLI_USER_ACCESS_TOKEN` 是否注入、当前用户 open_id、
  时长缓存条数；Trae 托管凭证（`credentials are provided externally`）不再误报为「未授权」。
- **open_id 缓存**：首次取到后写回配置，后续 `claim` / `rollback` 不再额外调接口。
- **未测出原因归类**：结果末尾按 HTTP 错误 / 未找到 mvhd / 缺少令牌等汇总，便于定位。

### 文档

- 新增「依赖与授权」章节：必需的 Trae 飞书插件、`lark-cli`、Python 版本、所需 scope
  （`wiki:node:retrieve`、`base:field:read`、`base:record:read`、`base:record:update`）、
  媒体令牌来源，以及 Trae 托管凭证与独立命令行扫码两种授权路径的差别。

## 0.6.2

### 新增

- `durations` 与 `claim` 支持行范围：`--row-start N` / `--row-end M`，按数据表当前顺序截取
  第 N–M 条（1 起、含两端），区间内仍只挑「标注员 / 标注时间 / 标注状态」全空的记录。
  - 只给 `--row-start` 表示到末尾，只给 `--row-end` 表示从第 1 行开始；
  - 输出首行打印实际区间，便于和界面行号复核；
  - 指定区间时先拉全表再本地判空，未指定时仍走服务端 `filter-json`。

## 0.6.1

### 文档

- 实测确认「作为本地插件」可行：把仓库复制到 `~/.trae-cn/plugins/local/<插件名>/<版本>/` 后重启，
  Trae 会扫描并注册其中的技能（前缀 `local:<插件名>`）。
  该插件**不会出现在插件市场列表**，属正常现象，README 已写明验证方法。

## 0.6.0

### 精简：只保留 Range 只读元数据方案

按要求删除其余实现，仓库只保留一条测时长路径：

- 删除油猴脚本 `userscript/`（画布渲染下不可用）；
- 删除整包解析模块 `lib/duration.py`（mp4 全文件解析 + ffprobe 兜底）；
- 删除 `stats` 子命令及其下载测时长链路（`collect_targets`、`write_report`、直方图与分位数试算）；
- 删除 `docs/方案书.md`（描述的是已废弃的多路线设计）；
- 移除配置项 `keep_videos`、`min_seconds`，参数统一为 `--count` / `--max`。

保留的五个动作：`init`、`probe`、`durations`、`claim`、`rollback`。
时长一律由 `lib/media.py` 通过 HTTP Range 读取 `moov.mvhd`，单条约 0.5–0.6MB，不下载视频。

## 0.5.0

### 更名

- 技能更名为**飞书视频附件挑选**，目录 `skills/feishu-video-pick/`，命令名 `feishu-video-pick`。
  数据目录仍是 `~/.feishu-video-claim/`，升级后无需迁移配置。

### 修复

- `rollback` 适配人员字段：按 `open_id` 判断归属（原来按姓名字符串比较，对 user 字段永远判不中），
  只清「当前值仍是本人」的单元格。
- `claim` 写入后轮询回读（最多 6 次、间隔 2.5 秒），修掉多维表格异步生效导致的误判失败。

## 0.4.0

### 新增

- `durations` 子命令：列出「标注员 / 标注时间 / 标注状态」全为空的记录，并测出视频时长。
  - **不下载视频**：用 HTTP Range 只取文件头 128KB 或尾 512KB，解析 mp4 的 `moov.mvhd`
    （`duration / timescale`），单条约 0.5–0.6MB；37 条约 24MB，而整包下载要 2.36GB。
  - 需要 `LARKSUITE_CLI_USER_ACCESS_TOKEN`（飞书插件注入）；缺失时明确报错，并提示改用下载兜底。
  - 结果按 `记录ID:file_token` 缓存；输出按时长升序，并写出 `data/reports/durations.csv`。
  - 参数：`--any-state`（只按标注员为空筛）、`--limit`（只测体积最小的 N 条）、`--max`（列出 N 秒内的）。

### 变更

- `claim` 改为复用 Range 测时长（零下载），并新增 `--count N` 显式指定写入条数；
  写入目标改为**人员字段** `[{"id": open_id}]`，写前复核三字段全空、写后按 open_id 回读。
- 配置默认值按真实表格校准：`标注员`（人员字段）、`标注时间`、`标注状态`、`文本`。
- `init` 支持知识库链接：自己解析不出 token 时回退到 `base +url-resolve`。
- `list_records` 支持服务端 `--filter-json` 下推，并新增 `max_pages`，避免 limit 很小时反复翻页。

### 经验记录

- 该表为**画布渲染**：DOM 无行/单元格、无开放 shadow 宿主，页面脚本无法定位目标。
- 数据经 `/im/gateway/` **protobuf** 传输，抓 HTTP 拿不到记录 JSON。
- 附件 `size` 与时长相关性仅 ρ≈0.61（16MB 的片子 19 秒、281MB 的 26 秒），**不能代替时长**。

## 0.3.2

### 新增

- `userscript/feishu-video-claim.user.js`：油猴脚本版本，供企业安全策略禁止第三方接口时使用。
  - 纯前端模拟操作，不调用开放平台接口，不需要任何企业授权；
  - 内置「诊断」按钮，输出真实行/列结构与 `data-field-id`，用于校准列索引而不是盲猜选择器；
  - 扫描与写入分两段：先量完全部空行时长，再统一写入，压缩误覆盖的时间窗；
  - 时长读 `<video>.duration`，流式视频用 seek 兜底，不解析界面文字；
  - 写入前重新定位并复核该行仍为空，写入后回读校验，不一致记为失败；
  - 日志实时显示并存 localStorage，支持一键复制、暂停、只预览不写入。

### 说明

- 接口路线（`skills/`）保持原样；两条路线并存，`probe` 报 21001 时改走油猴。

## 0.1.1

### 新增

- `init`：粘贴多维表格地址并给出姓名即可生成配置，不必手改 JSON；授权可用时顺带拉取字段清单、校验列名。
  已配置过表格后再改阈值/模式时无需重复提供地址。

### 修复

- 分页：记录列表在「清单不可读且接口对任何 offset 都返回同一页」的情况下，原先会空转并收集重复记录，
  现在按 `record_id` 去重，并在没有新记录时立即停止；最后一页的记录也能正确并入结果。
- 临时目录：读取记录产生的中间文件现在用完即删。
- 回读：`+record-get` 按 100 条分批，避免一次带过多记录 ID。
- 日志：批量写入整体失败时，原先不记日志；现在逐条记录「是否落库未确认」，便于事后核对。

### 变更

- `stats` 的「最短优先」一行改为直接列出会取到的条数与时长跨度，不再给出含义不明的候选数。
- 未完成授权时，报错压缩为一行（保留 CLI 的 message 与 hint），不再输出整段原始 JSON。
- 技能定位为与客户端无关的技能包：`skills/feishu-video-claim/` 是运行必需的全部内容，
  `.trae-plugin/` 只是其中一种打包方式。

### 测试

- 新增 `tests/`（仅标准库 unittest，21 项）：mp4 `mvhd` 时长解析、表格地址解析、分页行为、回读、单元格取值规范化。
  运行：`python -m unittest discover -s tests`

## 0.1.0

首个版本。

- `probe`：字段与授权体检，列出真实字段名与类型，校验配置项；
- `stats`：只读统计未标注行的视频时长，输出直方图、分位数、最短 10 条与阈值试算；
- `claim`：`range` / `shortest` 两种筛选模式，默认只预演，`--yes` 才写表；
- 写入安全：写前复核仍为空、写后回读校验，任何不通过即跳过；
- `rollback`：按 JSONL 日志撤回，只清「当前值仍等于姓名」的单元格；
- 时长解析：纯 Python 解析 mp4/mov 的 `moov.mvhd`，非 mp4 格式回落 `ffprobe`；
- 缓存：按 `record_id:file_token` 缓存时长，避免重复下载；
- 打包：`.trae-plugin/plugin.json` + 自包含 skill（含脚本），支持插件与单 skill 两种安装。
