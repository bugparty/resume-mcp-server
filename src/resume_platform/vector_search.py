from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

try:
    from chromadb import PersistentClient
except Exception:  # pragma: no cover - dependency guard
    PersistentClient = None

from resume_platform.infrastructure.bootstrap import bootstrap
from resume_platform.infrastructure.llm_config import get_embedding_model
from resume_platform.infrastructure.settings import get_settings
from resume_platform.resume.model import (
    PRESENT,
    PartialDate,
    Record,
    Resume,
    Value,
    plain,
    record_path,
)
from resume_platform.resume.repository import list_versions, load_model

COLLECTION_NAME = "resume_entries"
INDEXED_TYPES = ("experience", "projects", "volunteering")


@dataclass
class ChunkRecord:
    id: str
    text: str
    metadata: dict[str, Any]


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _normalize_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _chunk_id(level: str, text: str) -> str:
    # Ids and positions stay out, so identical content in several versions
    # merges and an unchanged bullet keeps its embedding.
    digest = hashlib.sha256(f"{level}\0{text}".encode()).hexdigest()
    return f"chunk_{digest}"


def _iso(value: Value | None) -> str:
    if value is PRESENT:
        return "present"
    if isinstance(value, PartialDate):
        parts = [f"{value.year:04d}"]
        parts += [f"{part:02d}" for part in (value.month, value.day) if part]
        return "-".join(parts)
    return ""


def _period(record: Record) -> str:
    dates = (_iso(record.fields.get(name)) for name in ("start", "end"))
    return " - ".join(date for date in dates if date)


def _field(record: Record, *names: str) -> str:
    return next(
        (plain(record.fields[name]) for name in names if record.fields.get(name)), ""
    )


def _entry_text(record: Record) -> str:
    """The entry as labelled plain text, markup removed."""
    lines = [
        f"{name.capitalize()}: {plain(value)}"
        for name, value in record.fields.items()
        if name not in ("start", "end", "url") and plain(value)
    ]
    if _period(record):
        lines.append(f"Dates: {_period(record)}")
    if record.lists.get("stack"):
        lines.append("Stack: " + ", ".join(map(plain, record.lists["stack"])))
    if record.bullets:
        lines.append("Bullets:")
        lines.extend(f"- {plain(bullet)}" for bullet in record.bullets)
    return "\n".join(lines).strip()


def _build_chunks_from_resume(version: str, resume: Resume) -> list[ChunkRecord]:
    chunks: list[ChunkRecord] = []
    for section in resume.sections:
        if section.type not in INDEXED_TYPES:
            continue
        for record in section.records:
            path = record_path(section.id, record)
            metadata = {
                "entry_type": section.type,
                "title": _field(record, "position", "name"),
                "organization": _field(record, "company", "organization"),
                "period": _period(record),
                "location": _field(record, "location"),
                "section_id": section.id,
                "versions": version,
            }
            pieces = [("entry", _entry_text(record), path)]
            pieces += [
                ("bullet", plain(bullet).strip(), f"{path}/bullet[{number}]")
                for number, bullet in enumerate(record.bullets, 1)
            ]
            for level, text, location in pieces:
                if not text:
                    continue
                where = [{"version": version, "path": location}]
                chunks.append(
                    ChunkRecord(
                        id=_chunk_id(level, text),
                        text=text,
                        metadata={
                            **metadata,
                            "chunk_level": level,
                            "locations": json.dumps(where),
                        },
                    )
                )
    return chunks


def _merge_chunks(chunks: list[ChunkRecord]) -> list[ChunkRecord]:
    """One chunk per distinct text, listing every place that holds it."""
    merged: dict[str, ChunkRecord] = {}
    versions: dict[str, set[str]] = {}
    locations: dict[str, dict[tuple[str, str], None]] = {}
    for chunk in chunks:
        merged.setdefault(chunk.id, chunk)
        versions.setdefault(chunk.id, set()).update(
            _split_versions(chunk.metadata["versions"])
        )
        locations.setdefault(chunk.id, {}).update(
            dict.fromkeys(
                (place["version"], place["path"])
                for place in json.loads(chunk.metadata["locations"])
            )
        )
    for chunk_id, chunk in merged.items():
        chunk.metadata["versions"] = ",".join(sorted(versions[chunk_id]))
        chunk.metadata["locations"] = json.dumps(
            [{"version": v, "path": p} for v, p in locations[chunk_id]]
        )
    return list(merged.values())


def _get_client_and_collection():
    if PersistentClient is None:
        raise RuntimeError(
            "chromadb is not installed. Please install dependencies and run again."
        )
    settings = get_settings()
    client = PersistentClient(path=str(settings.vector_db_dir))
    collection = client.get_or_create_collection(
        name=COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},
    )
    return client, collection


def _ensure_filesystems_initialized() -> None:
    """Assemble the runtime if a caller reached us without booting one.

    Delegates to the composition root rather than repeating the
    is_initialized()/init_filesystems() guard; bootstrap() is idempotent, so
    this is a no-op once a server or test session has started. See ADR-0001.
    """
    bootstrap()


def _read_status() -> dict[str, Any]:
    status_path = get_settings().index_status_path
    if not status_path.exists():
        return {
            "stale": True,
            "exists": False,
            "last_built_at": None,
            "last_reason": "index_not_initialized",
        }

    try:
        payload = json.loads(status_path.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            return payload
    except Exception:
        pass

    return {
        "stale": True,
        "exists": False,
        "last_built_at": None,
        "last_reason": "invalid_status_file",
    }


def _write_status(payload: dict[str, Any]) -> None:
    status_path = get_settings().index_status_path
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def mark_index_stale(reason: str = "resume_updated") -> dict[str, Any]:
    status = _read_status()
    status.update(
        {
            "stale": True,
            "last_reason": reason,
            "updated_at": _utc_now_iso(),
        }
    )
    _write_status(status)
    return status


def _batch(items: list[str], batch_size: int = 64) -> list[list[str]]:
    return [
        items[index : index + batch_size] for index in range(0, len(items), batch_size)
    ]


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    try:
        return list(value)
    except TypeError:
        return []


def _split_versions(value: Any) -> list[str]:
    text = _normalize_text(value)
    if not text:
        return []
    return [part.strip() for part in text.split(",") if part.strip()]


#: Entries at least this similar (cosine) are shown as one result.
SIMILAR_ENTRY = 0.92
#: Candidates read per requested result, so merging still leaves ``top_k``.
CANDIDATE_FACTOR = 4
_RESULT_FIELDS = ("entry_type", "chunk_level", "title", "organization", "period")


def _build_search_result_item(
    *, rank: int, document: str, metadata: dict[str, Any], distance: Any
) -> dict[str, Any]:
    similarity = None
    if isinstance(distance, (float, int)):
        similarity = round(max(0.0, 1.0 - float(distance)), 3)
    item: dict[str, Any] = {"rank": rank, "score": similarity, "text": document}
    for name in _RESULT_FIELDS:
        if metadata.get(name):
            item[name] = metadata[name]
    item["locations"] = json.loads(metadata.get("locations") or "[]")
    return item


def _cosine(a: Any, b: Any) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = (sum(x * x for x in a) * sum(y * y for y in b)) ** 0.5
    return dot / norm if norm else 0.0


def _merge_similar(
    candidates: list[tuple[dict[str, Any], Any]], top_k: int
) -> list[dict[str, Any]]:
    """Keep the best ``top_k`` results; one that is nearly the same text as a
    better one is listed under it as ``similar``, not among its locations."""
    kept: list[tuple[dict[str, Any], Any]] = []
    for item, vector in candidates:
        twin = next(
            (k for k, v in kept if _cosine(vector, v) >= SIMILAR_ENTRY),
            None,
        )
        if twin is not None:
            # Its locations hold other text, so they stay apart from the
            # shown result's own.
            twin.setdefault("similar", []).extend(
                {
                    **loc,
                    "score": item["score"],
                    "preview": item["text"].split("\n", 1)[0][:80],
                }
                for loc in item["locations"]
            )
        elif len(kept) < top_k:
            kept.append((item, vector))
    return [item for item, _ in kept]


def _embedding_context(provider: str, embedding_model: Any) -> str:
    model_name = _normalize_text(getattr(embedding_model, "model", "")) or "unknown"
    return f"provider={provider}, model={model_name}"


def _embed_documents_with_validation(
    embedding_model: Any, documents: list[str], provider: str
) -> list[list[float]]:
    try:
        vectors = embedding_model.embed_documents(documents)
    except Exception as exc:
        raise RuntimeError(
            "Failed to generate document embeddings. "
            f"Check embedding endpoint/model compatibility ({_embedding_context(provider, embedding_model)}): {exc}"
        ) from exc

    if vectors is None:
        raise RuntimeError(
            "Embedding API returned no document vectors (None). "
            f"Check embedding endpoint/model compatibility ({_embedding_context(provider, embedding_model)})."
        )
    if not isinstance(vectors, list):
        raise RuntimeError(
            "Embedding API returned an invalid document vectors payload. "
            f"Expected list, got {type(vectors).__name__} ({_embedding_context(provider, embedding_model)})."
        )
    if len(vectors) != len(documents):
        raise RuntimeError(
            "Embedding API returned a mismatched document vector count. "
            f"Expected {len(documents)}, got {len(vectors)} ({_embedding_context(provider, embedding_model)})."
        )
    return vectors


def _embed_query_with_validation(
    embedding_model: Any, query_text: str, provider: str
) -> list[float]:
    try:
        vector = embedding_model.embed_query(query_text)
    except Exception as exc:
        raise RuntimeError(
            "Failed to generate query embedding. "
            f"Check embedding endpoint/model compatibility ({_embedding_context(provider, embedding_model)}): {exc}"
        ) from exc

    if vector is None:
        raise RuntimeError(
            "Embedding API returned no query embedding (None). "
            f"Check embedding endpoint/model compatibility ({_embedding_context(provider, embedding_model)})."
        )
    if not isinstance(vector, list):
        raise RuntimeError(
            "Embedding API returned an invalid query embedding payload. "
            f"Expected list, got {type(vector).__name__} ({_embedding_context(provider, embedding_model)})."
        )
    return vector


def build_index(force_rebuild: bool = False) -> dict[str, Any]:
    _ensure_filesystems_initialized()
    _, collection = _get_client_and_collection()

    all_chunks: list[ChunkRecord] = []
    versions = list_versions()
    for version in versions:
        all_chunks.extend(_build_chunks_from_resume(version, load_model(version)))

    merged_chunks = _merge_chunks(all_chunks)

    existing = collection.get(include=["metadatas", "documents", "embeddings"])
    existing_ids = _as_list(existing.get("ids"))
    existing_documents = _as_list(existing.get("documents"))
    existing_embeddings = _as_list(existing.get("embeddings"))

    existing_by_id: dict[str, dict[str, Any]] = {}
    for idx, item_id in enumerate(existing_ids):
        existing_by_id[item_id] = {
            "document": (
                existing_documents[idx] if idx < len(existing_documents) else ""
            ),
            "embedding": (
                existing_embeddings[idx] if idx < len(existing_embeddings) else None
            ),
        }

    target_ids = [chunk.id for chunk in merged_chunks]
    target_set = set(target_ids)

    to_embed_ids: list[str] = []
    to_embed_docs: list[str] = []
    to_embed_meta: list[dict[str, Any]] = []

    cached_ids: list[str] = []
    cached_docs: list[str] = []
    cached_meta: list[dict[str, Any]] = []
    cached_embeddings: list[list[float]] = []

    for chunk in merged_chunks:
        existing_item = existing_by_id.get(chunk.id)
        if (
            not force_rebuild
            and existing_item is not None
            and existing_item.get("embedding") is not None
            and existing_item.get("document") == chunk.text
        ):
            cached_ids.append(chunk.id)
            cached_docs.append(chunk.text)
            cached_meta.append(chunk.metadata)
            cached_embeddings.append(existing_item["embedding"])
            continue

        to_embed_ids.append(chunk.id)
        to_embed_docs.append(chunk.text)
        to_embed_meta.append(chunk.metadata)

    if cached_ids:
        collection.upsert(
            ids=cached_ids,
            documents=cached_docs,
            metadatas=cached_meta,
            embeddings=cached_embeddings,
        )

    new_embedding_count = 0
    if to_embed_ids:
        provider = get_settings().embedding_provider
        embedding_model = get_embedding_model(provider)
        embedded_vectors: list[list[float]] = []
        for doc_batch in _batch(to_embed_docs, batch_size=64):
            batch_vectors = _embed_documents_with_validation(
                embedding_model, doc_batch, provider
            )
            embedded_vectors.extend(batch_vectors)

        collection.upsert(
            ids=to_embed_ids,
            documents=to_embed_docs,
            metadatas=to_embed_meta,
            embeddings=embedded_vectors,
        )
        new_embedding_count = len(to_embed_ids)

    stale_ids = [item_id for item_id in existing_ids if item_id not in target_set]
    if stale_ids:
        collection.delete(ids=stale_ids)

    entry_count = sum(
        1 for chunk in merged_chunks if chunk.metadata.get("chunk_level") == "entry"
    )
    bullet_count = sum(
        1 for chunk in merged_chunks if chunk.metadata.get("chunk_level") == "bullet"
    )

    status_payload = {
        "stale": False,
        "exists": True,
        "last_built_at": _utc_now_iso(),
        "last_reason": "manual_rebuild" if force_rebuild else "auto_or_manual_rebuild",
        "versions_indexed": versions,
        "total_chunks": len(merged_chunks),
        "entry_chunks": entry_count,
        "bullet_chunks": bullet_count,
        "cached_embeddings": len(cached_ids),
        "new_embeddings": new_embedding_count,
    }
    _write_status(status_payload)
    return status_payload


def ensure_index_ready() -> dict[str, Any]:
    status = _read_status()
    if status.get("stale", True) or not status.get("exists", False):
        rebuild_result = build_index(force_rebuild=False)
        rebuild_result["auto_rebuilt"] = True
        return rebuild_result

    status["auto_rebuilt"] = False
    return status


def get_index_status() -> dict[str, Any]:
    status = _read_status()
    try:
        _, collection = _get_client_and_collection()
        status["collection_count"] = collection.count()
    except Exception:
        status["collection_count"] = 0
    return status


def search_entries(
    query: str,
    entry_type: str | None = None,
    chunk_level: str = "entry",
    top_k: int = 5,
) -> dict[str, Any]:
    query_text = _normalize_text(query)
    if not query_text:
        raise ValueError("Query must not be empty.")

    normalized_level = _normalize_text(chunk_level).lower() or "entry"
    if normalized_level not in {"entry", "bullet"}:
        raise ValueError("chunk_level must be one of: entry, bullet.")

    normalized_type = _normalize_text(entry_type).lower()
    if normalized_type in {"all", "both", ""}:
        normalized_type = ""
    if normalized_type and normalized_type not in INDEXED_TYPES:
        allowed = ", ".join(INDEXED_TYPES)
        raise ValueError(f"entry_type must be one of: {allowed}, all.")

    ensure_state = ensure_index_ready()

    _, collection = _get_client_and_collection()
    provider = get_settings().embedding_provider
    embedding_model = get_embedding_model(provider)
    query_vector = _embed_query_with_validation(embedding_model, query_text, provider)

    where_filter: dict[str, Any] = {"chunk_level": normalized_level}
    if normalized_type:
        where_filter = {
            "$and": [
                {"chunk_level": normalized_level},
                {"entry_type": normalized_type},
            ]
        }

    wanted = max(1, top_k)
    asked = wanted * CANDIDATE_FACTOR
    while True:
        result = collection.query(
            query_embeddings=[query_vector],
            n_results=asked,
            where=where_filter,
            include=["documents", "metadatas", "distances", "embeddings"],
        )
        documents = (result.get("documents") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        vectors = (result.get("embeddings") or [[]])[0]

        candidates = [
            (
                _build_search_result_item(
                    rank=0,
                    document=document,
                    metadata=metadatas[idx] if idx < len(metadatas) else {},
                    distance=distances[idx] if idx < len(distances) else None,
                ),
                vectors[idx],
            )
            for idx, document in enumerate(documents)
        ]
        results = _merge_similar(candidates, wanted)
        # Merging can leave fewer than asked for; read more until it does not
        # or the index has nothing further that matches.
        if len(results) >= wanted or len(documents) < asked:
            break
        asked *= 2
    for rank, item in enumerate(results, 1):
        item["rank"] = rank

    return {
        "request": {
            "query": query_text,
            "entry_type": normalized_type or "all",
            "chunk_level": normalized_level,
            "top_k": top_k,
        },
        "result_count": len(results),
        "results": results,
        # The index status is get_vector_index_status; only a rebuild matters here.
        **({"index_rebuilt": True} if ensure_state.get("auto_rebuilt") else {}),
    }
