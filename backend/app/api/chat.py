import asyncio
import datetime
import json
import logging
import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import desc, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.agents.errors import AI_UNAVAILABLE_STATUS
from app.agents.gemini import extract_text_content as _extract_text_content
from app.agents.orchestrator import process_chat_request
from app.auth.dependencies import get_current_user
from app.database.connection import get_db
from app.models.conversation import ChatMessage, Conversation
from app.models.user import User
from app.schemas.chat import (
    ChatMessageItem,
    ChatRequest,
    ChatResponse,
    ConversationSummary,
    EscalationRequest,
    EscalationResponse,
)
from app.security.rate_limit import RateLimiter, enforce, get_rate_limiter
from app.services import escalation
from app.services.escalation import TICKET_STATUS_BY_OUTCOME

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/chat", tags=["chat"])

AI_UNAVAILABLE_MESSAGE = (
    "The AI assistant is temporarily unavailable, so your request was not processed and no ticket "
    "was created. Please try again later."
)

def _title_from_message(message: str, max_chars: int = 40) -> str:
    cleaned = message.strip().splitlines()[0] if message.strip() else "New Conversation"
    return cleaned[:max_chars].rstrip() + ("..." if len(cleaned) > max_chars else "")

def _default_governance_action(status_val: str | None) -> str:
    mapping = {
        "resolved": "grounded_answer",
        "no_match": "no_kb_match",
        "pending_approval": "pending_approval_ticket_created",
        "escalated": "escalation_ticket_created",
        "needs_clarification": "clarification_prompt",
    }
    return mapping.get(status_val or "", status_val or "unknown")

def _serialize_sources_and_trace(ai_result: dict) -> str:
    sources = ai_result.get("sources", []) or []
    trace = ai_result.get("agent_trace")
    if trace:
        return json.dumps({"sources": sources, "agent_trace": trace})
    return json.dumps(sources)

def parse_sources_and_trace(raw: str | None) -> tuple[list[str], Optional[dict]]:
    if not raw:
        return [], None
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return [str(s) for s in data], None
        if isinstance(data, dict):
            raw_sources = data.get("sources", [])
            sources = [str(s) for s in raw_sources] if isinstance(raw_sources, list) else []
            raw_trace = data.get("agent_trace")
            trace = raw_trace if isinstance(raw_trace, dict) else None
            return sources, trace
        return [str(data)], None
    except Exception:
        return [raw], None

def parse_sources(raw: str | None) -> list[str]:
    sources, _ = parse_sources_and_trace(raw)
    return sources

async def _extract_scalars(scalars, method: str = "all"):
    fn = getattr(scalars, method, None)
    if callable(fn):
        res = fn()
        if asyncio.iscoroutine(res):
            return await res
        return res
    return [] if method == "all" else None

async def _get_user_conversation(db: AsyncSession, conversation_id: str, user_id: int) -> Optional[Conversation]:
    try:
        res = await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.user_id == user_id
            )
        )
        scalars = res.scalars()
        if asyncio.iscoroutine(scalars):
            scalars = await scalars
        return await _extract_scalars(scalars, "first")
    except Exception as exc:
        logger.warning("Error fetching conversation %s: %s", conversation_id, exc)
    return None

async def _get_duplicate_reply(db: AsyncSession, conversation_id: str, client_message_id: str) -> Optional[ChatResponse]:
    try:
        res = await db.execute(
            select(ChatMessage).where(
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.client_message_id == client_message_id
            )
        )
        scalars = res.scalars()
        if asyncio.iscoroutine(scalars):
            scalars = await scalars
        user_msg = await _extract_scalars(scalars, "first")
        if user_msg and hasattr(user_msg, "id"):
            reply_res = await db.execute(
                select(ChatMessage).where(
                    ChatMessage.conversation_id == conversation_id,
                    ChatMessage.role == "assistant",
                    ChatMessage.id > user_msg.id
                ).order_by(ChatMessage.id.asc()).limit(1)
            )
            r_scalars = reply_res.scalars()
            if asyncio.iscoroutine(r_scalars):
                r_scalars = await r_scalars
            reply = await _extract_scalars(r_scalars, "first")
            if reply and hasattr(reply, "content"):
                sources, trace = parse_sources_and_trace(getattr(reply, "sources", None))
                return ChatResponse(
                    response=reply.content,
                    intent=getattr(reply, "intent", None) or "unknown",
                    confidence=getattr(reply, "confidence", None) or 1.0,
                    sources=sources,
                    ticket_id=getattr(reply, "ticket_id", None),
                    action=getattr(reply, "action", None),
                    status=getattr(reply, "status", None) or "resolved",
                    conversation_id=conversation_id,
                    agent_trace=trace,
                )
    except Exception as exc:
        logger.warning("Error checking duplicate reply: %s", exc)
    return None

async def _get_recent_history_messages(db: AsyncSession, conversation_id: str, max_turns: int = 6) -> list:
    try:
        res = await db.execute(
            select(ChatMessage)
            .where(ChatMessage.conversation_id == conversation_id)
            .order_by(ChatMessage.id.desc())
            .limit(max_turns)
        )
        scalars = res.scalars()
        if asyncio.iscoroutine(scalars):
            scalars = await scalars
        rows = await _extract_scalars(scalars, "all")
        if not rows or not isinstance(rows, (list, tuple)):
            return []
        history = []
        for row in reversed(rows):
            role = getattr(row, "role", "")
            content = getattr(row, "content", "")
            if role == "user":
                history.append(HumanMessage(content=content))
            elif role == "assistant":
                row_status = getattr(row, "status", None)
                kwargs = {"status": row_status} if row_status else {}
                history.append(AIMessage(content=content, additional_kwargs=kwargs))
        return history
    except Exception as exc:
        logger.warning("Error fetching history messages: %s", exc)
        return []

async def _persist_chat_turn(
    db: AsyncSession,
    user_id: int,
    conversation: Optional[Conversation],
    user_text: str,
    ai_result: dict,
    client_message_id: Optional[str] = None
) -> Optional[str]:
    try:
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        if not conversation or not hasattr(conversation, "id"):
            conversation = Conversation(
                id=str(uuid.uuid4()),
                user_id=user_id,
                title=_title_from_message(user_text),
                created_at=now,
                updated_at=now,
            )
            res = db.add(conversation)
            if asyncio.iscoroutine(res):
                await res
            await db.flush()

        user_msg = ChatMessage(
            conversation_id=conversation.id,
            role="user",
            content=user_text,
            client_message_id=client_message_id,
            created_at=now,
        )
        asst_msg = ChatMessage(
            conversation_id=conversation.id,
            role="assistant",
            content=_extract_text_content(ai_result.get("response", "")),
            intent=ai_result.get("intent"),
            confidence=ai_result.get("confidence"),
            status=ai_result.get("status"),
            sources=_serialize_sources_and_trace(ai_result),
            ticket_id=ai_result.get("ticket_id"),
            action=ai_result.get("action"),
            created_at=now + datetime.timedelta(milliseconds=50),
        )
        r_u = db.add(user_msg)
        if asyncio.iscoroutine(r_u):
            await r_u
        r_a = db.add(asst_msg)
        if asyncio.iscoroutine(r_a):
            await r_a
        conversation.updated_at = now
        await db.commit()
        return conversation.id
    except Exception as exc:
        logger.warning("Could not persist conversation turn: %s", exc)
        return conversation.id if conversation and hasattr(conversation, "id") else None

@router.post("", response_model=ChatResponse)
async def chat_endpoint(
    request: ChatRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limiter: RateLimiter = Depends(get_rate_limiter),
):
    # 1. Enforce rate limits before AI execution
    await enforce(limiter, "chat_user", str(current_user.id))
    await enforce(limiter, "ai_daily_quota", str(current_user.id))

    # 2. Check existing conversation if requested
    conversation: Optional[Conversation] = None
    history_messages: list = []
    if request.conversation_id:
        conversation = await _get_user_conversation(db, request.conversation_id, current_user.id)
        if not conversation:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Conversation not found"
            )
        if request.client_message_id:
            duplicate = await _get_duplicate_reply(db, conversation.id, request.client_message_id)
            if duplicate:
                return duplicate
        history_messages = await _get_recent_history_messages(db, conversation.id)

    # 3. Dispatch AI process_chat_request with conversation history
    loop = asyncio.get_running_loop()
    ai_result = await loop.run_in_executor(
        None, process_chat_request, request.message, history_messages
    )

    # 4. Fail-closed on AI outage: no ticket, no persistence
    if ai_result.get("status") == AI_UNAVAILABLE_STATUS:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "AI_UNAVAILABLE", "reason": ai_result.get("error"), "message": AI_UNAVAILABLE_MESSAGE},
        )

    # Ensure response is always a plain string before persistence or Pydantic serialization
    ai_result["response"] = _extract_text_content(ai_result.get("response", ""))

    # 5. Create ticket if required by the outcome
    if ai_result.get("status") in TICKET_STATUS_BY_OUTCOME:
        await enforce(limiter, "ticket_create_user", str(current_user.id))
        ticket = await escalation.create_ticket_for_outcome(db, current_user.id, request.message, ai_result)
        ai_result["ticket_id"] = str(ticket.id)

    # 6. Persist conversation turn in database
    conv_id = await _persist_chat_turn(
        db, current_user.id, conversation, request.message, ai_result, request.client_message_id
    )
    if conv_id:
        ai_result["conversation_id"] = conv_id

    return ChatResponse(**ai_result)

@router.get("/conversations", response_model=List[ConversationSummary])
async def list_conversations(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    """Lists conversations owned by the authenticated employee."""
    result = await db.execute(
        select(Conversation)
        .where(Conversation.user_id == current_user.id)
        .order_by(desc(Conversation.updated_at))
        .offset(offset)
        .limit(limit)
    )
    scalars = result.scalars()
    if asyncio.iscoroutine(scalars):
        scalars = await scalars
    conversations = await _extract_scalars(scalars, "all")

    summaries = []
    for conv in conversations:
        count = await db.scalar(
            select(func.count(ChatMessage.id)).where(ChatMessage.conversation_id == conv.id)
        )
        if not isinstance(count, int):
            count = 0
        last_res = await db.execute(
            select(ChatMessage.content)
            .where(ChatMessage.conversation_id == conv.id)
            .order_by(desc(ChatMessage.id))
            .limit(1)
        )
        l_scalars = last_res.scalars()
        if asyncio.iscoroutine(l_scalars):
            l_scalars = await l_scalars
        last_msg = await _extract_scalars(l_scalars, "first")
        if not isinstance(last_msg, str):
            last_msg = None

        summaries.append(ConversationSummary(
            id=conv.id,
            title=conv.title,
            created_at=conv.created_at,
            updated_at=conv.updated_at,
            message_count=count or 0,
            last_message=last_msg,
        ))
    return summaries

@router.get("/history", response_model=List[ChatMessageItem])
async def get_chat_history(
    conversation_id: str = Query(..., description="ID of the conversation to fetch"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """Fetches messages for a conversation, enforcing ownership and chronological ordering."""
    conv = await _get_user_conversation(db, conversation_id, current_user.id)
    if not conv:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")

    result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.id.asc())
        .offset(offset)
        .limit(limit)
    )
    scalars = result.scalars()
    if asyncio.iscoroutine(scalars):
        scalars = await scalars
    rows = await _extract_scalars(scalars, "all")

    items = []
    for row in rows:
        sources, trace = parse_sources_and_trace(getattr(row, "sources", None))
        row_intent = getattr(row, "intent", None)
        row_status = getattr(row, "status", None)
        if row.role == "assistant" and trace is None and (row_intent or row_status):
            trace = {
                "rewritten_query": None,
                "detected_intent": row_intent or "unknown",
                "retrieved_docs": [{"source": s, "title": s, "score": None} for s in sources],
                "extracted_slots": {},
                "governance_action": _default_governance_action(row_status),
            }
        items.append(ChatMessageItem(
            id=row.id,
            conversation_id=row.conversation_id,
            role=row.role,
            content=row.content,
            intent=row_intent,
            confidence=getattr(row, "confidence", None),
            status=row_status,
            sources=sources,
            ticket_id=getattr(row, "ticket_id", None),
            action=getattr(row, "action", None),
            client_message_id=getattr(row, "client_message_id", None),
            created_at=row.created_at,
            agent_trace=trace,
        ))
    return items

@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Deletes a conversation and its messages with ownership validation."""
    conv = await _get_user_conversation(db, conversation_id, current_user.id)
    if not conv:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")

    res_del = db.delete(conv)
    if asyncio.iscoroutine(res_del):
        await res_del
    await db.commit()
    return None

@router.post("/escalate", response_model=EscalationResponse, status_code=status.HTTP_201_CREATED)
async def escalate_endpoint(
    body: EscalationRequest,
    response: Response,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limiter: RateLimiter = Depends(get_rate_limiter),
):
    """The employee's explicit "Create Ticket" action: an OPEN ticket, no AI involved."""
    await enforce(limiter, "ticket_create_user", str(current_user.id))
    ticket, duplicate = await escalation.escalate(db, current_user.id, body.message, body.assistant_response)
    if duplicate:
        response.status_code = status.HTTP_200_OK
    return EscalationResponse(
        ticket_id=str(ticket.id),
        duplicate=duplicate,
        response=f"Ticket #{ticket.id} is open. IT support will follow up.",
    )
