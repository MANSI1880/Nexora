import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from langchain_core.messages import HumanMessage, AIMessage

from app.agents.orchestrator import (
    CLARIFICATION_QUESTION,
    clarify_node,
    generate_clarification_question,
    is_clarification_message,
    process_chat_request,
)
from app.agents.router import route_intent

def test_clarify_node_generates_contextual_question():
    mock_llm = MagicMock()
    mock_response = MagicMock()
    mock_response.content = "Which application or system do you need access to?"
    mock_llm.return_value = mock_response
    mock_llm.invoke.return_value = mock_response

    question = generate_clarification_question("I need access.", [], mock_llm)
    assert question == "Which application or system do you need access to?"

def test_clarify_node_falls_back_gracefully_on_error():
    mock_llm = MagicMock()
    mock_llm.side_effect = Exception("LLM connection timed out")
    mock_llm.invoke.side_effect = Exception("LLM connection timed out")

    question = generate_clarification_question("I need access.", [], mock_llm)
    # Should fall back to the safe CLARIFICATION_QUESTION without raising
    assert question == CLARIFICATION_QUESTION

def test_clarify_node_in_state_machine():
    state = {
        "user_message": "Something is broken",
        "conversation_history": [],
    }
    with patch("app.agents.orchestrator.get_llm") as mock_get_llm:
        mock_llm = MagicMock()
        mock_response = MagicMock()
        mock_response.content = "Which system is failing, and what error message do you see?"
        mock_llm.return_value = mock_response
        mock_llm.invoke.return_value = mock_response
        mock_get_llm.return_value = mock_llm

        result = clarify_node(state)
        assert result["final_status"] == "needs_clarification"
        assert result["generated_answer"] == "Which system is failing, and what error message do you see?"

def test_multi_turn_router_resolves_followup_intent():
    """Verify that when a user provides a follow-up answer to a clarification question,
    the router uses recent conversation context to classify the intended action."""
    mock_llm = MagicMock()
    mock_structured = MagicMock()
    mock_llm.with_structured_output.return_value = mock_structured

    history = [
        HumanMessage(content="I need access."),
        AIMessage(content="Which application or system do you need access to?"),
    ]

    state = {
        "user_message": "To Jira, for the engineering sprint.",
        "conversation_history": history,
    }

    mock_intent_result = MagicMock()
    mock_intent_result.intent = "application_access"
    mock_intent_result.confidence = 0.95
    mock_structured.return_value = mock_intent_result
    mock_structured.invoke.return_value = mock_intent_result

    result = route_intent(state, mock_llm)

    assert result["intent"] == "application_access"
    assert result["confidence"] == 0.95

def test_missing_slot_on_privileged_intent_routes_to_clarify():
    """When a privileged request lacks required slots, it must route to clarify_node, not action_node."""
    mock_llm = MagicMock()
    mock_structured = MagicMock()
    mock_llm.with_structured_output.return_value = mock_structured

    mock_intent_result = MagicMock()
    mock_intent_result.intent = "software_access"
    mock_intent_result.confidence = 0.95
    mock_intent_result.extracted_details = {}
    mock_intent_result.missing_info = ["software_name"]
    mock_structured.return_value = mock_intent_result
    mock_structured.invoke.return_value = mock_intent_result

    with patch("app.agents.orchestrator.get_llm", return_value=mock_llm):
        result = process_chat_request("I need software access")

    assert result["status"] == "needs_clarification"
    assert "software" in result["response"].lower()
    assert result["action"] is None

def test_multi_turn_slot_completion_routes_to_action():
    """When the user provides the missing slot in a follow-up turn, the request routes to action_node."""
    history = [
        HumanMessage(content="I need software access"),
        AIMessage(content="Which software do you need access to?"),
    ]

    mock_llm = MagicMock()
    mock_structured = MagicMock()
    mock_llm.with_structured_output.return_value = mock_structured

    mock_intent_result = MagicMock()
    mock_intent_result.intent = "software_access"
    mock_intent_result.confidence = 0.95
    mock_intent_result.extracted_details = {"software_name": "Jira"}
    mock_intent_result.missing_info = []
    mock_structured.return_value = mock_intent_result
    mock_structured.invoke.return_value = mock_intent_result

    # 1. Verify route_intent extracts the details with empty missing_info
    routed = route_intent({"user_message": "Jira", "conversation_history": history}, mock_llm)
    assert routed["intent"] == "software_access"
    assert routed["extracted_details"] == {"software_name": "Jira"}
    assert routed["missing_info"] == []

    # 2. Verify orchestrator routes to action_node
    with patch("app.agents.orchestrator.get_llm", return_value=mock_llm):
        result = process_chat_request("Jira", conversation_history=history)

    assert result["status"] == "pending_approval"
    assert result["action"] == "software_access"
    assert "approval request" in result["response"].lower()
    assert result["extracted_details"] == {"software_name": "Jira"}
    assert "Jira" in result["response"]

def test_complete_single_turn_privileged_request_routes_to_action():
    """A complete single-turn privileged request with all required details routes directly to action_node."""
    mock_llm = MagicMock()
    mock_structured = MagicMock()
    mock_llm.with_structured_output.return_value = mock_structured

    mock_intent_result = MagicMock()
    mock_intent_result.intent = "software_access"
    mock_intent_result.confidence = 0.95
    mock_intent_result.extracted_details = {"software_name": "Figma"}
    mock_intent_result.missing_info = []
    mock_structured.return_value = mock_intent_result
    mock_structured.invoke.return_value = mock_intent_result

    with patch("app.agents.orchestrator.get_llm", return_value=mock_llm):
        result = process_chat_request("I need access to Figma")

    assert result["status"] == "pending_approval"
    assert result["action"] == "software_access"

def test_clarification_loop_guard_escalates_after_consecutive_clarifications():
    """After 2 consecutive clarification turns where info is still missing, loop guard escalates."""
    history = [
        HumanMessage(content="I need software access"),
        AIMessage(content="Which software do you need access to?"),
        HumanMessage(content="I need it today"),
        AIMessage(content="Which software do you need access to?"),
    ]

    mock_llm = MagicMock()
    mock_structured = MagicMock()
    mock_llm.with_structured_output.return_value = mock_structured

    mock_intent_result = MagicMock()
    mock_intent_result.intent = "software_access"
    mock_intent_result.confidence = 0.95
    mock_intent_result.extracted_details = {}
    mock_intent_result.missing_info = ["software_name"]
    mock_structured.return_value = mock_intent_result
    mock_structured.invoke.return_value = mock_intent_result

    with patch("app.agents.orchestrator.get_llm", return_value=mock_llm):
        result = process_chat_request("Just give me access please", conversation_history=history)

    assert result["status"] == "escalated"
    assert "support ticket" in result["response"].lower()

def test_is_clarification_message_status_precedence():
    """Status in additional_kwargs takes precedence over question heuristics."""
    resolved_with_question = AIMessage(
        content="I have reset your password. Did that solve your issue?",
        additional_kwargs={"status": "resolved"},
    )
    assert is_clarification_message(resolved_with_question) is False

    needs_clarif = AIMessage(
        content="Which software do you need access to?",
        additional_kwargs={"status": "needs_clarification"},
    )
    assert is_clarification_message(needs_clarif) is True

    # Fallback when status is omitted
    fallback_with_q = AIMessage(content="Could you provide more details?")
    assert is_clarification_message(fallback_with_q) is True

    fallback_without_q = AIMessage(content="Your ticket has been opened.")
    assert is_clarification_message(fallback_without_q) is False

def test_generate_clarification_question_with_history_and_braces():
    mock_llm = MagicMock()
    mock_response = MagicMock()
    mock_response.content = "Which server failed with code {404}?"
    mock_llm.return_value = mock_response
    mock_llm.invoke.return_value = mock_response

    history = [
        HumanMessage(content="I saw error {500} in {auth_service}"),
        AIMessage(content="Could you share the log output?"),
    ]

    question = generate_clarification_question(
        "Error in {api_gateway} with status {404}",
        history,
        mock_llm,
        intent="incident_report",
        missing_info=["service_name"],
    )
    assert question == "Which server failed with code {404}?"

@pytest.mark.asyncio
async def test_multi_turn_privileged_ticket_description_enriched_with_extracted_details():
    from app.services.escalation import create_ticket_for_outcome

    mock_db = AsyncMock()
    mock_created_ticket = MagicMock()
    mock_created_ticket.id = 42

    with patch("app.services.escalation.ticket_service.create_ticket", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = mock_created_ticket

        ai_result = {
            "status": "pending_approval",
            "intent": "software_access",
            "action": "software_access",
            "response": "I've opened an approval request for Jira.",
            "extracted_details": {"software_name": "Jira"},
        }

        ticket = await create_ticket_for_outcome(mock_db, user_id=10, message="Jira", ai_result=ai_result)

        assert ticket == mock_created_ticket
        assert mock_create.called
        call_args = mock_create.call_args
        ticket_in = call_args[0][1]
        assert "Extracted details: software_name: Jira" in ticket_in.description
        assert "Employee message:\nJira" in ticket_in.description
        assert "Requested action: software_access" in ticket_in.description
