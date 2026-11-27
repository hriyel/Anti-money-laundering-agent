#!/bin/sh
# 容器隔离验证：在全新容器内解压技能包并运行（不挂载仓库任何目录）
# 前提：宿主机已安装 Docker，且本地已有如下镜像（或改为基础 python 镜像）
set -e
ZIP=${1:-dist/fastgpt-skill-aml-screen-v1.2.2.zip}
IMG=${2:-registry.cn-hangzhou.aliyuncs.com/fastgpt/fastgpt-code-sandbox:v5.0.0}
WORK=$(mktemp -d)
mkdir -p "$WORK/pkg" "$WORK/out"
( cd "$WORK/pkg" && unzip -q "$(cd $(dirname "$0")/../.. && pwd)/$ZIP" )
echo "--- 解包：$(find "$WORK/pkg" -type f | wc -l) 文件，label 文件 $(find "$WORK/pkg" -iname '*label*' | wc -l) 个 ---"
# --network none 断网；/pkg 只读挂载；-S 禁用 site-packages
docker run --rm --network none \
  -v "$WORK/pkg:/pkg:ro" -v "$WORK/out:/out" "$IMG" \
  sh -c 'cp -r /pkg /work && cd /work && python3 -VV && python3 -S skills/aml-screen/run.py --builtin && cp out/* /out/'
echo "--- 产物已导出到 $WORK/out ---"
