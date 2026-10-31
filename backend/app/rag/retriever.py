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

_cached_vector_store: Optional[Chroma] = None
_init_lock = threading.Lock()

def init_vector_store(kb_dir: Optional[str] = None):
    """Initializes the vector store from markdown files with graceful failure handling."""
    api_key = get_gemini_api_key()
    if not api_key:
        # Without credentials, embedding calls can only fail; don't make them.
        logger.warning("GEMINI_API_KEY is not set; knowledge base retrieval is unavailable.")
        return None
    embeddings = None
    try:
        target_dir = kb_dir or get_knowledge_base_dir()
        loader = DirectoryLoader(target_dir, glob="**/*.md", loader_cls=TextLoader)
        try:
            documents = loader.load()
        except Exception:
            return None

        if not documents:
            return None

        text_splitter = RecursiveCharacterTextSplitter(chunk_size=500, chunk_overlap=50)
        splits = text_splitter.split_documents(documents)

        # Bounded timeout and retries on every embedding call (see app/rag/embeddings.py)
        embeddings = BoundedGeminiEmbeddings(api_key=api_key)
        # We use in-memory chromadb for the MVP unit tests to avoid locking issues,
        # but in reality it could persist to VECTOR_STORE_DIR
        vectorstore = Chroma.from_documents(documents=splits, embedding=embeddings)
        return vectorstore
    except Exception as exc:
        logger.warning("Vector store initialization failed: %s", type(exc).__name__)
        if embeddings is not None:
            embeddings.close()
        return None

def get_vector_store(kb_dir: Optional[str] = None, force_reload: bool = False) -> Optional[Chroma]:
    """Retrieves the cached vector store, or initializes and caches it if not already loaded.
    Uses thread-safe double-checked locking to avoid duplicate concurrent initializations."""
    global _cached_vector_store

    # If a custom directory is requested, always initialize directly without mutating global default cache
    if kb_dir is not None:
        return init_vector_store(kb_dir=kb_dir)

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

def get_rag_answer(query: str, intent: str, llm: ChatGoogleGenerativeAI) -> Dict[str, Any]:
    """Answers from the knowledge base. Raises AIUnavailableError instead of returning an unfounded answer."""
    vectorstore = get_vector_store()

    if not vectorstore:
        raise AIUnavailableError(RETRIEVAL_ERROR)

    try:
        retriever = vectorstore.as_retriever(search_kwargs={"k": 3})
        docs = retriever.invoke(query)
    except Exception as exc:
        logger.warning("Knowledge base retrieval failed: %s", type(exc).__name__)
        raise AIUnavailableError(RETRIEVAL_ERROR) from exc
    
    context = "\n\n".join([d.page_content for d in docs])
    
    prompt = ChatPromptTemplate.from_messages([
        ("system", """You are an IT Support Agent. Answer the user's question based ONLY on the provided context.
        Do not invent IT procedures or URLs. Do not claim actions were completed. If the context does not contain the answer, say "I don't have enough information to solve this and recommend creating a ticket."
        
        CONTEXT:
        {context}"""),
        ("user", "{query}")
    ])
    
    chain = prompt | llm
    try:
        result = chain.invoke({"context": context, "query": query})
    except Exception as exc:
        logger.warning("RAG answer generation failed: %s", type(exc).__name__)
        raise AIUnavailableError(LLM_ERROR) from exc
    
    return {
        "answer": result.content,
        "sources": [{"page_content": d.page_content, "metadata": d.metadata} for d in docs]
    }
