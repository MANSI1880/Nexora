import pytest
import os
import threading
from pathlib import Path
from unittest.mock import patch, MagicMock
from langchain_community.document_loaders import DirectoryLoader, TextLoader
from langchain_core.messages import HumanMessage, AIMessage

from app.rag.retriever import (
    get_knowledge_base_dir,
    init_vector_store,
    get_vector_store,
    clear_vector_store_cache,
    get_rag_answer,
    rewrite_query_for_retrieval,
)
from app.agents.orchestrator import rag_node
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

def test_rewrite_query_single_turn_zero_llm_calls():
    """Single-turn rewrite with empty/None history returns original query with zero LLM calls."""
    mock_llm = MagicMock()
    query = "How do I reset my password?"

    # Empty list
    res_empty = rewrite_query_for_retrieval(query, [], mock_llm)
    assert res_empty == query
    mock_llm.invoke.assert_not_called()
    assert not mock_llm.called

    # None history
    res_none = rewrite_query_for_retrieval(query, None, mock_llm)
    assert res_none == query
    mock_llm.invoke.assert_not_called()
    assert not mock_llm.called

def test_rewrite_query_multi_turn_invokes_llm_and_returns_rewritten_query():
    """Multi-turn rewrite with history invokes LLM with context and returns standalone query."""
    mock_llm = MagicMock()
    mock_response = MagicMock()
    mock_response.content = "Cisco AnyConnect VPN troubleshooting Windows 11"
    mock_llm.return_value = mock_response
    mock_llm.invoke.return_value = mock_response

    history = [
        HumanMessage(content="My VPN is not connecting."),
        AIMessage(content="Please restart Cisco AnyConnect and try again."),
    ]
    query = "I already tried that on Windows 11"

    res = rewrite_query_for_retrieval(query, history, mock_llm)

    assert res == "Cisco AnyConnect VPN troubleshooting Windows 11"
    assert mock_llm.called or mock_llm.invoke.called

def test_rewrite_query_falls_back_to_original_on_llm_error():
    """Gracefully falls back to original query if the rewrite LLM call fails."""
    mock_llm = MagicMock()
    mock_llm.side_effect = RuntimeError("Gemini connection error")
    mock_llm.invoke.side_effect = RuntimeError("Gemini connection error")

    history = [HumanMessage(content="VPN help"), AIMessage(content="Try restarting")]
    query = "Still not working"

    res = rewrite_query_for_retrieval(query, history, mock_llm)
    assert res == query

def test_rag_node_passes_rewritten_query_to_retrieve_relevant():
    """rag_node passes the rewritten query to retrieve_relevant when conversation history exists."""
    history = [
        HumanMessage(content="My VPN is dropping."),
        AIMessage(content="Have you restarted Cisco AnyConnect?"),
    ]
    state = {
        "user_message": "Yes, but on Windows 11 it fails",
        "conversation_history": history,
    }

    mock_docs = [MagicMock(page_content="Windows 11 VPN troubleshooting steps", metadata={"title": "VPN Guide"})]

    with patch("app.agents.orchestrator.get_llm") as mock_get_llm, \
         patch("app.agents.orchestrator.rewrite_query_for_retrieval", return_value="Cisco AnyConnect Windows 11") as mock_rewrite, \
         patch("app.agents.orchestrator.retrieve_relevant", return_value=mock_docs) as mock_retrieve, \
         patch("app.agents.orchestrator.answer_from_documents", return_value={"answer": "Check driver", "sources": ["VPN Guide"], "status": "resolved"}) as mock_answer:

        result = rag_node(state)

        mock_rewrite.assert_called_once_with("Yes, but on Windows 11 it fails", history, mock_get_llm.return_value)
        mock_retrieve.assert_called_once_with("Cisco AnyConnect Windows 11")
        mock_answer.assert_called_once_with("Yes, but on Windows 11 it fails", mock_docs, mock_get_llm.return_value, history=history)
        assert result["generated_answer"] == "Check driver"
        assert result["final_status"] == "resolved"

def test_persistent_chromadb_hash_check_and_reindex(tmp_path, monkeypatch):
    """Persistent ChromaDB checks .kb_hash: loads existing collection without re-embedding when hash matches;
    re-indexes and updates .kb_hash when KB content changes."""
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    doc1 = kb_dir / "vpn.md"
    doc1.write_text("# VPN Guide\nRestart Cisco AnyConnect.", encoding="utf-8")

    persist_dir = tmp_path / "chroma_store"

    monkeypatch.setattr("app.rag.retriever.get_gemini_api_key", lambda: "fake-key-for-test")

    mock_embeddings = MagicMock()
    mock_embeddings.embed_documents.side_effect = lambda texts: [[0.1, 0.2, 0.3]] * len(texts)
    mock_embeddings.embed_query.side_effect = lambda text: [0.1, 0.2, 0.3]

    with patch("app.rag.retriever.BoundedGeminiEmbeddings", return_value=mock_embeddings):
        # 1. First run: persistent build creates store and writes .kb_hash
        store1 = init_vector_store(kb_dir=str(kb_dir), persist_dir=str(persist_dir), in_memory=False)
        assert store1 is not None

        initial_embed_count = mock_embeddings.embed_documents.call_count
        assert initial_embed_count > 0

        hash_file = persist_dir / ".kb_hash"
        assert hash_file.is_file()
        initial_hash = hash_file.read_text(encoding="utf-8").strip()
        assert len(initial_hash) == 64

        # 2. Second run with unchanged KB: loads existing collection without calling embed_documents again
        store2 = init_vector_store(kb_dir=str(kb_dir), persist_dir=str(persist_dir), in_memory=False)
        assert store2 is not None
        assert mock_embeddings.embed_documents.call_count == initial_embed_count

        # 3. Modify KB content: triggers re-indexing and updates .kb_hash
        doc2 = kb_dir / "email.md"
        doc2.write_text("# Email Guide\nRe-add your Outlook account.", encoding="utf-8")

        store3 = init_vector_store(kb_dir=str(kb_dir), persist_dir=str(persist_dir), in_memory=False)
        assert store3 is not None
        assert mock_embeddings.embed_documents.call_count > initial_embed_count

        new_hash = hash_file.read_text(encoding="utf-8").strip()
        assert len(new_hash) == 64
        assert new_hash != initial_hash

        # Close clients to release Windows file locks
        for s in (store1, store2, store3):
            if hasattr(s, "_client") and hasattr(s._client, "close"):
                try:
                    s._client.close()
                except Exception:
                    pass
