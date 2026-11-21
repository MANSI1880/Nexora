import pytest
from unittest.mock import MagicMock, patch
from langchain_core.messages import HumanMessage, AIMessage

from app.agents.orchestrator import (
    CLARIFICATION_QUESTION,
    clarify_node,
    generate_clarification_question,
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
