"""Fabrique de l'API FastAPI : POST /chat, POST /confirm, GET /trace, boutons, statiques."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import settings
from app.chat import ChatService
from app.clock import Clock
from app.llm import LLMClient
from app.providers import build_llm, model_name, provider_name
from app.session import SessionStore
from app.shop import Shop, ensure_data

Lang = Literal["fr", "en"] | None
class NoCacheStaticFiles(StaticFiles):
    """Interface locale en développement : le navigateur revalide toujours (jamais de JS périmé)."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


SESSION_ID = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


class ChatRequest(BaseModel):
    session_id: str | None = SESSION_ID
    mode: Literal["workflow", "agentic"] = "workflow"
    message: str
    lang: Lang = None


class CartRequest(BaseModel):
    session_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    product_id: str
    quantity: int = Field(default=1, ge=1, le=99)
    lang: Lang = None


class RemoveRequest(BaseModel):
    session_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    product_id: str
    lang: Lang = None


class PickupRequestBody(BaseModel):
    session_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    date: str
    lang: Lang = None


class ConfirmRequest(BaseModel):
    session_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    proposal_id: str
    lang: Lang = None


def create_app(
    *,
    llm: LLMClient | None = None,
    data_dir: Path | None = None,
    traces_dir: Path | None = None,
    assets_dir: Path | None = None,
    clock: Clock | None = None,
) -> FastAPI:
    data_dir = data_dir or settings.DATA_DIR
    ensure_data(data_dir, assets_dir)  # copie assets/ -> data/ au premier lancement
    shop = Shop.load(data_dir, clock)
    service = ChatService(shop, SessionStore(), llm or build_llm(),
                          traces_dir if traces_dir is not None else settings.TRACES_DIR)

    app = FastAPI(title="Candy Counter")
    app.state.service = service

    @app.get("/health")
    def health() -> dict:
        return {"ok": True, "provider": provider_name(), "model": model_name()}

    @app.post("/chat")
    def chat(req: ChatRequest) -> dict:
        return asdict(service.chat(req.session_id, req.mode, req.message, req.lang))

    @app.post("/confirm")
    def confirm(req: ConfirmRequest) -> dict:
        """Clic sur « Confirmer la réservation » : le SEUL chemin vers confirm_booking."""
        return asdict(service.confirm(req.session_id, req.proposal_id, req.lang))

    @app.post("/cart/add")
    def cart_add(req: CartRequest) -> dict:
        return asdict(service.add_to_cart(req.session_id, req.product_id, req.quantity, req.lang))

    @app.post("/cart/remove")
    def cart_remove(req: RemoveRequest) -> dict:
        return asdict(service.remove_from_cart(req.session_id, req.product_id, req.lang))

    @app.post("/pickup/propose")
    def pickup_propose(req: PickupRequestBody) -> dict:
        return asdict(service.propose_pickup(req.session_id, req.date, req.lang))

    @app.get("/state")
    def state(session_id: str) -> dict:
        return service.state(session_id)

    @app.get("/trace")
    def trace(session_id: str, turn: int | None = None) -> dict:
        if not session_id:
            raise HTTPException(400, "session_id requis")
        return service.trace(session_id, turn)

    if settings.WEB_DIR.exists():
        app.mount("/", NoCacheStaticFiles(directory=settings.WEB_DIR, html=True), name="web")
    return app

