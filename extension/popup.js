const DEFAULT_SERVER = "http://localhost:8000";

const el = {
  pageTitle: document.getElementById("page-title"),
  pageUrl: document.getElementById("page-url"),
  status: document.getElementById("status"),
  messages: document.getElementById("messages"),
  emptyState: document.getElementById("empty-state"),
  form: document.getElementById("chat-form"),
  input: document.getElementById("chat-input"),
  sendBtn: document.getElementById("send-btn"),
  reloadBtn: document.getElementById("reload-btn"),
  serverStatus: document.getElementById("server-status"),
  settingsBtn: document.getElementById("settings-btn"),
  settingsPanel: document.getElementById("settings-panel"),
  serverUrlInput: document.getElementById("server-url"),
  saveSettingsBtn: document.getElementById("save-settings-btn"),
};

let currentUrl = null;
let currentTitle = null;
let history = []; // [{role: "user"|"assistant", content: "..."}]
let serverUrl = DEFAULT_SERVER;

function showError(msg) {
  el.status.textContent = msg;
  el.status.classList.remove("hidden");
}

function clearError() {
  el.status.classList.add("hidden");
  el.status.textContent = "";
}

function storageKeyFor(url) {
  return "chat_history::" + url;
}

function renderMessages() {
  el.messages.innerHTML = "";
  if (history.length === 0) {
    el.messages.appendChild(el.emptyState);
    return;
  }
  for (const m of history) {
    const div = document.createElement("div");
    div.className = "msg " + (m.role === "user" ? "user" : "assistant");
    div.textContent = m.content;
    el.messages.appendChild(div);
  }
  el.messages.scrollTop = el.messages.scrollHeight;
}

function addTypingIndicator() {
  const div = document.createElement("div");
  div.className = "msg assistant typing";
  div.id = "typing-indicator";
  div.textContent = "Reading the page and thinking…";
  el.messages.appendChild(div);
  el.messages.scrollTop = el.messages.scrollHeight;
}

function removeTypingIndicator() {
  const t = document.getElementById("typing-indicator");
  if (t) t.remove();
}

async function loadSettings() {
  const stored = await chrome.storage.local.get(["server_url"]);
  serverUrl = stored.server_url || DEFAULT_SERVER;
  el.serverUrlInput.value = serverUrl;
}

async function saveSettings() {
  const val = el.serverUrlInput.value.trim() || DEFAULT_SERVER;
  serverUrl = val.replace(/\/+$/, "");
  await chrome.storage.local.set({ server_url: serverUrl });
  el.settingsPanel.classList.add("hidden");
  checkServerHealth();
}

async function checkServerHealth() {
  el.serverStatus.textContent = "Server: checking…";
  try {
    const res = await fetch(serverUrl + "/health", { method: "GET" });
    if (res.ok) {
      el.serverStatus.textContent = "Server: connected";
    } else {
      el.serverStatus.textContent = "Server: error";
    }
  } catch (e) {
    el.serverStatus.textContent = "Server: offline";
  }
}

async function loadHistoryForCurrentUrl() {
  const key = storageKeyFor(currentUrl);
  const stored = await chrome.storage.local.get([key]);
  history = stored[key] || [];
  renderMessages();
}

async function saveHistoryForCurrentUrl() {
  const key = storageKeyFor(currentUrl);
  await chrome.storage.local.set({ [key]: history });
}

async function initCurrentTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.url) {
    showError("Could not read the current tab.");
    return;
  }
  currentUrl = tab.url;
  currentTitle = tab.title || tab.url;
  el.pageTitle.textContent = currentTitle;
  el.pageUrl.textContent = currentUrl;

  if (!/^https?:\/\//i.test(currentUrl)) {
    showError("This page can't be read (not http/https).");
    el.input.disabled = true;
    el.sendBtn.disabled = true;
    return;
  }

  await loadHistoryForCurrentUrl();
}

async function sendMessage(text, { reset = false } = {}) {
  clearError();
  history.push({ role: "user", content: text });
  renderMessages();
  await saveHistoryForCurrentUrl();

  addTypingIndicator();
  el.sendBtn.disabled = true;

  try {
    const res = await fetch(serverUrl + "/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url: currentUrl,
        message: text,
        history: history.slice(0, -1), // history before this message
        reset,
      }),
    });

    removeTypingIndicator();

    if (!res.ok) {
      const errText = await res.text();
      throw new Error(errText || "Server error " + res.status);
    }

    const data = await res.json();
    history.push({ role: "assistant", content: data.reply });
    renderMessages();
    await saveHistoryForCurrentUrl();
  } catch (e) {
    removeTypingIndicator();
    showError(
      "Couldn't reach the backend (" +
        serverUrl +
        "). Is the server running? " +
        (e.message || "")
    );
  } finally {
    el.sendBtn.disabled = false;
  }
}

el.form.addEventListener("submit", (e) => {
  e.preventDefault();
  const text = el.input.value.trim();
  if (!text) return;
  el.input.value = "";
  el.input.style.height = "auto";
  sendMessage(text);
});

el.input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    el.form.requestSubmit();
  }
});

el.input.addEventListener("input", () => {
  el.input.style.height = "auto";
  el.input.style.height = Math.min(el.input.scrollHeight, 90) + "px";
});

el.reloadBtn.addEventListener("click", async () => {
  history = [];
  renderMessages();
  await saveHistoryForCurrentUrl();
  clearError();
  // Ping server to force it to re-fetch the page content next message.
  try {
    await fetch(serverUrl + "/reset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: currentUrl }),
    });
  } catch (e) {
    // ignore; will re-fetch lazily on next message anyway
  }
});

el.settingsBtn.addEventListener("click", () => {
  el.settingsPanel.classList.toggle("hidden");
});

el.saveSettingsBtn.addEventListener("click", saveSettings);

(async function main() {
  await loadSettings();
  await checkServerHealth();
  await initCurrentTab();
})();
