#!/usr/bin/env bash
# 飞书视频附件挑选：一键安装（macOS / Linux）
#
# 用法：
#   ./install.sh                    # 装成技能包：~/.trae-cn/skills/feishu-video-pick
#   ./install.sh --plugin           # 装成本地插件：~/.trae-cn/plugins/local/feishu-video-pick/<版本>/
#   ./install.sh --target DIR       # 装到指定技能目录
#   TRAE_SKILLS_DIR=DIR ./install.sh
#
# 只复制文件，不删除任何东西，可重复执行（覆盖同名文件）。

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_SOURCE="$REPO_DIR/skills/feishu-video-pick"
TARGET="${TRAE_SKILLS_DIR:-$HOME/.trae-cn/skills}"
PLUGIN_ROOT="${TRAE_PLUGIN_ROOT:-$HOME/.trae-cn/plugins/local}"
MODE="skill"

while [ $# -gt 0 ]; do
  case "$1" in
    --plugin) MODE="plugin"; shift ;;
    --target) TARGET="$2"; shift 2 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "未知参数：$1（可用：--plugin / --target DIR）" >&2; exit 2 ;;
  esac
done

if [ ! -f "$SKILL_SOURCE/SKILL.md" ]; then
  echo "没找到技能源目录：$SKILL_SOURCE（请在仓库根目录运行本脚本）" >&2
  exit 1
fi

find_python() {
  for name in python3 python; do
    if command -v "$name" >/dev/null 2>&1; then
      if "$name" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
        echo "$name"
        return 0
      fi
    fi
  done
  return 1
}

if ! PYTHON="$(find_python)"; then
  echo "没找到 Python 3.9+。请先安装 Python 后重试。" >&2
  exit 1
fi
echo "Python：$(command -v "$PYTHON")（$("$PYTHON" -c 'import sys;print("%d.%d" % sys.version_info[:2])')）"

if command -v lark-cli >/dev/null 2>&1; then
  echo "lark-cli：$(command -v lark-cli)"
else
  echo "lark-cli：未找到（装好文件后启用飞书/Lark 插件即可，不影响安装）"
fi

if [ "$MODE" = "plugin" ]; then
  VERSION="$(grep -m1 '"version"' "$REPO_DIR/.trae-plugin/plugin.json" | sed -E 's/.*"version"[[:space:]]*:[[:space:]]*"([^"]+)".*/\1/')"
  INSTALL_DIR="$PLUGIN_ROOT/feishu-video-pick/$VERSION"
  mkdir -p "$INSTALL_DIR"
  # 复制仓库全部内容，跳过版本库与本地产物
  ( cd "$REPO_DIR" && tar --exclude=.git --exclude=out -cf - . ) | ( cd "$INSTALL_DIR" && tar -xf - )
  echo "已安装为本地插件：$INSTALL_DIR"
  echo "首次使用前请完全退出客户端再启动（插件只在启动时扫描）。"
else
  INSTALL_DIR="$TARGET/feishu-video-pick"
  mkdir -p "$INSTALL_DIR"
  cp -R "$SKILL_SOURCE"/. "$INSTALL_DIR"/
  echo "已安装为技能包：$INSTALL_DIR"
  echo "首次使用前请重启客户端，让技能列表重新扫描。"
fi

MAIN_PY="$INSTALL_DIR/scripts/main.py"
if [ ! -f "$MAIN_PY" ]; then
  MAIN_PY="$INSTALL_DIR/skills/feishu-video-pick/scripts/main.py"
fi
if ! "$PYTHON" "$MAIN_PY" --help >/dev/null; then
  echo "安装后自检失败：$MAIN_PY 无法运行，请把上面的报错发给维护者。" >&2
  exit 1
fi
echo "自检通过：$MAIN_PY"

cat <<EOF

下一步（每人只做一次）：
  1. 在 Trae 里启用并授权「飞书 / Lark」插件；
  2. 配置表格：
     $PYTHON "$MAIN_PY" init --url "https://xxx.feishu.cn/base/bascnXXXX?table=tblXXXX" --name "你的名字"
  3. 体检：$PYTHON "$MAIN_PY" probe
  4. 看时长：$PYTHON "$MAIN_PY" durations --max 10
EOF
