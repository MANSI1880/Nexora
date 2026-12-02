import asyncio
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status

from app.agents.errors import AIUnavailableError
from app.auth.dependencies import get_current_user, require_role
from app.models.user import User
from app.rag.retriever import list_kb_documents, upsert_kb_document
from app.schemas.kb import KbDocumentsResponse, KbUploadResponse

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
