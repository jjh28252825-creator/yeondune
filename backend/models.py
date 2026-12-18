"""연두네 중계 서버 요청/응답 스키마 (Pydantic v2)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

RoomType = Literal["feed", "dept", "dm", "meeting"]
EmployeeStatus = Literal["active", "inactive"]
SenderType = Literal["ceo", "employee", "manager", "system"]


def _strip(value):
    if isinstance(value, str):
        return value.strip()
    return value


class LoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class EmployeeCreate(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    role: str = Field(min_length=1, max_length=80)
    department: str = Field(default="미배정", max_length=40)
    description: str = Field(default="", max_length=500)
    status: EmployeeStatus = "active"
    emoji: str = Field(default="🙂", max_length=8)
    color: str = Field(default="#8BC34A", max_length=16)
    is_manager: bool = False

    _strip = field_validator("name", "role", "department", "description", "emoji", "color", mode="before")(
        _strip
    )

    @field_validator("name", "role", "department")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("빈 값은 허용되지 않습니다.")
        return v


class EmployeeUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    role: str | None = Field(default=None, min_length=1, max_length=80)
    department: str | None = Field(default=None, min_length=1, max_length=40)
    description: str | None = Field(default=None, max_length=500)
    status: EmployeeStatus | None = None
    emoji: str | None = Field(default=None, max_length=8)
    color: str | None = Field(default=None, max_length=16)
    is_manager: bool | None = None

    _strip = field_validator("name", "role", "department", "description", "emoji", "color", mode="before")(
        _strip
    )


class RoomCreate(BaseModel):
    type: RoomType
    name: str | None = Field(default=None, max_length=80)
    department: str | None = Field(default=None, max_length=40)
    employee_id: int | None = None
    participant_ids: list[int] = Field(default_factory=list)
    topic: str = Field(default="", max_length=300)
    created_by: str | None = Field(default=None, max_length=40)

    _strip = field_validator("name", "department", "topic", "created_by", mode="before")(_strip)


class RoomUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    topic: str | None = Field(default=None, max_length=300)
    status: Literal["open", "closed"] | None = None
    participant_ids: list[int] | None = None

    _strip = field_validator("name", "topic", mode="before")(_strip)


class MessageCreate(BaseModel):
    room_id: int
    content: str = Field(min_length=1, max_length=8000)
    sender_type: SenderType | None = None
    sender_id: int | None = None
    sender_name: str | None = Field(default=None, max_length=60)
    mentions: list[int | str] | None = None
    recipient_ids: list[int] | None = None
    parent_id: int | None = None

    _strip = field_validator("content", "sender_name", mode="before")(_strip)


class ReplyCreate(BaseModel):
    employee_id: int
    content: str = Field(min_length=1, max_length=8000)
    queue_id: int | None = None
    message_id: int | None = None

    _strip = field_validator("content", mode="before")(_strip)


class ReplyAck(BaseModel):
    employee_id: int | None = None
    reply_ids: list[int] | None = None
    reply_id: int | None = None
    ack_all: bool = False


class KnowledgeCreate(BaseModel):
    category: str = Field(default="일반", max_length=40)
    title: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=30000)
    author: str | None = Field(default=None, max_length=60)

    _strip = field_validator("category", "title", "content", "author", mode="before")(_strip)


class KnowledgeUpdate(BaseModel):
    category: str | None = Field(default=None, max_length=40)
    title: str | None = Field(default=None, min_length=1, max_length=120)
    content: str | None = Field(default=None, min_length=1, max_length=30000)
    author: str | None = Field(default=None, max_length=60)

    _strip = field_validator("category", "title", "content", "author", mode="before")(_strip)


class ApprovalCreate(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=20000)
    category: str = Field(default="일반", max_length=40)
    drafter_id: int | None = None
    drafter_name: str | None = Field(default=None, max_length=60)
    department: str = Field(default="", max_length=40)
    budget: int | None = Field(default=None, ge=0)

    _strip = field_validator("title", "content", "category", "drafter_name", "department", mode="before")(
        _strip
    )


class ApprovalAction(BaseModel):
    action: Literal[
        "team_review",
        "submit",
        "lead_approved",
        "lead_approve",
        "approved",
        "rejected",
        "hold",
        "conditional",
    ]
    comment: str | None = Field(default=None, max_length=2000)
    actor_name: str | None = Field(default=None, max_length=60)

    _strip = field_validator("comment", "actor_name", mode="before")(_strip)
