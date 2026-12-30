# Agent evaluations

Two focused orchestration evaluations support the current runtime defaults:

- `python scripts/evaluate_supervisor_routing.py` runs 10 versioned offline
  route contracts from `datasets/supervisor_routing_v1.jsonl`. Deterministic
  cases must not invoke semantic routing; ambiguous cases use schema-validated
  fixture decisions. The current result is 10/10. This is a routing contract
  test, not a measurement of a live model's semantic accuracy.
- `python scripts/evaluate_tool_budget.py --budgets 1 2 3 4` executes the real
  bounded ReAct graph against 50 cases in `datasets/tool_budget_v1.jsonl`.
  Current coverage is 0.72, 0.88, 1.00, and 1.00, so three is the smallest
  per-specialist read-tool budget reaching the 1.00 target. The suite includes
  household, knowledge, combined, email, calendar, Amap, document, care-write,
  direct, and clarification workflows. It measures supported task shapes with
  correctly selected tools, not whether a live model chooses those tools.
  Workflow handoffs and approved side effects are recorded by the cases but are
  excluded from the read-only ReAct budget because they run in separate graphs.

This directory holds versioned behavioral scenarios and machine-readable reports. The original synthetic baseline is [`datasets/petcare_agent_v1.jsonl`](datasets/petcare_agent_v1.jsonl); the current 15-case suite is [`datasets/petcare_agent_v2.jsonl`](datasets/petcare_agent_v2.jsonl).

## 120-case live API evaluation

```bash
python scripts/evaluate_live_agent.py --concurrency 1 --report evals/reports/live_agent_v1.json
```

The versioned [dataset](datasets/live_agent_v1.tsv) covers six groups of 20 prompts. JSON and SSE each receive 60 requests against a disposable database and the configured model. The checks cover pet and care lookups, grounded facts, missing evidence, specialist coordination, application form handoffs, and clarification. The fixture uses its own household, records and documentation. Map, calendar and email prompts stop at a persisted handoff and do not contact these services.

The report keeps every completed case, including unsuccessful cases, and records the release, dataset hash, model HTTP error counts and measured token coverage. Use repeatable `--case` flags to retest specific numbered rows and save the results to a separate report.

Use `--baseline` with a report built from the same dataset to count case-by-case status changes. The runner records ASGI first-text latency for SSE and completion latency for successful requests. Supply `--model-prices INPUT OUTPUT` in USD per million tokens to estimate model cost when token usage is complete. Observed in-process dependency counts and model token calibration appear in the usage section.

Run `python scripts/evaluate_stateful_agent.py --mode offline` for reproducible memory deletion, read checkpoint recovery, and approved calendar-to-email recovery. `--mode live --model-rpm 10` exercises memory deletion, restart after a stored read, and the model's email handoff through the configured model and a disposable household. The benchmark tests authorization with a second household, verifies that duplicate approval sends once, and uses controlled calendar and email transports.

After authorization to send to a controlled test mailbox, `--send-test-email` opts into the configured SMTP transport for the approval scenario. Set `PETCARE_SMTP_TEST_RECIPIENT` to the authorized address. The run submits a synthetic attachment and checks SMTP acceptance and approval replay. The default uses a controlled transport.

`python scripts/evaluate_calendar_delivery.py --report REPORT` checks the configured calendar through a read-only lookup of a fresh test ID. After authorization to write to the dedicated test calendar, `--create-and-delete-test-event` creates a five-minute synthetic event without reminders or invitees, verifies replay against the same ID, and checks cleanup. If cleanup cannot be verified, the report preserves the operation ID.

For a rate-limited provider, combine `--concurrency 1` and `--stop-on-rate-limit` to stop dispatching after the first HTTP 429. The report keeps pending cases as skipped and excludes them from attempted requests. Use `evaluate_stateful_agent.py --mode live --profile NAME` to calibrate a single trusted profile with a separate report.

To continue an interrupted run, repeat the original case selection with the same report path and add `--resume --concurrency 1`. Resume preserves completed quality results and retries unfinished cases. The dataset, runtime fingerprint, case list, and model release must match. The report retains prior sessions' usage separately. With configured prices it can estimate cost for reported tokens even under partial coverage, while full cost requires complete coverage.

Use `--profile NAME` with a separate report to evaluate one existing trusted model profile against the same 120 cases. Explicit profile selection disables automatic failover for that benchmark process so it can attribute results to the selected model.

Use `--model-rpm` to space actual model requests inside each scenario, including retries and any configured failover calls. This limit governs the benchmark process. Add `--max-cases` to run a small batch against a saved report while leaving other cases pending.

Use `compare_agent_architectures.py --mode live --architecture all --isolated-demo --model-rpm 10` for a same-case comparison of Single ReAct, Supervisor ReAct, and Planner-Executor. Use `--architecture supervisor_react --compare-context --isolated-demo` to compare the configured history budget with a 512-token budget against the same 60-turn synthetic history. Reported latency includes pacing. For provider calibration, run the same command and case set under each configured `--profile`, saving separate reports, and compare `provider_usage.input_token_calibration`, reported-token coverage, and task success.

Run `evaluate_live_controls.py --suite all --model-rpm 10 --report REPORT` to compare the default, 512-token and 2,048-token history limits on 90 synthetic turns, and to compare three read attempts with one extra attempt available after a single argument validation error. The tool fault and reserve affect this benchmark only. When sharing the same model quota with another run, use a lower `--model-rpm` and pass `--companion-run RUN_REPORT` to switch to `--model-rpm-after-companion` after it completes. Both latency reports include pacing.

Use `compare_provider_calibration.py GEMINI_REPORT SECOND_PROVIDER_REPORT` to compare outcomes for overlapping case IDs from the same dataset and runtime. Use identical case sets when comparing token calibration directly. If one report has a broader workload, the comparison labels its token statistics accordingly.

`python scripts/evaluate_release_cost.py RUN_REPORT --ledger COST_LEDGER --limits MIN_SUCCESS_RATE MAX_P95_MS MAX_USD_PER_SUCCESS --require-ready` checks a complete live benchmark and fails if the cost or performance evidence is missing or exceeds the supplied limits. The ledger JSON has `report_sha256` for the exact report bytes and a `services` object with `model`, `embedding`, `rerank`, `database`, and `external` entries. Each entry supplies decimal `amount_usd` and a `basis` describing the invoice, allocation, or evidence that no billable usage occurred. Include retries and failed cases in the allocation. An omitted service remains unknown. A fixture with zero external calls does not establish production external costs.

The deterministic LangGraph migration suite is [`datasets/langgraph_migration_v1.jsonl`](datasets/langgraph_migration_v1.jsonl). Run `python scripts/evaluate_langgraph_migration.py --mode offline` to execute its 11 orchestration contracts. It covers ReAct bounds, Supervisor routing, durable interrupts, write approvals, external side-effect recovery, sensitive attachment redaction, retention safety, and compatibility bridges for chat and MCP writes. It does not call a model or external provider, so its pass rate measures code contracts rather than answer quality.

The 2026-12-18 offline migration run attempted all 11 scenarios and passed all
11, for a 1.0 contract pass rate with zero model calls and no external network.

From the project root, run `python scripts/evaluate_agent.py` to validate the dataset structure offline. Use `python scripts/evaluate_agent.py --mode live` to call the configured model and local read-only MCP tools. Live mode reads the current household's data and may incur model usage. It never calls MCP write tools. Use `--report evals/reports/petcare_agent_v2.json` to save the results; full model replies are omitted unless `--include-replies` is set. JSON reports are git-ignored because tool-call details may still reveal household data.

Run `python scripts/evaluate_agent.py --mode offline` for deterministic extraction baselines, clarification/chat-flow scenarios, and MCP-agent contract scenarios. Extraction cases run against `RuleBasedEventExtractor` and are labeled `deterministic_extraction_baseline`; they do not measure configured model quality. Their medication/symptom safety checks verify the closed output schema and that descriptions are grounded in the input; they do not assess veterinary advice quality. Clarification and chat-flow cases use `ChatService`, deterministic extraction, and an isolated temporary SQLite database. MCP-agent cases use scripted model completions and synthetic MCP results. The offline suite does not call Gemini or access the current household database. The knowledge fixture case checks citation propagation, the synthetic-source disclaimer, and the system prompt boundary; it validates orchestration, not live model quality. Pass rates describe the offline checks that were actually run.

## Latest recorded offline run

The 2026-12-11 run of `python scripts/evaluate_agent.py --mode offline` against `petcare_agent_v2.jsonl` reported 15 total scenarios: 15 attempted, 15 passed, 0 failed or errored, 0 partial, and 0 skipped. The pass rate was 1.0. By task, all 5 chat-flow, 1 clarification, 4 event-extraction, 2 safety, and 3 tool-selection scenarios passed. The two added chat-flow scenarios cover cancelling a detected duplicate and explicitly overriding a duplicate warning, including a confirmation retry that must not write a second time.

The run made 0 model calls and did not access the current household database. Clarification and chat-flow scenarios used an isolated temporary SQLite database. Event-extraction cases used `RuleBasedEventExtractor`, so those results describe the deterministic baseline rather than Gemini quality. MCP-agent cases used scripted completions and synthetic fixture results; they validate orchestration contracts, not live model quality.

## Seeded demo retrieval and citation check

Run `python scripts/evaluate_demo_retrieval.py` to exercise Chinese and English
knowledge questions against the real `search_knowledge` MCP tool using the fictional
demo seed script in an isolated temporary database. Scripted completions avoid model
API calls while the MCP stdio server, BM25 search, result handoff, and citation
projection run for real. Each case checks that only the knowledge tool is offered
and selected, the expected source is retrieved and passed to answer generation, and
the answer's citation matches the returned source metadata. Negative cases ask for
Mochi's vaccine brand, which is absent from the clinic note. Retrieval may return
that note because it matches the pet name; the answer must identify the missing fact
and omit the irrelevant citation. CI runs this check on every push and pull request.
These four demo cases validate integration and citation contracts; they are not a
broad measure of retrieval quality or model answer quality.

## Agent architecture comparison

`datasets/agent_architecture_v1.jsonl` is a small Chinese-language demo benchmark
for the current bounded tool-calling loop and an evaluation-only planner-executor
candidate. The candidate creates a JSON plan, validates read-only tool names and
arguments, executes the plan, then synthesizes an answer. It is not wired into the
application. Both variants use the same MCP tools and dataset; the report compares
scenario pass rate, mean latency, model calls, and tool calls. The current provider
response handling does not retain token usage, so token cost is not reported.
Runs alternate architectures per scenario and retry HTTP 429/503 responses up to
twice. The report separates provider/runtime errors from answer-check failures.

Validate the scenarios without model calls or database access:

```bash
python scripts/compare_agent_architectures.py --mode validate
```

Run the live comparison against the fictional demo database after seeding it:

```bash
PETCARE_DATABASE_PATH=data/demo/petcare.db \
  python scripts/compare_agent_architectures.py --mode live \
  --report evals/reports/agent_architecture_v1.json
```

To rerun only one scenario for one architecture, add `--case knowledge-supported-zh
--architecture planner_executor`. Repeat `--case` to select multiple cases.

Live mode reads household data through read-only MCP tools and may incur model
usage. Run it at least three times with the same model and dataset before comparing
latency; a single run is sensitive to provider and local service variation. The
five cases are a development benchmark, not a general quality claim.

The legacy SQLite status migration is checked separately with `python -m unittest tests.integration.test_conversation_status_migration -v`. That test uses a temporary database with the old `agent_conversations` status constraint and verifies that migration preserves the existing conversation and allows `duplicate_warning` afterward.

The live runner checks extraction fields, MCP read-tool selection and arguments, and whether a write request avoids write tools. Multi-turn chat-flow scenarios use deterministic extraction and an isolated temporary SQLite database to verify clarification, confirmation, cancellation, and save-once behavior without Gemini or the current household's data. Injected tool-result fixtures are evaluated only in offline mode; live mode skips them. Latency budgets and model cost are not measured yet. Keep synthetic fixtures free of personal or veterinary data, and do not claim targets as achieved without a reproducible report.

## Knowledge retrieval benchmark

Run `python scripts/evaluate_retrieval.py --k 3` to measure the local BM25
retriever against `datasets/retrieval_v1.jsonl` and the synthetic source files
in `fixtures/retrieval_sources`. It reports source-level macro Precision@k,
Recall@k, MRR, nDCG@k, and HitRate@k. The current 30-query, 20-source baseline
is Precision@3 0.211, Recall@3 0.633, MRR 0.572, nDCG@3 0.588, and HitRate@3
0.633. All three unanswerable queries intentionally measure whether the
retriever returns irrelevant passages; BM25 returned passages for all three.
Use the same dataset and cutoff when comparing a future hybrid retriever. These
synthetic results are a development baseline, not a general or clinical quality
claim.

A local species-filter ablation on the same 30 cases applied `species=cat` to
queries naming Mochi and `species=dog` to queries naming Nori, while preserving
any existing filters. BM25 Precision@3, Recall@3, and HitRate@3 were unchanged;
MRR rose from 0.572 to 0.589 and nDCG@3 from 0.588 to 0.600. This isolates the
effect of supplying a known species filter; it does not evaluate the model's
ability to resolve a pet through `list_pets` or establish production quality.

The experimental sparse TF-IDF + BM25 RRF candidate can be run with
`python scripts/evaluate_retrieval.py --k 3 --retriever sparse-hybrid`. It scored
Precision@3 0.200, Recall@3 0.600, MRR 0.561, nDCG@3 0.571, and HitRate@3
0.600. This did not beat BM25, so it remains an evaluation comparator and is
not used by `KnowledgeService`. A semantic hybrid evaluation is available with
`python scripts/evaluate_retrieval.py --k 3 --retriever hybrid` after setting
`GEMINI_API_KEY`. It sends the synthetic fixture chunks and queries to Gemini
for embeddings and may incur API usage. On 2026-12-12,
`gemini-embedding-001` scored Precision@3 0.256, Recall@3 0.767, MRR 0.678,
nDCG@3 0.701, and HitRate@3 0.767, improving all five metrics over the BM25
baseline on the 30 synthetic queries. Treat this as a small development result,
not a production-quality claim. The app keeps BM25 as its default retriever.

## Single-Agent and Supervisor comparison

`python scripts/compare_agent_architectures.py --architecture specialists --mode validate`
validates the five-case comparison dataset locally. In live mode, use the
isolated fictional demo household through the usual database and model
configuration. The paired runner uses the same model, dataset, request
budgets, and read-only tools. The single Agent sees the combined tool scope
in one ReAct loop, and the Supervisor routes to the appropriate specialists.
The runner alternates which architecture goes first and reports required-tool,
argument and answer checks, latency, and model and tool call counts. The
five cases are a smoke comparison; repeat and extend them for an architecture
decision.
