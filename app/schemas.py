"""Request bodies."""
from typing import Literal

from pydantic import BaseModel, Field

Level = Literal["simple", "balanced", "expert"]


class GitProjectIn(BaseModel):
    url: str = Field(min_length=3, max_length=1024)


class MessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=8000)
    level: Level = "balanced"
    # Edit and resend: id of an earlier user message in this chat. It and every later message are replaced.
    replace_from: int | None = None


class ImpactIn(BaseModel):
    targets: list[str] = Field(default_factory=list, max_length=6)
    description: str = Field(default="", max_length=4000)
    level: Level = "balanced"
