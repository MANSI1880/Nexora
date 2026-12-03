import asyncio
import json
import logging
import re
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from langchain_chroma import Chroma
from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel, Field

from app.agents import orchestrator
from app.agents.errors import AIUnavailableError
from app.agents.gemini import extract_text_content
from app.auth.dependencies import get_current_user, require_role
from app.models.user import User
from app.rag import retriever
from app.rag.retriever import list_kb_documents, upsert_kb_document
from app.schemas.kb import KbDocumentsResponse, KbUploadResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/kb", tags=["knowledge-base"])

MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB


@router.get("/documents", response_model=KbDocumentsResponse)
async def get_kb_documents(
    current_user: User = Depends(get_current_user),
):
    """Lists all knowledge base documents currently indexed in ChromaDB."""
    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(None, list_kb_documents)
    return KbDocumentsResponse(**result)


@router.post("/upload", response_model=KbUploadResponse, status_code=status.HTTP_201_CREATED)
async def upload_kb_document(
    file: UploadFile = File(...),
    current_user: User = Depends(require_role(["admin"])),
):
    """Admin-only endpoint to ingest .txt, .md, or .pdf policy documents into ChromaDB."""
    if not file.filename:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Filename is required.")

    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Uploaded file exceeds the 5 MB limit.",
        )

    loop = asyncio.get_running_loop()
    try:
        result = await loop.run_in_executor(None, upsert_kb_document, file.filename, content)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except AIUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "AI_UNAVAILABLE",
                "reason": exc.reason,
                "message": "Vector store / embedding service is currently unavailable.",
            },
        )

    return KbUploadResponse(**result)


class KbSearchMatch(BaseModel):
    source: str
    snippet: str


class KbSearchResponse(BaseModel):
    matches: List[KbSearchMatch] = Field(default_factory=list)


class KbSuggestFixRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    description: str = Field(default="", max_length=4000)
    status: str = Field(default="OPEN", max_length=50)


class KbSuggestFixResponse(BaseModel):
    steps: List[str] = Field(default_factory=list)
    policy_used: Optional[str] = None


def _search_kb_matches(query: str, limit: int = 2) -> list[dict[str, str]]:
    """Queries ChromaDB for top policy snippets matching query, with empty-KB/error fallbacks."""
    cleaned = (query or "").strip()
    if not cleaned:
        return []

    try:
        vectorstore = retriever.get_vector_store()
        if not vectorstore:
            return []

        collection = getattr(vectorstore, "_collection", None)
        if collection is not None:
            count = collection.count()
            if count == 0:
                return []
            k = max(1, min(limit, count))
        else:
            k = limit

        if isinstance(vectorstore, Chroma):
            results = vectorstore.similarity_search_with_relevance_scores(
                cleaned, k=k, score_threshold=retriever.rag_min_relevance()
            )
            docs = [doc for doc, _score in results]
        else:
            docs = retriever.retrieve_relevant(cleaned)[:limit]
    except Exception as exc:
        logger.warning("KB policy search failed safely: %s", type(exc).__name__)
        return []

    matches: list[dict[str, str]] = []
    for doc in docs[:limit]:
        raw_text = " ".join((getattr(doc, "page_content", "") or "").split())
        if not raw_text:
            continue
        snippet = raw_text if len(raw_text) <= 360 else raw_text[:357].rstrip() + "..."
        matches.append({
            "source": retriever.document_title(doc),
            "snippet": snippet,
        })
    return matches


def _fallback_triage_steps(ticket_status: str, policy_used: Optional[str]) -> list[str]:
    status_upper = (ticket_status or "").strip().upper()
    if status_upper == "PENDING_APPROVAL":
        step1 = (
            f"Review eligibility requirements in '{policy_used}' before authorization."
            if policy_used
            else "Verify requester eligibility and business justification for this access request."
        )
        return [
            step1,
            "Confirm peer or IT administrator approval is recorded before changing permissions.",
            "Approve or reject the request in Governance Actions and record fulfillment notes.",
        ]

    step1 = (
        f"Check '{policy_used}' for documented remediation procedures matching this issue."
        if policy_used
        else "Confirm the affected system, error details, and scope with the requester."
    )
    return [
        step1,
        "Run standard service diagnostics to rule out account lockouts or broader outages.",
        "Apply the verified fix with the user and transition the ticket status once resolved.",
    ]


def _parse_ai_steps(raw_text: str) -> list[str]:
    text = (raw_text or "").strip()
    if not text:
        return []

    fenced = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        parsed = json.loads(fenced)
        if isinstance(parsed, list):
            steps = [str(item).strip() for item in parsed if str(item).strip()]
            if steps:
                return steps[:3]
    except Exception:
        pass

    steps: list[str] = []
    for line in text.splitlines():
        cleaned = re.sub(r"^\s*(?:\d+[\.\)]|[-*•])\s*", "", line).strip()
        if cleaned:
            steps.append(cleaned)
        if len(steps) >= 3:
            break
    return steps


def _suggest_ticket_fix(payload: KbSuggestFixRequest) -> dict[str, Any]:
    query = f"{payload.title}\n{payload.description[:600]}".strip()
    matches = _search_kb_matches(query, limit=2)
    policy_used = matches[0]["source"] if matches else None

    policy_context = (
        "\n\n".join(f"[{m['source']}]\n{m['snippet']}" for m in matches)
        if matches
        else "No matching internal policy document is currently indexed."
    )

    try:
        llm = orchestrator.get_llm()
        prompt = ChatPromptTemplate.from_messages([
            (
                "system",
                "You are an enterprise IT Service Desk Copilot.\n"
                "Provide exactly 3 concise, actionable IT remediation or governance steps for the ticket.\n"
                "Ground recommendations in the policy context when relevant. If status is PENDING_APPROVAL, "
                "emphasize governance authorization before making system changes.\n"
                "Never invent internal URLs or claim changes were already executed.\n"
                "Return ONLY a JSON array of 3 concise strings.",
            ),
            (
                "user",
                "Ticket Title: {title}\n"
                "Ticket Status: {status}\n"
                "Ticket Description:\n{description}\n\n"
                "Relevant KB Policy Context:\n{policy_context}",
            ),
        ])
        chain = prompt | llm
        result = chain.invoke({
            "title": payload.title,
            "status": payload.status,
            "description": payload.description[:2000],
            "policy_context": policy_context,
        })
        raw_content = result.content if hasattr(result, "content") else result
        steps = _parse_ai_steps(extract_text_content(raw_content))
        if steps:
            return {"steps": steps[:3], "policy_used": policy_used}
    except Exception as exc:
        logger.warning("AI fix suggestion fell back safely: %s", type(exc).__name__)

    return {
        "steps": _fallback_triage_steps(payload.status, policy_used),
        "policy_used": policy_used,
    }


@router.get("/search", response_model=KbSearchResponse)
async def search_kb_policies(
    q: str = Query(default="", max_length=1000),
    limit: int = Query(default=2, ge=1, le=5),
    current_user: User = Depends(get_current_user),
):
    """Searches ChromaDB for top policy snippets matching a query or ticket summary."""
    loop = asyncio.get_running_loop()
    matches = await loop.run_in_executor(None, _search_kb_matches, q, limit)
    return KbSearchResponse(matches=[KbSearchMatch(**m) for m in matches])


@router.post("/suggest-fix", response_model=KbSuggestFixResponse)
async def suggest_kb_fix(
    payload: KbSuggestFixRequest,
    current_user: User = Depends(get_current_user),
):
    """Generates 3 concise remediation or governance steps using matched KB policy and Gemini."""
    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(None, _suggest_ticket_fix, payload)
    return KbSuggestFixResponse(**result)
