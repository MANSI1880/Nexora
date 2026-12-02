"""Wave 1 RAG relevance: a real Chroma index over a small knowledge base, with embeddings from the
real SDK client through an offline fake Gemini transport (topic-based vectors, no network)."""
import functools
import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import pytest

from app.agents.errors import AIUnavailableError, RETRIEVAL_ERROR
from app.agents.orchestrator import process_chat_request
from app.rag import retriever
from app.rag.embeddings import BoundedGeminiEmbeddings

TOPICS = {"vpn": [1.0, 0.0, 0.0], "email": [0.0, 1.0, 0.0], "outlook": [0.0, 1.0, 0.0]}
UNRELATED = [0.0, 0.0, 1.0]


def topic_vector(text: str) -> list[float]:
    lowered = text.lower()
    for word, vector in TOPICS.items():
        if word in lowered:
            return vector
    return UNRELATED


def fake_gemini(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    items = body.get("requests", [body])
    vectors = [topic_vector(" ".join(p.get("text", "") for p in item["content"]["parts"])) for item in items]
    return httpx.Response(200, json={"embeddings": [{"values": v} for v in vectors]})


@pytest.fixture
def knowledge_base(tmp_path, monkeypatch):
    (tmp_path / "vpn.md").write_text("# VPN Troubleshooting Guide\nIf the VPN drops, restart Cisco AnyConnect.\n", encoding="utf-8")
    (tmp_path / "email.md").write_text("# Email Help\nIf Outlook email will not sync, re-add the account.\n", encoding="utf-8")
    monkeypatch.setenv("ANONYMIZED_TELEMETRY", "False")
    monkeypatch.setattr(retriever, "COLLECTION_NAME", f"test_kb_{uuid.uuid4().hex[:8]}")  # isolate from other tests
    monkeypatch.setattr(retriever, "get_gemini_api_key", lambda: "fake-key-mock-transport-only")
    monkeypatch.setattr(retriever, "BoundedGeminiEmbeddings", functools.partial(
        BoundedGeminiEmbeddings, retry_initial_delay=0.01, client_args={"transport": httpx.MockTransport(fake_gemini)}))
    store = retriever.init_vector_store(kb_dir=str(tmp_path))
    assert store is not None
    with patch.object(retriever, "get_vector_store", return_value=store):
        yield SimpleNamespace(store=store, path=tmp_path)


def test_relevant_query_returns_only_the_matching_article(knowledge_base):
    docs = retriever.retrieve_relevant("My VPN keeps dropping")
    assert docs and {retriever.document_title(d) for d in docs} == {"VPN Troubleshooting Guide"}


def test_irrelevant_query_returns_nothing(knowledge_base):
    assert retriever.retrieve_relevant("How do I bake sourdough bread?") == []


def test_titles_come_from_headings_not_paths(knowledge_base):
    titles = {retriever.document_title(d) for d in retriever.retrieve_relevant("outlook email sync")}
    assert titles == {"Email Help"}


def test_reingesting_does_not_duplicate_chunks(knowledge_base):
    before = knowledge_base.store._collection.count()
    again = retriever.init_vector_store(kb_dir=str(knowledge_base.path))
    assert again._collection.count() == before


def test_invalid_relevance_threshold_is_a_retrieval_error(knowledge_base, monkeypatch):
    monkeypatch.setenv("RAG_MIN_RELEVANCE", "2")
    with pytest.raises(AIUnavailableError) as exc:
        retriever.retrieve_relevant("vpn")
    assert exc.value.reason == RETRIEVAL_ERROR


def test_irrelevant_question_is_no_match_and_skips_the_answer_llm(knowledge_base):
    with patch("app.agents.orchestrator.route_intent", return_value={"intent": "general_it_support", "confidence": 0.9}), \
         patch("app.agents.orchestrator.get_llm", MagicMock()), \
         patch("app.agents.orchestrator.answer_from_documents") as answer:
        result = process_chat_request("How do I bake sourdough bread?")
    assert result["status"] == "no_match"
    assert result["ticket_id"] is None
    answer.assert_not_called()


def test_relevant_question_continues_through_the_existing_workflow(knowledge_base):
    llm = MagicMock()
    llm.return_value = SimpleNamespace(content="Restart Cisco AnyConnect.")
    with patch("app.agents.orchestrator.route_intent", return_value={"intent": "vpn_troubleshooting", "confidence": 0.9}), \
         patch("app.agents.orchestrator.get_llm", return_value=llm):
        result = process_chat_request("My VPN keeps dropping")
    assert result["status"] == "resolved"
    assert result["response"] == "Restart Cisco AnyConnect."
    assert result["sources"] == ["VPN Troubleshooting Guide"]
    prompt_text = str(llm.call_args)
    assert "AnyConnect" in prompt_text and "Outlook" not in prompt_text  # only relevant chunks reach the LLM
