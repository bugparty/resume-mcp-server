from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

import pytest

from resume_platform import vector_search
from resume_platform.infrastructure import llm_config
from resume_platform.resume import document, model


def _sample_resume(bullet: str = "Built distributed systems for inference."):
    return model.from_xml(
        document.parse(
            f"""<resume lang="en">
  <header><first_name>A</first_name><last_name>B</last_name></header>
  <layout template="awesome-cv"><order>
    <ref id="experience"/><ref id="projects"/><ref id="skills"/>
  </order></layout>
  <experience id="experience" title="Work">
    <entry id="ml">
      <position>ML Engineer</position><company><b>OpenAI</b></company>
      <location>Remote</location><start>2024</start><end>present</end>
      <stack><item>Go</item><item>CUDA</item></stack>
      <bullet>{bullet}</bullet>
      <bullet>Improved <code>retrieval</code> quality for resume search.</bullet>
    </entry>
  </experience>
  <projects id="projects" title="Projects">
    <entry id="rm">
      <name>Resume MCP</name><organization>Personal</organization>
      <start>2025</start>
      <bullet>Implemented vector search with bullet-level indexing.</bullet>
    </entry>
  </projects>
  <skills id="skills" title="Skills"><tools><item>Git</item></tools></skills>
</resume>"""
        )
    )


def _reordered_resume():
    """The same experience entry, behind another one."""
    resume = _sample_resume()
    experience = resume.sections[0]
    other = dataclasses.replace(
        experience.records[0],
        id="zz",
        fields={"position": (model.Text("Intern"),)},
        bullets=(),
        lists={},
    )
    moved = dataclasses.replace(experience, records=(other, *experience.records))
    return dataclasses.replace(resume, sections=(moved, *resume.sections[1:]))


class FakeEmbeddings:
    def __init__(self) -> None:
        self.embed_documents_calls: list[list[str]] = []
        self.embed_query_calls: list[str] = []

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.embed_documents_calls.append(list(texts))
        return [[float(len(text)), float(index)] for index, text in enumerate(texts)]

    def embed_query(self, text: str) -> list[float]:
        self.embed_query_calls.append(text)
        return [float(len(text)), 1.0]


class FakeCollection:
    def __init__(self, existing: dict[str, dict] | None = None) -> None:
        self.store = existing or {}
        self.last_query: dict | None = None

    def get(self, include: list[str] | None = None) -> dict:
        ids = list(self.store.keys())
        return {
            "ids": ids,
            "documents": [self.store[item_id]["document"] for item_id in ids],
            "embeddings": [self.store[item_id]["embedding"] for item_id in ids],
            "metadatas": [self.store[item_id]["metadata"] for item_id in ids],
        }

    def upsert(
        self,
        *,
        ids: list[str],
        documents: list[str],
        metadatas: list[dict],
        embeddings: list[list[float]],
    ) -> None:
        for item_id, text, metadata, embedding in zip(
            ids, documents, metadatas, embeddings, strict=True
        ):
            self.store[item_id] = {
                "document": text,
                "metadata": metadata,
                "embedding": embedding,
            }

    def delete(self, ids: list[str]) -> None:
        for item_id in ids:
            self.store.pop(item_id, None)

    def count(self) -> int:
        return len(self.store)

    def query(
        self,
        *,
        query_embeddings: list[list[float]],
        n_results: int,
        where: dict,
        include: list[str],
    ) -> dict:
        self.last_query = {
            "query_embeddings": query_embeddings,
            "n_results": n_results,
            "where": where,
            "include": include,
        }
        return {
            "documents": [
                [
                    "Built distributed systems for inference.",
                    "Implemented vector search with bullet-level indexing.",
                ]
            ],
            "metadatas": [
                [
                    {"entry_type": "experience", "chunk_level": "bullet"},
                    {"entry_type": "projects", "chunk_level": "bullet"},
                ]
            ],
            "distances": [[0.1, 0.4]],
            "embeddings": [[[1.0, 0.0], [0.0, 1.0]]],
        }


def test_build_chunks_from_resume_extracts_entry_and_bullet_metadata() -> None:
    chunks = vector_search._build_chunks_from_resume("resume_a", _sample_resume())

    assert len(chunks) == 5

    entry_chunk = next(c for c in chunks if c.metadata["chunk_level"] == "entry")
    assert entry_chunk.metadata["entry_type"] == "experience"
    assert entry_chunk.metadata["versions"] == "resume_a"
    assert entry_chunk.metadata["title"] == "ML Engineer"
    assert entry_chunk.metadata["organization"] == "OpenAI"
    assert entry_chunk.metadata["period"] == "2024 - present"
    assert entry_chunk.text.splitlines() == [
        "Position: ML Engineer",
        "Company: OpenAI",
        "Location: Remote",
        "Dates: 2024 - present",
        "Stack: Go, CUDA",
        "Bullets:",
        "- Built distributed systems for inference.",
        "- Improved retrieval quality for resume search.",
    ]
    assert json.loads(entry_chunk.metadata["locations"]) == [
        {"version": "resume_a", "path": "experience/entry[@id='ml']"}
    ]

    bullet_chunk = next(
        c
        for c in chunks
        if c.metadata["chunk_level"] == "bullet"
        and c.metadata["entry_type"] == "projects"
    )
    assert bullet_chunk.text == "Implemented vector search with bullet-level indexing."
    assert bullet_chunk.metadata["title"] == "Resume MCP"
    assert bullet_chunk.metadata["organization"] == "Personal"
    assert json.loads(bullet_chunk.metadata["locations"])[0]["path"] == (
        "projects/entry[@id='rm']/bullet[1]"
    )


def test_markup_is_not_embedded() -> None:
    chunks = vector_search._build_chunks_from_resume("a", _sample_resume())
    assert not any("<" in c.text or "**" in c.text or "`" in c.text for c in chunks)
    assert any(
        c.text == "Improved retrieval quality for resume search." for c in chunks
    )


def test_locations_cover_every_version() -> None:
    chunks = vector_search._build_chunks_from_resume("resume_a", _sample_resume())
    chunks += vector_search._build_chunks_from_resume("resume_b", _reordered_resume())

    merged = vector_search._merge_chunks(chunks)

    assert len(merged) == 6  # the extra entry
    shared = next(c for c in merged if c.text.startswith("Position: ML Engineer"))
    assert shared.metadata["versions"] == "resume_a,resume_b"
    assert json.loads(shared.metadata["locations"]) == [
        {"version": "resume_a", "path": "experience/entry[@id='ml']"},
        {"version": "resume_b", "path": "experience/entry[@id='ml']"},
    ]
    bullet = next(c for c in merged if c.text.startswith("Built distributed"))
    assert [loc["version"] for loc in json.loads(bullet.metadata["locations"])] == [
        "resume_a",
        "resume_b",
    ]


def test_build_index_reuses_cached_embeddings_and_writes_status(
    monkeypatch, tmp_path: Path
) -> None:
    settings = vector_search.get_settings()
    monkeypatch.setattr(
        vector_search,
        "get_settings",
        lambda: type(
            "Settings",
            (),
            {
                "vector_db_dir": tmp_path / "vector_db",
                "index_status_path": tmp_path / "vector_db" / "index_status.json",
                "embedding_provider": settings.embedding_provider,
                "resume_fs_url": "mem://",
                "jd_fs_url": "mem://",
            },
        )(),
    )
    monkeypatch.setattr(vector_search, "list_versions", lambda: ["resume_a"])
    monkeypatch.setattr(vector_search, "load_model", lambda version: _sample_resume())

    fresh_chunks = vector_search._merge_chunks(
        vector_search._build_chunks_from_resume("resume_a", _sample_resume())
    )
    cached_chunk = fresh_chunks[0]
    fake_collection = FakeCollection(
        {
            cached_chunk.id: {
                "document": cached_chunk.text,
                "metadata": cached_chunk.metadata,
                "embedding": [0.5, 0.6],
            }
        }
    )
    monkeypatch.setattr(
        vector_search, "_get_client_and_collection", lambda: (object(), fake_collection)
    )
    fake_embeddings = FakeEmbeddings()
    monkeypatch.setattr(
        vector_search, "get_embedding_model", lambda provider=None: fake_embeddings
    )

    result = vector_search.build_index()

    assert result["exists"] is True
    assert result["entry_chunks"] == 2
    assert result["bullet_chunks"] == 3
    assert result["cached_embeddings"] == 1
    assert result["new_embeddings"] == 4
    assert len(fake_embeddings.embed_documents_calls) == 1
    assert (tmp_path / "vector_db" / "index_status.json").exists()


def test_bullet_edit_reembeds_only_that_bullet(monkeypatch) -> None:
    collection, embeddings = FakeCollection(), FakeEmbeddings()
    stored = {"resume_a": _sample_resume()}
    monkeypatch.setattr(vector_search, "list_versions", lambda: ["resume_a"])
    monkeypatch.setattr(vector_search, "load_model", stored.__getitem__)
    monkeypatch.setattr(
        vector_search, "_get_client_and_collection", lambda: (object(), collection)
    )
    monkeypatch.setattr(
        vector_search, "get_embedding_model", lambda provider=None: embeddings
    )
    vector_search.build_index()
    stored["resume_a"] = _sample_resume("Built a new thing.")

    result = vector_search.build_index()

    # The changed bullet and the entry that contains it; the other bullets of
    # that entry keep their embeddings.
    assert result["new_embeddings"] == 2
    assert [text.splitlines()[0] for text in embeddings.embed_documents_calls[-1]] == [
        "Position: ML Engineer",
        "Built a new thing.",
    ]


def test_search_results_list_locations(monkeypatch) -> None:
    item = vector_search._build_search_result_item(
        rank=1,
        document="d",
        metadata={"locations": '[{"version": "a", "path": "p"}]', "versions": "a"},
        distance=0.25,
    )
    assert item["locations"] == [{"version": "a", "path": "p"}]
    assert "indices" not in item


def test_ensure_filesystems_initialized_delegates_to_bootstrap(monkeypatch) -> None:
    # The guard no longer reimplements is_initialized()/init_filesystems(); it
    # defers to the composition root, which is idempotent (see ADR-0001).
    bootstrap_calls: list[int] = []

    monkeypatch.setattr(vector_search, "bootstrap", lambda: bootstrap_calls.append(1))

    vector_search._ensure_filesystems_initialized()

    assert bootstrap_calls == [1]


def test_search_entries_applies_filters_and_returns_similarity(monkeypatch) -> None:
    fake_collection = FakeCollection()
    fake_embeddings = FakeEmbeddings()

    monkeypatch.setattr(
        vector_search, "ensure_index_ready", lambda: {"auto_rebuilt": False}
    )
    monkeypatch.setattr(
        vector_search, "_get_client_and_collection", lambda: (object(), fake_collection)
    )
    monkeypatch.setattr(
        vector_search, "get_embedding_model", lambda provider=None: fake_embeddings
    )
    monkeypatch.setattr(
        vector_search,
        "get_settings",
        lambda: type("Settings", (), {"embedding_provider": "google"})(),
    )

    result = vector_search.search_entries(
        query="distributed systems",
        entry_type="experience",
        chunk_level="bullet",
        top_k=2,
    )

    assert result["request"]["entry_type"] == "experience"
    assert result["request"]["chunk_level"] == "bullet"
    assert result["result_count"] == 2
    assert len(result["results"]) == 2
    first = result["results"][0]
    assert first["score"] == 0.9
    assert (first["entry_type"], first["chunk_level"]) == ("experience", "bullet")
    assert first["text"].startswith("Built distributed")
    assert set(result) == {"request", "result_count", "results"}
    assert not {"preview", "source", "metadata", "score_percent"} & set(first)
    assert fake_collection.last_query is not None
    assert fake_collection.last_query["where"] == {
        "$and": [
            {"chunk_level": "bullet"},
            {"entry_type": "experience"},
        ]
    }
    assert fake_embeddings.embed_query_calls == ["distributed systems"]


def test_get_embedding_model_caches_by_provider(monkeypatch) -> None:
    class FakeGoogleEmbeddings:
        def __init__(self, *, model: str, google_api_key: str) -> None:
            self.model = model
            self.google_api_key = google_api_key

    class FakeOpenAIEmbeddings:
        def __init__(
            self,
            *,
            model: str,
            api_key: str,
            base_url: str | None = None,
            check_embedding_ctx_length: bool | None = None,
            tiktoken_enabled: bool | None = None,
        ) -> None:
            self.model = model
            self.api_key = api_key
            self.base_url = base_url
            self.check_embedding_ctx_length = check_embedding_ctx_length
            self.tiktoken_enabled = tiktoken_enabled

    monkeypatch.setenv("GOOGLE_API_KEY", "google-test-key")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:1234/v1")
    monkeypatch.setenv(
        "OPENAI_EMBEDDING_MODEL",
        "text-embedding-embedder_collection/nomic-embed-text-v2-moe",
    )
    monkeypatch.setattr(
        llm_config, "GoogleGenerativeAIEmbeddings", FakeGoogleEmbeddings
    )
    monkeypatch.setattr(llm_config, "OpenAIEmbeddings", FakeOpenAIEmbeddings)
    monkeypatch.setattr(llm_config, "_google_embeddings", None)
    monkeypatch.setattr(llm_config, "_openai_embeddings", None)

    google_first = llm_config.get_embedding_model("google")
    google_second = llm_config.get_embedding_model("google")
    openai_first = llm_config.get_embedding_model("openai")
    openai_second = llm_config.get_embedding_model("openai")

    assert google_first is google_second
    assert google_first.model == "models/gemini-embedding-001"
    assert openai_first is openai_second
    assert (
        openai_first.model
        == "text-embedding-embedder_collection/nomic-embed-text-v2-moe"
    )
    assert openai_first.base_url == "http://127.0.0.1:1234/v1"
    assert openai_first.check_embedding_ctx_length is False
    assert openai_first.tiktoken_enabled is False


def test_search_entries_returns_clear_error_when_embedding_call_fails(
    monkeypatch,
) -> None:
    class BrokenEmbeddings:
        model = "text-embedding-3-small"

        def embed_query(self, text: str) -> list[float]:
            raise TypeError("'NoneType' object is not iterable")

    monkeypatch.setattr(
        vector_search, "ensure_index_ready", lambda: {"auto_rebuilt": False}
    )
    monkeypatch.setattr(
        vector_search,
        "_get_client_and_collection",
        lambda: (object(), FakeCollection()),
    )
    monkeypatch.setattr(
        vector_search, "get_embedding_model", lambda provider=None: BrokenEmbeddings()
    )
    monkeypatch.setattr(
        vector_search,
        "get_settings",
        lambda: type("Settings", (), {"embedding_provider": "openai"})(),
    )

    with pytest.raises(RuntimeError) as exc_info:
        vector_search.search_entries(query="backend payments", chunk_level="bullet")
    message = str(exc_info.value)
    assert "Failed to generate query embedding" in message
    assert "provider=openai" in message


def test_build_index_returns_clear_error_when_document_embeddings_fail(
    monkeypatch, tmp_path: Path
) -> None:
    class BrokenEmbeddings:
        model = "text-embedding-3-small"

        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            raise TypeError("'NoneType' object is not iterable")

    monkeypatch.setattr(
        vector_search,
        "get_settings",
        lambda: type(
            "Settings",
            (),
            {
                "vector_db_dir": tmp_path / "vector_db",
                "index_status_path": tmp_path / "vector_db" / "index_status.json",
                "embedding_provider": "openai",
                "resume_fs_url": "mem://",
                "jd_fs_url": "mem://",
            },
        )(),
    )
    monkeypatch.setattr(vector_search, "list_versions", lambda: ["resume_a"])
    monkeypatch.setattr(vector_search, "load_model", lambda version: _sample_resume())
    monkeypatch.setattr(
        vector_search,
        "_get_client_and_collection",
        lambda: (object(), FakeCollection()),
    )
    monkeypatch.setattr(
        vector_search, "get_embedding_model", lambda provider=None: BrokenEmbeddings()
    )

    with pytest.raises(RuntimeError) as exc_info:
        vector_search.build_index(force_rebuild=True)
    message = str(exc_info.value)
    assert "Failed to generate document embeddings" in message
    assert "provider=openai" in message


def test_get_embedding_model_uses_openrouter_sdk_when_base_url_is_openrouter(
    monkeypatch,
) -> None:
    class FakeEmbeddingsAPI:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def generate(self, *, input, model: str):
            self.calls.append({"input": input, "model": model})
            return {
                "data": [
                    {"embedding": [0.11, 0.22]},
                    {"embedding": [0.33, 0.44]},
                ]
            }

    class FakeOpenRouterClient:
        def __init__(self, api_key: str) -> None:
            self.api_key = api_key
            self.embeddings = FakeEmbeddingsAPI()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return None

    class FakeOpenRouterFactory:
        def __init__(self) -> None:
            self.instances: list[FakeOpenRouterClient] = []

        def __call__(self, *, api_key: str):
            client = FakeOpenRouterClient(api_key=api_key)
            self.instances.append(client)
            return client

    fake_factory = FakeOpenRouterFactory()
    fake_module = type("FakeOpenRouterModule", (), {"OpenRouter": fake_factory})()
    monkeypatch.setitem(sys.modules, "openrouter", fake_module)

    monkeypatch.setenv("OPENAI_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("OPENAI_EMBEDDING_MODEL", "Taurus")
    monkeypatch.setenv("OPENROUTER_API_KEY", "openrouter-test-key")
    monkeypatch.setattr(llm_config, "_openrouter_embeddings", None)
    monkeypatch.setattr(llm_config, "_openai_embeddings", None)

    model = llm_config.get_embedding_model("openai")
    vectors = model.embed_documents(["alpha", "beta"])
    query_vector = model.embed_query("gamma")

    assert vectors == [[0.11, 0.22], [0.33, 0.44]]
    assert query_vector == [0.11, 0.22]
    assert len(fake_factory.instances) == 2
    assert fake_factory.instances[0].api_key == "openrouter-test-key"
    assert fake_factory.instances[0].embeddings.calls[0] == {
        "input": ["alpha", "beta"],
        "model": "Taurus",
    }


def test_near_duplicates_are_merged_into_one_result(monkeypatch) -> None:
    class Collection(FakeCollection):
        def query(self, *, query_embeddings, n_results, where, include):
            self.last_query = {"n_results": n_results, "include": include}

            def meta(path: str, title: str) -> dict:
                return {
                    "entry_type": "projects",
                    "chunk_level": "entry",
                    "title": title,
                    "locations": json.dumps([{"version": path, "path": "p"}]),
                }

            return {
                "documents": [["llama.cpp CUDA", "llama.cpp CUDA kernels", "Other"]],
                "metadatas": [[meta("a", "L"), meta("b", "L"), meta("c", "O")]],
                "distances": [[0.1, 0.12, 0.2]],
                "embeddings": [[[1.0, 0.0], [0.98, 0.1], [0.0, 1.0]]],
            }

    collection = Collection()
    monkeypatch.setattr(vector_search, "ensure_index_ready", lambda: {})
    monkeypatch.setattr(
        vector_search, "_get_client_and_collection", lambda: (object(), collection)
    )
    monkeypatch.setattr(
        vector_search, "get_embedding_model", lambda provider=None: FakeEmbeddings()
    )
    monkeypatch.setattr(
        vector_search,
        "get_settings",
        lambda: type("Settings", (), {"embedding_provider": "google"})(),
    )

    result = vector_search.search_entries(query="cuda", top_k=2)

    assert collection.last_query["n_results"] > 2, "candidates beyond top_k are read"
    assert "embeddings" in collection.last_query["include"]
    first, second = result["results"]
    assert result["result_count"] == 2
    assert [first["rank"], second["rank"]] == [1, 2]
    assert first["text"] == "llama.cpp CUDA"
    # Only versions holding exactly the shown text are locations; the reworded
    # copy is listed apart, with its own place and score.
    assert [loc["version"] for loc in first["locations"]] == ["a"]
    assert first["similar"] == [
        {
            "version": "b",
            "path": "p",
            "score": 0.88,
            "preview": "llama.cpp CUDA kernels",
        }
    ]
    assert second["text"] == "Other" and "similar" not in second


def test_search_widens_until_merging_leaves_top_k(monkeypatch) -> None:
    class Collection(FakeCollection):
        def __init__(self) -> None:
            super().__init__()
            self.asked: list[int] = []

        def query(self, *, query_embeddings, n_results, where, include):
            self.asked.append(n_results)
            vectors = [[1.0, 0.0]] * 8 + [[0.0, 1.0], [-1.0, 0.0]]
            meta = {"locations": json.dumps([{"version": "v", "path": "p"}])}
            rows = range(min(n_results, len(vectors)))
            return {
                "documents": [[f"doc{i}" for i in rows]],
                "metadatas": [[meta for _ in rows]],
                "distances": [[0.1 for _ in rows]],
                "embeddings": [[vectors[i] for i in rows]],
            }

    collection = Collection()
    monkeypatch.setattr(vector_search, "ensure_index_ready", lambda: {})
    monkeypatch.setattr(
        vector_search, "_get_client_and_collection", lambda: (object(), collection)
    )
    monkeypatch.setattr(
        vector_search, "get_embedding_model", lambda provider=None: FakeEmbeddings()
    )
    monkeypatch.setattr(
        vector_search,
        "get_settings",
        lambda: type("Settings", (), {"embedding_provider": "google"})(),
    )

    result = vector_search.search_entries(query="x", top_k=2)
    assert result["result_count"] == 2
    assert collection.asked == [8, 16]

    collection.asked.clear()
    assert vector_search.search_entries(query="x", top_k=3)["result_count"] == 3
    assert collection.asked == [12]
