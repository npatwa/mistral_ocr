const drop = document.getElementById("drop");
const fileInput = document.getElementById("file-input");
const transcribeForm = document.getElementById("transcribe-form");
const transcribeBtn = document.getElementById("transcribe-btn");
const statusEl = document.getElementById("status");
const timingsEl = document.getElementById("timings");
const downloadCsvHeaderFooter = document.getElementById("download-csv-header-footer");
const layoutWarningsEl = document.getElementById("layout-warnings");
const reviewFlagEl = document.getElementById("review-flag");
const proformaFlagEl = document.getElementById("proforma-flag");
const ocrConfidenceEl = document.getElementById("ocr-confidence");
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
const rateItemsSelect = document.getElementById("rate-items");
const rateHeaderSelect = document.getElementById("rate-header");
const rateSaved = document.getElementById("rate-saved");
const repeatModal = document.getElementById("repeat-modal");
const repeatMessage = document.getElementById("repeat-message");
const repeatAnywayBtn = document.getElementById("repeat-anyway");
const repeatCancelBtn = document.getElementById("repeat-cancel");
const csvViewerEl = document.getElementById("csv-viewer");
const csvTable = document.getElementById("csv-table");
const csvFilterInput = document.getElementById("csv-filter");
const csvCount = document.getElementById("csv-count");
const csvEmpty = document.getElementById("csv-empty");
const csvError = document.getElementById("csv-error");
const csvTabItems = document.getElementById("csv-tab-items");
const csvTabHeader = document.getElementById("csv-tab-header");

let currentTranscriptionId = null;

// --- Excel-style CSV viewer -----------------------------------------------
// The generated CSVs are the ultimate test of a transcription, so they are
// rendered as a sortable, filterable spreadsheet in the result pane instead
// of forcing a download. Data comes from /grid (server parses the CSV with
// Python's csv module); the viewer only fetches, caches, sorts and filters.
const csvState = {
  part: "items",
  grids: {}, // part -> {columns, rows}
  loading: false,
  sortCol: null,
  sortDir: 1,
};

function csvCellKey(value) {
  const text = String(value == null ? "" : value).replace(/[",\\s]/g, "");
  if (text !== "" && Number.isFinite(Number(text))) return Number(text);
  return null;
}

function csvSortedRows() {
  const grid = csvState.grids[csvState.part];
  if (!grid) return [];
  const query = (csvFilterInput.value || "").trim().toLowerCase();
  let rows = grid.rows;
  if (query) {
    rows = rows.filter((row) =>
      row.some((cell) => String(cell == null ? "" : cell).toLowerCase().includes(query))
    );
  }
  if (csvState.sortCol != null && csvState.sortCol < grid.columns.length) {
    const col = csvState.sortCol;
    const dir = csvState.sortDir;
    rows = [...rows].sort((a, b) => {
      const na = csvCellKey(a[col]);
      const nb = csvCellKey(b[col]);
      if (na != null && nb != null) return (na - nb) * dir;
      if (na != null) return -1; // numbers before text, matching Excel
      if (nb != null) return 1;
      const sa = String(a[col] == null ? "" : a[col]).toLowerCase();
      const sb = String(b[col] == null ? "" : b[col]).toLowerCase();
      if (sa === "" && sb !== "") return 1; // empty cells last
      if (sb === "" && sa !== "") return -1;
      return sa.localeCompare(sb, "ar");
    });
  }
  return rows;
}

function renderCsvGrid() {
  const grid = csvState.grids[csvState.part];
  csvTable.textContent = "";
  csvEmpty.hidden = true;
  csvError.hidden = true;
  if (csvState.loading) {
    csvCount.textContent = "Loading\u2026";
    return;
  }
  if (!grid) return;
  const rows = csvSortedRows();
  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  const corner = document.createElement("th");
  corner.className = "row-no";
  corner.textContent = "#";
  headRow.appendChild(corner);
  grid.columns.forEach((name, index) => {
    const th = document.createElement("th");
    th.textContent = name;
    th.title = "Click to sort";
    if (csvState.sortCol === index) {
      const arrow = document.createElement("span");
      arrow.className = "sort-arrow";
      arrow.textContent = csvState.sortDir === 1 ? "\u25B4" : "\u25BE";
      th.appendChild(arrow);
    }
    th.addEventListener("click", () => {
      if (csvState.sortCol === index) {
        csvState.sortDir = -csvState.sortDir;
      } else {
        csvState.sortCol = index;
        csvState.sortDir = 1;
      }
      renderCsvGrid();
    });
    headRow.appendChild(th);
  });
  thead.appendChild(headRow);
  csvTable.appendChild(thead);

  const tbody = document.createElement("tbody");
  rows.forEach((row, position) => {
    const tr = document.createElement("tr");
    const no = document.createElement("td");
    no.className = "row-no";
    no.textContent = String(position + 1);
    tr.appendChild(no);
    row.forEach((cell) => {
      const td = document.createElement("td");
      td.textContent = cell == null ? "" : String(cell);
      tr.appendChild(td);
    });
    tbody.appendChild(tr);
  });
  csvTable.appendChild(tbody);

  csvEmpty.hidden = rows.length > 0;
  csvEmpty.textContent = query_is_active()
    ? "No rows match the filter."
    : "No rows to show.";
  csvCount.textContent = `${rows.length} of ${grid.rows.length} row(s)`;
}

function query_is_active() {
  return Boolean((csvFilterInput.value || "").trim());
}

async function loadCsvGrid(part) {
  if (!currentTranscriptionId) return;
  if (csvState.grids[part]) return; // cached
  csvState.loading = true;
  csvCount.textContent = "Loading\u2026";
  try {
    const response = await fetch(
      `/api/transcriptions/${encodeURIComponent(currentTranscriptionId)}/grid?part=${part}`
    );
    if (!response.ok) {
      const detail = await response.json().catch(() => ({}));
      throw new Error(detail.detail || `HTTP ${response.status}`);
    }
    csvState.grids[part] = await response.json();
  } catch (error) {
    csvError.hidden = false;
    csvError.textContent = `Could not load the ${part} CSV: ${error.message}`;
  } finally {
    csvState.loading = false;
    renderCsvGrid();
  }
}

function resetCsvViewer() {
  csvState.part = "items";
  csvState.grids = {};
  csvState.sortCol = null;
  csvState.sortDir = 1;
  csvFilterInput.value = "";
  csvTabItems.classList.add("active");
  csvTabHeader.classList.remove("active");
  csvTable.textContent = "";
  csvCount.textContent = "";
  csvEmpty.hidden = true;
  csvError.hidden = true;
}

function selectCsvPart(part) {
  csvState.part = part;
  csvState.sortCol = null;
  csvState.sortDir = 1;
  csvTabItems.classList.toggle("active", part === "items");
  csvTabHeader.classList.toggle("active", part === "header");
  renderCsvGrid();
  loadCsvGrid(part);
}

csvTabItems.addEventListener("click", () => selectCsvPart("items"));
csvTabHeader.addEventListener("click", () => selectCsvPart("header"));
csvFilterInput.addEventListener("input", () => renderCsvGrid());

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
  // The history list is no longer shown on the main page (the admin page
  // at /admin.html covers document management); history still powers the
  // repeat-transcription warning.
  try {
    const response = await fetch("/api/history");
    if (!response.ok) return;
    const data = await response.json();
    history = Array.isArray(data.history) ? data.history : [];
  } catch {
    /* history is advisory only */
  }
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
    if (!/\.pdf$/i.test(files[0].name)) {
      // PDF-only app: the OCR pipeline (viewer, page range, image-retry)
      // is built around PDFs, so don't accept anything else.
      statusEl.textContent = "Only PDF files are supported.";
      fileInput.value = "";
      return;
    }
    fileInput.files = files;
    openViewer(files[0]);
  }
});

fileInput.addEventListener("change", () => openViewer(fileInput.files?.[0]));

// Show the pipeline stage timings (seconds) reported by the server:
// button press -> OCR API call, Mistral OCR transcription, markdown -> CSV.
// OCR confidence indicator. The server buckets the aggregated score into
// high/medium/low (thresholds are env-tunable server-side); an absent score
// (older OCR model or confidence disabled) leaves the level empty and the
// chip stays hidden instead of guessing.
function renderOcrConfidence(data) {
  if (!ocrConfidenceEl) return;
  const level = data.confidence_level || "";
  const score = Number(data.ocr_confidence);
  if (!level || !Number.isFinite(score)) {
    ocrConfidenceEl.hidden = true;
    ocrConfidenceEl.textContent = "";
    ocrConfidenceEl.className = "";
    return;
  }
  const pages = Array.isArray(data.page_confidences)
    ? data.page_confidences.filter((value) => value !== null && value !== undefined)
    : [];
  const weakest = pages.length ? Math.min(...pages) : null;
  let label;
  if (level === "low") {
    label = `Low OCR confidence: ${(score * 100).toFixed(0)}% - carefully review the output before use`;
  } else if (level === "medium") {
    label = `Medium OCR confidence: ${(score * 100).toFixed(0)}% - spot-check the output`;
  } else {
    label = `High OCR confidence: ${(score * 100).toFixed(0)}%`;
  }
  if (weakest !== null && weakest < score - 0.001) {
    label += ` (weakest page ${(weakest * 100).toFixed(0)}%)`;
  }
  ocrConfidenceEl.hidden = false;
  ocrConfidenceEl.className = level;
  ocrConfidenceEl.textContent = label;
}

// Proforma-order banner: pages headed طلب تزويد (supply request) are not
// purchase orders; they are excluded from the CSVs and flagged here.
function renderProformaFlag(data) {
  if (!proformaFlagEl) return;
  const pages = data.proforma_pages || [];
  proformaFlagEl.hidden = pages.length === 0;
  if (!pages.length) {
    proformaFlagEl.textContent = "";
    return;
  }
  proformaFlagEl.textContent =
    "\u2139 Proforma order page(s) skipped: "
    + pages.join(", ")
    + " \u2014 headed \u0637\u0644\u0628 \u062A\u0632\u0648\u064A\u062F (supply request), not a purchase order. "
    + "They are excluded from the CSVs. ";
}

function renderTimings(timings) {
  if (!timingsEl) return;
  if (!timings || typeof timings !== "object") {
    timingsEl.hidden = true;
    timingsEl.textContent = "";
    return;
  }
  const fmt = (seconds) => {
    const value = Number(seconds);
    if (!Number.isFinite(value)) return null;
    return value >= 10 ? `${value.toFixed(1)}s` : `${value.toFixed(2)}s`;
  };
  const stages = [
    ["button \u2192 upload", timings.preprocess_seconds],
    ["file upload + signed URL", timings.upload_seconds],
    ["Mistral OCR", timings.ocr_seconds],
  ];
  if (timings.retry_pages > 0 && timings.retry_ocr_seconds != null) {
    stages.push([
      `image retry (${timings.retry_pages} page${timings.retry_pages === 1 ? "" : "s"})`,
      timings.retry_ocr_seconds,
    ]);
  }
  stages.push(["CSV conversion", timings.csv_seconds]);
  const parts = stages
    .map(([label, value]) => {
      const text = fmt(value);
      return text ? `<span>${label}: <strong>${text}</strong></span>` : null;
    })
    .filter(Boolean);
  if (!parts.length) {
    timingsEl.hidden = true;
    timingsEl.textContent = "";
    return;
  }
  timingsEl.innerHTML = `\u23F1 ${parts.join("")}`;
  timingsEl.hidden = false;
}

function renderAnnotation(annotation) {
  annotationTable.innerHTML = "";
  const rows = [
    ["Order number", annotation?.order_number],
    ["Customer", annotation?.customer_name],
    ["Branch", annotation?.branch],
    ["Order date", annotation?.order_date],
    ["Delivery date", annotation?.delivery_date],
    ["Discount / free-of-cost", annotation?.discount_free_instructions],
    ["Document type", annotation?.document_type],
    ["Language", annotation?.language],
    ["Title", annotation?.title],
    ["Summary", annotation?.summary],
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
  if (!/\.pdf$/i.test(file.name)) {
    statusEl.textContent = "Only PDF files are supported.";
    return;
  }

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
  timingsEl.hidden = true;

  try {
    const body = new FormData();
    body.append("file", file);
    if (isPdf && start) body.append("page_start", String(start));
    if (isPdf && end) body.append("page_end", String(end));
    const response = await fetch("/api/transcribe", { method: "POST", body });
    // A failed request may carry a non-JSON body (proxy pages, plain-text
    // errors): parse tolerantly so the real message is shown instead of a
    // confusing "Unexpected token ... is not valid JSON".
    const rawBody = await response.text();
    let data;
    try {
      data = rawBody ? JSON.parse(rawBody) : {};
    } catch {
      data = { error: rawBody || response.statusText };
    }
    if (!response.ok) {
      const detail = data.error || (typeof data.detail === "string" ? data.detail : null);
      throw new Error(detail || `Transcription failed (HTTP ${response.status})`);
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
    renderTimings(data.timings);
    layoutWarningsEl.textContent = "";
    layoutWarningsEl.hidden = !(data.layout_warnings || []).length;
    for (const warning of data.layout_warnings || []) {
      const item = document.createElement("div");
      item.textContent = `\u26A0 ${warning}`;
      layoutWarningsEl.appendChild(item);
    }
    reviewFlagEl.textContent = "";
    reviewFlagEl.hidden = !data.needs_review;
    if (data.needs_review) {
      reviewFlagEl.textContent =
        "\u26A0 OCR reliability warning: this customer's documents are known to be "
        + "mis-read by the OCR - review every value before use. ";
      if (data.review_reason) {
        const reason = document.createElement("span");
        reason.className = "review-reason";
        reason.textContent = "Reason: " + data.review_reason;
        reviewFlagEl.appendChild(reason);
      }
    }
    renderProformaFlag(data);
    renderOcrConfidence(data);
    result.hidden = false;
    resetCsvViewer();
    loadCsvGrid("items");
    refreshHistory();
  } catch (error) {
    statusEl.textContent = `Error: ${error.message}`;
  } finally {
    transcribeBtn.disabled = false;
  }
});
