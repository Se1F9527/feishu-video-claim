# feishu-video-claim

飞书多维表格「视频标注任务」小助手：**量时长 → 挑短视频 → 回写姓名**。

共享表里有几十条未认领的视频任务，每条附件时长不同。这个小工具只读取「标注者」为空的行，
下载附件测量真实时长，按秒数区间或最短优先挑出候选，写入前复核、写入后回读，并把你的名字填进去。
不新增字段、不改视图、不动别人的行。

## 功能

| 动作 | 说明 | 写表 |
|---|---|---|
| `probe` | 字段与授权体检，打印真实字段清单 | 否 |
| `stats` | 只读统计：条数、直方图、中位数、分位数、最短 10 条、阈值试算 | 否 |
| `claim` | 按区间或最短优先筛选并回写姓名，默认只预演 | 需 `--yes` |
| `rollback` | 按日志撤回自己写过的内容，只清「值仍是你」的格子 | 需 `--yes` |

两种筛选模式：

- `range`：时长落在 `[min_seconds, max_seconds]` 内才算候选；
- `shortest`：不看上限，直接取最短的 `top_n` 条，`min_seconds` 当地板排除空片。

## 依赖

- Python 3.9+（只用标准库，不需要 pip install）
- 已安装并启用 **飞书 / Lark 插件**，`lark-cli` 在 PATH 上
- 可选：`ffprobe`（装了能解析非 mp4/mov 格式，不装则这类附件记为「时长未知」）

## 安装

**方式一：作为插件**

把本仓库放进 Trae 插件目录，按 `<registry>/<plugin>/<version>/` 结构组织：

```
~/.trae-cn/plugins/<registry>/feishu-video-claim/0.1.0/
```

然后重启 Trae，插件会通过 `.trae-plugin/plugin.json` 注册 `skills/feishu-video-claim`。

**方式二：作为单个 skill（最省事）**

```bash
git clone https://github.com/Se1F9527/-.git feishu-video-claim
cp -r feishu-video-claim/skills/feishu-video-claim ~/.trae-cn/skills/
```

Windows 下直接把 `skills\feishu-video-claim` 整个文件夹复制到 `C:\Users\<你>\.trae-cn\skills\` 即可。
skill 目录自带脚本，复制过去就能用。

## 配置

首次运行会自动生成 `~/.feishu-video-claim/config.json`：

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

`base_token` 与 `table_id` 从表格地址取：

```
https://xxx.feishu.cn/base/bascnxxxxxxxxx?table=tblxxxxxxxx
                            ^^^^^^^^^^^^^        ^^^^^^^^^^
```

字段名照抄表头即可，不确定就先跑 `probe` 看真实字段清单。

## 用法

装好后直接用自然语言说需求，AI 会选对应动作：

> 你：飞书那批标注任务，现在空着的视频都多长？
> AI：43 条空行，测出 41 条。中位数 14 秒，最短 4 条是 5.2 / 6.1 / 6.8 / 7.4 秒，8–12 秒命中 7 条。
> 你：抢最短的 3 条。
> AI：准备写入任务 12（5.2s）、27（6.1s）、31（6.8s），写吗？
> 你：写。
> AI：3 条已写入并回读校验通过，日志在 `~/.feishu-video-claim/data/logs/claim_20261211.log`。

也可以直接跑命令：

```bash
python scripts/main.py probe
python scripts/main.py stats
python scripts/main.py stats --min 8 --max 12          # 试算命中数，不写表
python scripts/main.py claim --mode shortest --top-n 5 # 预演，不写表
python scripts/main.py claim --mode shortest --top-n 5 --yes
python scripts/main.py claim --mode range --min 6 --max 10 --limit 3 --yes
python scripts/main.py claim --yes --watch 120         # 守候新任务
python scripts/main.py rollback                        # 预演撤回
python scripts/main.py rollback --yes
```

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
.trae-plugin/plugin.json          插件清单
skills/feishu-video-claim/
  SKILL.md                        触发词、意图映射、执行规程
  scripts/main.py                 四个动作的入口
  scripts/lib/config.py           配置与数据目录
  scripts/lib/lark.py             lark-cli 调用封装
  scripts/lib/duration.py         时长解析（mp4 mvhd + ffprobe 兜底）
config.example.json               配置模板
docs/方案书.md                     设计与验收标准
```

## License

MIT
