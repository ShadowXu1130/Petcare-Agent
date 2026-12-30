# Evaluation datasets

Store versioned synthetic JSONL scenarios here. `petcare_agent_v1.jsonl` is the original 10-case baseline. `petcare_agent_v2.jsonl` adds multi-turn clarification, confirmation, save-once, cancellation, duplicate detection and override, retry idempotency, and cited knowledge retrieval cases. Cases use fictional pets and do not contain real veterinary information.

Each line is one JSON object with a stable `id`, `task`, `language`, `input`, `expected`, and `checks`. Keep exact labels for deterministic fields; use explicit checks for semantic behavior such as grounding or medical-safety boundaries. The dataset is a scenario specification, not a measured result. Document schema changes and keep released versions stable enough for comparison. Do not include personal or real veterinary information.

The separate `retrieval_v1.jsonl` dataset uses `id`, `query`,
`relevant_source_ids`, and optional metadata `filters` to score source-level
retrieval quality. Its matching documents are synthetic benchmark fixtures.

The `demo_retrieval_v1.jsonl` cases cover answerable and unsupported Chinese and
English questions against the fictional seeded clinic note. Run them with
`python scripts/evaluate_demo_retrieval.py`; the evaluator checks real MCP retrieval
and citation propagation in a temporary demo database while using scripted model
completions. Unsupported vaccine-brand cases may retrieve the note by pet name, but
must leave the answer uncited because the note does not contain that fact.

`agent_architecture_v1.jsonl` defines five read-only scenarios for comparing the
bounded tool-calling agent with an experimental planner-executor. The cases cover
pet listing, care history, supported and unsupported knowledge questions, and a
request that needs both pet lookup and care history. Run the opt-in comparison with
`python scripts/compare_agent_architectures.py --mode live`; its report contains
aggregate metrics and per-case check results without full answer text.

`langgraph_migration_v1.jsonl` maps 11 stable migration scenarios to exact
deterministic test targets. Its schema is `id`, `task`, `test`, and `checks`.
The runner rejects targets outside the test package and reports each contract
separately; these checks measure orchestration invariants, not model quality.

`supervisor_routing_v1.jsonl` contains 10 synthetic direct, knowledge,
household, both, clarify, and semantic-fallback routing contracts.
`tool_budget_v1.jsonl` contains 50 supported task shapes. Each case declares
independent Household and Knowledge specialist read-tool sequences plus any
workflow handoff or post-approval operation. The set covers household,
knowledge, combined, email, calendar, Amap, document, care-write, direct, and
clarification scenarios. Its evaluator applies the budget independently to each
specialist. Workflow handoffs and approved side effects are reported but do not
consume the read-only ReAct budget. These results are deterministic
orchestration coverage and must not be quoted as live model quality.
## Retrieval v2

`retrieval_v2.jsonl` contains 200 synthetic questions over 50 documents in
`../fixtures/retrieval_v2_sources`. It has 140 answerable and 60 unanswerable
questions. The 40-question holdout is grouped by fictional household. It tests
source ranking with same-name pets, bilingual questions and competing values.
Its prompts are generated from templates and are not a production sample.
Retrieval returning a candidate for an unanswerable question is measured
separately from whether the downstream answer generator abstains.

Regenerate with `python scripts/build_retrieval_v2.py`. Pass the dataset and
source directory to `scripts/evaluate_retrieval.py`. Use `--split holdout` for
the held-out questions or `--retriever hybrid --compare-variants` to compare
BM25, dense retrieval, RRF and RRF with lexical reranking on the same embeddings.

## Agent architecture v2

`agent_specialists_v2.jsonl` contains 20 simple reads, 20 cross-domain
reads, and 20 multi-step read-only handoffs on the isolated Mochi and Milo
fixture. The scenarios share fixture facts. The score checks required tool
selection, explicit pet arguments where applicable, and answer patterns.
Pattern matches are a proxy for factual accuracy and do not establish that a
matched value was attributed to the correct source in the answer.

Run the same cases against single ReAct, Supervisor ReAct, and the
evaluation-only Planner-Executor:

```sh
python scripts/compare_agent_architectures.py --architecture all \
  --dataset evals/datasets/agent_specialists_v2.jsonl \
  --mode live --isolated-demo --model-rpm 10 \
  --report evals/reports/specialists_v2_live.json
```

The report gives per-category and overall success, completed-case P95 latency,
mean tool and model calls, and counts of errors or cases skipped after a 429.

Add `--resume` to the isolated live command to reuse completed results from
the report and save each subsequent completed comparison in a checkpoint
next to it. Keep the same dataset, model release, and architecture selection.
Skipped and interrupted comparisons are eligible to run again. The report's
`provider_usage` describes the current invocation, while its category and
architecture summaries include retained results.

## Stateful API regression matrices

Run the persisted approval, memory, and read-task matrices with:

```sh
python -m pytest -q \
  tests/integration/test_agent_action_graph.py \
  tests/integration/test_memory_workflow_matrix.py \
  tests/integration/test_read_task_recovery_matrix.py
```

Each case initializes a fresh local database. The read-task matrix crosses ten
household and knowledge requests with five persisted recovery outcomes. The
API and leases are real and the Agent responses are simulated to reproduce
controlled faults. Count these results as stateful API regressions. Live
Agent task attainment is measured by the separate provider benchmarks.

## Local 300-scenario workflow matrix

Run `python scripts/evaluate_local_workflow_matrix.py` for the grouped local
baseline. It enforces 50 household reads, 60 knowledge evidence checks,
50 cross-domain evidence checks, 50 approval workflows, 40 memory workflows,
and 50 recovery workflows, with one result per test ID. Its summary and
JUnit reports are written under `evals/reports/local_workflow_matrix`.

Household and cross-domain cases use actual API and MCP calls. Knowledge
cases replay fixed drafts through the production evidence verifier. Recovery
cases inject controlled Agent outcomes and verify the persisted task via the
API. This baseline measures local workflow contracts. Provider-backed task
attainment, generation quality, latency and cost are tracked separately.

## Frozen acceptance and repeated model runs

`evaluation_acceptance_v1.json` freezes 60 local workflow cases, stratified
at 20% per category, and records the RAG holdout of 40 questions from ten
documents in a distinct synthetic household. These fixtures were previously
exercised, so the manifest establishes a fixed split for future changes.
Use `evaluate_local_workflow_matrix.py --split development` during iteration
and `--split holdout` for acceptance. The live RAG runner defaults to
development and accepts `--split holdout` explicitly.

`evaluate_live_repeats.py --report-dir evals/reports/critical_live_repeats`
uses the same 30 cases in each of three rounds. Completed case results are
retained on resume. Variability is computed only from scored observations,
and a provider rate limit stops the run before dispatching a later round.
