# Mistral Document App

Minimal web app built with the official [`mistralai`](https://github.com/mistralai/mistralai-python) Python SDK and FastAPI, with **Pydantic** models for document annotations:

- **Chat** — simple chat UI backed by `mistral-small-latest`.
- **Transcribe** — upload a PDF or image, OCR it with Mistral Document AI, and extract structured **document annotations** (type, language, title, summary, key fields) via `response_format_from_pydantic_model`.
- **Download CSV** — after transcription, download the result as a CSV file. If the document contains a Markdown table, it is converted to CSV rows; otherwise each page becomes a `page,content` row (or the annotation fields if no text was detected).

The `MISTRAL_API_KEY` is only ever read on the server (`app/main.py`); the browser never sees it.

## Requirements

- Python 3.10+
- A Mistral API key from [console.mistral.ai](https://console.mistral.ai)

## Setup

**macOS / Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # then edit .env and set MISTRAL_API_KEY
```

**Windows (PowerShell)**

```powershell
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env   # then edit .env and set MISTRAL_API_KEY
```

## Run locally

```bash
uvicorn app.main:app --reload --port 3000
```

Then open <http://localhost:3000>.

Alternatively: `python -m app.main`.

## How it works

| Route | Description |
| --- | --- |
| `POST /api/chat` | Chat completion with `mistral-small-latest` |
| `POST /api/transcribe` | Uploads the file to the Mistral Files API, then runs `ocr.process` with a Pydantic-defined `document_annotation_format` |
| `GET /api/transcriptions/{id}/download` | Returns the transcription as a CSV attachment |

Pydantic models for the annotation schema live in `app/models.py`; the OCR + annotation flow in `app/transcribe.py`; CSV conversion in `app/csv_convert.py`.

## CSV exports

Two CSV files are generated per transcription, both named after the customer-provided order number found in the document (falling back to the uploaded file name):

- **`<order number>_items.csv`** — one row per line item across all pages, with the fixed columns:
  `page, line, barcode, item_code, description, case_quantity, piece_quantity, price, total_amount`
- **`<order number>_header.csv`** — a single header row with the fixed columns:
  `internal_customer_code, branch_code, order_number, order_date, delivery_date, discount_free_of_cost_instructions`

Arabic values (item descriptions, discount/free-of-cost instructions, etc.) are translated to English automatically before the CSVs are written.

### In-app CSV viewer

The result page shows both generated CSVs as an Excel-style spreadsheet, so
the ultimate check — the CSV itself — happens in the app instead of opening
a downloaded file. Items CSV and Header CSV are tabs; the grid has a sticky
header row, sticky row numbers, click-a-column-to-sort (numbers sort
numerically, text sorts with Arabic collation, empty cells last) and a
filter box that narrows rows to those containing the text. Downloads are
unchanged. The grid is served by
`GET /api/transcriptions/{id}/grid?part=items|header`, which parses the CSV
server-side with Python's `csv` module (quoted commas, embedded newlines)
and also refreshes the archived copy in the transcription store, exactly
like the download endpoint.

### Proforma pages (`طلب تزويد`)

Some suppliers attach proforma pages to their purchase-order PDFs. A page
headed **طلب تزويد** (supply request) is a proforma order, not a purchase
order, so it is handled by a fixed rule:

- The page's **header region** (top 12 lines) is checked against both the
  OCR text and the PDF text layer (whitespace-normalized, so line breaks
  and spacing variants still match).
- Flagged pages are **excluded from the generated CSVs** — their rows never
  reach `items.csv` — and the user sees a blue banner: *"Proforma order
  page(s) skipped: 1, 3 — headed طلب تزويد (supply request), not a purchase
  order. They are excluded from the CSVs."*
- The page **stays in the raw transcript** so the flag can be verified
  against the source, and the admin page badges such documents with the
  skipped page numbers.
- The rule is body-safe: a mention of طلب تزويد deeper in the page (e.g. a
  reference to a proforma number in the order terms) does **not** trigger
  it — only the header region counts.

### Poor-scan retry

Low-quality scans occasionally make OCR return junk (or nothing) for the item
table while reading the rest of the page fine. When the first pass yields no
item rows at all, the app re-OCRs each non-blank page as a 200-dpi rendered
image and keeps whichever pass produces more usable item rows. Documents that
transcribe normally on the first pass are never re-processed. This uses
`pymupdf` (installed with the requirements) to render pages locally.

**Suspect-page detection (scanned-down pages).** A skewed or vertically
shifted scan is often read *marginally*: item rows and quantities come back,
so the page looks healthy, but the barcode and item-code digit runs are lost
on most rows. Because those anchors are what the row merge and the
PDF text-layer rescue match on, such a page silently produces unusable CSV
rows. When a page's anchored-row rate (rows carrying a barcode or item code)
falls 0.25 or more below the document's best page — and the best page anchors
most of its rows — the page is retried as a high-DPI image too. The retry is
still only accepted when it scores strictly better, so this can never make a
result worse; it only adds one image OCR call per genuinely suspect page.
Documents without barcodes or item codes are never flagged. Flagged pages are
logged as
`page(s) N read with most barcode/item-code anchors missing`.

### OCR model selection

Both OCR passes (the main document pass and the poor-scan image retry) call
the moving `mistral-ocr-latest` alias by default (currently the OCR 4.1
generation). Pin them from `.env` to a versioned model ID if you want to
freeze the generation — recommended, and required to keep OCR confidence
scores stable (see the next section):

```env
# Pin both passes to the OCR 4.1 generation:
MISTRAL_OCR_MODEL=mistral-ocr-4-1
MISTRAL_OCR_RETRY_MODEL=mistral-ocr-4-1
```

- `MISTRAL_OCR_MODEL` — the main transcription + annotation pass.
- `MISTRAL_OCR_RETRY_MODEL` — the poor-scan per-page image retry.
  Independent of the main setting: if only `MISTRAL_OCR_MODEL` is set, the
  retry stays on the alias.
- List price reference (check Mistral's pricing page for current rates):
  OCR 3 (`mistral-ocr-2512`) is $2 per 1,000 pages ($3 annotated); OCR 4.1
  (`mistral-ocr-4-1`) is $4 ($5 annotated); the Batch API halves both.
- Before switching the main pass to an older/cheaper model, re-transcribe a
  few known documents and compare the CSVs: pinned baselines and the
  per-customer regression guard make the diff easy to see. All layout
  repairs were built from the newest model's failure modes, and an older
  model mis-reads different things.

### OCR confidence scores

Every transcription reports how confident the OCR model was about what it
read, as a 0–1 score shown in the UI:

- **High** (green) — at or above `MISTRAL_OCR_CONFIDENCE_GOOD` (default
  `0.9`). The output read cleanly.
- **Medium** (amber) — between the good threshold and
  `MISTRAL_OCR_CONFIDENCE_FLOOR` (default `0.75`). Spot-check the output.
- **Low** (red) — below the floor. Carefully review every value; a warning
  is also written to the server log.
- No indicator at all when the model returned no scores.

How it works: the app requests per-page confidence scores from the OCR API
(`confidence_scores_granularity`, default `page`; set
`MISTRAL_OCR_CONFIDENCE_GRANULARITY` to `block`, `word`, or `off`). The
document score is a length-weighted mean of the page averages, floored by
the weakest page's score, so one badly mis-read page cannot hide behind a
good average. Pages repaired by the poor-scan image retry carry the weaker
of the two passes' scores. The score is stored in the transcription
metadata and history and badged on the admin documents page alongside the
review flag.

- **OCR 4.x required.** Confidence scores are only returned by the OCR 4
  generation (`mistral-ocr-latest` currently resolves to 4.1). Older
  models — including the cheaper OCR 3 (`mistral-ocr-2512`) — return no
  scores, and the app silently hides the indicator. If you pin
  `MISTRAL_OCR_MODEL`, pin an OCR 4.x model (e.g. `mistral-ocr-4-1`) to
  keep confidence reporting.
- **Thresholds are placeholders.** 0.9 / 0.75 were chosen without ground
  truth. Once enough documents have been transcribed (and their CSVs
  verified), calibrate both values in `.env` against the pinned baselines:
  lower the floor until known-good documents stop landing in red, and
  raise the good threshold until known-bad scans stop landing in green.

## Customer mapping (`mappings.csv`)

The header CSV maps the document's customer name and branch to your internal codes. Maintain this in **`mappings.csv`** in the project root:

```csv
customer_name,branch,customer_code,branch_code
جمعية مدينة سعد التعاونية,فرع قطعة 9,CUST-001,BR-09
جمعية مدينة سعد التعاونية,,CUST-001,
```

- Edit the file any time — it is re-read on every transcription, no restart needed.
- Matching is tolerant of Arabic letter variants and OCR noise: a row matches when the mapped customer name and the document's customer name contain each other (ignoring punctuation and spacing), so `فرع قطعة 9` matches a document branch line like `الي موقع 18 - فرع قطعة (9ج)`.
- The row with the most specific branch match wins; a row with an empty `branch` acts as a customer-level default (its `branch_code` may be empty).
- If nothing matches, `internal_customer_code` / `branch_code` are left empty in the header CSV.

## OCR-reliability watch list (`review_customers.csv`)

Some suppliers' documents are systematically mis-read by the OCR (cells split or
shifted, column headers dropped, quantities missing). For those customers the
transcription should never be trusted without a human checking it. List them in
**`review_customers.csv`** in the project root:

```csv
customer_name,reason
Circle United General Trading Co,Pages 2-5 lose the Total Amount header; page 1 splits the bilingual description cell
Tawseel General Trading WLL Co,Qty-by-Unit layout needs manual verification
```

- `customer_name` — the customer as it appears on the PO letterhead (Arabic or
  English); `reason` — free text shown to the reviewer. Lines starting with `#`
  are comments.
- The file is re-read on every transcription, no restart needed. A missing or
  broken file is ignored (matching simply finds nothing).
- Matching is tolerant: case/punctuation-insensitive, Arabic letter variants
  (أ/إ/آ→ا, ى→ي, ة→ه, diacritics dropped) are folded, and the name matches when
  either side contains the other (minimum 4 characters), so `Circle United`
  matches `Circle United General Trading Co`.
- When a transcription matches a listed customer, the app sets `needs_review`
  with the `review_reason` in the transcription API response and in the stored
  metadata; the result page shows an amber "review before use" banner and the
  admin documents table badges the document. Adding a customer to the file also
  flags its **existing** documents retroactively in the admin table.
- The CSV export schema is unchanged — the flag is advisory, for the review
  workflow only.

## Column synonyms (`column_map.csv`)

Each supplier prints its item-table headers differently. The app ships with built-in
mappings for the layouts seen so far (Arabic and English). When a new supplier uses a
header the app does not recognize, add it to **`column_map.csv`** in the project root
instead of changing code:

```csv
header,output_name
Line Total,total_amount
Pack Qty,quantity
```

- `header` — the table header exactly as it appears in the transcription (Arabic or
  English, case-insensitive; Arabic letter variants like أ/إ/آ and ة/ه are folded).
- `output_name` — the internal column it feeds. The useful ones:
  `barcode`, `item_code`, `description`, `case_quantity`, `piece_quantity`, `price`,
  `total_amount`, `uom`, `serial_no`, `quantity`, `required_quantity`.
- Lines starting with `#` are comments; entries in this file **override** the built-in
  mappings.
- The file is re-read automatically when it changes — no restart needed. A missing or
  broken file is ignored and the built-in mappings keep working.

## Shared issuer-layout registry (multi-tenant promotion)

When this app is sold to multiple FMCG companies receiving POs from the same
stores, each deployment learns issuer layouts privately. Validated layout
profiles can be **promoted** into a shared registry that every deployment
can use - with a machine-enforced scrub gate that rejects any profile
carrying item data, prices, barcodes or buyer codes, and an append-only
audit log showing exactly what was shared.

See `docs/LAYOUT_REGISTRY.md` for the profile schema, the rejection rules
and the CLI:

```bash
python -m app.layout_registry promote profile.json   # validate + merge + audit
python -m app.layout_registry export --tenant acme   # "what did we ever share?"
```

## API (curl examples)

```bash
# Chat
curl -s http://localhost:3000/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"Hello!"}]}'

# Transcribe a document
curl -s http://localhost:3000/api/transcribe -F file=@invoice.pdf

# Transcribe only pages 5-9 of a PDF (1-based, inclusive)
curl -s http://localhost:3000/api/transcribe -F file=@invoice.pdf -F page_start=5 -F page_end=9

# Download the item CSV (use the id returned above)
curl -sOJ http://localhost:3000/api/transcriptions/<id>/download

# Download the header CSV
curl -sOJ "http://localhost:3000/api/transcriptions/<id>/download?part=header"

# List everything the app has transcribed (used for the repeat warning)
curl -s http://localhost:3000/api/history
```

## PDF viewer, page range & transcription history

- **PDF viewer** — after choosing (or dropping) a PDF it is rendered in the
  browser with pdf.js at US Letter size (8.5 in × 11 in): page-by-page preview
  with Prev/Next. Clicking the shown page selects it as the transcription
  range.
- **Page range** — for PDFs you can pick which pages to transcribe ("Transcribe
  pages X to Y"). Only those pages are sent to Mistral OCR, so it is faster and
  cheaper for large documents. Leave the default (1 to last page) to process the
  whole document. Images are always processed whole.
- **History & repeat warning** — every successful transcription is recorded in
  `transcription_history.json` (created next to the app; survives restarts).
  The "Previously transcribed" list shows the last entries, and if you submit a
  file name + page range that overlaps an earlier run, a warning popup appears
  asking whether to transcribe again anyway. Matching is by exact file name.
  Delete `transcription_history.json` to reset the history.

## CSV quality ratings & stored files

- **Rating** — after a transcription you can rate both generated CSVs (items
  and header) on a 1–5 scale using the dropdowns under the download buttons.
  Ratings are saved via `POST /api/rate` into `transcription_history.json` and
  into the transcription's `metadata.json`, and are shown as ★ in the
  "Previously transcribed" list.
- **Stored files** — every transcription is archived in
  `transcription_store/<transcription-id>/` (override the location with the
  `TRANSCRIPTION_STORE_DIR` environment variable). Each folder contains:
  - the original upload under its own file name (e.g.
    `13C156-24-11-2026.pdf`) — the exact bytes uploaded, before any
    page-range slicing,
  - `<order>_items.csv` and `<order>_header.csv` — the generated downloads,
  - `metadata.json` — file name, page range, timestamps and ratings.
- **Improving low-rated transcriptions later** — the store is designed as
  training/review material: pick the folders whose `metadata.json` has a low
  `ratings.items` or `ratings.header`, and feed the stored original PDF plus
  the corresponding CSV back to an AI assistant to compare, diagnose and
  improve the transcription/parsing rules.

## Document management (admin page)

All archived transcriptions are listed on a separate admin page at
[`/admin.html`](http://localhost:3000/admin.html) — date & time, original
file, customer, page range, ratings, OCR seconds and download links for the
original PDF, both CSVs and the transcript. The page is **not linked** from
the transcription UI; open it directly and sign in with the admin username
and password.

Credentials come from environment variables (add them to `.env`):

```env
ADMIN_USERNAME=admin
ADMIN_PASSWORD=change-me
# Optional: a fixed secret so admin sessions survive a server restart.
# If unset, a fresh secret is drawn at startup and sessions end on restart.
ADMIN_SESSION_SECRET=
```

If `ADMIN_PASSWORD` is not set it falls back to `admin` (a warning is logged
at startup — set a real password). A successful login sets an HttpOnly,
HMAC-signed session cookie valid for 12 hours; every `/api/admin/*` endpoint
rejects requests without it, so the archived files are never downloadable by
an anonymous visitor.
