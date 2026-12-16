# 飞书视频附件挑选（feishu-video-pick）

飞书多维表格「视频标注任务」小助手：**量时长 → 挑短视频 → 写入标注员**。

共享表里有几十条未认领的视频任务，每条附件时长不同。这个小工具只挑出「标注员 / 标注时间 / 标注状态」
全为空的记录，用 HTTP Range **只读元数据**测出视频时长（不下载视频），按时长升序排列，
再按你指定的条数把本人写入「标注员」人员字段。不新增字段、不改视图、不动别人的行。

## 功能

| 动作 | 说明 | 写表 |
|---|---|---|
| `init` | 用表格地址生成配置并校验列名 | 否 |
| `probe` | 字段与授权体检，打印真实字段清单 | 否 |
| **`durations`** | **列出三字段全空的记录并测时长（不下载视频）** | 否 |
| `claim` | 按时长取前 N 条写入标注员，默认只预演 | 需 `--yes` |
| `rollback` | 按日志撤回本人写入（可 `--record` 指定单条），只清「当前值仍是你」的格子，撤回后回读确认 | 需 `--yes` |

## 时长怎么测（不下载视频）

飞书媒体下载接口支持 HTTP `Range`，所以只取文件头 128KB 或尾 512KB，
解析 mp4 的 `moov.mvhd`（`duration / timescale`）即可得到秒数。

| 方式 | 读取量 | 结果 |
|---|---|---|
| 完整下载 37 条 | 2.36 GB | 精确 |
| **Range 只读元数据** | **约 24 MB** | 与整包解析结果完全一致 |

依赖环境变量 `LARKSUITE_CLI_USER_ACCESS_TOKEN`（Trae + 飞书插件环境自动注入）；
缺失时脚本会明确报错，不会退回下载整片。多条记录默认 **6 路并发**读取，逐条打印进度；
未测出的条目会在结果末尾按原因归类，且**失败不写入缓存**，下次运行会自动重试（成功的才缓存）。
服务端若忽略 `Range` 返回 200，脚本会立即中止，避免把整片视频读进内存。

```bash
python $SKILL durations              # 三字段全空的记录，按时长升序
python $SKILL durations --max 10     # 额外列出 10 秒内的
python $SKILL durations --limit 10   # 只对体积最小的 10 条真正发请求
python $SKILL durations --row-start 100 --row-end 5000   # 只看第 100–5000 行
```

## 依赖与授权

| 组件 | 用途 | 说明 |
|---|---|---|
| Python 3.9+ | 运行脚本 | 只用标准库，不需要 `pip install` |
| **飞书 / Lark 官方插件** | 提供 `lark-cli`、托管凭证、注入媒体令牌 | Trae 内置 `trae-remote-official:lark`；独立使用时装单机版 `lark-cli` |
| 目标多维表格的编辑权限 | 写入「标注员」人员字段 | 只读权限只能跑 `durations`，写不进去 |

**所需 scope**

| scope | 何时需要 |
|---|---|
| `wiki:node:retrieve` | 表格地址是 `/wiki/` 链接，需要解析出 base_token |
| `base:field:read` | `init` 校验列名、`probe` 体检 |
| `base:record:read` | 读记录、写前复核、Range 读附件元数据 |
| `base:record:update` | `claim` 写入、`rollback` 撤回 |

只跑 `durations`（只看时长）时不需要 `base:record:update`。

**两种授权路径**

- **在 Trae 里**：首次使用飞书能力时客户端弹出授权，授权后凭证由客户端托管。
  此时 `lark-cli auth status` 会返回 `"credentials are provided externally"`，**这是正常的**，
  表示凭证由宿主提供；`probe` 会显示「由宿主托管」，可继续使用。
- **独立命令行**：`lark-cli config init` 扫码登录，权限等于你本人账号。

**媒体读取令牌**

Range 读视频头尾依赖环境变量 `LARKSUITE_CLI_USER_ACCESS_TOKEN`，由飞书插件自动注入：

- `probe` 会显示「已注入 / 未注入」；
- 未注入时 `durations` / `claim` 会明确报「缺少访问令牌」，**不会**退回去下载整片；
- 修复方式只有启用并授权飞书插件后重跑，纯命令行下无法替代。

技能本身不依赖任何特定客户端：`.trae-plugin/plugin.json` 只是清单包装，真正的能力都在
`skills/feishu-video-pick/`（`SKILL.md` + `scripts/`）里，与宿主无关。

## 安装

三种形态按环境任选：

| 形态 | 适合 | 需要的文件 |
|---|---|---|
| 技能包（最通用） | 任何支持 `SKILL.md` 的 AI 客户端 | `skills/feishu-video-pick/` |
| 插件 | 支持插件清单的客户端（如 Trae） | 整个仓库 |
| 纯命令行 | 不需要 AI 参与 | `skills/feishu-video-pick/scripts/` |

### 方式零：一条命令安装（推荐给他人分发）

仓库自带安装脚本，会把文件复制到对应目录并立刻自检能否运行：

```powershell
# Windows（PowerShell）
git clone https://github.com/Se1F9527/feishu-video-claim.git
cd feishu-video-claim
powershell -ExecutionPolicy Bypass -File install.ps1              # 技能包（默认）
powershell -ExecutionPolicy Bypass -File install.ps1 -Plugin      # 本地插件形态
```

```bash
# macOS / Linux
git clone https://github.com/Se1F9527/feishu-video-claim.git
cd feishu-video-claim
./install.sh              # 技能包（默认）
./install.sh --plugin     # 本地插件形态
```

- 也支持 `-Target <目录>` / `--target <目录>` 指定技能目录；
- Windows 下双击 `install.cmd` 等同默认安装；
- 只复制文件、不删除任何东西，可重复执行（覆盖同名文件）；
- 脚本会检查 Python 3.9+、提示 `lark-cli` 是否在 PATH，并运行一次 `--help` 自检；
- 装完仍需**每人自己**做两件事：授权飞书插件、用自己的表格地址跑一次 `init`（见下）。

安装完成后重启客户端，然后直接说「飞书那批标注任务，空着的视频都多长」即可触发技能。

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

### 方式二：作为本地插件（已验证）

仓库根目录的 `.trae-plugin/plugin.json` 是插件清单，声明名称、版本、图标与 `skills` 入口。
把整个仓库复制到本地插件目录，按 `<来源>/<插件名>/<版本>/` 组织，例如 Trae：

```bash
git clone https://github.com/Se1F9527/feishu-video-claim.git
VERSION=$(grep -m1 '"version"' feishu-video-claim/.trae-plugin/plugin.json | sed -E 's/.*"([0-9.]+)".*/\1/')
mkdir -p ~/.trae-cn/plugins/local/feishu-video-pick/$VERSION
cp -r feishu-video-claim/* ~/.trae-cn/plugins/local/feishu-video-pick/$VERSION/
```

Windows 下目标路径是 `C:\Users\<你>\.trae-cn\plugins\local\feishu-video-pick\<版本>\`。
升级时换成新版本号的目录，旧版本目录删掉，避免同一技能被注册两次。
（用 `install.ps1 -Plugin` / `install.sh --plugin` 会自动按版本号建目录。）

**完全退出客户端再启动**（不是关窗口，插件只在启动时扫描）。

> **实测说明**：Trae 会扫描 `plugins\` 下的本地目录并注册其中的技能，技能前缀为 `local:<插件名>`。
> 但它**不会出现在插件市场列表**里——那个列表只显示市场同步来源的插件，看不到本地插件是正常现象。

验证是否生效：直接说「这些视频都多长」应能触发本技能；或运行 `probe` 确认脚本路径为
`...\plugins\local\feishu-video-pick\<版本>\skills\feishu-video-pick\scripts\main.py`。

清单文件名与目录层级是客户端相关的。换到别的客户端时优先用方式一；若对方也支持插件打包，
只需按它的规范补一份清单，`SKILL.md` 与 `scripts/` 可原样复用。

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
`--video <视频列> --annotator <标注员列> --time <标注时间列> --status <标注状态列> --id <任务标识列>` 指定。
`--id` 只用于显示，表里没有该列时只提醒、不阻止保存。之后要改阈值不必再带地址：

```bash
python $SKILL init --max 10     # 以后 claim/durations 默认只考虑 10 秒以内（0 表示不限）
python $SKILL init --limit 5    # 以后每轮最多写 5 条（claim 的 --count 超过它就按 5 条执行）
python $SKILL init --host https://open.larksuite.com   # Lark 国际版媒体域名
```

注意：知识库链接（`/wiki/`）里没有 `base_token`，`init` 会明确报错，请复制 `/base/` 开头的地址。

生成的文件在 `~/.feishu-video-claim/config.json`（根目录可用环境变量 `FEISHU_VIDEO_CLAIM_HOME` 覆盖，
配置、日志、缓存、报表都跟着走）：

```json
{
  "base_token": "bascnxxxx",
  "table_id": "tblxxxx",
  "field_video": "视频附件",
  "field_annotator": "标注员",
  "field_time": "标注时间",
  "field_status": "标注状态",
  "field_id": "文本",
  "claim_name": "你的名字",
  "open_id": "",
  "media_host": "",
  "max_seconds": 60,
  "max_claims_per_run": 10
}
```

`max_seconds` 是 `claim` / `durations` 的默认时长上限，`0` 表示不限；命令行 `--max` 覆盖它。
`media_host` 留空时用 `https://open.feishu.cn`，Lark 国际版填 `https://open.larksuite.com`。
`max_claims_per_run` 是单轮写入的硬上限：`claim` 实际只写 `min(--count, max_claims_per_run)` 条，
超过时会先提示、再按上限执行。

手改配置也不容易踩坑：`"max_claims_per_run": "10"` 这类字符串会转成数字，非数字或非正数退回默认值并给提醒；
`config.json` 不是合法 JSON 时只打印一句可读提示（含文件路径）后退出，不会抛 traceback。
配置与时长缓存都是原子写（临时文件 + rename），写到一半中断不会留下坏 JSON。
`open_id` 每次运行都会与当前授权账号比对，换账号后自动刷新并提示；`claim_name` 与账号姓名不一致时只提醒、不阻断。

### 体检输出什么（probe）

`probe` 是只读体检，确认「字段找得到 + 授权能读」：

- lark-cli 路径、授权状态（凭证由宿主托管时显示「由宿主托管」）、媒体令牌「已注入 / 未注入」；
- 字段清单，每行是 `名称｜类型｜field_id`，类型用飞书字段类型的中文名（附件 / 人员 / 日期 / 单选 …），
  并标出 `<- 视频列`、`<- 标注者列`；
- 当前账号的 `open_id` 与姓名（与配置不一致会自动刷新保存）；`claim_name` 对不上只提醒；
- 样本记录条数、附件数与标注者取值。

注意：`probe` 只验证**读**权限（`base:field:read`、`base:record:read`）。写权限
（`base:record:update`）要等 `claim --yes` 才会暴露，所以「体检通过」不等于一定能写入；
要确认写权限，用 `claim --count 1` 预演后再 `--yes` 试一条最稳。

## 用法

加载技能后，直接用自然语言说需求，宿主 AI 会按 `SKILL.md` 的意图映射选对应动作：

> 你：飞书那批标注任务，现在空着的视频都多长？
> AI：43 条空行，测出 41 条。中位数 14 秒，最短 4 条是 5.2 / 6.1 / 6.8 / 7.4 秒，8–12 秒命中 7 条。
> 你：抢最短的 3 条。
> AI：准备写入任务 12（5.2s）、27（6.1s）、31（6.8s），写吗？
> 你：写。
> AI：成功 3 条｜跳过 0 条｜失败 0 条
> 已写入：任务 12（5.2s）、27（6.1s）、31（6.8s）；没有漏写。日志在 `~/.feishu-video-claim/data/logs/claim_20261211.log`。

> 技能装好后叫「飞书视频附件挑选」，目录名是 `feishu-video-pick`。

也可以直接跑命令（在仓库根目录执行）：

```bash
SKILL=skills/feishu-video-pick/scripts/main.py
python $SKILL probe
python $SKILL durations                      # 三字段全空 → 按时长升序
python $SKILL claim --count 5                 # 预演：列前 5 条，不写表
python $SKILL claim --count 5 --yes           # 确认写入
python $SKILL claim --count 3 --max 10 --yes  # 只拿 10 秒内的前 3 条
python $SKILL claim --count 5 --row-start 100 --row-end 5000 --max 10   # 只在第 100–5000 行里挑
python $SKILL rollback                        # 预演撤回（逐条列出 label｜record_id｜时长）
python $SKILL rollback --yes
python $SKILL rollback --record recXXXX --yes # 只撤回指定记录，可重复 --record 选多条
```

`--record` 里若有记录不在日志中，其余记录照常撤回，但命令会以非 0 退出并明确列出缺失的 `record_id`。

Windows PowerShell 下把 `$SKILL` 换成完整路径并加引号，例如
`python "skills\feishu-video-pick\scripts\main.py" durations`。

### 只看某几行（--row-start / --row-end）

表很大、只想看一段时，用行范围先缩小搜索范围，再叠 `--max` 筛时长：

```bash
python $SKILL durations --row-start 100 --row-end 5000 --max 10   # 第 100–5000 行里 10 秒内的
python $SKILL claim --count 3 --row-start 100 --row-end 5000 --max 10        # 预演
python $SKILL claim --count 3 --row-start 100 --row-end 5000 --max 10 --yes  # 写入
```

- 行号从 **1** 起、**含两端**；只给 `--row-start` 表示到末尾，只给 `--row-end` 表示从第 1 行开始。
- 按**数据表当前顺序**计数，等价于「未排序视图中从左侧数第几行」。界面手动排过序或开过筛选时，
  显示的序号会和它对不上，先取消排序/筛选再核对。
- 指定区间时脚本读到区间末尾就停（`--row-end 5000` 不会拉全表），再在区间内判空。
- 区间只缩小范围，**不改变**「只处理三字段全空记录」这条红线。
- 运行首行会打印实际区间，例如 `行范围：第 100–5000 条（全表 13449 条）`，可据此复核。

### 写入结果长什么样

`claim --yes` 结束后固定分三块输出：总览、**已写入**逐条、**没写进去**逐条（附原因）；
批量写入接口整体报错时会再多一块「状态未确认」。

```
成功 3 条｜跳过 2 条（已被占用 2、读不到 0）｜失败 0 条（撞车 0、其他 0）

== 已写入（3 条）==
  任务A：3.67s
  任务B：7.63s
  任务C：7.72s

== 没写进去 ==
  任务D：已被占用：标注员=张三
  任务E：已被占用：标注员=李四
  本次实际写入 3 条（原计划 5 条），没有自动换人补位；想换别的条目就重新跑 durations / claim。

  提示：2 条是被别人先认领（写前复核就发现），不是写入失败。
```

- **已写入**：回读确认归属你的行（按 `open_id`），带时长，方便直接核对；
- **没写进去**：四类原因——`已被占用`（写前复核发现别人先抢，会给出占用者姓名）、
  `回读不到`、`回读不一致`（撞车，写后被别人顶替）、`写入后仍未生效` / `批量写入失败`；
- **不会自动补位**：原计划 5 条、2 条写不进去，就只写 3 条，不会拿第 6、7 短的凑数；
- 预演（不加 `--yes`）只打印「待写入清单」，那只是当时快照，不代表写入结果。

批量写入接口整体报错时会多一块「状态未确认」：脚本补一次只读回读，回读看到你的 `open_id` 的进「已写入」，
看不到的列进「状态未确认」并给出 `record_id`——这类行可能没写进去，也可能还没生效，请到表里核对后
再决定是否重跑，**不要直接重跑 `claim`**（可能重复写入）。未确认的行不会在「没写进去」里重复列一次，
总览里的「其他」也不含未确认。

```
批量写入失败：lark-cli 失败：base +record-batch-update｜…

成功 1 条｜跳过 0 条（已被占用 0、读不到 0）｜失败 2 条（撞车 0、其他 0、未确认 2）

== 已写入（1 条）==
  任务A：3.67s
  说明：批量写入接口报错，以上是事后回读确认已写入的条目。

== 没写进去 ==
  本次实际写入 1 条（原计划 3 条），没有自动换人补位；想换别的条目就重新跑 durations / claim。

== 状态未确认（2 条）==
  任务B｜recXXXX
  任务C｜recYYYY
  说明：批量写入接口报错，回读也没看到你的名字——可能没写进去，也可能还没生效。
```

## 安全设计

- 只处理「标注员 / 标注时间 / 标注状态」全空的记录（`--any-state` 时只看标注员），任一非空即跳过；
  服务端筛选、行区间本地筛选、写前复核共用同一个判空口径（`is_blank`：文本为空且不含人员 id）；
- 写入前重新回读该行字段，已有值就跳过，尽量不覆盖同事已填的内容；
- 写入后轮询回读（最多 6 次），按 `open_id` 确认已归属本人，否则记为失败；
- 写入的是**人员字段** `[{"id": "<open_id>"}]`，不会写错人名；`open_id` 每次与当前账号比对，换账号自动刷新；
- 单轮写入条数 = `min(--count, max_claims_per_run)`（上限默认 10，`init --limit` 调整）：
  `--count`、`--watch`、`--limit` 必须是正整数，`--max` 只接受有限非负数（负数、`nan`、`inf` 直接报错，`0` 才表示不限）；
- 批量写入失败时补一次只读回读，区分「已写入 / 未确认」，不把未知当成功；
- 写表默认只预演，必须显式 `--yes`；
- 日志为 JSONL，`rollback` 只清「当前值仍是本人」的单元格，撤回后同样回读确认，
  并可用 `--record` 精确到单条或多条；回读接口报错时提示「撤回请求已发出、确认失败」并记 `verified=false`；
  `--record` 里的记录不在日志时，能撤的照常撤，但退出码非 0 并列出缺失项。

写入结果逐条可见：成功的进「已写入」、失败的进「没写进去」，并按**已被占用**（写前发现有人先抢）、
**读不到**、**撞车**（写后回读发现被改成别人）、**其他失败**分类统计。出现撞车时单独打印「撞车提示」，
列出具体行与当前归属，日志里 `kind=conflict`，方便集中放任务时快速判断是不是抢重了。

> 关于并发：多维表格没有条件更新（compare-and-set），「写前复核」和「批量写入」之间隔着一次接口调用
> （通常 1 秒左右），极小概率与同事同时写到同一行。因此这里的保护是**降低概率 + 事后可核对**
> （失败入日志、`rollback` 可撤回），而不是绝对互斥。

## 隐私

仓库里不含任何表格 ID、人名、凭证。真实配置与运行数据都在 `~/.feishu-video-claim/`
（可用环境变量 `FEISHU_VIDEO_CLAIM_HOME` 指到别处），已被 `.gitignore` 兜住。
授权凭证由 `lark-cli` 本地保管，本工具不读取也不保存 App Secret。

## 目录结构

```
install.ps1                       一键安装（Windows，技能包 / -Plugin 插件）
install.sh                        一键安装（macOS / Linux，--plugin 插件）
install.cmd                       Windows 双击入口
.trae-plugin/plugin.json          插件清单（客户端相关，方式二才需要）
skills/feishu-video-pick/        技能本体（与客户端无关，方式一/三只需要这一层）
  SKILL.md                        触发词、意图映射、执行规程
  scripts/main.py                 五个动作的入口
  scripts/lib/config.py           配置与数据目录
  scripts/lib/lark.py             lark-cli 调用封装
  scripts/lib/media.py            Range 只读元数据测时长（零下载）
tests/test_core.py                本地测试（不需要飞书授权）
config.example.json               配置模板
```

只有 `skills/feishu-video-pick/` 是运行必需；`.trae-plugin/`、`assets/` 服务于插件打包。

## 测试

只依赖标准库，不需要飞书授权，也不会访问任何表格：

```bash
python -m unittest discover -s tests
```

覆盖 `mvhd` 解析（Range 方案的核心）、表格地址解析、分页与去重、按记录回读、单元格取值规范化，
以及配置类型转换与损坏兜底、统一判空口径、单轮写入条数上限。

## License

MIT
