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

const viewerWrap = document.getElementById("viewer-wrap");
const viewerPrev = document.getElementById("viewer-prev");
const viewerNext = document.getElementById("viewer-next");
const viewerPageLabel = document.getElementById("viewer-page");
const viewerTotal = document.getElementById("viewer-total");
const pdfCanvas = document.getElementById("pdf-canvas");
const pageStartInput = document.getElementById("page-start");
const pageEndInput = document.getElementById("page-end");
const historyList = document.getElementById("history-list");
const rateItemsSelect = document.getElementById("rate-items");
const rateHeaderSelect = document.getElementById("rate-header");
const rateSaved = document.getElementById("rate-saved");
const repeatModal = document.getElementById("repeat-modal");
const repeatMessage = document.getElementById("repeat-message");
const repeatAnywayBtn = document.getElementById("repeat-anyway");
const repeatCancelBtn = document.getElementById("repeat-cancel");

const messages = [];
let currentTranscriptionId = null;

// --- CSV quality ratings ---------------------------------------------------
function setRatingControlsEnabled(enabled) {
  rateItemsSelect.disabled = !enabled;
  rateHeaderSelect.disabled = !enabled;
  rateItemsSelect.value = "";
  rateHeaderSelect.value = "";
  rateSaved.hidden = true;
}

function prefillRatings() {
  if (!currentTranscriptionId) return;
  const entry = history.find((h) => h.transcription_id === currentTranscriptionId);
  if (!entry) return;
  if (entry.rating_items) rateItemsSelect.value = String(entry.rating_items);
  if (entry.rating_header) rateHeaderSelect.value = String(entry.rating_header);
}

async function submitRating(part, value) {
  if (!currentTranscriptionId || !value) return;
  rateSaved.hidden = true;
  try {
    const response = await fetch("/api/rate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        transcription_id: currentTranscriptionId,
        part,
        rating: parseInt(value, 10),
      }),
    });
    if (!response.ok) throw new Error("save failed");
    rateSaved.textContent = "Rating saved \u2713";
    rateSaved.hidden = false;
    await refreshHistory();
  } catch {
    rateSaved.textContent = "Could not save rating";
    rateSaved.hidden = false;
  }
}

rateItemsSelect.addEventListener("change", () => submitRating("items", rateItemsSelect.value));
rateHeaderSelect.addEventListener("change", () => submitRating("header", rateHeaderSelect.value));
setRatingControlsEnabled(false);

// --- PDF viewer (pdf.js) -------------------------------------------------
if (window.pdfjsLib) {
  window.pdfjsLib.GlobalWorkerOptions.workerSrc =
    "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js";
}
let pdfDoc = null;
let viewerIndex = 1;
let totalPdfPages = 0;

async function renderViewerPage() {
  if (!pdfDoc) return;
  const page = await pdfDoc.getPage(viewerIndex);
  const base = page.getViewport({ scale: 1 });
  // US Letter footprint: 8.5 in x 11 in at 96 dpi CSS pixels.
  const LETTER_W = 612;
  const LETTER_H = 792;
  const scale = Math.max(
    0.3,
    Math.min(2.5, Math.min(LETTER_W / base.width, LETTER_H / base.height))
  );
  const viewport = page.getViewport({ scale });
  pdfCanvas.width = Math.floor(viewport.width);
  pdfCanvas.height = Math.floor(viewport.height);
  await page.render({
    canvasContext: pdfCanvas.getContext("2d"),
    viewport,
  }).promise;
  viewerPageLabel.textContent = `Page ${viewerIndex} / ${totalPdfPages}`;
  viewerPrev.disabled = viewerIndex <= 1;
  viewerNext.disabled = viewerIndex >= totalPdfPages;
}

async function openViewer(file) {
  pdfDoc = null;
  viewerWrap.hidden = true;
  totalPdfPages = 0;
  if (!file || !/\.pdf$/i.test(file.name) || !window.pdfjsLib) return;
  try {
    const data = new Uint8Array(await file.arrayBuffer());
    pdfDoc = await window.pdfjsLib.getDocument({ data }).promise;
    totalPdfPages = pdfDoc.numPages;
    viewerIndex = 1;
    pageStartInput.max = totalPdfPages;
    pageEndInput.max = totalPdfPages;
    pageStartInput.value = 1;
    pageEndInput.value = totalPdfPages;
    viewerTotal.textContent = `(document has ${totalPdfPages} pages)`;
    viewerWrap.hidden = false;
    await renderViewerPage();
  } catch (error) {
    viewerPageLabel.textContent = "Preview unavailable for this file";
    viewerWrap.hidden = false;
  }
}

viewerPrev.addEventListener("click", async () => {
  if (viewerIndex > 1) {
    viewerIndex -= 1;
    await renderViewerPage();
  }
});
viewerNext.addEventListener("click", async () => {
  if (viewerIndex < totalPdfPages) {
    viewerIndex += 1;
    await renderViewerPage();
  }
});

// Clicking the page in the viewer selects that single page for transcription.
pdfCanvas.addEventListener("click", () => {
  if (!totalPdfPages) return;
  pageStartInput.value = viewerIndex;
  pageEndInput.value = viewerIndex;
});

// --- Transcription history + repeat warning ------------------------------
let history = [];
let repeatResolve = null;

async function refreshHistory() {
  try {
    const response = await fetch("/api/history");
    if (!response.ok) return;
    const data = await response.json();
    history = Array.isArray(data.history) ? data.history : [];
    renderHistory();
  } catch {
    /* history is advisory only */
  }
}

function renderHistory() {
  historyList.innerHTML = "";
  if (!history.length) {
    const li = document.createElement("li");
    li.textContent = "No transcriptions yet.";
    historyList.appendChild(li);
    return;
  }
  const recent = history.slice(-10).reverse();
  recent.forEach((entry, i) => {
    const li = document.createElement("li");
    if (i === 0) li.className = "recent";
    const pages =
      entry.page_count > 1 && entry.page_start && entry.page_end
        ? `pages ${entry.page_start}\u2013${entry.page_end}`
        : `page ${entry.page_start ?? 1}`;
    const when = (entry.transcribed_at || "").slice(0, 10);
    const stars = (rating) => (rating ? ` \u2605${rating}` : "");
    const ratings =
      entry.rating_items || entry.rating_header
        ? ` \u2014 items${stars(entry.rating_items)} / header${stars(entry.rating_header)}`
        : "";
    li.textContent = `${entry.file_name} \u2014 ${pages} \u2014 ${when}${ratings}`;
    historyList.appendChild(li);
  });
}

function overlappingHistory(fileName, start, end) {
  return history.filter(
    (entry) =>
      entry.file_name === fileName &&
      !(entry.page_end < start || entry.page_start > end)
  );
}

function confirmRepeat(message) {
  return new Promise((resolve) => {
    repeatResolve = resolve;
    repeatMessage.textContent = message;
    repeatModal.hidden = false;
  });
}

function settleRepeat(answer) {
  repeatModal.hidden = true;
  if (repeatResolve) {
    repeatResolve(answer);
    repeatResolve = null;
  }
}

repeatAnywayBtn.addEventListener("click", () => settleRepeat(true));
repeatCancelBtn.addEventListener("click", () => settleRepeat(false));

refreshHistory();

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
    openViewer(files[0]);
  }
});

fileInput.addEventListener("change", () => openViewer(fileInput.files?.[0]));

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

  const isPdf = /\.pdf$/i.test(file.name);
  const start = isPdf ? Math.max(1, parseInt(pageStartInput.value, 10) || 1) : 0;
  const end = isPdf
    ? Math.min(totalPdfPages || 1, parseInt(pageEndInput.value, 10) || totalPdfPages || 1)
    : 0;

  const overlaps = overlappingHistory(file.name, start || 1, end || start || 1);
  if (overlaps.length) {
    const lines = overlaps
      .slice(-3)
      .map(
        (entry) =>
          `\u2022 ${entry.file_name}, pages ${entry.page_start}\u2013${entry.page_end} on ${(entry.transcribed_at || "").slice(0, 10)}`
      );
    const answer = await confirmRepeat(lines.join("\n"));
    if (!answer) {
      statusEl.textContent = "Cancelled \u2014 nothing was transcribed again.";
      return;
    }
  }

  transcribeBtn.disabled = true;
  const partial = isPdf && totalPdfPages ? start > 1 || end < totalPdfPages : false;
  const rangeText = partial ? ` (pages ${start}\u2013${end})` : "";
  statusEl.textContent = `Uploading and transcribing "${file.name}"${rangeText}\u2026 this can take a moment.`;
  result.hidden = true;

  try {
    const body = new FormData();
    body.append("file", file);
    if (isPdf && start) body.append("page_start", String(start));
    if (isPdf && end) body.append("page_end", String(end));
    const response = await fetch("/api/transcribe", { method: "POST", body });
    const data = await response.json();
    if (!response.ok) {
      const detail = data.error || (typeof data.detail === "string" ? data.detail : null);
      throw new Error(detail || "Transcription failed");
    }

    const offset = data.page_start ? data.page_start - 1 : 0;
    transcriptionEl.textContent = data.pages
      .map((page) => `--- Page ${page.index + 1 + offset} ---\n${page.markdown}`)
      .join("\n\n");
    renderAnnotation(data.annotation);
    currentTranscriptionId = data.id;
    setRatingControlsEnabled(true);
    prefillRatings();
    downloadCsv.href = `/api/transcriptions/${encodeURIComponent(data.id)}/download`;
    downloadCsvHeaderFooter.href = `/api/transcriptions/${encodeURIComponent(data.id)}/download?part=summary`;
    statusEl.textContent = data.page_start
      ? `Done: pages ${data.page_start}\u2013${data.page_end} (${data.page_count} page(s)) transcribed.`
      : `Done: ${data.page_count} page(s) transcribed.`;
    result.hidden = false;
    refreshHistory();
  } catch (error) {
    statusEl.textContent = `Error: ${error.message}`;
  } finally {
    transcribeBtn.disabled = false;
  }
});
