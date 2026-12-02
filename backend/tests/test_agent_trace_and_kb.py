"""Tests for Agent X-Ray reasoning trace and Live Knowledge Base policy ingestion."""
import functools
import json
import uuid
import zlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.agents.orchestrator import process_chat_request
from app.auth.dependencies import get_current_user
from app.database.connection import get_db
from app.main import app
from app.rag import retriever
from app.rag.embeddings import BoundedGeminiEmbeddings


def _build_minimal_pdf(text: str) -> bytes:
    """Builds a minimal valid PDF with a FlateDecode compressed BT/ET text stream."""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    content_stream = f"BT\n/F1 12 Tf\n72 720 Td\n({escaped}) Tj\nET\n".encode("latin-1")
    compressed = zlib.compress(content_stream)
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>\nendobj\n",
        (
            f"4 0 obj\n<< /Length {len(compressed)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
            + compressed
            + b"\nendstream\nendobj\n"
        ),
    ]
    header = b"%PDF-1.4\n"
    body = b"".join(objects)
    return header + body + b"%%EOF\n"


def _topic_vector(text: str) -> list[float]:
    lowered = text.lower()
    if "vpn" in lowered:
        return [1.0, 0.0, 0.0]
    if "wifi" in lowered or "eduroam" in lowered:
        return [0.0, 1.0, 0.0]
    return [0.0, 0.0, 1.0]


def _fake_gemini(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    items = body.get("requests", [body])
    vectors = [_topic_vector(" ".join(p.get("text", "") for p in item["content"]["parts"])) for item in items]
    return httpx.Response(200, json={"embeddings": [{"values": v} for v in vectors]})


@pytest.fixture
def isolated_kb_store(tmp_path, monkeypatch):
    (tmp_path / "vpn.md").write_text("# VPN Policy\nUse GlobalProtect VPN for remote access.\n", encoding="utf-8")
    monkeypatch.setenv("ANONYMIZED_TELEMETRY", "False")
    monkeypatch.setattr(retriever, "COLLECTION_NAME", f"test_xray_kb_{uuid.uuid4().hex[:8]}")
    monkeypatch.setattr(retriever, "get_gemini_api_key", lambda: "fake-key-mock-transport-only")
    monkeypatch.setattr(
        retriever,
        "BoundedGeminiEmbeddings",
        functools.partial(
            BoundedGeminiEmbeddings,
            retry_initial_delay=0.01,
            client_args={"transport": httpx.MockTransport(_fake_gemini)},
        ),
    )
    store = retriever.init_vector_store(kb_dir=str(tmp_path), in_memory=True)
    assert store is not None
    with patch.object(retriever, "get_vector_store", return_value=store):
        yield store


def test_agent_trace_rag_resolved_includes_score_and_rewritten_query(isolated_kb_store):
    llm = MagicMock()
    llm.return_value = SimpleNamespace(content="Use GlobalProtect VPN.")
    with patch("app.agents.orchestrator.route_intent", return_value={"intent": "vpn_troubleshooting", "confidence": 0.96}), \
         patch("app.agents.orchestrator.get_llm", return_value=llm):
        result = process_chat_request("How do I use VPN?")

    trace = result.get("agent_trace")
    assert trace is not None
    assert trace["detected_intent"] == "vpn_troubleshooting"
    assert trace["rewritten_query"] == "How do I use VPN?"
    assert trace["governance_action"] == "grounded_answer"
    assert trace["extracted_slots"] == {}
    assert len(trace["retrieved_docs"]) >= 1
    doc_trace = trace["retrieved_docs"][0]
    assert doc_trace["title"] == "VPN Policy"
    assert result["agent_trace"]["retrieved_docs"][0]["source"] == "vpn.md"
    assert isinstance(doc_trace["score"], float)
    assert doc_trace["score"] >= 0.5


def test_list_structured_content_blocks_converted_to_plain_str(isolated_kb_store):
    """When LangChain/Gemini returns AIMessage.content as a list of content blocks,
    process_chat_request and POST /api/chat must serialize a plain string response."""
    block_content = [
        {"type": "thinking", "thinking": "Internal reasoning should be omitted."},
        {"type": "text", "text": "Based on the provided context, "},
        {"type": "text", "text": "use GlobalProtect VPN.", "extras": {"signature": "sig123"}},
    ]
    llm = MagicMock()
    llm.return_value = SimpleNamespace(content=block_content)
    with patch("app.agents.orchestrator.route_intent", return_value={"intent": "vpn_troubleshooting", "confidence": 0.95}), \
         patch("app.agents.orchestrator.get_llm", return_value=llm):
        result = process_chat_request("How do I use VPN?")

    assert isinstance(result["response"], str)
    assert result["response"] == "Based on the provided context, use GlobalProtect VPN."
    assert "Internal reasoning" not in result["response"]


def test_agent_trace_slot_prompt_and_pending_approval():
    with patch(
        "app.agents.orchestrator.route_intent",
        return_value={
            "intent": "software_access",
            "confidence": 0.94,
            "extracted_details": {},
            "missing_info": ["software_name"],
        },
    ), patch("app.agents.orchestrator.get_llm", MagicMock()):
        clarify_res = process_chat_request("I need software access")

    assert clarify_res["status"] == "needs_clarification"
    assert clarify_res["agent_trace"]["detected_intent"] == "software_access"
    assert clarify_res["agent_trace"]["governance_action"] == "slot_prompt"

    with patch(
        "app.agents.orchestrator.route_intent",
        return_value={
            "intent": "software_access",
            "confidence": 0.98,
            "extracted_details": {"software_name": "Jira"},
            "missing_info": [],
        },
    ), patch("app.agents.orchestrator.get_llm", MagicMock()):
        action_res = process_chat_request("I need Jira access")

    assert action_res["status"] == "pending_approval"
    assert action_res["agent_trace"]["extracted_slots"] == {"software_name": "Jira"}
    assert action_res["agent_trace"]["governance_action"] == "pending_approval_ticket_created"


@pytest.mark.asyncio
async def test_chat_endpoint_returns_agent_trace():
    mock_db = AsyncMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1, role="user", is_active=True)
    ai_payload = {
        "response": "Restart AnyConnect.",
        "intent": "vpn_troubleshooting",
        "confidence": 0.92,
        "sources": ["VPN Guide"],
        "ticket_id": None,
        "action": None,
        "status": "resolved",
        "agent_trace": {
            "rewritten_query": "Restart Cisco AnyConnect VPN",
            "detected_intent": "vpn_troubleshooting",
            "retrieved_docs": [{"source": "vpn.md", "title": "VPN Guide", "score": 0.89}],
            "extracted_slots": {},
            "governance_action": "grounded_answer",
        },
    }
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            with patch("app.api.chat.process_chat_request", return_value=ai_payload):
                resp = await client.post("/api/chat", json={"message": "VPN keeps failing"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["agent_trace"]["detected_intent"] == "vpn_troubleshooting"
        assert body["agent_trace"]["retrieved_docs"][0]["score"] == 0.89
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


def test_pdf_text_extraction_roundtrip():
    pdf_bytes = _build_minimal_pdf("Corporate WiFi Policy: Connect to Eduroam with SSO.")
    text, ext = retriever.extract_text_from_upload("wifi-policy.pdf", pdf_bytes)
    assert ext == "pdf"
    assert "Corporate WiFi Policy" in text
    assert "Eduroam" in text


@pytest.mark.parametrize("role,expected_status", [("user", 403), ("it_support", 403)])
@pytest.mark.asyncio
async def test_kb_upload_forbidden_for_non_admin(role, expected_status):
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=9, role=role, is_active=True)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/api/kb/upload",
                files={"file": ("policy.txt", b"Sample policy content", "text/plain")},
            )
        assert resp.status_code == expected_status
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
async def test_kb_upload_and_list_live_search_for_admin(isolated_kb_store):
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1, role="admin", is_active=True)
    try:
        pdf_bytes = _build_minimal_pdf("Campus WiFi Guide: Connect to Eduroam using your company email.")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            upload_resp = await client.post(
                "/api/kb/upload",
                files={"file": ("wifi-guide.pdf", pdf_bytes, "application/pdf")},
            )
            assert upload_resp.status_code == 201
            up_data = upload_resp.json()
            assert up_data["filename"] == "wifi-guide.pdf"
            assert up_data["file_type"] == "pdf"
            assert up_data["chunk_count"] >= 1
            assert up_data["status"] == "indexed"

            list_resp = await client.get("/api/kb/documents")
            assert list_resp.status_code == 200
            docs_data = list_resp.json()
            sources = {d["source"] for d in docs_data["documents"]}
            assert "wifi-guide.pdf" in sources
            assert "vpn.md" in sources

        # Immediately searchable via retrieve_relevant
        matched = retriever.retrieve_relevant("How do I connect to eduroam wifi?")
        assert any(d.metadata.get("source") == "wifi-guide.pdf" for d in matched)
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
async def test_kb_upload_rejects_unsupported_extension():
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1, role="admin", is_active=True)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/api/kb/upload",
                files={"file": ("malware.exe", b"MZ...", "application/octet-stream")},
            )
        assert resp.status_code == 400
        assert "Unsupported file type" in resp.json()["detail"]
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
async def test_kb_upload_allows_files_over_128kb_json_limit(isolated_kb_store):
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1, role="admin", is_active=True)
    big_text = ("# WiFi Policy\nConnect to Eduroam WiFi safely.\n" * 5000).encode("utf-8")
    assert len(big_text) > 128 * 1024  # Larger than default 128 KB JSON cap, under 5 MB upload cap
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/api/kb/upload",
                files={"file": ("large-wifi.md", big_text, "text/markdown")},
            )
        assert resp.status_code == 201
        assert resp.json()["chunk_count"] > 1
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
async def test_uploaded_txt_without_heading_uses_clean_filename_and_persists_trace(isolated_kb_store):
    """Uploaded .txt files without '# ' headings keep their clean filename (not snippet text),
    and serialized agent_trace survives GET /api/chat/history roundtrip."""
    from app.api.chat import _serialize_sources_and_trace, parse_sources_and_trace
    from app.models.conversation import ChatMessage, Conversation
    from datetime import datetime, timezone

    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1, role="admin", is_active=True)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            up_resp = await client.post(
                "/api/kb/upload",
                files={"file": ("internet_policy.txt", b"Employees are eligible for a Rs 3000 reimbursement.", "text/plain")},
            )
        assert up_resp.status_code == 201
        assert up_resp.json()["title"] == "internet_policy.txt"
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    ai_payload = {
        "response": "You are eligible for Rs 3000.",
        "intent": "general_it_support",
        "confidence": 0.91,
        "sources": ["internet_policy.txt"],
        "ticket_id": None,
        "action": None,
        "status": "resolved",
        "agent_trace": {
            "rewritten_query": "internet reimbursement policy",
            "detected_intent": "general_it_support",
            "retrieved_docs": [{"source": "internet_policy.txt", "title": "internet_policy.txt", "score": 0.88}],
            "extracted_slots": {},
            "governance_action": "grounded_answer",
        },
    }
    serialized = _serialize_sources_and_trace(ai_payload)
    parsed_sources, parsed_trace = parse_sources_and_trace(serialized)
    assert parsed_sources == ["internet_policy.txt"]
    assert parsed_trace == ai_payload["agent_trace"]

    # Also verify GET /api/chat/history returns agent_trace cleanly
    mock_db = AsyncMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=42, role="user", is_active=True)
    conv = Conversation(id="conv-xray", user_id=42, title="Internet Policy")
    msg = ChatMessage(
        id=2,
        conversation_id="conv-xray",
        role="assistant",
        content="You are eligible for Rs 3000.",
        intent="general_it_support",
        confidence=0.91,
        status="resolved",
        sources=serialized,
        created_at=datetime.now(timezone.utc),
    )
    try:
        with patch("app.api.chat._get_user_conversation", AsyncMock(return_value=conv)):
            mock_scalars = MagicMock()
            mock_scalars.all.return_value = [msg]
            mock_exec = MagicMock()
            mock_exec.scalars.return_value = mock_scalars
            mock_db.execute.return_value = mock_exec
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                hist_resp = await client.get("/api/chat/history?conversation_id=conv-xray")
        assert hist_resp.status_code == 200
        hist_items = hist_resp.json()
        assert len(hist_items) == 1
        assert hist_items[0]["sources"] == ["internet_policy.txt"]
        assert hist_items[0]["agent_trace"]["retrieved_docs"][0]["score"] == 0.88
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)
