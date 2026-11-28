#!/usr/bin/env bash
# 一键安装 aml-comp git hooks（WP-6）：把 scripts/git-hooks/ 下的钩子装进 .git/hooks/。
#
# 用法：bash scripts/install_hooks.sh
# 幂等：重复执行安全；已存在且内容不同的同名钩子先备份为 <钩子>.bak.<时间戳>。
set -euo pipefail

cd "$(dirname "$0")/.."
SRC_DIR="scripts/git-hooks"
HOOKS_DIR="$(git rev-parse --git-dir)/hooks"

installed=0
for src in "$SRC_DIR"/*; do
  name="$(basename "$src")"
  dst="$HOOKS_DIR/$name"
  if [ -f "$dst" ] && ! cmp -s "$src" "$dst"; then
    bak="$dst.bak.$(date +%Y%m%d%H%M%S)"
    mv "$dst" "$bak"
    echo "已备份原钩子 -> $bak"
  fi
  cp "$src" "$dst"
  chmod +x "$dst"
  echo "已安装 $dst"
  installed=$((installed + 1))
done

echo "完成：安装 $installed 个钩子。"
echo "验证：git hook run pre-commit（git >= 2.36；或直接 bash $SRC_DIR/pre-commit）"
echo "卸载：rm \"$HOOKS_DIR/pre-commit\""
