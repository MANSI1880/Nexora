from typing import List
from pydantic import BaseModel, Field


class KbDocumentItem(BaseModel):
    source: str
    title: str
    chunk_count: int
    file_type: str = "md"
    uploaded: bool = False


class KbDocumentsResponse(BaseModel):
    documents: List[KbDocumentItem] = Field(default_factory=list)
    total_documents: int = 0
    total_chunks: int = 0


class KbUploadResponse(BaseModel):
    filename: str
    title: str
    file_type: str
    chunk_count: int
    status: str = "indexed"
    message: str
