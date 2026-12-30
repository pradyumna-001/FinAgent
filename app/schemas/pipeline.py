from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


class TriggerRequest(BaseModel):
    manager_id: int
    portfolio_id: int


class TriggerResponse(BaseModel):
    pipeline_run_id: UUID = Field(default_factory=uuid4)
    morning_note_id: int  # canonical MorningNote.id, same id as GET /morning-notes/{id}
    portfolio_id: int
    tickers_count: int
    status: Literal["pending"] = "pending"


class AdminCreateManagerRequest(BaseModel):
    name: str
    email: str
    password_hash: str


class AdminCreateManagerResponse(BaseModel):
    id: int
    name: str
    email: str
    is_admin: bool
    telegram_chat_id: int | None
