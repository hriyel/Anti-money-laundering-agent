#!/bin/bash
# FastGPT 技能初始化脚本：技能包零第三方依赖，这里只做环境自检并预热演示数据。
set -e

echo "[aml-skill] python: $(python3 --version 2>&1)"
echo "[aml-skill] workdir: $(pwd)"

if [ -f "requirements.txt" ] && [ -s "requirements.txt" ]; then
  pip install --no-cache-dir -r requirements.txt
fi

# 预热：确认纯标准库依赖可用（失败不阻断，脚本自身会给出可读错误）
python3 - <<'PY' || true
import csv, json, statistics, collections, datetime
print("[aml-skill] stdlib check ok")
PY

if [ -f "data/demo.csv" ]; then
  echo "[aml-skill] builtin demo rows: $(($(wc -l < data/demo.csv) - 1))"
fi

echo "[aml-skill] ready"
