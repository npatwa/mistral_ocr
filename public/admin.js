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

let documents = [];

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
  return escapeHtml(name || "(unknown)") + badge + profile;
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
    await loadDocuments();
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

loadDocuments();
