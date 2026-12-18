import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlmodel import Session, select

from app.api.routes.auth import get_current_user
from app.db.session import get_session
from app.models.chat import ChatSession
from app.services.bot_service import generate_chat_response, generate_chat_response_stream

router = APIRouter()


class ChatHistoryUpdate(BaseModel):
    history: List[Dict[str, Any]]


class BotMessage(BaseModel):
    role: str  # "user" or "assistant"
    content: str


class ChatRequest(BaseModel):
    message: str
    history: Optional[List[BotMessage]] = []
    customer_name: Optional[str] = None
    customer_id: Optional[str] = None


class ChatResponse(BaseModel):
    response: str


@router.post("/", response_model=ChatResponse, summary="AI Concierge single-turn reply")
async def chat_endpoint(request: ChatRequest):
    try:
        reply = await generate_chat_response(request.message, request.history or [])
        return ChatResponse(response=reply)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/stream", summary="AI Concierge SSE streaming reply")
async def chat_stream_endpoint(request: ChatRequest):
    async def event_generator():
        try:
            async for chunk in generate_chat_response_stream(
                request.message,
                request.history or [],
                request.customer_name,
                request.customer_id,
            ):
                yield f"data: {json.dumps({'text': chunk})}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'error': str(e)})}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.get("/history", summary="Get user chat history")
def get_chat_history(
    session: Session = Depends(get_session),
    current_user=Depends(get_current_user),
):
    """Retrieve the chat history for the currently authenticated user."""
    chat_session = session.exec(
        select(ChatSession).where(ChatSession.customer_id == str(current_user.id))
    ).first()
    if chat_session:
        return {"history": chat_session.history}
    return {"history": []}


@router.post("/history", summary="Update user chat history")
def update_chat_history(
    data: ChatHistoryUpdate,
    session: Session = Depends(get_session),
    current_user=Depends(get_current_user),
):
    """Save or update the chat history for the authenticated user."""
    chat_session = session.exec(
        select(ChatSession).where(ChatSession.customer_id == str(current_user.id))
    ).first()

    if chat_session:
        chat_session.history = data.history
        chat_session.updated_at = datetime.utcnow()
    else:
        chat_session = ChatSession(
            customer_id=str(current_user.id),
            history=data.history,
        )

    session.add(chat_session)
    session.commit()
    return {"message": "Chat history synced successfully"}
