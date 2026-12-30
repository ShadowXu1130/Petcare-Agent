"""Local document loading and chunking for the PetCare knowledge base."""

from backend.app.retrieval.documents import KnowledgeChunk, KnowledgeDocument
from backend.app.retrieval.loader import load_markdown_documents
from backend.app.retrieval.chunker import chunk_document
from backend.app.retrieval.embedding_client import (
    EmbeddingError,
    GeminiEmbeddingClient,
    embedding_text,
)
from backend.app.retrieval.hybrid import (
    DenseVectorIndex,
    HybridIndex,
    SparseHybridIndex,
)
from backend.app.retrieval.search import BM25Index, SearchHit, tokenize
from backend.app.retrieval.sparse_vector import SparseTfidfIndex

__all__ = [
    "KnowledgeChunk",
    "KnowledgeDocument",
    "BM25Index",
    "DenseVectorIndex",
    "EmbeddingError",
    "GeminiEmbeddingClient",
    "HybridIndex",
    "SparseHybridIndex",
    "SparseTfidfIndex",
    "SearchHit",
    "chunk_document",
    "embedding_text",
    "load_markdown_documents",
    "tokenize",
]
