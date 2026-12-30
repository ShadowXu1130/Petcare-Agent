# PetCare Agent 评测

在仓库根目录生成一份离线报告。

```sh
python scripts/evaluate_engineering.py --report /tmp/petcare-engineering-report.json
```

CI 上传同一份 JSON 报告。报告包含 11 项检查、逐项结果和样本指纹。命令使用可复现的合成模型响应、隔离 SQLite 和本地 MCP 演示数据。

| 检查 | 发布依据 |
|---|---|
| Agent、Supervisor、上下文、长期记忆、固定证据、迁移、演示检索 | 已定义用例须全部通过。 |
| 工具预算 | 在相同 50 案下报告 1–4 次逻辑工具调用的结果，并选出满足目标通过率的最小评测预算。 |
| 检索 | 报告候选召回、最终排名指标和无答案误召回。样本必须同时包含可答和无答案查询。质量阈值等真实基线标定后再设。 |
| JSON 和 SSE API 冒烟 | 两个入口各跑 8 个请求。SSE 统计从应用接收请求到发出首个文本事件的时间。 |

离线门槛通过后，可在已隔离的测试家庭使用项目现有的 [真实模型评测与版本对照入口](../../scripts/evaluate_agent.py)。固定数据集、模型配置、家庭数据快照和工具权限后再比较。脚本默认省略完整模型回答。真实模型报告与离线 CI 工件分别保留。

工具预算按逻辑调用计数，单次 MCP 的传输重试和已批准的外部写操作走各自的验收。真实任务达成以事实、权限和权威状态共同判定。成本统计应计入失败尝试，恢复成功率还要求副作用未重复。详见 [工程化清单](../architecture/engineering-optimization-checklist.md)。

比较三种架构时，可以用临时演示家庭运行同一组只读场景。

```sh
python scripts/compare_agent_architectures.py --mode live --isolated-demo \
  --architecture all --report /tmp/petcare-architecture-live.json
```

该入口使用配置的模型服务。可通过 `--model-prices INPUT OUTPUT` 传入每百万输入与输出 Token 的美元价格。报告只在所有尝试都有用量时计算完整模型成本，每成功任务成本的分子包含失败尝试。P95 单独标注仅覆盖完成的样本，达成率分母包含供应商和运行错误。

使用合成 MCP 数据测量真实模型的 SSE 首字延迟。

```sh
python scripts/benchmark_agent_api.py --live-model --stream \
  --requests 4 --warmup 0 --runs 1 --concurrency 1 \
  --report /tmp/petcare-live-ttft.json
```

报告标出实际发出首字的请求数、错误数和供应商用量覆盖。传入 `--model-prices INPUT OUTPUT` 后，仅在用量齐全且没有模型切换时计算费用。

本地检索规模测试使用 100、1,000、5,000 条合成片段，报告 BM25 与精确余弦的建索引时间、索引内存峰值、查询 P95 和目标命中率。

```sh
python scripts/benchmark_retrieval_scale.py --report /tmp/petcare-retrieval-scale.json
```
