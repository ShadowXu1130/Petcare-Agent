# Agent API performance baseline

This baseline measures application orchestration without external model or network
variance. It is not a Gemini latency benchmark or a deployed HTTP load test.

## Result

Measured on 2026-12-18 with Python 3.12.4 on macOS 15.7.4 arm64:

| Requests | Concurrency | Errors | p50 | p95 | Throughput | Tool calls / request |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 600 | 8 | 0 | 134.09 ms | 916.57 ms | 32.38 req/s | 0.75 |

The aggregate combines three 200-request trials after 20 warm-up requests. Trial
throughput was 33.83, 30.92, and 32.53 req/s. The benchmark completed 450 actual
MCP tool executions across the 600 measured requests.

## Scope and workload

[`scripts/benchmark_agent_api.py`](../scripts/benchmark_agent_api.py) sends
authenticated requests to `POST /api/v1/agent/chat` through in-process ASGI. Each
request traverses the production FastAPI route, bounded LangGraph Supervisor/ReAct
workflow, durable SQLAlchemy checkpoint saver, and conversation persistence in an
isolated SQLite database.

The fixed workload sends 75% one-tool `list_pets` requests and 25% direct-answer
requests. Scripted model completions and synthetic MCP results make the run
deterministic and prevent external provider latency from obscuring orchestration
cost. Average tool calls counts MCP tool executions only; per-request `list_tools`
discovery is deliberately excluded.

Latency starts after a request obtains a concurrency slot and ends after the full
API response is validated. Throughput uses all measured requests divided by the
sum of measured trial wall times. Percentiles use the nearest-rank method.

## Reproduce

```bash
./.venv/bin/python scripts/benchmark_agent_api.py \
  --requests 200 --concurrency 8 --warmup 20 --runs 3 \
  --report evals/reports/agent_api_benchmark_v1.json
```

Compare the report's environment, scope, and workload fields before comparing
results from different runs. For deployed capacity or provider-facing latency,
run a separate benchmark against the real server and configured model endpoint.
