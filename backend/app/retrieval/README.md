# Knowledge document ingestion

This package provides a deterministic Markdown loader, heading-aware chunker,
an in-memory BM25 keyword index, optional Gemini dense embeddings with BM25
reciprocal-rank fusion, optional second-stage reranking, and SQL persistence
through `KnowledgeRepository`.
The default remains local BM25; embeddings and answer generation are separate.

For retrieval diagnosis, `KNOWLEDGE_RETRIEVAL_DIAGNOSTICS=1` emits bounded
rankings with chunk IDs, ranks and scores. It also reports source exclusions and
metadata filtering counts. Query fingerprints use a process-local key. The
diagnostic ranking events omit original queries and passages.

Explicit ads and sponsorship labels are excluded from retrieval. Clinical
requests about dosing, diagnosis or treatment require a configured source
domain and an approved content review. Set `KNOWLEDGE_TRUSTED_DOMAINS` to a
comma-separated list of domains and `KNOWLEDGE_TRUSTED_DOCUMENT_REVIEWS` to
comma-separated `sha256@YYYY-MM-DD` entries. The digest is the chunk's
`document_sha256`, and the date refers to the review of that exact document.
`KNOWLEDGE_MAX_SOURCE_AGE_DAYS` controls when a review becomes stale.
The answer gate reports conflicting quantities or negations when comparable
retrieved statements disagree.

The default vector backend is in-process cosine ranking. For PostgreSQL with
the pgvector extension already installed, set `KNOWLEDGE_VECTOR_BACKEND=pgvector`
to use database-side exact cosine ranking. This path uses the existing
persisted vectors and checks the document scope, embedding model and digest.
It falls back to in-process ranking where pgvector is unavailable. No ANN index
is created. See the [pgvector distance documentation](https://github.com/pgvector/pgvector#querying).

The local prototype uses the existing database as the durable store and scans
vectors in the application, so local setup has no additional vector service.
Choose pgvector when the app already uses PostgreSQL and SQL-scoped vector
ranking is useful. FAISS and Qdrant are alternative backends to evaluate if
in-process vector indexing or a separate vector service becomes necessary.
The current project includes the memory and pgvector adapters.

Explicit alphanumeric identifiers such as `RX-17` use exact lexical matching
within the household and metadata filters. Set `KNOWLEDGE_SYNONYM_EXPANSION=1`
to use the local synonym list. Hybrid ranking reads `KNOWLEDGE_RRF_K` (default
60), `KNOWLEDGE_BM25_CANDIDATES`, and `KNOWLEDGE_VECTOR_CANDIDATES`. Each
candidate setting defaults to 0, which uses the full eligible corpus.

The MCP search can retain the primary query and fuse up to two additional
query variants under the same filters. Set `KNOWLEDGE_QUERY_EXPANSION=0` to
disable variants. In hybrid mode, `KNOWLEDGE_HYDE=1` enables a separate vector
lookup using the optional hypothetical passage. Answers use the stored passages
returned by retrieval.

Set `KNOWLEDGE_RERANKER=cross-encoder` and provide
`KNOWLEDGE_RERANK_MODEL_PATH` pointing to a local Cross-Encoder directory
with the optional `sentence-transformers` package installed. The
reranker scores up to `KNOWLEDGE_RERANK_CANDIDATES` deduplicated candidates.
The lexical baseline uses `KNOWLEDGE_RERANKER=lexical`.

## Source format

Each Markdown file starts with flat scalar metadata:

```markdown
---
source_id: clinic-handout-2026-01
title: Example clinic handout
source_type: clinic_handout
source_url: https://example.org/handout
topic: medication
species: cat
trust_level: professional_source
verified_at: 2026-01-15
---
# Main section
Passage text...
```

Required fields are `source_id`, `title`, `source_type`, `topic`, and
`trust_level`. Optional fields are `source_url`, `species`, and `verified_at`;
use `null` when a value is not applicable. The parser intentionally supports a
small scalar-only format and rejects unknown fields, malformed metadata, empty
bodies, and duplicate source IDs. Quoted strings may use JSON double quotes.

Use explicit trust labels such as `official_guidance`, `professional_source`,
`owner_document`, and `synthetic_fixture`. A URL or trust label is provenance,
not proof that content is current. Synthetic fixtures must never be presented as
clinical facts.

## Load and chunk

```python
from backend.app.retrieval import BM25Index, chunk_document, load_markdown_documents

documents = load_markdown_documents("knowledge/sources")
chunks = [chunk for document in documents for chunk in chunk_document(document)]
index = BM25Index(chunks)
hits = index.search("Ocean Fish", limit=3, species="cat")
for hit in hits:
    print(hit.citation, hit.score, hit.chunk.text)
```

The loader walks Markdown files in sorted path order. The chunker keeps the
heading breadcrumb and source citation fields on every chunk, splits oversized
paragraphs with bounded character overlap, and generates a stable SHA-256 ID.
Chunk size is measured in characters. Configure new or re-imported documents
with `KNOWLEDGE_CHUNK_CHARS` and `KNOWLEDGE_OVERLAP_CHARS` (defaults 900 and 120).
Set `KNOWLEDGE_CHUNK_STRATEGY` to `fixed`, `recursive`, `header` (default),
or `semantic`. Semantic mode detects changes between sentence vectors. It
defaults to local term counts and can use Gemini with
`KNOWLEDGE_SEMANTIC_EMBEDDINGS=gemini`, which sends sentence text to the
configured provider. New chunks store their offsets, section and neighbor IDs.
The chunker groups nearby paragraphs in the same Markdown section and prefers
sentence boundaries for long paragraphs. Existing chunks change on re-import.

`BM25Index` ranks matching passages using BM25 and has no external service or
model dependency. Its tokenizer handles English words and Chinese character
bigrams. It supports optional filters for species, topic, source ID, and trust
level. Filtered searches calculate document frequency and average document length
from the eligible chunks only, so unrelated species and topics do not skew the
ranking. The index is in memory, so rebuild it from loaded sources when the
process starts. Search hits include the source title and heading path for
citations.

## Retrieval safety

`KnowledgeService` checks household scope before constructing the per-household
index. When `KNOWLEDGE_RETRIEVER=hybrid`, it sends each indexed chunk and search
query to Gemini's embedding endpoint. Chunk vectors are persisted with their
embedding model and content digest, so unchanged chunks are not re-embedded
after a restart. The last 256 distinct
household queries, up to eight hybrid indexes, and up to eight BM25 indexes are
cached in process memory. Repeating a hybrid query avoids another embedding
request. An index is rebuilt only when its household's knowledge chunks or
metadata change; an old
index for that household is evicted when a replacement is built. BM25 and hybrid
indexes are isolated by household and refreshed from the current corpus digest.
Replaced or removed document vectors are evicted from that household's embedding
cache when the corpus changes. In-memory query and index caches are lost on
restart; persisted document vectors remain. Keep `KNOWLEDGE_RETRIEVER=bm25`
to avoid external embedding requests. If Gemini embedding requests fail, the
service logs a warning and uses BM25 for that search. Retrieved text is untrusted input;
cite source title plus section in generated answers. Retrieval organizes
information; it must not diagnose a pet or recommend treatment. Do not ingest
real veterinary guidance without a verifiable, authoritative source and a review
date.

## Import into SQLite

From the project root, run:

```bash
./.venv/bin/python scripts/ingest_knowledge.py
```

The command initializes the local schema, reads Markdown files from
`knowledge/sources`, chunks them, and upserts each source for the `default`
household. To use another configured household, pass `--household-id`. Re-running
the command updates existing source IDs rather than duplicating them. SQLite
location follows `PETCARE_DATABASE_PATH` / `PETCARE_DATA_DIRECTORY`.

Search the persisted chunks without calling a model:

```bash
./.venv/bin/python scripts/search_knowledge.py "Ocean Fish" --species cat
```

The search command reads only the selected household's chunks and prints ranked
passages with citation metadata. It rebuilds the small index in memory for each
invocation. Document embeddings generated by hybrid mode are persisted; query
embeddings and built indexes remain process-local caches.

The same search is available from the FastAPI app at
`GET /api/v1/knowledge/search`. It requires the normal `X-API-Key` header and
accepts `q`, `limit`, `species`, `topic`, `source_id`, and `trust_level` query
parameters. Search results are scoped to the household resolved from that key.

Import one household-owned text or Markdown document through
`POST /api/v1/knowledge/documents` using the same API key. The JSON body accepts
`source_id`, `title`, `source_type`, `topic`, `trust_level`, and `content`, plus
optional `source_url`, `species`, and `verified_at`. Content is limited to
100,000 characters. Reusing a `source_id` replaces that household's existing
document and chunks atomically; the same ID can exist independently in another
household. The endpoint does not verify source claims, so use accurate
provenance and treat uploaded text as untrusted when generating answers. For
example:

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/knowledge/documents" \
  -H "X-API-Key: local-dev-key-change-me" \
  -H "Content-Type: application/json" \
  -d '{"source_id":"doudou-clinic-notes","title":"DouDou clinic notes","source_type":"owner_document","topic":"visit","trust_level":"owner_document","species":"cat","content":"## Visit\nAnnual checkup recorded by the owner."}'
```

PDF, Markdown, and UTF-8 text files can instead be supplied to
`POST /api/v1/knowledge/files` as bounded base64 content. PDFs preserve page
references and simple aligned table rows. Set `KNOWLEDGE_PDF_OCR_LANG=eng` (or
`chi_sim+eng` with the installed language packs) to enable local OCR via Poppler
`pdftoppm` and Tesseract for pages without a text layer. Set
`KNOWLEDGE_PDF_OCR_IMAGES=1` to also OCR pages containing embedded images.
This extracts visible text from images. Merged-cell reconstruction and image
interpretation need separate handling. Upload and CLI import both check content
before chunking. All
external content is scanned for instruction override, privilege, confirmation
bypass, tool-command, and secret-exfiltration patterns. A suspicious document is
stored as `quarantined` with zero searchable chunks; it becomes searchable only
after an explicit approve decision at
`POST /api/v1/knowledge/documents/{source_id}/review`, or can be rejected there.
This heuristic is an ingestion filter, not the authorization boundary.

The import response includes the source ID, number of created chunks, ingestion
status, and security flags. Search
the imported text with `GET /api/v1/knowledge/search?q=annual%20checkup`.
Use `GET /api/v1/knowledge/documents` to list source metadata and chunk counts
without returning document contents. `DELETE /api/v1/knowledge/documents/{source_id}`
removes that source and its chunks only from the authenticated household; the
endpoint returns 404 when the source is not owned by that household.

## Offline retrieval evaluation

The tagged dataset `evals/datasets/retrieval_intents_v1.jsonl` uses the corpus at
`evals/fixtures/retrieval_intents`. Use `--query-type` to select `exact`,
`paraphrase`, `cross-language`, or `unanswerable` queries. Compare
`--retriever bm25`, `bm25-synonyms`, `dense`, and `hybrid` with the same
dataset and corpus. Dense and hybrid send the benchmark text to Gemini.
Use `--rrf-k`, `--bm25-candidates`, and `--vector-candidates` to vary fusion.
Compare `--reranker none` and `--reranker lexical` at the same
`--candidate-depth`. For a local Cross-Encoder, use `--reranker cross-encoder`
and `--rerank-model-path`. The evaluator also reports recall before reranking.
Run `scripts/evaluate_knowledge_grounding.py` to replay fixed evidence and
candidate answers independently from retrieval.

Run the synthetic retrieval benchmark from the project root:

```bash
./.venv/bin/python scripts/evaluate_retrieval.py --k 3
```

Pass `--chunk-chars` and `--overlap-chars` to compare chunk configurations on
the same labels. Use `--chunk-strategy` for the strategy comparison and
`--chinese-tokenizer` for unigram, bigram, trigram, or optional Jieba (installed
separately). The application setting is `KNOWLEDGE_CHINESE_TOKENIZER`.
Reports include chunk count, mean chunk length, and local build and search times.
Set `KNOWLEDGE_MMR_LAMBDA` to enable diversified result selection after deduplication.

Compare the experimental sparse-vector fusion with BM25 using
`./.venv/bin/python scripts/evaluate_retrieval.py --k 3 --retriever sparse-hybrid`.
This candidate fuses BM25 and TF-IDF cosine rankings with reciprocal-rank
fusion; it is a lexical baseline, not a semantic embedding model. To evaluate
Gemini dense embeddings plus BM25 RRF, set `GEMINI_API_KEY` and run
`./.venv/bin/python scripts/evaluate_retrieval.py --k 3 --retriever hybrid`.
That command sends only the synthetic fixture chunks and benchmark queries to
Gemini. It requires network access and may incur API usage.

The versioned relevance set is `evals/datasets/retrieval_v1.jsonl`; its four
sources live in `evals/fixtures/retrieval_sources`. They contain fictional
profile, schedule, appointment, and grooming notes, not real pet-care guidance.
Labels are judged at the source level and may use graded relevance for nDCG.
The evaluator reports macro Precision@k, Recall@k, MRR, nDCG@k, and HitRate@k,
plus per-query rankings. It separately reports answerable-query metrics and
unanswerable correct-abstention/false-evidence rates.
BM25 and sparse-hybrid modes run locally and make no model calls. Save a local
JSON report with `--report evals/reports/retrieval_v1.json`; generated reports
are ignored by Git.

The current 30-query, 20-source BM25 baseline at k=3 is Precision@3 0.211,
Recall@3 0.633, MRR 0.572, nDCG@3 0.588, and HitRate@3 0.633. All three
unanswerable queries returned unrelated passages. This expanded set includes
nearby topics and repeated pet names to expose weak matches; these results
describe only synthetic fixtures and are not a production-quality claim.

The experimental BM25+TF-IDF fusion scored Precision@3 0.200, Recall@3 0.600,
MRR 0.561, nDCG@3 0.571, and HitRate@3 0.600 on the same set. Since it did not
improve the baseline, `KnowledgeService` continues to use BM25 by default.

The Gemini semantic hybrid was evaluated on 2026-12-12 with
`gemini-embedding-001`. It scored Precision@3 0.256, Recall@3 0.767, MRR 0.678,
nDCG@3 0.701, and HitRate@3 0.767, improving all five metrics over the BM25
baseline on these synthetic cases. This small fixture result is directional,
not a production quality guarantee. The application stays on BM25 by default;
opt in with `KNOWLEDGE_RETRIEVER=hybrid` only after deciding that sending
household knowledge chunks and queries to Gemini is appropriate.
