# Page Chat — Chrome Extension + LangChain Backend

Chat in real time about whatever webpage you're on. Click the extension
icon, ask questions, and get answers grounded in that page's actual content.

- **Chrome extension** (Manifest V3): popup chat UI, reads the active tab's
  URL, sends chat messages to a local backend, remembers per-page history.
- **Backend API** (FastAPI + LangChain): uses `WebBaseLoader` to fetch and
  parse the page, then chats about it with an LLM (Claude by default, or
  OpenAI).

```
chrome-page-chat/
├── extension/          Chrome extension (load unpacked)
│   ├── manifest.json
│   ├── popup.html / popup.css / popup.js
│   ├── background.js
│   └── icons/
├── server/              FastAPI backend
│   ├── app.py
│   ├── requirements.txt
│   └── .env.example
└── README.md
```

## 1. Run the backend

```bash
cd server
python3 -m venv venv
venv\Scripts\activate
pip install -r requirements.txt

```

Add `server/.env` and add an **API** key

```bash
uvicorn app:app --host 0.0.0.0 --port 8000 --reload
```

Verify it's alive: open `http://localhost:8000/health` — you should see
`{"status":"ok","provider":"groq"}`.

### How the backend works (RAG pipeline)

- `POST /chat` takes `{ url, message, history }`.
- On first message for a given `url`, it runs LangChain's `WebBaseLoader`
  against that URL, splits the extracted text into overlapping chunks
  (`CHUNK_SIZE`/`CHUNK_OVERLAP`), embeds each chunk locally with a free
  Hugging Face sentence-transformers model (`EMBEDDING_MODEL`, default
  `all-MiniLM-L6-v2`, runs on CPU — no API key, no cost), and stores the
  chunks in a per-URL FAISS vector index. This whole index is cached in
  memory (default TTL 10 minutes, `PAGE_CACHE_TTL_SECONDS`).
- On every message, the question is embedded and used to retrieve the
  `RETRIEVAL_K` most relevant chunks from that page's index (plus the
  opening chunk, so broad questions like "what is this page about" still
  get general context). Only those chunks — not the whole page — go into
  the prompt.
- That retrieved context + conversation history is sent to the LLM
  (`ChatGroq`, `ChatOllama`, `ChatOpenAI`, or `ChatAnthropic` via LangChain,
  depending on `LLM_PROVIDER`) with a system prompt instructing it to
  answer only from the excerpts.
- `POST /reset` clears the cached index for a URL (used by the extension's
  reload button), useful if a page changed or extraction looked wrong.

This means long pages (like a full Wikipedia article) work well — the model
sees only what's relevant to each specific question instead of getting cut
off after a fixed character limit.

This is a local dev server (CORS wide open, in-memory cache). For real
deployment, put it behind HTTPS, add auth, and swap the in-memory FAISS
cache for a persistent vector DB if you need it to survive restarts or
scale horizontally.

## 2. Load the extension in Chrome

1. Go to `chrome://extensions`.
2. Turn on **Developer mode** (top right).
3. Click **Load unpacked** and select the `extension/` folder.
4. Pin the extension (puzzle-piece icon → pin "Page Chat").

## 3. Use it

1. Open any regular webpage (`http://…` or `https://…`).
2. Click the Page Chat icon — the popup shows the page title/URL and a
   "Server: connected" status if the backend is reachable.
3. Type a question ("summarize this page", "what does this article say
   about X?") and hit Enter or **Send**.
4. Chat history is kept per-URL (stored in `chrome.storage.local`) so
   revisiting a page later restores the conversation.
5. Hit the ↻ button to clear history for the current page and force the
   backend to re-fetch its content on the next message.
6. Hit the ⚙ button if your backend isn't running on
   `http://localhost:8000` — you can point the extension at a different
   server URL there.

## Notes & limitations

- Only works on `http://`/`https://` pages — `chrome://`, the Chrome Web
  Store, and similar internal pages can't be scripted or fetched.
- `WebBaseLoader` fetches the page server-side (not from the DOM you're
  looking at), so it won't see content that's only rendered client-side
  after heavy JS execution, and it won't reflect anything behind a login
  wall. For those cases you'd extend this to instead grab
  `document.body.innerText` from the active tab via a content script and
  send that to the backend.
- Page text is split into overlapping chunks and only the most relevant
  ones are retrieved per question (RAG), so even very long pages work well —
  tune `CHUNK_SIZE`, `CHUNK_OVERLAP`, and `RETRIEVAL_K` in `.env` if answers
  feel like they're missing context (raise `RETRIEVAL_K` for broader recall).
- The first time the server embeds a page, it downloads the embedding model
  (`all-MiniLM-L6-v2`, ~90MB) from Hugging Face — this needs internet access
  once, then it's cached locally and works offline after that.
