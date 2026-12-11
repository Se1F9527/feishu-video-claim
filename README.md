# 飞书视频附件挑选（feishu-video-pick）

飞书多维表格「视频标注任务」小助手：**量时长 → 挑短视频 → 回写姓名**。

共享表里有几十条未认领的视频任务，每条附件时长不同。这个小工具只读取「标注者」为空的行，
下载附件测量真实时长，按秒数区间或最短优先挑出候选，写入前复核、写入后回读，并把你的名字填进去。
不新增字段、不改视图、不动别人的行。

## 功能

| 动作 | 说明 | 写表 |
|---|---|---|
| `init` | 用表格地址生成配置并校验列名 | 否 |
| `probe` | 字段与授权体检，打印真实字段清单 | 否 |
| **`durations`** | **列出三字段全空的记录并测时长，只读不下载视频** | 否 |
| `stats` | 只读统计：条数、直方图、中位数、分位数、最短 10 条、阈值试算 | 否 |
| `claim` | 按区间或最短优先筛选并回写姓名，默认只预演 | 需 `--yes` |
| `rollback` | 按日志撤回自己写过的内容，只清「值仍是你」的格子 | 需 `--yes` |

两种筛选模式：

- `range`：时长落在 `[min_seconds, max_seconds]` 内才算候选；
- `shortest`：不看上限，直接取最短的 `top_n` 条，`min_seconds` 当地板排除空片。

## 时长怎么测（不下载视频）

`durations` 不下载附件：飞书媒体下载接口支持 HTTP `Range`，只取文件头 128KB 或尾 512KB，
解析 mp4 的 `moov.mvhd`（`duration / timescale`）。

| 方式 | 读取量 | 结果 |
|---|---|---|
| 完整下载 37 条 | 2.36 GB | 精确 |
| **Range 只读元数据** | **约 24 MB** | 与下载解析结果完全一致 |

依赖环境变量 `LARKSUITE_CLI_USER_ACCESS_TOKEN`（飞书插件注入）。缺失时明确报错，
可用 `stats --limit N` 走下载兜底。

```bash
python $SKILL durations              # 三字段全空的记录，按时长升序
python $SKILL durations --max 10     # 额外列出 10 秒内的
python $SKILL durations --limit 10   # 只测体积最小的 10 条
```

## 两条路线

| 路线 | 前提 | 特点 |
|---|---|---|
| **接口版**（`skills/.../scripts/`） | `lark-cli` 授权成功，企业允许应用访问多维表格 | 最稳，可重跑、可守候，写入前复核写入后回读 |
| **油猴脚本**（`userscript/`） | 只需浏览器 + Tampermonkey | 不需要任何企业授权，靠模拟人工操作，依赖页面结构 |

判断方法：跑 `probe`，若报「权限被组织安全策略限制」（错误码 21001），说明企业封了自建应用，
继续申请也没用，直接改走油猴脚本。

## 依赖

- Python 3.9+（只用标准库，不需要 pip install）
- `lark-cli` 在 PATH 上（随飞书 / Lark 客户端的能力插件提供，也可单独安装）
- 可选：`ffprobe`（装了能解析非 mp4/mov 格式，不装则这类附件记为「时长未知」）

技能本身不依赖任何特定客户端：`.trae-plugin/plugin.json` 只是清单包装，真正的能力都在
`skills/feishu-video-pick/`（`SKILL.md` + `scripts/`）里，与宿主无关。

## 安装

三种形态按环境任选：

| 形态 | 适合 | 需要的文件 |
|---|---|---|
| 技能包（最通用） | 任何支持 `SKILL.md` 的 AI 客户端 | `skills/feishu-video-pick/` |
| 插件 | 支持插件清单的客户端（如 Trae） | 整个仓库 |
| 纯命令行 | 不需要 AI 参与 | `skills/feishu-video-pick/scripts/` |

### 方式一：作为技能包（最通用，推荐）

技能的核心是 `skills/feishu-video-pick/SKILL.md`，遵循通用的 Agent Skills 格式（YAML frontmatter
里的 `name` 与 `description`，正文写触发条件、意图映射与执行规程）。把整个
`skills/feishu-video-pick/` 文件夹复制到你所用客户端的技能目录即可：

| 客户端 | 技能目录 |
|---|---|
| Trae | `~/.trae-cn/skills/`（Windows：`C:\Users\<你>\.trae-cn\skills\`） |
| Claude Code | `~/.claude/skills/`，或项目内 `.claude/skills/` |
| 其他 | 按其文档约定的 skills 目录 |

```bash
git clone https://github.com/Se1F9527/feishu-video-claim.git
cp -r feishu-video-claim/skills/feishu-video-pick ~/.trae-cn/skills/   # 换成你的技能目录
```

skill 目录自带脚本，复制过去就能用，不需要额外安装或构建。

### 方式二：作为插件

仓库根目录的 `.trae-plugin/plugin.json` 是插件清单，声明名称、版本、图标与 `skills` 入口。
支持该清单格式的客户端，把整个仓库按它约定的插件目录结构放进去即可，例如 Trae：

```
~/.trae-cn/plugins/<registry>/feishu-video-pick/0.5.0/
```

重启客户端后，插件通过清单注册内置技能，不必再单独复制 skill 文件夹。

清单文件名与目录层级是客户端相关的。换到别的客户端时，优先用方式一；若对方也支持插件打包，
只需按它的规范补一份对应清单，`SKILL.md` 与 `scripts/` 可原样复用。

### 方式三：不作为技能，直接命令行

只要 Python 和 `lark-cli` 就够，clone 下来即可运行：

```bash
git clone https://github.com/Se1F9527/feishu-video-claim.git
cd feishu-video-claim
python skills/feishu-video-pick/scripts/main.py probe
```

## 配置

用 `init` 生成配置，不用手改 JSON：粘贴表格地址、给出姓名即可。

```bash
SKILL=skills/feishu-video-pick/scripts/main.py
python $SKILL init --url "https://xxx.feishu.cn/base/bascnxxxx?table=tblxxxx" --name "你的名字"
```

地址直接取自浏览器地址栏：

```
https://xxx.feishu.cn/base/bascnxxxxxxxxx?table=tblxxxxxxxx
                            ^^^^^^^^^^^^^        ^^^^^^^^^^
```

授权可用时，`init` 会顺带拉取字段清单并校验列名；列名不是默认值时用
`--video <视频列> --annotator <标注者列> --id <任务标识列>` 指定。
之后要改阈值或模式，不必再带地址：

```bash
python $SKILL init --max 10                          # 以后只考虑 10 秒以内的
python $SKILL init --mode range --min 6 --max 10      # 改成 6–10 秒
```

注意：知识库链接（`/wiki/`）里没有 `base_token`，`init` 会明确报错，请复制 `/base/` 开头的地址。

生成的文件在 `~/.feishu-video-claim/config.json`：

```json
{
  "base_token": "bascnxxxx",
  "table_id": "tblxxxx",
  "field_video": "视频附件",
  "field_annotator": "标注者",
  "field_id": "任务序号",
  "claim_name": "你的名字",
  "mode": "range",
  "min_seconds": 8,
  "max_seconds": 12,
  "top_n": 10,
  "max_claims_per_run": 10,
  "keep_videos": false
}
```

## 用法

加载技能后，直接用自然语言说需求，宿主 AI 会按 `SKILL.md` 的意图映射选对应动作：

> 你：飞书那批标注任务，现在空着的视频都多长？
> AI：43 条空行，测出 41 条。中位数 14 秒，最短 4 条是 5.2 / 6.1 / 6.8 / 7.4 秒，8–12 秒命中 7 条。
> 你：抢最短的 3 条。
> AI：准备写入任务 12（5.2s）、27（6.1s）、31（6.8s），写吗？
> 你：写。
> AI：3 条已写入并回读校验通过，日志在 `~/.feishu-video-claim/data/logs/claim_20261211.log`。

> 技能装好后叫「飞书视频附件挑选」，目录名是 `feishu-video-pick`。

也可以直接跑命令（在仓库根目录执行）：

```bash
SKILL=skills/feishu-video-pick/scripts/main.py
python $SKILL probe
python $SKILL stats
python $SKILL stats --min 8 --max 12          # 试算命中数，不写表
python $SKILL claim --count 5                 # 预演：列前 5 条，不写表
python $SKILL claim --count 5 --yes           # 确认写入
python $SKILL claim --mode range --min 6 --max 10 --limit 3 --yes
python $SKILL claim --yes --watch 120         # 守候新任务
python $SKILL rollback                        # 预演撤回
python $SKILL rollback --yes
```

Windows PowerShell 下把 `$SKILL` 换成完整路径并加引号，例如
`python "skills\feishu-video-pick\scripts\main.py" stats`。

## 安全设计

- 只处理「标注者为空」的记录，已被认领的一律跳过；
- 写入前重新回读该行，非空就跳过，绝不覆盖同事已填的名字；
- 写入后立即回读校验，不一致记为失败；
- 单轮写入条数受 `max_claims_per_run` / `--limit` 限制；
- 写表默认只预演，必须显式 `--yes`；
- 日志为 JSONL，`rollback` 只清「当前值仍等于你的名字」的单元格。

## 隐私

仓库里不含任何表格 ID、人名、凭证。真实配置与运行数据都在 `~/.feishu-video-claim/`，
已被 `.gitignore` 兜住。授权凭证由 `lark-cli` 本地保管，本工具不读取也不保存 App Secret。

## 目录结构

```
.trae-plugin/plugin.json          插件清单（客户端相关，方式二才需要）
skills/feishu-video-pick/        技能本体（与客户端无关，方式一/三只需要这一层）
  SKILL.md                        触发词、意图映射、执行规程
  scripts/main.py                 六个动作的入口
  scripts/lib/config.py           配置与数据目录
  scripts/lib/lark.py             lark-cli 调用封装
  scripts/lib/media.py            Range 只读元数据测时长（零下载）
  scripts/lib/duration.py         整包解析兜底（mp4 mvhd + ffprobe）
userscript/feishu-video-claim.user.js  油猴脚本（接口不可用时使用）
tests/test_core.py                本地测试（不需要飞书授权）
config.example.json               配置模板
docs/方案书.md                     设计与验收标准
```

只有 `skills/feishu-video-pick/` 是运行必需；`.trae-plugin/`、`assets/`、`docs/` 都服务于插件打包与文档。

## 油猴脚本

> **实测结论（本环境不适用）**
> 在目标表格上验证过两轮，两条路都不通：
> 1. 表格为**画布渲染**：DOM 中无行、无单元格，连 shadow DOM 也没有（`canvas 2`、语义属性 0 个、`findRows()` 0 行）；
> 2. 数据经 `/im/gateway/` 以 **protobuf 二进制**传输，HTTP 层抓不到记录 JSON，WebSocket 同样是二进制帧。
>
> 本脚本仍适用于「DOM 渲染 + JSON 接口」的普通多维表格，但对上述画布形态无效。
> 这类表格建议走导出文件或官方接口，而不是页面自动化。

接口被企业策略挡住时的替代思路（备查）：

**安装**

1. 浏览器装 [Tampermonkey](https://www.tampermonkey.net/) 扩展；
2. 打开 `userscript/feishu-video-claim.user.js`，Tampermonkey 会提示安装（或复制全文后「添加新脚本」粘贴保存）；
3. 打开多维表格页面，右下角出现「视频任务认领」面板。

**首次使用顺序**

1. 点 **诊断**：把识别到的行数、每列的 `data-field-id`、单元格文字复制出来。
   - 第一次用请把诊断结果贴给我，按你页面真实结构校准列索引；
2. 填姓名，设「附件列 / 标注列 / 标识列」的**列序号**（从 1 开始，默认 3 / 5 / 1）；
3. 点 **扫描**：逐个打开附件读时长，只记录不写表；
4. 勾选「只预览不写入」先看候选清单，确认无误后取消勾选，点 **认领** 真正写入。

**它会做什么**

- 只处理「标注者」列为空的行，非空一律跳过；
- 时长读预览弹窗里 `<video>` 的 `duration`，不解析界面文字；流式视频用 seek 兜底；
- 写入前重新滚动定位该行并复核仍为空，写入后回读校验，不一致记为失败；
- 日志实时显示，存 localStorage（刷新不丢），可一键复制。

**已知限制**

- 列索引依赖表格实际列序，需要按诊断结果校准；
- 飞书前端改版会导致定位失效，届时点「诊断」重新校准；
- 每行要打开一次预览，速度约 2–4 秒/行，几十条需要几分钟；
- 预览打不开或时长读不出的行，跳过并记日志，不猜。

## 测试

只依赖标准库，不需要飞书授权，也不会访问任何表格：

```bash
python -m unittest discover -s tests
```

覆盖 mp4 时长解析、表格地址解析、分页与去重、按记录回读、单元格取值规范化。

## License

MIT
