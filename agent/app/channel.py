"""Веб-канал дежурного (FastAPI): тот же Store, что и тестовый вход —
одобрение через веб ничем не отличается от одобрения через CLI.

Единственная HTML-страница отдаётся из app/static/index.html, внешних
зависимостей нет (никаких CDN: наружу агентам нужен только DeepSeek и канал).
"""
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from .store import StoreError


def build_app(store) -> FastAPI:
    app = FastAPI(
        title="Канал дежурного: агенты обслуживания сервера",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    index = Path(__file__).parent / "static" / "index.html"

    class AskBody(BaseModel):
        text: str

    class ApproveBody(BaseModel):
        id: int

    class RejectBody(BaseModel):
        id: int
        reason: str = ""

    class ReplyBody(BaseModel):
        id: int
        text: str

    def compact(t: dict) -> dict:
        return {
            "id": t["id"],
            "state": t["state"],
            "message": t["message"],
            "plan": t["plan"],
            "source": t["source"],
            "verify_rounds": t["verify_rounds"],
            "created_at": t["created_at"],
            "updated_at": t["updated_at"],
        }

    @app.get("/")
    def index_page():
        return FileResponse(index, media_type="text/html; charset=utf-8")

    @app.get("/api/tasks")
    def tasks():
        return {"tasks": [compact(t) for t in store.list_tasks()]}

    @app.post("/api/ask")
    def ask(body: AskBody):
        try:
            task_id = store.create_task(body.text)
        except StoreError as e:
            return JSONResponse(status_code=400, content={"error": str(e)})
        return {"id": task_id}

    @app.post("/api/approve")
    def approve(body: ApproveBody):
        try:
            store.approve(body.id)
        except StoreError as e:
            return JSONResponse(status_code=400, content={"error": str(e)})
        return {"ok": True}

    @app.post("/api/reject")
    def reject(body: RejectBody):
        try:
            store.reject(body.id, body.reason)
        except StoreError as e:
            return JSONResponse(status_code=400, content={"error": str(e)})
        return {"ok": True}

    @app.post("/api/reply")
    def reply(body: ReplyBody):
        try:
            store.reply(body.id, body.text)
        except StoreError as e:
            return JSONResponse(status_code=400, content={"error": str(e)})
        return {"ok": True}

    @app.get("/api/tokens")
    def tokens():
        return store.totals()

    return app
