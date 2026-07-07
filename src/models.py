"""Modèles pydantic v2 — ce module *est* le schéma JSON de sortie (il fait foi).

Règles de sérialisation (calquées sur le brief) :
- Toutes les dates sont des `datetime` aware en UTC, sérialisées en ISO-8601.
- Les champs manquants valent `null`, jamais omis : la CLI appelle
  `model_dump(mode="json")` SANS `exclude_none`.
- `comments` reste `[]` tant que `--with-comments` n'est pas passé.
"""

from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel, field_serializer


def to_utc(dt: datetime | None) -> datetime | None:
    """Force un `datetime` en aware-UTC (rattache UTC si naïf)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class _TZModel(BaseModel):
    """Base commune : sérialise tout champ `datetime` en ISO-8601 UTC."""

    @field_serializer("*", when_used="json", check_fields=False)
    def _serialize_datetimes(self, value: object) -> object:
        if isinstance(value, datetime):
            return to_utc(value).isoformat()
        return value


class Music(_TZModel):
    title: str | None = None
    author: str | None = None
    url: str | None = None


class Reply(_TZModel):
    id: str | None = None
    username: str | None = None
    text: str | None = None
    created_at: datetime | None = None
    likes: int | None = None


class Comment(_TZModel):
    id: str | None = None
    username: str | None = None
    text: str | None = None
    created_at: datetime | None = None
    likes: int | None = None
    replies: list[Reply] = []


class Video(_TZModel):
    id: str
    url: str
    description: str | None = None
    created_at: datetime | None = None
    duration_seconds: int | None = None
    views: int | None = None
    likes: int | None = None
    comments_count: int | None = None
    shares: int | None = None
    hashtags: list[str] = []
    mentions: list[str] = []
    music: Music = Music()
    cover_url: str | None = None
    thumbnails: list[str] = []
    width: int | None = None
    height: int | None = None
    resolution: str | None = None
    fps: float | None = None
    uploader_url: str | None = None
    local_path: str | None = None
    comments: list[Comment] = []


class Profile(_TZModel):
    username: str
    profile_url: str
    user_id: str | None = None
    nickname: str | None = None
    signature: str | None = None
    verified: bool = False
    followers: int | None = None
    following: int | None = None
    likes_total: int | None = None
    video_count: int | None = None
    avatar_url: str | None = None
    scraped_at: datetime


class Meta(_TZModel):
    total_videos: int = 0
    comments_enabled: bool = False
    ytdlp_version: str = ""
    run_started_at: datetime
    run_finished_at: datetime
    errors: list[str] = []


class ScrapeResult(_TZModel):
    """Document racine écrit dans `output/<username>/<username>.json`."""

    profile: Profile
    videos: list[Video] = []
    meta: Meta
