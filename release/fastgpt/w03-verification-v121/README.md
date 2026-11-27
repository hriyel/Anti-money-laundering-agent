# v1.2.1 真机验收证据（FastGPT 沙箱）

- 批次号 `B20261127061243`，引擎版本 `1.2.1`，数据 `demo.csv`（指纹 `1bf2bb09…`）
- 运行环境：FastGPT 技能沙箱，`data_file` 记为 `/workspace/data/demo.csv`（容器内路径，可证明非本地 CLI 运行）
- 结论：**通过**。分布 8,000 笔 / 603 户 / 高 10 / 中 9 / 低 1；台账 20 列；manifest 17 键。

## 跨环境确定性验证（本目录的核心证据）

在项目根用同一份代码、同一份数据本地复跑，与沙箱产物比对两个内容指纹：

| 指纹 | 沙箱值 | 本地复算 | 一致 |
|---|---|---|---|
| `result_sha256` | `38a6fcd9…eda0aa72` | 同值 | ✔ |
| `audit_payload_sha256` | `f9cb634f…15ca8abd` | 同值 | ✔ |

说明：沙箱内运行的确实是本仓库 v1.2.1 的同一份实现，且结果跨环境逐位可复现——`audit_payload_sha256`
覆盖证据事实、风险等级、正常经营画像与核查建议，因此连「疑似熟人互转组 0.79 降 16 分」这类细节都一致。
仅 `run_at` / 批次号 / `report_sha256`（含时间戳）会因运行时刻不同而不同。

复算命令：

```
python3 -c "import sys;sys.path.insert(0,'.');from aml_lib.screen import screen;r=screen(data='data/demo.csv');print(r.manifest['result_sha256'],r.manifest['audit_payload_sha256'])"
```

## 已知观察（不影响通过）

1. **时间戳为 UTC**：`run_at = 2026-11-27 06:12:43` 对应北京时间 14:12:43。沙箱容器时区为 UTC，
   报告与台账时间戳均无时区后缀。归档时需注意换算，避免把「06:12」误读为本地上午。
2. `latest.json` 顶层不含 `engine_version`，版本号在 manifest 与 Markdown 头部审计行中。
