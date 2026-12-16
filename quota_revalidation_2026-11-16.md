# quota 消融复验（2026-11-16）：doc_quota=1 证据基座成立

## 背景与目的

2026-10-21 的配额消融（README round 2）是生产默认值 `doc_quota=1` 的唯一证据基座，但其地基此后暴露两处缺陷：消融脚本对 resolved 条目的 `missing` 静默回落 golden 口径（green-while-red 潜雷，本轮已修为红灯硬拒）；沙箱全量重建无断点、嵌入端点断连即重来。在修复后的地基上（U0 沙箱修复、U2 硬拒护栏、U5 断点续跑）复跑同一消融，复验结论是否成立。

## 环境与方法

- 语料/期望：frames_small 20 题（C 轮建库态语料 118 文件 4522 chunk）；跑前重跑 `resolve_expected_paths.py` 刷新 resolved.json，**零缺失闸通过**（20 题 0 missing）后才开跑（KTD10）。
- 向量库：pgvector（192.168.14.119 kb_member_test 库内 `frames_small` 沙箱 schema，与部署实例的 public 表隔离）；嵌入 bge-m3（内网端点）。全量重建经断点续跑形态完成（本轮实跑一次失败后续跑成功）。
- 判读：确定性指标（DocRecall@8 主指标、HitRate/MRR@8 反指标），单轮即可判读；选档护栏沿用既定判据——档间 DocRecall 差 ≥0.05 且 HitRate 不降时取更小配额。

## 结果

| quota | DocRecall@8 | HitRate@8 | MRR@8 | 回填率 |
|---|---|---|---|---|
| None（无配额，旧行为） | 0.690 | 1.000 | 0.867 | 0.00 |
| **1（生产默认）** | **0.882** | 1.000 | 0.875 | 0.35 |
| 2 | 0.771 | 1.000 | 0.867 | 0.15 |
| 3 | 0.707 | 1.000 | 0.867 | 0.00 |

（逐题明细 `.tmp/frames_small_quota_ablation.json`，不入库。）

## 判读与结论

- **quota=1 复验胜出，结论维持**：DocRecall 0.882 领先 quota=2 档 0.111、quota=None 档 0.192，远超 0.05 判据；HitRate/MRR 全档无回退。quota=None 精确复现调研基线 0.690（口径对齐 sanity check 通过）。
- 与 2026-10-21 轮（0.690/0.877/0.771/0.707）比对：None/2/3 三档逐位一致；quota=1 档 DocRecall 0.877→0.882、回填率 0.20→0.35——本轮全量重嵌入的向量与上轮非逐位相同（端点批次效应），个别题在回填边界翻转。档间比较是同臂的（四档共享同一批向量），选档结论不受影响。
- **生产默认值处置建议：`doc_quota=1` 维持不变**，无需任何调整动作。

## 本轮附带修复

- `kb_sandbox.py`：沙箱 search_path 尾挂 `public`——pgvector 扩展对象（`vector` 类型与距离算子）库内只装一份、在 public，不挂则数据集 schema 内建表报 `type "vector" does not exist`（openGauss 时期设计的遗留，实跑暴露）。
- 探针实跑同库交叉印证：`run_e2e.py --probe` 直出 DocRecall 0.882 / HitRate 1.000 / MRR 0.875，与消融 quota=1 档一致；首跑基线已记 `baselines/probe_frames_small.json`。
