const chatLog = document.getElementById("chat-log");
const chatForm = document.getElementById("chat-form");
const chatInput = document.getElementById("chat-input");

const tabChat = document.getElementById("tab-chat");
const tabTranscribe = document.getElementById("tab-transcribe");
const sectionChat = document.getElementById("section-chat");
const sectionTranscribe = document.getElementById("section-transcribe");

const drop = document.getElementById("drop");
const fileInput = document.getElementById("file-input");
const transcribeForm = document.getElementById("transcribe-form");
const transcribeBtn = document.getElementById("transcribe-btn");
const statusEl = document.getElementById("status");
const downloadCsvHeaderFooter = document.getElementById("download-csv-header-footer");
const result = document.getElementById("result");
const transcriptionEl = document.getElementById("transcription");
const annotationTable = document.getElementById("annotation-table");
const downloadCsv = document.getElementById("download-csv");

const messages = [];

function showTab(tab) {
  const chatActive = tab === "chat";
  tabChat.classList.toggle("active", chatActive);
  tabTranscribe.classList.toggle("active", !chatActive);
  sectionChat.hidden = !chatActive;
  sectionTranscribe.hidden = chatActive;
}

tabChat.addEventListener("click", () => showTab("chat"));
tabTranscribe.addEventListener("click", () => showTab("transcribe"));

function addMessage(role, text) {
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  div.textContent = text;
  chatLog.appendChild(div);
  chatLog.scrollTop = chatLog.scrollHeight;
  return div;
}

chatForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = chatInput.value.trim();
  if (!text) return;

  messages.push({ role: "user", content: text });
  addMessage("user", text);
  chatInput.value = "";

  const pending = addMessage("assistant", "…");
  try {
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ messages }),
    });
    const data = await response.json();
    if (!response.ok) {
      const detail = data.error || (typeof data.detail === "string" ? data.detail : null);
      throw new Error(detail || "Request failed");
    }
    pending.textContent = data.reply;
    messages.push({ role: "assistant", content: data.reply });
  } catch (error) {
    pending.className = "msg error";
    pending.textContent = error.message;
  }
});

["dragenter", "dragover"].forEach((type) =>
  drop.addEventListener(type, (event) => {
    event.preventDefault();
    drop.classList.add("dragover");
  })
);
["dragleave", "drop"].forEach((type) =>
  drop.addEventListener(type, (event) => {
    event.preventDefault();
    drop.classList.remove("dragover");
  })
);
drop.addEventListener("drop", (event) => {
  const files = event.dataTransfer?.files;
  if (files && files.length > 0) {
    fileInput.files = files;
  }
});

function renderAnnotation(annotation) {
  annotationTable.innerHTML = "";
  const rows = [
    ["Document type", annotation?.document_type],
    ["Language", annotation?.language],
    ["Title", annotation?.title],
    ["Summary", annotation?.summary],
    [
      "Key information",
      (annotation?.key_information ?? [])
        .map((item) => {
          let text = `${item.field}: ${item.value}`;
          if (item.value_english && item.value_english !== item.value) {
            text += ` — ${item.value_english}`;
          }
          if (item.unit && item.unit !== "unspecified") {
            text += ` (${item.unit})`;
          }
          return text;
        })
        .join("\n"),
    ],
  ];
  for (const [label, value] of rows) {
    const tr = document.createElement("tr");
    const th = document.createElement("th");
    const td = document.createElement("td");
    th.textContent = label;
    td.textContent = value || "—";
    tr.append(th, td);
    annotationTable.appendChild(tr);
  }
}

transcribeForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = fileInput.files?.[0];
  if (!file) return;

  transcribeBtn.disabled = true;
  statusEl.textContent = `Uploading and transcribing "${file.name}"… this can take a moment.`;
  result.hidden = true;

  try {
    const body = new FormData();
    body.append("file", file);
    const response = await fetch("/api/transcribe", { method: "POST", body });
    const data = await response.json();
    if (!response.ok) {
      const detail = data.error || (typeof data.detail === "string" ? data.detail : null);
      throw new Error(detail || "Transcription failed");
    }

    transcriptionEl.textContent = data.pages
      .map((page) => `--- Page ${page.index + 1} ---\n${page.markdown}`)
      .join("\n\n");
    renderAnnotation(data.annotation);
    downloadCsv.href = `/api/transcriptions/${encodeURIComponent(data.id)}/download`;
    downloadCsvHeaderFooter.href = `/api/transcriptions/${encodeURIComponent(data.id)}/download?part=summary`;
    statusEl.textContent = `Done: ${data.pageCount} page(s) transcribed.`;
    result.hidden = false;
  } catch (error) {
    statusEl.textContent = `Error: ${error.message}`;
  } finally {
    transcribeBtn.disabled = false;
  }
});
