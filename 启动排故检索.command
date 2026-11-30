#!/bin/bash
# 双击启动 737 FIM 排故检索（本地网页），关闭此窗口即停止服务。
cd "$(dirname "$0")/app" || exit 1
if ! command -v uv >/dev/null 2>&1; then
  echo "未找到 uv，请先安装：https://docs.astral.sh/uv/"
  read -r -p "按回车退出"
  exit 1
fi
uv run python -m fim_search.server
