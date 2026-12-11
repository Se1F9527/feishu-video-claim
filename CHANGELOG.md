# CHANGELOG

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
