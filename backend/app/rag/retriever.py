import hashlib
import logging
import os
import threading
from pathlib import Path
from typing import Dict, Any, Optional
from langchain_community.document_loaders import DirectoryLoader, TextLoader
from langchain_chroma import Chroma
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.prompts import ChatPromptTemplate
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.agents.errors import AIUnavailableError, LLM_ERROR, RETRIEVAL_ERROR
from app.agents.gemini import get_gemini_api_key
from app.rag.embeddings import BoundedGeminiEmbeddings

logger = logging.getLogger(__name__)

VECTOR_STORE_DIR = "./chroma_db"
COLLECTION_NAME = "nexora_kb"
# Cosine space, so relevance scores are 1 - cosine distance in [0, 1] for any embedding scale.
COLLECTION_METADATA = {"hnsw:space": "cosine"}
RETRIEVAL_K = 3
# Chunks scoring below this are treated as unrelated and never reach the LLM. The default is a
# starting point; calibrate it against real Gemini embeddings of known questions before relying on it.
DEFAULT_RAG_MIN_RELEVANCE = 0.5
NO_MATCH_ANSWER = (
    "I couldn't find a knowledge-base article that matches this. If you still need help, "
    "you can create a ticket and IT support will follow up."
)

def rag_min_relevance() -> float:
    value = float(os.getenv("RAG_MIN_RELEVANCE", DEFAULT_RAG_MIN_RELEVANCE))
    if not 0.0 <= value <= 1.0:
        raise ValueError("RAG_MIN_RELEVANCE must be between 0 and 1")
    return value

def document_title(document) -> str:
    """Human-readable title: the article's first '# ' heading, else its file name. Never a server path."""
    metadata = getattr(document, "metadata", None) or (document.get("metadata", {}) if isinstance(document, dict) else {})
    if metadata.get("title"):
        return metadata["title"]
    return Path(str(metadata.get("source", ""))).name or "Knowledge base article"

def _heading_title(text: str) -> str | None:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip() or None
    return None

def get_knowledge_base_dir() -> str:
    """Resolves the knowledge base directory robustly across environments."""
    env_dir = os.environ.get("KNOWLEDGE_BASE_DIR")
    if env_dir and os.path.isdir(env_dir):
        return os.path.abspath(env_dir)

    rag_dir = Path(__file__).resolve().parent

    # 1. Standard repo structure: <repo_root>/knowledge-base (parents[2] from app/rag)
    repo_kb = rag_dir.parents[2] / "knowledge-base"
    if repo_kb.is_dir():
        return str(repo_kb)

    # 2. Container/package structure: backend/knowledge-base
    backend_kb = rag_dir.parents[1] / "knowledge-base"
    if backend_kb.is_dir():
        return str(backend_kb)

    # 3. Relative to current working directory
    cwd_kb = Path.cwd() / "knowledge-base"
    if cwd_kb.is_dir():
        return str(cwd_kb)

    cwd_parent_kb = Path.cwd().parent / "knowledge-base"
    if cwd_parent_kb.is_dir():
        return str(cwd_parent_kb)

    return str(repo_kb)

KNOWLEDGE_BASE_DIR = get_knowledge_base_dir()

def get_chroma_persist_dir() -> str:
    """Returns the configured ChromaDB persist directory."""
    return os.environ.get("CHROMA_PERSIST_DIR", VECTOR_STORE_DIR)

def is_chroma_in_memory() -> bool:
    """Determines whether ChromaDB should run in-memory (ephemeral) or persist to disk."""
    env_in_mem = os.environ.get("CHROMA_IN_MEMORY", "").strip().lower()
    if env_in_mem in ("1", "true", "yes"):
        return True
    if env_in_mem in ("0", "false", "no"):
        return False
    if os.environ.get("APP_ENV") == "test" or "PYTEST_CURRENT_TEST" in os.environ:
        return True
    return False

def compute_kb_hash(kb_dir: str, chunk_size: int = 500, chunk_overlap: int = 50) -> str:
    """Computes a deterministic SHA-256 fingerprint of the KB files and splitting configuration."""
    hasher = hashlib.sha256()
    config_str = f"chunk_size={chunk_size};chunk_overlap={chunk_overlap};collection={COLLECTION_NAME};space=cosine"
    hasher.update(config_str.encode("utf-8"))

    kb_path = Path(kb_dir)
    if kb_path.is_dir():
        md_files = sorted(kb_path.glob("**/*.md"), key=lambda p: str(p.relative_to(kb_path)).replace("\\", "/"))
        for file_path in md_files:
            rel_path = str(file_path.relative_to(kb_path)).replace("\\", "/")
            hasher.update(f"\n--- FILE: {rel_path} ---\n".encode("utf-8"))
            try:
                content = file_path.read_bytes()
                hasher.update(content)
            except Exception as exc:
                logger.warning("Could not read file %s for hashing: %s", file_path, exc)
    return hasher.hexdigest()

def _read_stored_kb_hash(persist_dir: str) -> Optional[str]:
    hash_file = Path(persist_dir) / ".kb_hash"
    if hash_file.is_file():
        try:
            return hash_file.read_text(encoding="utf-8").strip()
        except Exception:
            return None
    return None

def _write_stored_kb_hash(persist_dir: str, kb_hash: str) -> None:
    try:
        persist_path = Path(persist_dir)
        persist_path.mkdir(parents=True, exist_ok=True)
        hash_file = persist_path / ".kb_hash"
        hash_file.write_text(kb_hash, encoding="utf-8")
    except Exception as exc:
        logger.warning("Could not write .kb_hash to %s: %s", persist_dir, exc)

_cached_vector_store: Optional[Chroma] = None
_init_lock = threading.Lock()

def init_vector_store(
    kb_dir: Optional[str] = None,
    persist_dir: Optional[str] = None,
    in_memory: Optional[bool] = None,
) -> Optional[Chroma]:
    """Initializes the vector store from markdown files with graceful failure handling.

    In persistent mode:
      Checks .kb_hash against current KB files. If matching and collection is non-empty,
      loads Chroma from disk without re-embedding.
      If hash changed or collection is empty, re-chunks, embeds, and writes updated .kb_hash.

    In in-memory mode (default in tests):
      Builds Chroma in-memory without disk persistence to prevent Windows SQLite locks.
    """
    api_key = get_gemini_api_key()
    if not api_key:
        # Without credentials, embedding calls can only fail; don't make them.
        logger.warning("GEMINI_API_KEY is not set; knowledge base retrieval is unavailable.")
        return None

    target_dir = kb_dir or get_knowledge_base_dir()
    use_in_memory = is_chroma_in_memory() if in_memory is None else in_memory
    effective_persist_dir = None if use_in_memory else (persist_dir or get_chroma_persist_dir())

    embeddings = None
    try:
        # Bounded timeout and retries on every embedding call (see app/rag/embeddings.py)
        embeddings = BoundedGeminiEmbeddings(api_key=api_key)

        # 1. Persistent mode check: can we load existing without re-embedding?
        if not use_in_memory and effective_persist_dir:
            current_hash = compute_kb_hash(target_dir)
            stored_hash = _read_stored_kb_hash(effective_persist_dir)

            if stored_hash and stored_hash == current_hash:
                try:
                    existing_store = Chroma(
                        collection_name=COLLECTION_NAME,
                        embedding_function=embeddings,
                        persist_directory=effective_persist_dir,
                        collection_metadata=COLLECTION_METADATA,
                    )
                    count = existing_store._collection.count()
                    if count > 0:
                        logger.info(
                            "Loaded existing persistent ChromaDB from %s (%d chunks, hash %s)",
                            effective_persist_dir, count, current_hash[:8]
                        )
                        return existing_store
                except Exception as exc:
                    logger.warning("Failed to open existing ChromaDB at %s: %s. Re-indexing...", effective_persist_dir, exc)

        # 2. Document loading and chunking
        loader = DirectoryLoader(target_dir, glob="**/*.md", loader_cls=TextLoader)
        try:
            documents = loader.load()
        except Exception:
            return None

        if not documents:
            return None
        for document in documents:
            document.metadata["title"] = _heading_title(document.page_content) or Path(document.metadata.get("source", "")).stem

        chunk_size = 500
        chunk_overlap = 50
        text_splitter = RecursiveCharacterTextSplitter(chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        splits = text_splitter.split_documents(documents)
        # Stable ids (article + chunk number): re-ingesting upserts instead of duplicating chunks.
        ids = []
        counters: dict[str, int] = {}
        for split in splits:
            name = Path(split.metadata.get("source", "")).name
            counters[name] = counters.get(name, 0) + 1
            ids.append(f"{name}#{counters[name]}")

        kwargs = {
            "documents": splits,
            "embedding": embeddings,
            "ids": ids,
            "collection_name": COLLECTION_NAME,
            "collection_metadata": COLLECTION_METADATA,
        }
        if not use_in_memory and effective_persist_dir:
            kwargs["persist_directory"] = effective_persist_dir

        vectorstore = Chroma.from_documents(**kwargs)

        # Write .kb_hash on successful persistent build
        if not use_in_memory and effective_persist_dir:
            current_hash = compute_kb_hash(target_dir, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
            _write_stored_kb_hash(effective_persist_dir, current_hash)
            logger.info("Indexed %d chunks into persistent ChromaDB at %s (hash %s)", len(splits), effective_persist_dir, current_hash[:8])

        return vectorstore
    except Exception as exc:
        logger.warning("Vector store initialization failed: %s", type(exc).__name__)
        if embeddings is not None:
            embeddings.close()
        return None

def get_vector_store(
    kb_dir: Optional[str] = None,
    force_reload: bool = False,
    persist_dir: Optional[str] = None,
    in_memory: Optional[bool] = None,
) -> Optional[Chroma]:
    """Retrieves the cached vector store, or initializes and caches it if not already loaded.
    Uses thread-safe double-checked locking to avoid duplicate concurrent initializations."""
    global _cached_vector_store

    # If custom directory or persistence is requested, always initialize directly without mutating global default cache
    if kb_dir is not None or persist_dir is not None or in_memory is not None:
        return init_vector_store(kb_dir=kb_dir, persist_dir=persist_dir, in_memory=in_memory)

    # Fast path: already initialized and no reload requested
    if _cached_vector_store is not None and not force_reload:
        return _cached_vector_store

    with _init_lock:
        # Second check inside lock to prevent race conditions
        if _cached_vector_store is None or force_reload:
            vs = init_vector_store(kb_dir=None)
            # Cache successfully initialized instance, or keep None if failed to allow retries
            _cached_vector_store = vs
            return vs
        return _cached_vector_store

def clear_vector_store_cache() -> None:
    """Resets the in-memory cached vector store."""
    global _cached_vector_store
    with _init_lock:
        _cached_vector_store = None

def retrieve_relevant(query: str) -> list:
    """Chunks scoring at least RAG_MIN_RELEVANCE, best first (at most RETRIEVAL_K). [] means no match.

    Raises AIUnavailableError if retrieval itself fails.
    """
    vectorstore = get_vector_store()

    if not vectorstore:
        raise AIUnavailableError(RETRIEVAL_ERROR)

    try:
        retriever = vectorstore.as_retriever(
            search_type="similarity_score_threshold",
            search_kwargs={"k": RETRIEVAL_K, "score_threshold": rag_min_relevance()},
        )
        return list(retriever.invoke(query))
    except Exception as exc:
        logger.warning("Knowledge base retrieval failed: %s", type(exc).__name__)
        raise AIUnavailableError(RETRIEVAL_ERROR) from exc

def no_match_result() -> Dict[str, Any]:
    return {"status": "no_match", "answer": NO_MATCH_ANSWER, "sources": []}

def get_rag_answer(query: str, intent: str, llm: ChatGoogleGenerativeAI) -> Dict[str, Any]:
    """Answers from the knowledge base, or returns a no_match result without calling the LLM.

    Raises AIUnavailableError instead of returning an unfounded answer.
    """
    docs = retrieve_relevant(query)
    if not docs:
        return no_match_result()
    return answer_from_documents(query, docs, llm)

def format_rag_history(history: list | None, max_turns: int = 4) -> str:
    """Formats recent dialogue turns for RAG context awareness."""
    if not history:
        return ""
    lines = []
    for msg in history[-max_turns:]:
        msg_type = getattr(msg, "type", "")
        role = "User" if msg_type in ("human", "user") or type(msg).__name__ == "HumanMessage" else "Assistant"
        content = getattr(msg, "content", "")
        if content and isinstance(content, str):
            lines.append(f"{role}: {content.strip()}")
    return "\n".join(lines)

REWRITE_QUERY_PROMPT = ChatPromptTemplate.from_messages([
    ("system", (
        "You are an IT search query optimizer. Given a conversation history and a user's latest message, "
        "rephrase the latest message into a clear, standalone IT support search query suitable for searching a knowledge base.\n\n"
        "Rules:\n"
        "1. Resolve any pronouns, references, or follow-ups using the conversation history (e.g. 'I already tried that on Windows 11' after discussing Cisco AnyConnect -> 'Cisco AnyConnect VPN troubleshooting Windows 11').\n"
        "2. If the user switched to a completely new topic, output only the new topic search query without mixing in old topics.\n"
        "3. Keep the query concise, factual, and focused on IT search terms.\n"
        "4. Do NOT answer the question. Output ONLY the rewritten search query and nothing else."
    )),
    ("user", (
        "Conversation History:\n{history}\n\n"
        "Latest User Message: {query}\n\n"
        "Standalone Search Query:"
    ))
])

def rewrite_query_for_retrieval(query: str, history: list | None, llm: Any = None) -> str:
    """Rewrites a conversational follow-up question into a standalone IT retrieval query.

    Fast path: returns the original query if history is empty without calling the LLM.
    Fail-safe: returns the original query if rewriting fails.
    """
    if not history or not query or not query.strip():
        return query

    history_text = format_rag_history(history, max_turns=6)
    if not history_text.strip():
        return query

    if llm is None:
        return query

    try:
        chain = REWRITE_QUERY_PROMPT | llm
        result = chain.invoke({"history": history_text, "query": query})
        text = result.content.strip() if hasattr(result, "content") else str(result).strip()
        if text.startswith("Standalone Search Query:"):
            text = text[len("Standalone Search Query:"):].strip()
        first_line = text.splitlines()[0].strip() if text else ""
        if first_line:
            text = first_line
        if text.startswith('"') and text.endswith('"'):
            text = text[1:-1].strip()
        return text if text else query
    except Exception as exc:
        logger.warning("Query rewriting failed: %s; falling back to original query", type(exc).__name__)
        return query

def answer_from_documents(
    query: str, docs: list, llm: ChatGoogleGenerativeAI, history: list | None = None
) -> Dict[str, Any]:
    """One grounded LLM call over relevant chunks only."""
    context = "\n\n".join([d.page_content for d in docs])

    messages = [
        ("system", """You are an IT Support Agent. Answer the user's question based ONLY on the provided context.
        Do not invent IT procedures or URLs. Do not claim actions were completed. If the context does not contain the answer, say "I don't have enough information to solve this and recommend creating a ticket."

        CONTEXT:
        {context}""")
    ]

    history_text = format_rag_history(history)
    if history_text:
        messages.append(("system", f"Recent conversation context:\n{history_text}"))
    messages.append(("user", "{query}"))

    prompt = ChatPromptTemplate.from_messages(messages)
    
    chain = prompt | llm
    try:
        result = chain.invoke({"context": context, "query": query})
    except Exception as exc:
        logger.warning("RAG answer generation failed: %s", type(exc).__name__)
        raise AIUnavailableError(LLM_ERROR) from exc
    
    return {
        "status": "resolved",
        "answer": result.content,
        "sources": [{"page_content": d.page_content, "metadata": d.metadata} for d in docs]
    }
