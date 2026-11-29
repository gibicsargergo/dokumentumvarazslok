from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import chromadb

from .chunking import sliding_window
from .config import (
    CHROMA_DIR,
    CHUNK_OVERLAP,
    CHUNK_SIZE,
    COLLECTION_NAME,
    DISTANCE_METRIC,
    RELEVANCE_THRESHOLD,
    RERANK_WEIGHTS,
    RETURN_K,
    SCORE_CLIFF_RATIO,
    TOP_K_CANDIDATES,
)
from .document_file import DocumentFile, load
from .embeddings import Embedder
from .reranker import Reranker


class KnowledgeBase:
    """Search index over document chunks (ChromaDB).

    It stores chunks, vectors and metadata only; the original files live in
    the FileStore and are referenced by path in each chunk's ``source``.
    """

    def __init__(
        self,
        chroma_dir: Path | str = CHROMA_DIR,
        collection_name: str = COLLECTION_NAME,
    ) -> None:
        self.chroma_path = Path(chroma_dir)

        self.client = chromadb.PersistentClient(path=str(self.chroma_path))
        self.collection = self.client.get_or_create_collection(
            name=collection_name,
            metadata={"hnsw:space": DISTANCE_METRIC},
        )
        self.reranker = Reranker(RERANK_WEIGHTS)

    # -- write -----------------------------------------------------------
    def add(
        self,
        path: Path | str,
        title: str | None = None,
        category: str | None = None,
        tags: list[str] | None = None,
        *,
        uploader_id: str,
        is_private: bool = False,
    ) -> dict:
        """Ingest one file: extract, chunk, embed, store.

        The file itself is not copied: it stays where the caller (the
        FileStore) put it, and every chunk's ``source`` metadata points there.
        Deleting the file is likewise the caller's job (see :meth:`delete`).
        *uploader_id* and *is_private* are copied onto every chunk so that
        :meth:`search` can hide private documents from other users.
        """
        src = Path(path).resolve()
        doc: DocumentFile = load(src)  # raises on unsupported extension
        doc_id = uuid.uuid4().hex

        chunks = sliding_window(doc.read_blocks(), CHUNK_SIZE, CHUNK_OVERLAP)
        now = datetime.now(UTC).isoformat()
        texts: list[str] = []
        metadatas: list[chromadb.Metadata] = []
        for idx, (text, page_start, page_end) in enumerate(chunks):
            texts.append(text)
            metadatas.append(
                {
                    "doc_id": doc_id,
                    "title": title or doc.filename,
                    "category": category or "",
                    "tags": ",".join(tags or []),
                    "page_start": -1 if page_start is None else int(page_start),
                    "page_end": -1 if page_end is None else int(page_end),
                    "chunk_index": idx,
                    "source": str(src),
                    "filename": doc.filename,
                    "created_at": now,
                    "uploader_id": uploader_id,
                    "is_private": bool(is_private),
                }
            )

        if not texts:
            return {"id": doc_id, "chunks": 0}

        vectors = Embedder.embed_texts(texts)
        ids = [f"{doc_id}:{i}" for i in range(len(texts))]
        self.collection.upsert(
            ids=ids,
            documents=texts,
            metadatas=metadatas,
            embeddings=vectors.tolist(),
        )
        return {"id": doc_id, "chunks": len(texts)}

    def set_visibility(self, doc_id: str, is_private: bool) -> int:
        """Mirror a document's privacy flag onto all of its chunks; returns the chunk count."""
        existing = self.collection.get(where={"doc_id": doc_id}, include=["metadatas"])
        ids = existing.get("ids", [])
        if ids:
            self.collection.update(
                ids=ids,
                metadatas=[{"is_private": bool(is_private)} for _ in ids],
            )
        return len(ids)

    def update_metadata(
        self,
        doc_id: str,
        *,
        title: str | None = None,
        category: str | None = None,
        tags: list[str] | None = None,
    ) -> int:
        """Mirror metadata edits onto every chunk of *doc_id*; returns the chunk count.

        ``None`` leaves a field unchanged, so callers send only what changed.
        Only the per-chunk metadata copy is rewritten -- text and vectors stay.
        """
        partial: chromadb.Metadata = {}
        if title is not None:
            partial["title"] = title
        if category is not None:
            partial["category"] = category
        if tags is not None:
            partial["tags"] = ",".join(tags)
        if not partial:
            return 0

        ids = self.collection.get(where={"doc_id": doc_id}).get("ids", [])
        if not ids:
            return 0
        self.collection.update(ids=ids, metadatas=[dict(partial) for _ in ids])
        return len(ids)

    # -- read ------------------------------------------------------------
    def delete(self, doc_id: str) -> int:
        """Remove every chunk belonging to *doc_id*; returns the chunk count.

        Only the index is touched. The original file belongs to the FileStore,
        whose ``delete()`` removes it from disk.
        """
        existing = self.collection.get(where={"doc_id": doc_id})
        ids = existing.get("ids", [])
        if ids:
            self.collection.delete(ids=ids)
        return len(ids)

    def list_documents(self) -> list[dict]:
        data = self.collection.get(include=["metadatas"])
        grouped: dict[str, dict] = {}
        for meta in data.get("metadatas") or []:
            doc_id = str(meta.get("doc_id", ""))
            entry = grouped.setdefault(
                doc_id,
                {
                    "id": doc_id,
                    "title": "",
                    "category": "",
                    "tags": [],
                    "chunks": 0,
                    "source": "",
                },
            )
            entry["title"] = meta.get("title", "")
            entry["category"] = meta.get("category", "")
            raw_tags = str(meta.get("tags", ""))
            entry["tags"] = [t for t in raw_tags.split(",") if t]
            entry["chunks"] += 1
            entry["source"] = meta.get("source", "")
        return list(grouped.values())

    def search(
        self,
        query: str,
        k: int | None = None,
        *,
        viewer_id: str | None = None,
        see_all: bool = False,
    ) -> list[dict]:
        """Embed query -> cosine top-N -> BM25+fuzzy rerank -> top-k above threshold.

        Only chunks the caller may see are considered: public chunks plus the
        private ones uploaded by *viewer_id*. ``see_all=True`` (admins) lifts
        the restriction. The filter runs inside the vector query, so hidden
        documents never take up candidate slots.
        """
        k = k or RETURN_K
        count = self.collection.count()
        if count == 0:
            return []

        where: chromadb.Where | None = None
        if not see_all:
            public: chromadb.Where = {"is_private": False}
            where = (
                {"$or": [public, {"uploader_id": viewer_id}]} if viewer_id else public
            )

        qvec = Embedder.embed_query(query).tolist()
        n_results = min(TOP_K_CANDIDATES, count)
        res = self.collection.query(
            query_embeddings=[qvec],
            n_results=n_results,
            where=where,
            include=["documents", "metadatas", "distances"],
        )
        _docs = res["documents"]
        _metas = res["metadatas"]
        _dists = res["distances"]
        docs = _docs[0] if _docs else []
        metas = _metas[0] if _metas else []
        dists = _dists[0] if _dists else []

        candidates = [
            {"text": text, "meta": meta, "cos_sim": max(0.0, 1.0 - dist)}
            for text, meta, dist in zip(docs, metas, dists)
        ]

        ranked = self.reranker.score(query, candidates)

        out: list[dict] = []
        prev_score: float | None = None
        for item in ranked:
            if item["cosine"] < RELEVANCE_THRESHOLD:
                continue
            if prev_score is not None and item["score"] < prev_score * SCORE_CLIFF_RATIO:
                break
            meta = item["meta"]
            page_start = meta.get("page_start", -1)
            page_end = meta.get("page_end", -1)
            out.append(
                {
                    "text": item["text"],
                    "score": round(item["score"], 4),
                    "bm25": round(item["bm25"], 4),
                    "fuzzy": round(item["fuzzy"], 4),
                    "cosine": round(item["cosine"], 4),
                    "title": meta.get("title", ""),
                    "category": meta.get("category", ""),
                    "tags": [t for t in (meta.get("tags", "").split(",")) if t],
                    "page": page_start if page_start >= 0 else None,
                    "page_end": page_end if page_end >= 0 else None,
                    "source": meta.get("source", ""),
                    "filename": meta.get("filename", ""),
                    "doc_id": meta.get("doc_id", ""),
                    "is_private": bool(meta.get("is_private", False)),
                }
            )
            prev_score = item["score"]
            if len(out) >= k:
                break
        return out
