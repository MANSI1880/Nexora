import hashlib
import io
import json
import logging
import os
import re
import threading
import zlib
from pathlib import Path
from typing import Dict, Any, Optional
from langchain_community.document_loaders import DirectoryLoader, TextLoader
from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.prompts import ChatPromptTemplate
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.agents.errors import AIUnavailableError, LLM_ERROR, RETRIEVAL_ERROR
from app.agents.gemini import extract_text_content as _extract_text_content, get_gemini_api_key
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
            heading = line[2:].strip()
            if heading and len(heading) <= 80:
                return heading
            return None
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

def get_uploaded_kb_dir(persist_dir: Optional[str] = None) -> str:
    """Directory for persisting uploaded KB policy documents outside tests."""
    env_dir = os.environ.get("KB_UPLOAD_DIR")
    if env_dir:
        return os.path.abspath(env_dir)
    base = persist_dir or get_chroma_persist_dir()
    return str(Path(base) / "uploaded_docs")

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
            document.metadata["file_type"] = "md"
            document.metadata["uploaded"] = False

        # In default persistent mode, include any previously uploaded KB documents
        if kb_dir is None and not use_in_memory and effective_persist_dir:
            documents.extend(_load_persisted_uploaded_documents(effective_persist_dir))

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
        if isinstance(vectorstore, Chroma):
            results = vectorstore.similarity_search_with_relevance_scores(
                query, k=RETRIEVAL_K, score_threshold=rag_min_relevance()
            )
            docs = []
            for doc, score in results:
                doc.metadata = {**(doc.metadata or {}), "score": round(float(score), 4)}
                docs.append(doc)
            return docs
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
        raw_content = result.content if hasattr(result, "content") else result
        text = _extract_text_content(raw_content).strip()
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
    
    raw_content = result.content if hasattr(result, "content") else result
    return {
        "status": "resolved",
        "answer": _extract_text_content(raw_content),
        "sources": [{"page_content": d.page_content, "metadata": d.metadata} for d in docs]
    }


ALLOWED_KB_EXTENSIONS = {"txt", "md", "pdf"}


def _sanitize_kb_filename(filename: str) -> str:
    raw = Path(filename or "").name.strip()
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", raw).lstrip(".")
    if not cleaned:
        raise ValueError("Invalid filename.")
    return cleaned


def _unescape_pdf_literal(raw: bytes) -> str:
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == 0x5C and i + 1 < n:  # backslash
            nxt = raw[i + 1]
            if nxt in b"n":
                out.extend(b"\n")
                i += 2
            elif nxt in b"r":
                out.extend(b"\r")
                i += 2
            elif nxt in b"t":
                out.extend(b"\t")
                i += 2
            elif nxt in b"b":
                out.extend(b"\b")
                i += 2
            elif nxt in b"f":
                out.extend(b"\f")
                i += 2
            elif nxt in (0x5C, 0x28, 0x29):  # \, (, )
                out.append(nxt)
                i += 2
            elif nxt in (0x0A, 0x0D):
                i += 2
                if nxt == 0x0D and i < n and raw[i] == 0x0A:
                    i += 1
            elif 0x30 <= nxt <= 0x37:  # octal \ddd
                oct_digits = bytes([nxt])
                j = i + 2
                while j < min(i + 4, n) and 0x30 <= raw[j] <= 0x37:
                    oct_digits += bytes([raw[j]])
                    j += 1
                out.append(int(oct_digits, 8) & 0xFF)
                i = j
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(ch)
            i += 1
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError:
        return out.decode("latin-1", errors="replace")


def _extract_text_from_bt_block(block: bytes) -> str:
    parts: list[str] = []
    i = 0
    n = len(block)
    pending_strings: list[str] = []

    while i < n:
        ch = block[i]
        if ch == 0x28:  # '(' literal string
            depth = 1
            start = i + 1
            i += 1
            while i < n and depth > 0:
                c = block[i]
                if c == 0x5C:
                    i += 2
                    continue
                if c == 0x28:
                    depth += 1
                elif c == 0x29:
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            pending_strings.append(_unescape_pdf_literal(block[start:i]))
            i += 1
        elif ch == 0x3C and (i + 1 >= n or block[i + 1] != 0x3C):  # '<' hex string
            end = block.find(b">", i + 1)
            if end == -1:
                break
            hex_clean = re.sub(rb"\s+", b"", block[i + 1:end])
            if len(hex_clean) % 2 == 1:
                hex_clean += b"0"
            try:
                raw_bytes = bytes.fromhex(hex_clean.decode("ascii"))
                if len(raw_bytes) >= 2 and raw_bytes[0] == 0x00:
                    pending_strings.append(raw_bytes.decode("utf-16-be", errors="replace"))
                else:
                    pending_strings.append(raw_bytes.decode("latin-1", errors="replace"))
            except Exception:
                pass
            i = end + 1
        elif ch in (0x54, 0x27, 0x22):  # 'T*', 'Tj', 'TJ', 'Td', 'TD', 'Tm', "'", '"'
            two = block[i:i + 2]
            if two in (b"Tj", b"TJ") or ch in (0x27, 0x22):
                if pending_strings:
                    parts.append("".join(pending_strings))
                    pending_strings.clear()
                if ch in (0x27, 0x22) or two == b"T*":
                    parts.append("\n")
                i += 2 if two in (b"Tj", b"TJ") else 1
            elif two in (b"Td", b"TD", b"T*", b"Tm"):
                if parts and not parts[-1].endswith(("\n", " ")):
                    parts.append("\n" if two == b"T*" else " ")
                pending_strings.clear()
                i += 2
            else:
                i += 1
        else:
            i += 1

    return "".join(parts)


def _extract_pdf_text(content: bytes) -> str:
    if b"%PDF" not in content[:1024]:
        raise ValueError("Invalid PDF file header.")

    try:
        import pypdf  # type: ignore

        reader = pypdf.PdfReader(io.BytesIO(content))
        pages = [page.extract_text() or "" for page in reader.pages]
        joined = "\n\n".join(p.strip() for p in pages if p.strip())
        if joined.strip():
            return joined
    except ImportError:
        pass
    except Exception as exc:
        logger.warning("pypdf extraction failed, falling back to stream parser: %s", type(exc).__name__)

    extracted_blocks: list[str] = []
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\n?endstream", content, re.DOTALL):
        raw_stream = match.group(1)
        stream_data = raw_stream
        for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
            try:
                stream_data = zlib.decompress(raw_stream, wbits)
                break
            except zlib.error:
                continue

        bt_blocks = re.findall(rb"BT\b(.*?)\bET", stream_data, re.DOTALL)
        for blk in bt_blocks:
            txt = _extract_text_from_bt_block(blk).strip()
            if txt:
                extracted_blocks.append(txt)

    text = "\n\n".join(extracted_blocks)
    # Normalize PDF spacing artifacts while keeping paragraph breaks
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        raise ValueError(
            "Could not extract selectable text from PDF. Please upload a text-based .pdf, .md, or .txt file."
        )
    return text


def extract_text_from_upload(filename: str, content: bytes) -> tuple[str, str]:
    """Extracts clean text and normalized file extension from .txt, .md, or .pdf bytes."""
    ext = Path(filename or "").suffix.lower().lstrip(".")
    if ext not in ALLOWED_KB_EXTENSIONS:
        raise ValueError("Unsupported file type. Allowed extensions: .txt, .md, .pdf.")
    if not content:
        raise ValueError("Uploaded file is empty.")

    if ext == "pdf":
        return _extract_pdf_text(content), ext

    if b"\x00" in content:
        raise ValueError("Binary content is not allowed in .txt or .md files.")

    text = ""
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue

    text = text.strip()
    if not text:
        raise ValueError("Uploaded document contains no text.")
    return text, ext


def _load_persisted_uploaded_documents(persist_dir: str) -> list[Document]:
    upload_dir = Path(get_uploaded_kb_dir(persist_dir))
    if not upload_dir.is_dir():
        return []
    docs: list[Document] = []
    for json_file in sorted(upload_dir.glob("*.json")):
        try:
            data = json.loads(json_file.read_text(encoding="utf-8"))
            text = data.get("text", "")
            if not text:
                continue
            docs.append(
                Document(
                    page_content=text,
                    metadata={
                        "source": data.get("source", json_file.stem),
                        "title": data.get("title", json_file.stem),
                        "file_type": data.get("file_type", "txt"),
                        "uploaded": True,
                    },
                )
            )
        except Exception as exc:
            logger.warning("Could not load uploaded KB artifact %s: %s", json_file.name, exc)
    return docs


def _persist_uploaded_document(source: str, title: str, file_type: str, text: str) -> None:
    if is_chroma_in_memory():
        return
    try:
        upload_dir = Path(get_uploaded_kb_dir())
        upload_dir.mkdir(parents=True, exist_ok=True)
        out_path = upload_dir / f"{source}.json"
        out_path.write_text(
            json.dumps({"source": source, "title": title, "file_type": file_type, "text": text}),
            encoding="utf-8",
        )
    except Exception as exc:
        logger.warning("Could not persist uploaded KB artifact %s: %s", source, exc)


def upsert_kb_document(filename: str, content: bytes) -> Dict[str, Any]:
    """Extracts text from .txt/.md/.pdf, chunks it, and upserts into the active ChromaDB collection."""
    safe_name = _sanitize_kb_filename(filename)
    text, file_type = extract_text_from_upload(safe_name, content)
    title = _heading_title(text) or safe_name

    vectorstore = get_vector_store()
    if not vectorstore:
        raise AIUnavailableError(RETRIEVAL_ERROR)

    doc = Document(
        page_content=text,
        metadata={
            "source": safe_name,
            "title": title,
            "file_type": file_type,
            "uploaded": True,
        },
    )
    splitter = RecursiveCharacterTextSplitter(chunk_size=500, chunk_overlap=50)
    splits = splitter.split_documents([doc])
    if not splits:
        raise ValueError("Document produced zero searchable chunks.")

    ids = [f"{safe_name}#{idx}" for idx in range(1, len(splits) + 1)]

    try:
        collection = getattr(vectorstore, "_collection", None)
        if collection is not None:
            existing = collection.get(where={"source": safe_name})
            existing_ids = existing.get("ids") if isinstance(existing, dict) else None
            if existing_ids:
                collection.delete(ids=existing_ids)
    except Exception:
        pass

    try:
        vectorstore.add_documents(documents=splits, ids=ids)
    except Exception as exc:
        logger.warning("Failed to upsert KB document '%s': %s", safe_name, type(exc).__name__)
        raise AIUnavailableError(RETRIEVAL_ERROR) from exc

    _persist_uploaded_document(safe_name, title, file_type, text)

    return {
        "filename": safe_name,
        "title": title,
        "file_type": file_type,
        "chunk_count": len(splits),
        "status": "indexed",
        "message": f"Indexed {len(splits)} chunk(s) from '{safe_name}' into Knowledge Base.",
    }


def list_kb_documents() -> Dict[str, Any]:
    """Lists documents currently indexed in ChromaDB (or KB directory fallback if uninitialized)."""
    vectorstore = get_vector_store()
    grouped: dict[str, dict[str, Any]] = {}

    if vectorstore is not None and getattr(vectorstore, "_collection", None) is not None:
        try:
            data = vectorstore._collection.get(include=["metadatas"])
            metadatas = (data.get("metadatas") if isinstance(data, dict) else None) or []
            for meta in metadatas:
                if not isinstance(meta, dict):
                    continue
                raw_source = str(meta.get("source", "")).strip()
                source_name = Path(raw_source).name if raw_source else str(meta.get("title", "Unknown"))
                title = str(meta.get("title") or Path(source_name).stem)
                file_type = str(meta.get("file_type") or Path(source_name).suffix.lstrip(".") or "md").lower()
                uploaded = bool(meta.get("uploaded", False))
                if source_name not in grouped:
                    grouped[source_name] = {
                        "source": source_name,
                        "title": title,
                        "chunk_count": 0,
                        "file_type": file_type,
                        "uploaded": uploaded,
                    }
                grouped[source_name]["chunk_count"] += 1
        except Exception as exc:
            logger.warning("Failed to read ChromaDB collection metadata: %s", type(exc).__name__)

    if not grouped:
        kb_path = Path(get_knowledge_base_dir())
        if kb_path.is_dir():
            for md_file in sorted(kb_path.glob("**/*.md")):
                content = ""
                try:
                    content = md_file.read_text(encoding="utf-8")
                except Exception:
                    pass
                title = _heading_title(content) or md_file.stem
                grouped[md_file.name] = {
                    "source": md_file.name,
                    "title": title,
                    "chunk_count": 0,
                    "file_type": "md",
                    "uploaded": False,
                }

    docs = sorted(grouped.values(), key=lambda d: (not d["uploaded"], d["title"].lower()))
    return {
        "documents": docs,
        "total_documents": len(docs),
        "total_chunks": sum(d["chunk_count"] for d in docs),
    }
