# Local Setup Troubleshooting

- **Backend DB Connection Error:** Verify DATABASE_URL in ackend/.env points to your active Neon PostgreSQL instance and run lembic upgrade head.
- **Empty Knowledge Base Results:** Re-upload policy .md or .pdf files from the Dashboard Knowledge Base panel to populate ChromaDB (
exora_kb).
- **Frontend API Timeout:** Ensure FastAPI is running on port 8000 (uvicorn app.main:app --reload) before starting 
pm run dev.
