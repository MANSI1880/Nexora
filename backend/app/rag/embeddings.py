"""Gemini embeddings with an explicit timeout and bounded retries.

langchain-google-genai's GoogleGenerativeAIEmbeddings (4.4.0) never passes a timeout to the
google-genai SDK; with no timeout configured the SDK sends every request with timeout=None,
which httpx treats as "wait forever". Its `request_options` field is declared but unused.
This adapter talks to the SDK's public API instead (Client + HttpOptions(timeout, retry_options))
and keeps the LangChain `Embeddings` interface so the vector store is unchanged.

Timeouts are enforced by httpx at the socket level, so a stuck request fails and its
connection is closed; no thread has to be cancelled.
"""
import logging
from typing import Any

from google import genai
from google.genai import types
from langchain_core.embeddings import Embeddings

from app.agents.errors import AIUnavailableError, RETRIEVAL_ERROR
from app.agents.gemini import gemini_max_retries, gemini_timeout_seconds

logger = logging.getLogger(__name__)

DEFAULT_EMBEDDING_MODEL = "models/gemini-embedding-2"
BATCH_SIZE = 100  # Gemini batchEmbedContents limit
RETRY_INITIAL_DELAY_SECONDS = 1.0
RETRY_MAX_DELAY_SECONDS = 4.0


class BoundedGeminiEmbeddings(Embeddings):
    """Worst case per batch: attempts x timeout plus at most (attempts - 1) x 4s backoff."""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_EMBEDDING_MODEL,
        timeout_seconds: float | None = None,
        max_retries: int | None = None,
        retry_initial_delay: float = RETRY_INITIAL_DELAY_SECONDS,
        client_args: dict[str, Any] | None = None,
    ):
        self.model = model
        self.timeout_seconds = timeout_seconds if timeout_seconds is not None else gemini_timeout_seconds()
        retries = max_retries if max_retries is not None else gemini_max_retries()
        self.max_attempts = max(1, retries + 1)
        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=int(self.timeout_seconds * 1000),  # milliseconds
                retry_options=types.HttpRetryOptions(
                    attempts=self.max_attempts,
                    initial_delay=retry_initial_delay,
                    max_delay=max(retry_initial_delay, RETRY_MAX_DELAY_SECONDS),
                ),
                client_args=client_args,
            ),
        )

    def _embed(self, contents, task_type: str, expected: int) -> list[list[float]]:
        try:
            result = self._client.models.embed_content(
                model=self.model,
                contents=contents,
                config=types.EmbedContentConfig(task_type=task_type),
            )
        except Exception as exc:
            # Provider errors, timeouts and exhausted retries all end here.
            logger.warning("Gemini embedding request failed: %s", type(exc).__name__)
            raise AIUnavailableError(RETRIEVAL_ERROR) from exc
        vectors = [list(e.values or []) for e in (result.embeddings or [])]
        if len(vectors) != expected or any(not v for v in vectors):
            logger.warning("Gemini embedding response had %d vectors for %d inputs", len(vectors), expected)
            raise AIUnavailableError(RETRIEVAL_ERROR)
        return vectors

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), BATCH_SIZE):
            batch = texts[start:start + BATCH_SIZE]
            # One Content per text; a plain list of strings would be embedded as a single item.
            contents = [{"parts": [{"text": text}]} for text in batch]
            vectors.extend(self._embed(contents, "RETRIEVAL_DOCUMENT", len(batch)))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text, "RETRIEVAL_QUERY", 1)[0]

    def close(self) -> None:
        self._client.close()
