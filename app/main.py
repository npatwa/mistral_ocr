import logging
import os
from contextlib import asynccontextmanager

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("mistral-doc-app")

from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from mistralai import AssistantMessage, Mistral, SystemMessage, UserMessage
from mistralai.models import SDKError

from .csv_convert import (
    csv_base_name,
    transcription_to_csv,
    transcription_to_header_csv,
)
from .translate import translate_transcription
from .models import is_supported_file
from .transcribe import transcribe_document

load_dotenv()

port = int(os.environ.get("PORT", "3000"))
api_key = os.environ.get("MISTRAL_API_KEY")
if not api_key:
    raise SystemExit(
        "MISTRAL_API_KEY is not set. Copy .env.example to .env and add your key "
        "from https://console.mistral.ai"
    )

client = Mistral(api_key=api_key)
transcriptions: dict[str, object] = {}


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield


app = FastAPI(lifespan=lifespan)


@app.post("/api/chat")
async def chat(request: Request):
    body = await request.json()
    raw_messages = body.get("messages") if isinstance(body, dict) else None
    if not isinstance(raw_messages, list) or not raw_messages:
        raise HTTPException(
            status_code=400, detail="Body must include a non-empty 'messages' array."
        )

    role_classes = {"user": UserMessage, "assistant": AssistantMessage}
    messages = []
    for message in raw_messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        content = message.get("content")
        if role in role_classes and isinstance(content, str):
            messages.append(role_classes[role](content=content))

    if not messages:
        raise HTTPException(status_code=400, detail="No valid messages provided.")

    try:
        response = client.chat.complete(
            model="mistral-small-latest",
            messages=[
                SystemMessage(content="You are a helpful assistant. Answer concisely."),
                *messages,
            ],
        )
    except SDKError as error:
        logger.error("Chat failed: %s %s", error.status_code, error.body)
        raise HTTPException(
            status_code=502,
            detail=f"Mistral API request failed ({error.status_code}): {error.body}",
        )

    reply = response.choices[0].message.content if response.choices else None
    return {"reply": reply or "Sorry, the model returned an empty response."}


@app.post("/api/transcribe")
async def transcribe(file: UploadFile = File(...)):
    if not file.filename or not is_supported_file(file.filename):
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Use PDF, PNG, JPEG, WebP or GIF.",
        )

    content = await file.read()
    try:
        transcription = transcribe_document(client, file.filename, content)
        logger.info(
            "Transcribed %s: %d page(s)", file.filename, transcription.page_count
        )
    except SDKError as error:
        logger.error(
            "Transcription failed: %s %s", error.status_code, error.body
        )
        raise HTTPException(
            status_code=502,
            detail=f"Document transcription failed ({error.status_code}): {error.body}",
        )

    try:
        transcription.translations = translate_transcription(client, transcription)
        if transcription.translations:
            logger.info("Translated Arabic content for %s", file.filename)
    except (SDKError, ValueError) as error:
        logger.warning("Translation pass skipped: %s", error)
    transcriptions[transcription.id] = transcription
    return transcription


@app.get("/api/transcriptions/{transcription_id}/download")
def download(transcription_id: str, request: Request):
    transcription = transcriptions.get(transcription_id)
    if transcription is None:
        raise HTTPException(
            status_code=404,
            detail="Transcription not found. Upload the document again.",
        )

    part = request.query_params.get("part", "items")
    base_name = csv_base_name(transcription)
    if part in ("header", "summary"):
        csv_content = transcription_to_header_csv(transcription)
        file_name = f"{base_name}_header.csv"
    else:
        csv_content = transcription_to_csv(transcription)
        file_name = f"{base_name}_items.csv"
    return Response(
        content=csv_content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{file_name}"'},
    )


app.mount("/", StaticFiles(directory="public", html=True), name="static")


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
