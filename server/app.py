"""
Page Chat backend.

Loads the content of whatever webpage the Chrome extension's active tab is
pointing at (via LangChain's WebBaseLoader), splits it into chunks, embeds
those chunks locally with a free sentence-transformers model, and stores
them in a per-URL FAISS vector index. Each chat message retrieves only the
most relevant chunks for that question (RAG) instead of stuffing the whole
page into the prompt, then answers using an LLM.

Run:
    uvicorn app:app --host 0.0.0.0 --port 8000 --reload
"""

import os
import time
import logging
from typing import List, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from langchain_community.document_loaders import WebBaseLoader
from langchain_community.vectorstores import FAISS
from langchain_text_splitters import RecursiveCharacterTextSplitter

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("page-chat")

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "groq").lower()  # groq | ollama | anthropic | openai
CACHE_TTL_SECONDS = int(os.getenv("PAGE_CACHE_TTL_SECONDS", "600"))

# RAG / chunking settings
CHUNK_SIZE = int(os.getenv("CHUNK_SIZE", "1000"))
CHUNK_OVERLAP = int(os.getenv("CHUNK_OVERLAP", "150"))
RETRIEVAL_K = int(os.getenv("RETRIEVAL_K", "6"))
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2")

app = FastAPI(title="Page Chat API")

# The Chrome extension popup runs from a chrome-extension:// origin.
# Allow all origins here for local development simplicity.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --------------------------------------------------------------------------
# LLM setup
# --------------------------------------------------------------------------


def build_llm():
    if LLM_PROVIDER == "groq":
        # Free tier, no billing info required: https://console.groq.com
        from langchain_groq import ChatGroq

        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            raise RuntimeError("GROQ_API_KEY is not set")
        model = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
        return ChatGroq(model=model, api_key=api_key, temperature=0.3)

    if LLM_PROVIDER == "ollama":
        # Fully local and free, no API key needed. Requires Ollama running
        # (https://ollama.com) with the model pulled, e.g.:
        #   ollama pull llama3.1
        from langchain_ollama import ChatOllama

        model = os.getenv("OLLAMA_MODEL", "llama3.1")
        base_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
        return ChatOllama(model=model, base_url=base_url, temperature=0.3)

    if LLM_PROVIDER == "openai":
        from langchain_openai import ChatOpenAI

        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not set")
        model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        return ChatOpenAI(model=model, api_key=api_key, temperature=0.3)

    if LLM_PROVIDER == "anthropic":
        from langchain_anthropic import ChatAnthropic

        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        model = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")
        return ChatAnthropic(model=model, api_key=api_key, temperature=0.3)

    raise RuntimeError(
        f"Unknown LLM_PROVIDER '{LLM_PROVIDER}'. Use one of: groq, ollama, openai, anthropic."
    )


_llm = None


def get_llm():
    global _llm
    if _llm is None:
        _llm = build_llm()
    return _llm


# --------------------------------------------------------------------------
# Embeddings setup (local, free, no API key — runs on CPU)
# --------------------------------------------------------------------------

_embeddings = None


def get_embeddings():
    """Local sentence-transformers embedding model, shared across requests.

    Runs entirely on-device (downloads the model from Hugging Face the first
    time it's used, then caches it locally). No API key, no per-call cost —
    this is what lets the whole pipeline stay free even though it's doing
    real vector retrieval.
    """
    global _embeddings
    if _embeddings is None:
        from langchain_huggingface import HuggingFaceEmbeddings

        logger.info("Loading local embedding model: %s", EMBEDDING_MODEL)
        _embeddings = HuggingFaceEmbeddings(model_name=EMBEDDING_MODEL)
    return _embeddings


# --------------------------------------------------------------------------
# Page content cache (chunked + embedded into a per-URL FAISS index)
# --------------------------------------------------------------------------

# url -> {"vectorstore": FAISS, "title": str, "chunks": int, "loaded_at": float}
_page_cache: dict[str, dict] = {}

_text_splitter = RecursiveCharacterTextSplitter(
    chunk_size=CHUNK_SIZE,
    chunk_overlap=CHUNK_OVERLAP,
    separators=["\n\n", "\n", ". ", " ", ""],
)


def build_page_index(url: str) -> dict:
    """Fetch a page (via WebBaseLoader), split it into chunks, and embed the
    chunks into a FAISS vector index so questions can retrieve just the
    relevant parts instead of stuffing the whole page into the prompt."""
    cached = _page_cache.get(url)
    if cached and (time.time() - cached["loaded_at"] < CACHE_TTL_SECONDS):
        return cached

    logger.info("Loading page content via WebBaseLoader: %s", url)
    try:
        loader = WebBaseLoader(
            web_paths=[url],
            header_template={
                "User-Agent": (
                    "Mozilla/5.0 (compatible; PageChatBot/1.0; "
                    "+https://example.com/bot)"
                )
            },
        )
        docs = loader.load()
    except Exception as e:
        logger.exception("Failed to load page")
        raise HTTPException(
            status_code=502, detail=f"Could not load page content: {e}"
        )

    if not docs:
        raise HTTPException(status_code=502, detail="No content extracted from page")

    for d in docs:
        d.page_content = " ".join(d.page_content.split())  # collapse whitespace

    if not any(d.page_content.strip() for d in docs):
        raise HTTPException(
            status_code=502, detail="Page loaded but had no readable text"
        )

    title = docs[0].metadata.get("title") or url

    chunks = _text_splitter.split_documents(docs)
    if not chunks:
        raise HTTPException(status_code=502, detail="Page text could not be chunked")

    logger.info("Embedding %d chunks for %s", len(chunks), url)
    vectorstore = FAISS.from_documents(chunks, get_embeddings())

    entry = {
        "vectorstore": vectorstore,
        "title": title,
        "chunks": len(chunks),
        "loaded_at": time.time(),
    }
    _page_cache[url] = entry
    return entry


def retrieve_context(index: dict, question: str, k: int = RETRIEVAL_K) -> str:
    """Pull the most relevant chunks for this question, always including the
    page's opening chunk too so broad questions ("what is this page about")
    still have general context even if similarity search skips the intro."""
    vectorstore = index["vectorstore"]

    results = vectorstore.similarity_search(question, k=k)

    # Always include chunk 0 (the top of the page) for general framing.
    try:
        intro = vectorstore.similarity_search(" ", k=1)
    except Exception:
        intro = []

    seen = set()
    ordered_chunks = []
    for doc in intro + results:
        key = doc.page_content[:80]
        if key in seen:
            continue
        seen.add(key)
        ordered_chunks.append(doc.page_content)

    return "\n\n---\n\n".join(ordered_chunks)


# --------------------------------------------------------------------------
# API models
# --------------------------------------------------------------------------


class ChatMessage(BaseModel):
    role: str  # "user" | "assistant"
    content: str


class ChatRequest(BaseModel):
    url: str
    message: str
    history: List[ChatMessage] = Field(default_factory=list)
    reset: bool = False


class ChatResponse(BaseModel):
    reply: str
    page_title: str


class ResetRequest(BaseModel):
    url: str


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------


@app.get("/health")
def health():
    return {"status": "ok", "provider": LLM_PROVIDER}


@app.post("/reset")
def reset(req: ResetRequest):
    _page_cache.pop(req.url, None)
    return {"status": "reset", "url": req.url}


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest):
    if req.reset:
        _page_cache.pop(req.url, None)

    index = build_page_index(req.url)
    context = retrieve_context(index, req.message)

    system_prompt = (
        "You are a helpful assistant embedded in a Chrome extension that lets "
        "a user chat about the webpage they're currently viewing. "
        "Answer questions using ONLY the page excerpts provided below plus the "
        "ongoing conversation. These excerpts were retrieved because they're "
        "most relevant to the user's question — the full page is longer. "
        "If the answer isn't in the excerpts, say so clearly rather than "
        "guessing. Be concise and direct.\n\n"
        f"Page URL: {req.url}\n"
        f"Page title: {index['title']}\n"
        f"Relevant excerpts from the page:\n\"\"\"\n{context}\n\"\"\""
    )

    lc_messages = [("system", system_prompt)]
    for m in req.history:
        role = "human" if m.role == "user" else "ai"
        lc_messages.append((role, m.content))
    lc_messages.append(("human", req.message))

    llm = get_llm()
    try:
        result = llm.invoke(lc_messages)
    except Exception as e:
        logger.exception("LLM call failed")
        raise HTTPException(status_code=502, detail=f"LLM error: {e}")

    reply_text = result.content if hasattr(result, "content") else str(result)

    return ChatResponse(reply=reply_text, page_title=index["title"])


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)
