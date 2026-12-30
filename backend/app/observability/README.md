# Observability

Agent API routes return a server-generated `X-Request-ID` for each request and
bind it as the trace ID. Nested spans carry span and parent-span IDs across
Supervisor routing, model calls, MCP tools, BM25, dense retrieval, RRF, and
reranking. The same ID connects JSON log events for the request, model calls,
and MCP discovery or tool calls. Events include route/status, selected tool
names, prompt version, provider token counts and finish reason when available,
result counts, elapsed milliseconds, streaming TTFT, and sanitized error
categories. Knowledge-search tool events also
include the returned source IDs so retrieval results can be traced without logging
the retrieved passages.

These events use Python's standard logger and serialize each event as a compact
JSON message. Spans use the OpenTelemetry API; a deployment can install a tracer
provider/exporter for Jaeger, Tempo, or another backend. No external telemetry
service is required for local operation.

Knowledge retrieval emits a structured event for search mode, duration, indexed
chunk and result counts and final source IDs, plus records for embedding request
duration and document
or query embedding cache hits, plus BM25 index cache hits. These records
also report how many stale document vectors were evicted, without identifying the
household. Logs intentionally omit household IDs, search text, retrieved passages,
credentials, and pet data.

The standalone reminder worker emits JSON events for poll duration, claimed counts,
delivery outcomes, and retry scheduling. Its local heartbeat snapshot is used by the
Compose health check to detect stale or failed polling cycles. A healthy heartbeat
indicates loop liveness; VAPID configuration and delivery results are separate fields.

Logs intentionally omit API keys, authorization headers, household IDs, search text,
raw conversations, retrieved passages, and uploaded veterinary records. They log
source IDs only for knowledge hits, as these are needed to trace citation provenance.
Model and MCP failures record the exception class as an error category; exception
messages are not included.
