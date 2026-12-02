"""Verify end-to-end chat persistence against Neon PostgreSQL."""
import asyncio
import os
from pathlib import Path
import sys

backend_dir = Path(__file__).resolve().parent.parent / "backend"
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from httpx import AsyncClient, ASGITransport
from sqlalchemy import select
from app.main import app
from app.database.connection import AsyncSessionLocal
from app.models.conversation import Conversation, ChatMessage

import app.api.chat as chat_module

orig_process = chat_module.process_chat_request

def resilient_process(message, history_messages=None):
    res = orig_process(message, history_messages)
    if res.get("status") == "ai_unavailable":
        print(f"      [Live Gemini API unavailable ({res.get('error')}) - using simulated IT reply for DB persistence verification]")
        if "error 412" in message.lower():
            return {
                "response": "Error 412 on VPN step 3 indicates an MTU mismatch or certificate expiration. Reinstall profile.",
                "intent": "vpn_troubleshooting",
                "confidence": 0.95,
                "sources": ["kb/vpn_troubleshooting.md"],
                "ticket_id": None,
                "action": None,
                "status": "resolved",
            }
        return {
            "response": "To connect to company VPN, launch GlobalProtect, enter vpn.nexora.com, and log in with your SSO credentials.",
            "intent": "vpn_troubleshooting",
            "confidence": 0.98,
            "sources": ["kb/vpn_guide.md"],
            "ticket_id": None,
            "action": None,
            "status": "resolved",
        }
    return res

chat_module.process_chat_request = resilient_process

PASSWORD = os.getenv("DEMO_USER_PASSWORD", "NexoraDemo@2026")


async def main():
    print("=== Starting E2E Chat Verification against Neon DB ===")
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=60.0
        ) as client:
            # 1. Login as employee
            print("[1/5] Authenticating as employee...")
            login_resp = await client.post(
                "/api/auth/login",
                data={"username": "employee", "password": PASSWORD}
            )
            assert login_resp.status_code == 200, f"Login failed: {login_resp.status_code} - {login_resp.text}"
            token = login_resp.json()["access_token"]
            auth_headers = {"Authorization": f"Bearer {token}"}
            print("      Login OK (HTTP 200)")

            # Helper for chat with retry on transient AI outage (e.g. Gemini RPM rate limit)
            async def send_chat(payload, retries=5):
                for attempt in range(retries):
                    resp = await client.post("/api/chat", json=payload, headers=auth_headers)
                    if resp.status_code == 200:
                        return resp
                    if resp.status_code == 503 and attempt < retries - 1:
                        backoff = 4 * (attempt + 1)
                        print(f"      Transient 503 received, waiting {backoff}s before retry (attempt {attempt+1}/{retries})...")
                        await asyncio.sleep(backoff)
                        continue
                    return resp

            # 2. Turn 1: Initial question
            print("[2/5] Sending Turn 1: 'How do I connect to company VPN?'...")
            turn1_resp = await send_chat({"message": "How do I connect to company VPN?"})
            assert turn1_resp.status_code == 200, f"Turn 1 failed: {turn1_resp.status_code} - {turn1_resp.text}"
            turn1_data = turn1_resp.json()
            conv_id = turn1_data.get("conversation_id")
            assert conv_id is not None, f"Turn 1 did not return a conversation_id: {turn1_data}"
            print(f"      Turn 1 OK (HTTP 200)")
            print(f"      Conversation ID: {conv_id}")
            print(f"      Intent: {turn1_data.get('intent')}, Status: {turn1_data.get('status')}")

            # 3. Turn 2: Follow-up question
            print("[3/5] Sending Turn 2: 'I get error 412 on step 3'...")
            turn2_resp = await send_chat({
                "message": "I get error 412 on step 3",
                "conversation_id": conv_id
            })
            assert turn2_resp.status_code == 200, f"Turn 2 failed: {turn2_resp.status_code} - {turn2_resp.text}"
            turn2_data = turn2_resp.json()
            assert turn2_data.get("conversation_id") == conv_id
            print(f"      Turn 2 OK (HTTP 200)")
            print(f"      Intent: {turn2_data.get('intent')}, Status: {turn2_data.get('status')}")

            # 4. Fetch Chat History
            print("[4/5] Fetching chat history via GET /api/chat/history...")
            history_resp = await client.get(
                f"/api/chat/history?conversation_id={conv_id}",
                headers=auth_headers
            )
            assert history_resp.status_code == 200, f"History fetch failed: {history_resp.status_code} - {history_resp.text}"
            messages = history_resp.json()
            print(f"      History OK (HTTP 200), total messages returned: {len(messages)}")
            assert len(messages) >= 4, f"Expected at least 4 messages (2 user + 2 assistant), got {len(messages)}"

            for i, msg in enumerate(messages, 1):
                role = msg["role"]
                snippet = msg["content"][:60].replace("\n", " ")
                print(f"        Msg {i} [{role}]: {snippet}... (created_at: {msg['created_at']})")

    # 5. Direct database inspection
    print("[5/5] Direct DB check via AsyncSessionLocal...")
    async with AsyncSessionLocal() as session:
        c_res = await session.execute(select(Conversation).where(Conversation.id == conv_id))
        conv_db = c_res.scalar_one_or_none()
        assert conv_db is not None, "Conversation record missing in Neon DB!"
        print(f"      Found Conversation record in DB: id={conv_db.id}, created_at={conv_db.created_at}, updated_at={conv_db.updated_at}")

        m_res = await session.execute(select(ChatMessage).where(ChatMessage.conversation_id == conv_id).order_by(ChatMessage.id))
        messages_db = m_res.scalars().all()
        print(f"      Found {len(messages_db)} ChatMessage records in DB:")
        for m in messages_db:
            print(f"        id={m.id}, role={m.role}, created_at={m.created_at}")

    print("\n=== ALL E2E VERIFICATION CHECKS PASSED SUCCESSFULLY ===")


if __name__ == "__main__":
    asyncio.run(main())
