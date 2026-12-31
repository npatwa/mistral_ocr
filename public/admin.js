// Document management page: lists archived transcriptions (history + on-disk
// store) and serves their files straight from the store, so downloads work
// even after a server restart.
"use strict";

const rowsEl = document.getElementById("rows");
const emptyEl = document.getElementById("empty");
const statusEl = document.getElementById("status");
const searchEl = document.getElementById("search");
const unidentifiedEl = document.getElementById("unidentified");
const lowratedEl = document.getElementById("lowrated");
const loginViewEl = document.getElementById("login-view");
const adminViewEl = document.getElementById("admin-view");
const loginFormEl = document.getElementById("login-form");
const loginErrorEl = document.getElementById("login-error");
const loginUsernameEl = document.getElementById("login-username");
const loginPasswordEl = document.getElementById("login-password");
const signoutEl = document.getElementById("signout");
const regressionStatusEl = document.getElementById("regression-status");
const runRegressionEl = document.getElementById("run-regression");
const loopWarningsEl = document.getElementById("loop-warnings");
const runSummaryEl = document.getElementById("run-summary");

let documents = [];
let regressionData = null;

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text == null ? "" : String(text);
  return div.innerHTML;
}

function formatDateTime(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return escapeHtml(iso);
  return escapeHtml(
    date.toLocaleString(undefined, {
      year: "numeric",
      month: "short",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    })
  );
}

function stars(rating) {
  if (!rating) return '<span class="sub">—</span>';
  const value = Math.max(1, Math.min(5, Number(rating)));
  return (
    '<span class="stars">' +
    "★".repeat(value) +
    '<span class="sub">' + "☆".repeat(5 - value) + "</span></span>"
  );
}

function customerCell(doc) {
  const name = doc.customer_name || "";
  const identified = doc.customer_identified;
  if (!name && identified == null) {
    // Transcriptions made before the customer-profile feature: no data.
    return '<span class="sub">—</span>';
  }
  const badge = identified
    ? '<span class="badge ok">identified</span>'
    : '<span class="badge warn">unidentified</span>';
  const profile = doc.customer_profile
    ? '<div class="sub">profile: ' + escapeHtml(doc.customer_profile) + "</div>"
    : "";
  const review = doc.needs_review
    ? '<span class="badge warn">review</span>'
      + (doc.review_reason
        ? '<div class="sub">OCR watch list: ' + escapeHtml(doc.review_reason) + "</div>"
        : "")
    : "";
  const proforma = (doc.proforma_pages || []).length
    ? '<span class="badge info">proforma: '
      + doc.proforma_pages.map((p) => "p" + p).join(", ")
      + "</span>"
    : "";
  const confidence = doc.confidence_level
    ? '<span class="badge '
      + (doc.confidence_level === "high"
        ? "ok"
        : doc.confidence_level === "low"
        ? "bad"
        : "warn")
      + '">conf '
      + (doc.ocr_confidence != null
        ? Math.round(Number(doc.ocr_confidence) * 100) + "%"
        : escapeHtml(doc.confidence_level))
      + "</span>"
    : "";
  return escapeHtml(name || "(unknown)") + badge + review + proforma + confidence + profile;
}

function downloadsCell(doc) {
  const id = encodeURIComponent(doc.transcription_id);
  const base = "/api/admin/documents/" + id + "/files/";
  const links = [];
  if (doc.files && doc.files.original) {
    links.push('<a href="' + base + 'original">Original</a>');
  }
  if (doc.files && doc.files.items) {
    links.push('<a href="' + base + 'items">Items CSV</a>');
  }
  if (doc.files && doc.files.header) {
    links.push('<a href="' + base + 'header">Header CSV</a>');
  }
  if (doc.files && doc.files.transcript) {
    links.push('<a href="' + base + 'transcript">Transcript</a>');
  }
  if (!links.length) return '<span class="sub">not archived</span>';
  return '<div class="dl">' + links.join("") + "</div>";
}

function pagesCell(doc) {
  const count = doc.page_count != null ? doc.page_count : "";
  const range =
    doc.page_start != null && doc.page_end != null
      ? '<div class="sub">pages ' + doc.page_start + "–" + doc.page_end + "</div>"
      : "";
  return escapeHtml(count) + range;
}

function matchesFilters(doc) {
  const query = searchEl.value.trim().toLowerCase();
  if (query) {
    const haystack =
      (doc.file_name || "") + " " + (doc.customer_name || "");
    if (!haystack.toLowerCase().includes(query)) return false;
  }
  if (unidentifiedEl.checked && doc.customer_identified !== false) return false;
  if (
    lowratedEl.checked &&
    !(Number(doc.ratings && doc.ratings.items) <= 2 ||
      Number(doc.ratings && doc.ratings.header) <= 2)
  ) {
    return false;
  }
  return true;
}

function render() {
  const visible = documents.filter(matchesFilters);
  rowsEl.innerHTML = visible
    .map(
      (doc) =>
        "<tr>" +
        '<td class="wrap">' + formatDateTime(doc.transcribed_at) + "</td>" +
        '<td class="wrap">' + escapeHtml(doc.file_name || "—") + "</td>" +
        "<td>" + customerCell(doc) + "</td>" +
        "<td>" + pagesCell(doc) + "</td>" +
        "<td>" + stars(doc.ratings && doc.ratings.items) + " / " +
        stars(doc.ratings && doc.ratings.header) + "</td>" +
        "<td>" +
        (doc.timings && doc.timings.ocr_seconds != null
          ? Number(doc.timings.ocr_seconds).toFixed(1)
          : '<span class="sub">—</span>') +
        "</td>" +
        "<td>" + regressionCell(doc) + "</td>" +
        "<td>" + downloadsCell(doc) + "</td>" +
        "</tr>"
    )
    .join("");
  emptyEl.hidden = documents.length > 0;
}

function showLogin() {
  loginViewEl.hidden = false;
  adminViewEl.hidden = true;
  signoutEl.hidden = true;
  statusEl.textContent = "";
  loginErrorEl.textContent = "";
  loginPasswordEl.value = "";
}

function showAdmin() {
  loginViewEl.hidden = true;
  adminViewEl.hidden = false;
  signoutEl.hidden = false;
}

async function loadDocuments() {
  statusEl.textContent = "Loading…";
  try {
    const response = await fetch("/api/admin/documents");
    if (response.status === 401) {
      showLogin();
      return;
    }
    if (!response.ok) throw new Error("HTTP " + response.status);
    showAdmin();
    loadRegression();
    const data = await response.json();
    documents = Array.isArray(data.documents) ? data.documents : [];
    statusEl.textContent = documents.length
      ? documents.length + " document(s)"
      : "";
    render();
  } catch (error) {
    statusEl.textContent = "Could not load documents: " + error.message;
  }
}

loginFormEl.addEventListener("submit", async (event) => {
  event.preventDefault();
  loginErrorEl.textContent = "";
  try {
    const response = await fetch("/api/admin/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        username: loginUsernameEl.value,
        password: loginPasswordEl.value,
      }),
    });
    if (!response.ok) {
      loginErrorEl.textContent =
        response.status === 401
          ? "Invalid username or password."
          : "Login failed: HTTP " + response.status;
      return;
    }
    loginPasswordEl.value = "";
    await Promise.all([loadDocuments(), loadRegression()]);
  } catch (error) {
    loginErrorEl.textContent = "Login failed: " + error.message;
  }
});

signoutEl.addEventListener("click", async () => {
  try {
    await fetch("/api/admin/logout", { method: "POST" });
  } catch (error) {
    // Signing out client-side even if the request fails.
  }
  showLogin();
});

searchEl.addEventListener("input", render);
unidentifiedEl.addEventListener("change", render);
lowratedEl.addEventListener("change", render);
document.getElementById("refresh").addEventListener("click", loadDocuments);

// --- Regression guard ---------------------------------------------------
//
// Per-document baseline state is shown inside the documents table (see
// regressionCell); the strip above the table only runs checks and shows
// loop warnings. Every panel element is null-guarded so a cached page
// paired with an updated script (or the reverse) still renders the
// documents table with its download links and ratings.

function regressionInfo(id) {
  if (!regressionData) return null;
  return (
    (regressionData.documents || []).find(
      (d) => d.transcription_id === id
    ) || null
  );
}

function regressionCell(doc) {
  const id = encodeURIComponent(doc.transcription_id);
  if (!regressionInfo(doc.transcription_id) || !(regressionInfo(doc.transcription_id) || {}).baselined) {
    return '<button class="pinbtn" data-action="pin" data-id="' + id + '">Pin baseline</button>';
  }
  const info = regressionInfo(doc.transcription_id);
  const status = info.last_status;
  const badge =
    !status ? '<span class="sub">never checked</span>'
    : status === "unchanged" ? '<span class="status-unchanged">\u2713 unchanged</span>'
    : status === "changed" ? '<span class="status-changed">\u26a0 changed</span>'
    : '<span class="status-error">\u2717 error</span>';
  const note = info.baseline_note
    ? '<div class="sub">' + escapeHtml(info.baseline_note) + "</div>"
    : "";
  const changes =
    status === "changed" && (info.last_changes || []).length
      ? '<div class="changes">' + info.last_changes.map(escapeHtml).join("<br>") + "</div>"
      : "";
  return (
    badge +
    note +
    changes +
    '<div class="dl">' +
    '<button class="pinbtn" data-action="refresh" data-id="' + id + '">Refresh</button>' +
    '<button class="pinbtn" data-action="remove" data-id="' + id + '">Remove</button>' +
    "</div>"
  );
}

function renderRegressionStrip() {
  const warnings = (regressionData && regressionData.loop_warnings) || [];
  if (!loopWarningsEl) return;
  loopWarningsEl.innerHTML = warnings
    .map(
      (w) =>
        '<div class="loopwarn">\u267b <strong>Possible fix loop:</strong> ' +
        escapeHtml(w.customer_name || w.file_name || w.transcription_id) +
        " \u2014 " + escapeHtml(w.message) + "</div>"
    )
    .join("");
}

async function loadRegression() {
  try {
    const response = await fetch("/api/admin/regression");
    if (response.status === 401) return;
    if (!response.ok) throw new Error("HTTP " + response.status);
    regressionData = await response.json();
    render();
    renderRegressionStrip();
  } catch (error) {
    if (regressionStatusEl) {
      regressionStatusEl.textContent =
        "Could not load regression status: " + error.message;
    }
  }
}

if (runRegressionEl) {
  runRegressionEl.addEventListener("click", async () => {
    runRegressionEl.disabled = true;
    if (regressionStatusEl) regressionStatusEl.textContent = "Running check\u2026";
    try {
      const response = await fetch("/api/admin/regression/run", { method: "POST" });
      if (!response.ok) throw new Error("HTTP " + response.status);
      const report = await response.json();
      if (runSummaryEl) {
        runSummaryEl.hidden = false;
        runSummaryEl.innerHTML =
          "Check finished " + formatDateTime(report.run_at) + ": " +
          '<span class="status-unchanged">' + report.unchanged + " unchanged</span>, " +
          '<span class="status-changed">' + report.changed + " changed</span>, " +
          '<span class="status-error">' + report.errors + " errors</span>";
      }
      if (regressionStatusEl) regressionStatusEl.textContent = "";
    } catch (error) {
      if (regressionStatusEl) regressionStatusEl.textContent = "Check failed: " + error.message;
    } finally {
      runRegressionEl.disabled = false;
    }
    await loadRegression();
  });
}

async function regressionPin(id, note) {
  await fetch("/api/admin/regression/" + id + "/baseline", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ note: note }),
  });
}

rowsEl.addEventListener("click", async (event) => {
  const button = event.target.closest("button.pinbtn");
  if (!button) return;
  const action = button.dataset.action;
  const id = button.dataset.id;
  if (action === "remove") {
    if (!confirm("Remove the regression baseline for this document?")) return;
    await fetch("/api/admin/regression/" + id + "/baseline", { method: "DELETE" });
  } else {
    const info = regressionInfo(decodeURIComponent(id));
    const note = prompt(
      action === "pin"
        ? 'Optional note for this baseline (e.g. "verified after pack-size fix")...'
        : "Refresh note (replaces the previous note, leave empty to keep it)...",
      action === "refresh" && info ? info.baseline_note || "" : ""
    );
    if (note === null) return;
    await regressionPin(id, note);
  }
  await Promise.all([loadDocuments(), loadRegression()]);
});

loadDocuments();
