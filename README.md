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

## API (curl examples)

```bash
# Chat
curl -s http://localhost:3000/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"Hello!"}]}'

# Transcribe a document
curl -s http://localhost:3000/api/transcribe -F file=@invoice.pdf

# Download the CSV (use the id returned above)
curl -sOJ http://localhost:3000/api/transcriptions/<id>/download
```
