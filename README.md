# Nexora — Enterprise AI IT Service Desk & Governance Platform

Nexora is an AI-native enterprise IT Service Desk and Governance platform built with **FastAPI**, **LangGraph**, **ChromaDB**, **Gemini**, **Neon PostgreSQL**, and **Next.js 16**. It pairs conversational RAG troubleshooting and multi-agent triage with strict **Maker-Checker RBAC approval workflows**, live **Agent X-Ray** observability, and full audit logging.

---

## System Architecture

```text
+-----------------------------------------------------------------------------+
|                        Next.js 16 Dashboard (frontend/)                     |
|   Overview Command Center   |   Tickets & Audit Rail   |   AI Support Chat  |
+--------------------------------------+--------------------------------------+
                                       | HTTPS / JWT Bearer + Rate Limits
                                       v
+-----------------------------------------------------------------------------+
|                         FastAPI API Gateway (backend/)                      |
|  /api/auth     /api/chat     /api/tickets     /api/kb     /health           |
+----------+-----------------------------+-----------------------+------------+
           |                             |                       |
           v                             v                       v
+------------------------+   +-----------------------+   +--------------------+
| LangGraph Orchestrator |   | ChromaDB Vector Store |   |  Neon PostgreSQL   |
|  1. Intent Classifier  |   |  (nexora_kb, cosine)  |   |  users             |
|  2. Query Rewriter     |<->|  Bounded Gemini       |   |  tickets           |
|  3. Policy RAG / Guard |   |  Embeddings & Search  |   |  approvals         |
|  4. Agent X-Ray Trace  |   |  (.txt / .md / .pdf)  |   |  audit_logs        |
+------------------------+   +-----------------------+   |  conversations     |
                                                         |  chat_messages     |
                                                         |  rate_limit_cntrs  |
                                                         +--------------------+
```

---

## Core Capabilities

- **AI Service Desk Chat & Agent X-Ray**
  - LangGraph state machine routes each turn across policy RAG (`resolved`), slot-filling / intent clarification (`needs_clarification`), escalation fallback (`no_match` / `escalated`), or privileged access request (`pending_approval`).
  - Inline **Agent X-Ray** observability pills (`Intent`, `RAG` status, and governance/ticket outcomes), expandable pipeline telemetry, cited knowledge source pills, and 1-click formatted JSON trace copy.
  - Saved conversation history persisted in Neon PostgreSQL with a header **Recent Chats** switcher (`?conversation=<id>`) and empty-state **Quick-Start Scenarios**.

- **Maker-Checker Ticket Governance**
  - Privileged actions (such as software/application access or hardware requests) queue as `PENDING_APPROVAL` tickets—never mutating systems automatically.
  - **Self-approval prevention:** Requesters cannot approve or reject their own tickets (`403 Forbidden` + immutable `audit_logs` event); a peer reviewer is required.
  - Optional **Governance Decision Note** persisted directly with the approval/rejection transaction and surfaced in the Ticket Detail **Audit Timeline**.

- **Live Knowledge Base RAG & Ticket Copilot**
  - Admin-only ingestion of `.txt`, `.md`, and `.pdf` policy files (up to 5 MB) chunked (`500` chars / `50` overlap) and indexed into ChromaDB (`POST /api/kb/upload`).
  - Interactive **Indexed Policy Preview** directly inside the Overview Knowledge Base panel (`GET /api/kb/search`).
  - Ticket-level **AI Resolution Copilot** grounding troubleshooting or governance steps in matched ChromaDB policies (`POST /api/kb/suggest-fix`), alongside requester ticket history and copyable Ticket IDs.

- **Executive Operations Dashboard**
  - Connected metric strip, real-time **Ticket Distribution** segmented bar (`Pending Approval`, `Approved`, `Open`, `In Progress`, `Resolved`, `Rejected`, `Closed`), and **System Architecture Status** strip (Neon PostgreSQL, ChromaDB, LangGraph).
  - Tickets command bar with segmented live-count filter tabs, `/` keyboard shortcut to focus search, and 1-click RFC 4180 **Export CSV** (`nexora-tickets-export.csv`).

---

## Role-Based Access Control (RBAC) Matrix

| Capability | `USER` (Employee) | `IT_SUPPORT` (Staff) | `ADMIN` (Administrator) |
| :--- | :---: | :---: | :---: |
| Start AI Chat & Escalate Unmatched Issues | Yes | Yes | Yes |
| View Own Tickets & History | Yes | Yes | Yes |
| View All Organization Tickets | No (`404` on foreign ID) | Yes | Yes |
| Transition Lifecycle (`OPEN`, `IN_PROGRESS`, `RESOLVED`, `CLOSED`) | No (`403`) | Yes | Yes |
| Approve / Reject `PENDING_APPROVAL` Requests (Peer Only) | No (`403`) | API Allowed | Yes (Primary UI) |
| Self-Approve / Self-Reject Own Ticket | Blocked (`403` + Audit Log) | Blocked (`403` + Audit Log) | Blocked (`403` + Audit Log) |
| Search KB Policies & Generate AI Ticket Fix Steps | Yes | Yes | Yes |
| Upload & Index Policy Docs (`.txt`, `.md`, `.pdf`) | No (`403`) | No (`403`) | Yes |

> **Governance Guards:** `PENDING_APPROVAL` tickets are locked from `PUT /api/tickets/{id}` edits (`409 Conflict`), and `title` / `description` cannot be altered after an approval decision is recorded.

---

## API Reference Summary

| Group | Method & Path | Auth / Role | Description |
| :--- | :--- | :--- | :--- |
| **System** | `GET /health` | Public | Verifies PostgreSQL database connectivity (`200` / `503`). |
| **Auth** | `POST /api/auth/register` | Public (Rate-limited) | Creates user account with bcrypt password hashing. |
| **Auth** | `POST /api/auth/login` | Public (Rate-limited) | Issues signed HS256 JWT bearer token (`sub`, `role`). |
| **Chat** | `POST /api/chat` | Authenticated | Executes LangGraph turn, persists messages, returns `agent_trace`. |
| **Chat** | `GET /api/chat/conversations` | Authenticated | Lists caller's saved conversations newest first. |
| **Chat** | `GET /api/chat/history` | Owner Only | Returns ordered conversation messages with reconstructed traces. |
| **Chat** | `DELETE /api/chat/conversations/{id}` | Owner Only | Deletes an owned conversation and its messages. |
| **Chat** | `POST /api/chat/escalate` | Authenticated | Explicitly opens an `OPEN` ticket from a chat turn (idempotent). |
| **Tickets** | `GET /api/tickets` | Authenticated | Lists all tickets (`admin`/`it_support`) or caller's own tickets (`user`). |
| **Tickets** | `POST /api/tickets` | Authenticated | Creates a manual support ticket. |
| **Tickets** | `GET /api/tickets/{id}` | Owner or Staff | Fetches ticket detail (`404` + audit log for unauthorized access). |
| **Tickets** | `PUT /api/tickets/{id}` | Staff (`admin`/`it_support`) | Applies validated status/priority transitions. |
| **Tickets** | `POST /api/tickets/{id}/approve` | Staff (`admin`/`it_support`, non-self) | Approves `PENDING_APPROVAL` ticket with optional `{ "reason" }`. |
| **Tickets** | `POST /api/tickets/{id}/reject` | Staff (`admin`/`it_support`, non-self) | Rejects `PENDING_APPROVAL` ticket with optional `{ "reason" }`. |
| **KB** | `GET /api/kb/documents` | Authenticated | Lists ChromaDB-indexed policy files and chunk counts. |
| **KB** | `POST /api/kb/upload` | `admin` Only | Validates, chunks, and upserts `.txt`, `.md`, or `.pdf` (max 5 MB). |
| **KB** | `GET /api/kb/search` | Authenticated | Retrieves top matching ChromaDB policy chunks (`q`, `limit`). |
| **KB** | `POST /api/kb/suggest-fix` | Authenticated | Generates 3 policy-grounded remediation/governance steps. |

---

## Local Development & Verification

### Prerequisites

- **Python 3.12+** (workspace `.venv` uses Python 3.14)
- **Node.js `>=22.18.0`** and `npm`
- **PostgreSQL / Neon PostgreSQL** connection string (`DATABASE_URL`) and a **Google Gemini API key** (`GEMINI_API_KEY`)

### 1. Environment Configuration

Copy the repository templates and supply your own local credentials (never commit `.env` files):

```powershell
Copy-Item .env.example .env
Copy-Item frontend\.env.example frontend\.env.local
```

Key required variables (see [`.env.example`](.env.example)):

- `DATABASE_URL` (`postgresql+asyncpg://...`)
- `JWT_SECRET` (generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"`; placeholder values are rejected at startup)
- `GEMINI_API_KEY` (required for live LangGraph routing, RAG answers, and ChromaDB embeddings)
- `NEXT_PUBLIC_API_URL` (defaults to `http://localhost:8000` in `frontend/.env.example`)

### 2. Backend (`backend/`)

```powershell
# Activate the repository virtual environment
.\.venv\Scripts\Activate.ps1

# Install dependencies if setting up fresh
pip install -r backend\requirements.txt

# Apply database migrations (from backend/)
cd backend
alembic upgrade head

# Start the FastAPI server
uvicorn app.main:app --reload --port 8000
```

### 3. Frontend (`frontend/`)

```powershell
cd frontend
npm install
npm run dev
```

Open `http://localhost:3000` in your browser.

### 4. Test, Lint & Typecheck Commands

Run backend verification (uses `TEST_DATABASE_URL` when set, otherwise skips live DB/LLM suites safely):

```powershell
cd backend
..\.venv\Scripts\python.exe -m pytest
```

Run frontend unit tests, ESLint, and TypeScript checks:

```powershell
cd frontend
npm test
npm run lint
npx tsc --noEmit
```

---

## Team & Ownership

- **Mansi Singh (`MANSI1880`)** — Project Lead & AI/ML: LangGraph multi-agent orchestration, Gemini integration, RAG retrieval (`backend/app/agents/`, `backend/app/rag/`).
- **Yukti Pandey (`yukti239`)** — Backend & Security: FastAPI endpoints, JWT/RBAC, Maker-Checker governance, PostgreSQL models, rate limiting, audit logging (`backend/app/api/`, `backend/app/auth/`, `backend/app/services/`).
- **Shreya Sharma (`Shreya-0007`)** — Frontend & DevOps: Next.js 16 App Router UI, Tailwind CSS v4 design system, TypeScript client integration (`frontend/`, `docker/`).

## Live Demo Walkthrough
1. Command Center & Live Stack Telemetry
2. AI Chat & Agent X-Ray Observability
3. Tickets Command Bar & CSV Audit Export
4. Maker-Checker Governance & Audit Trail

- **Step 1 (Command Center):** Login as Admin to inspect live status distribution and Neon/ChromaDB/LangGraph health.
- **Step 2 (AI Chat & X-Ray):** Trigger a Quick-Start scenario and inspect Agent X-Ray intent routing and cited policy chunks.
- **Step 3 (Tickets & Export):** Filter tickets via status tabs or '/' search and export audit CSV.
- **Step 4 (Maker-Checker):** Approve/reject a pending ticket with decision rationale and verify the Audit Timeline.
