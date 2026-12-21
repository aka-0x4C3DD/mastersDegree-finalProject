# SPDX-License-Identifier: Apache-2.0
"""Vector store backends for RAG (embedded LanceDB + in-memory test store)."""

from clinicalgpt.services.retrieval.vector_store.base import VectorRecord, VectorStore
from clinicalgpt.services.retrieval.vector_store.lancedb_store import LanceDBVectorStore
from clinicalgpt.services.retrieval.vector_store.memory_store import InMemoryVectorStore

__all__ = [
    "InMemoryVectorStore",
    "LanceDBVectorStore",
    "VectorRecord",
    "VectorStore",
]
