import pytest
import os
import threading
from pathlib import Path
from unittest.mock import patch, MagicMock
from langchain_community.document_loaders import DirectoryLoader, TextLoader

from app.rag.retriever import (
    get_knowledge_base_dir,
    init_vector_store,
    get_vector_store,
    clear_vector_store_cache,
    get_rag_answer,
)
from app.agents.errors import AIUnavailableError, RETRIEVAL_ERROR

EXPECTED_KB_FILES = {
    "account-unlock.md",
    "application-access.md",
    "email.md",
    "password.md",
    "software.md",
    "vpn.md",
}

@pytest.fixture(autouse=True)
def cleanup_vector_store_cache():
    """Guarantees that the global vector-store cache is cleared before and after each test,
    even if assertions fail."""
    clear_vector_store_cache()
    try:
        yield
    finally:
        clear_vector_store_cache()

def test_knowledge_base_path_resolves_and_exists():
    kb_dir = get_knowledge_base_dir()
    assert os.path.isabs(kb_dir)
    assert os.path.isdir(kb_dir)
    assert Path(kb_dir).name == "knowledge-base"

def test_knowledge_base_all_six_documents_discovered():
    kb_dir = get_knowledge_base_dir()
    loader = DirectoryLoader(kb_dir, glob="**/*.md", loader_cls=TextLoader)
    documents = loader.load()

    assert len(documents) == 6
    found_files = {Path(doc.metadata.get("source", "")).name for doc in documents}
    assert found_files == EXPECTED_KB_FILES

def test_knowledge_base_custom_env_override(tmp_path, monkeypatch):
    custom_kb = tmp_path / "custom_kb"
    custom_kb.mkdir()
    doc_file = custom_kb / "custom_topic.md"
    doc_file.write_text("# Custom Knowledge\nContent for testing.", encoding="utf-8")

    monkeypatch.setenv("KNOWLEDGE_BASE_DIR", str(custom_kb))
    resolved_dir = get_knowledge_base_dir()
    assert resolved_dir == str(custom_kb)

    loader = DirectoryLoader(resolved_dir, glob="**/*.md", loader_cls=TextLoader)
    documents = loader.load()
    assert len(documents) == 1
    assert "custom_topic.md" in documents[0].metadata.get("source", "")

@patch("app.rag.retriever.Chroma.from_documents")
@patch("app.rag.retriever.BoundedGeminiEmbeddings")
def test_init_vector_store_with_custom_dir(mock_embeddings, mock_chroma, tmp_path, monkeypatch):
    monkeypatch.setattr("app.rag.retriever.get_gemini_api_key", lambda: "fake-key-embeddings-are-mocked")
    temp_kb = tmp_path / "temp_docs"
    temp_kb.mkdir()
    (temp_kb / "guide.md").write_text("Guide content for vector store test", encoding="utf-8")

    mock_chroma.return_value = MagicMock()
    vs = init_vector_store(kb_dir=str(temp_kb))

    assert vs is not None
    assert mock_chroma.called
    splits_arg = mock_chroma.call_args[1]["documents"]
    assert any("guide.md" in s.metadata.get("source", "") for s in splits_arg)

def test_get_vector_store_caching():
    try:
        clear_vector_store_cache()
        mock_vs = MagicMock()
        with patch("app.rag.retriever.init_vector_store", return_value=mock_vs) as mock_init:
            # First call initializes and caches
            vs1 = get_vector_store()
            # Second call returns cached instance without re-initializing
            vs2 = get_vector_store()
            assert vs1 is mock_vs
            assert vs2 is mock_vs
            assert mock_init.call_count == 1
    finally:
        clear_vector_store_cache()

def test_get_vector_store_thread_safe_concurrent_initialization():
    try:
        clear_vector_store_cache()
        mock_vs = MagicMock()
        with patch("app.rag.retriever.init_vector_store", return_value=mock_vs) as mock_init:
            results = []
            def worker():
                vs = get_vector_store()
                results.append(vs)

            threads = [threading.Thread(target=worker) for _ in range(10)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            assert len(results) == 10
            assert all(res is mock_vs for res in results)
            assert mock_init.call_count == 1
    finally:
        clear_vector_store_cache()

def test_get_rag_answer_raises_on_uninitialized_store():
    """Regression: a missing vector store used to return a canned answer marked as resolved."""
    with patch("app.rag.retriever.get_vector_store", return_value=None):
        mock_llm = MagicMock()
        with pytest.raises(AIUnavailableError) as exc:
            get_rag_answer("How do I fix VPN?", "vpn_troubleshooting", mock_llm)
        assert exc.value.reason == RETRIEVAL_ERROR
        mock_llm.invoke.assert_not_called()

def test_get_rag_answer_raises_on_retrieval_failure():
    mock_vs = MagicMock()
    mock_vs.as_retriever.return_value.invoke.side_effect = RuntimeError("embedding quota exceeded")
    with patch("app.rag.retriever.get_vector_store", return_value=mock_vs):
        with pytest.raises(AIUnavailableError) as exc:
            get_rag_answer("How do I fix VPN?", "vpn_troubleshooting", MagicMock())
        assert exc.value.reason == RETRIEVAL_ERROR

def test_init_vector_store_skips_embedding_calls_without_api_key(monkeypatch, tmp_path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    (tmp_path / "doc.md").write_text("content", encoding="utf-8")
    with patch("app.rag.retriever.BoundedGeminiEmbeddings") as mock_embeddings:
        assert init_vector_store(kb_dir=str(tmp_path)) is None
        mock_embeddings.assert_not_called()
