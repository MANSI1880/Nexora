from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
import asyncio

from app.database.connection import get_db
from app.models.user import User
from app.auth.dependencies import get_current_user
from app.schemas.chat import ChatRequest, ChatResponse
from app.schemas.ticket import TicketCreate
from app.services import ticket as ticket_service
from app.models.ticket import TicketStatus
from app.agents.orchestrator import process_chat_request
from app.agents.errors import AI_UNAVAILABLE_STATUS

router = APIRouter(prefix="/api/chat", tags=["chat"])

# Workflow outcomes that warrant a ticket. Anything else (including AI outages) creates none.
TICKET_STATUS_BY_OUTCOME = {
    "pending_approval": TicketStatus.PENDING_APPROVAL,
    "needs_escalation": TicketStatus.OPEN,
}

@router.post("", response_model=ChatResponse)
async def chat_endpoint(
    request: ChatRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    # Call the AI orchestrator. It expects a message string.
    # process_chat_request is synchronous, so we should run it in a threadpool to not block the event loop
    loop = asyncio.get_running_loop()
    ai_result = await loop.run_in_executor(None, process_chat_request, request.message)
    
    if ai_result.get("status") == AI_UNAVAILABLE_STATUS:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "AI_UNAVAILABLE",
                "reason": ai_result.get("error"),
                "message": "The AI assistant is temporarily unavailable, so your request was not processed and no ticket was created. Please try again later.",
            },
        )

    initial_status = TICKET_STATUS_BY_OUTCOME.get(ai_result.get("status"))
    if initial_status is not None:
        title = f"Request: {ai_result.get('intent', 'general')}"
        description = f"User message: {request.message}\nAction: {ai_result.get('action')}\nAI Response: {ai_result.get('response')}"

        ticket_in = TicketCreate(title=title, description=description, priority="MEDIUM")
        new_ticket = await ticket_service.create_ticket(db, ticket_in, current_user.id, status=initial_status)
        
        # Log specifically for AI creation
        await ticket_service.create_audit_log(db, "ai_ticket_created", current_user.id, f"AI created ticket {new_ticket.id} with status {initial_status}")
        await db.commit()
        
        ai_result["ticket_id"] = str(new_ticket.id)
        
    return ChatResponse(**ai_result)
