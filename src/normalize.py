"""Mappe la sortie brute de yt-dlp (info-dict) vers les modèles pydantic.

Principe directeur : **défensif partout**. Aucun champ n'est supposé présent —
on utilise `.get()` systématiquement, on attrape les conversions douteuses, et
on ne lève JAMAIS d'exception vers l'appelant. Toute anomalie est ignorée
silencieusement (la valeur devient `None`) ; les erreurs réellement notables
sont collectées via `collect_error` pour finir dans `meta.errors`.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from .models import Music, Profile, Video

# #hashtag et @mention — `\w` inclut les lettres accentuées et underscores.
_HASHTAG_RE = re.compile(r"#([\wÀ-ɏ]+)", re.UNICODE)
_MENTION_RE = re.compile(r"@([\w.À-ɏ]+)", re.UNICODE)


def _to_int(value: object) -> int | None:
    """Convertit en int de façon tolérante ; renvoie None si impossible."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None


def _to_float(value: object) -> float | None:
    """Convertit en float de façon tolérante ; renvoie None si impossible."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _to_str(value: object) -> str | None:
    """Convertit en str non vide ; renvoie None si vide/absent."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def parse_date(info: dict) -> datetime | None:
    """Date de publication en `datetime` UTC.

    yt-dlp expose `timestamp` (epoch, prioritaire) et/ou `upload_date`
    (chaîne `YYYYMMDD`). On tente l'un puis l'autre, sans jamais lever.
    """
    ts = info.get("timestamp")
    if ts is not None:
        try:
            return datetime.fromtimestamp(int(ts), tz=timezone.utc)
        except (TypeError, ValueError, OSError, OverflowError):
            pass
    upload_date = info.get("upload_date")
    if upload_date:
        try:
            return datetime.strptime(str(upload_date), "%Y%m%d").replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            pass
    return None


def _extract_tags(description: str | None, info: dict) -> tuple[list[str], list[str]]:
    """Hashtags + mentions : champ natif yt-dlp si présent, sinon parse du texte."""
    hashtags: list[str] = []
    native = info.get("tags")
    if isinstance(native, (list, tuple)):
        hashtags = [str(t).lstrip("#") for t in native if t]
    if not hashtags and description:
        hashtags = _HASHTAG_RE.findall(description)

    mentions: list[str] = []
    if description:
        mentions = _MENTION_RE.findall(description)

    # Déduplication en conservant l'ordre.
    return list(dict.fromkeys(hashtags)), list(dict.fromkeys(mentions))


def _extract_thumbnails(info: dict) -> list[str]:
    """Liste d'URLs de miniatures depuis `thumbnails` (filtre vides, déduplique)."""
    raw = info.get("thumbnails")
    urls: list[str] = []
    if isinstance(raw, (list, tuple)):
        for t in raw:
            if isinstance(t, dict):
                u = _to_str(t.get("url"))
            else:
                u = _to_str(t)
            if u:
                urls.append(u)
    return list(dict.fromkeys(urls))


def _extract_music(info: dict) -> Music:
    """Musique depuis `track`/`artist`/`album` (souvent absents sur TikTok)."""
    title = _to_str(info.get("track")) or _to_str(info.get("album"))
    author = _to_str(info.get("artist")) or _to_str(info.get("creator"))
    url = _to_str(info.get("track_url"))
    return Music(title=title, author=author, url=url)


def normalize_video(info: dict) -> Video:
    """info-dict yt-dlp d'une vidéo → modèle `Video`. Ne lève jamais."""
    if not isinstance(info, dict):
        info = {}

    vid = _to_str(info.get("id")) or "unknown"
    url = _to_str(info.get("webpage_url")) or _to_str(info.get("url")) or ""
    # yt-dlp met la légende TikTok dans `description` (et parfois `title`).
    description = _to_str(info.get("description")) or _to_str(info.get("title"))

    hashtags, mentions = _extract_tags(description, info)

    return Video(
        id=vid,
        url=url,
        description=description,
        created_at=parse_date(info),
        duration_seconds=_to_int(info.get("duration")),
        views=_to_int(info.get("view_count")),
        likes=_to_int(info.get("like_count")),
        comments_count=_to_int(info.get("comment_count")),
        shares=_to_int(info.get("repost_count")),
        hashtags=hashtags,
        mentions=mentions,
        music=_extract_music(info),
        cover_url=_to_str(info.get("thumbnail")),
        thumbnails=_extract_thumbnails(info),
        width=_to_int(info.get("width")),
        height=_to_int(info.get("height")),
        resolution=_to_str(info.get("resolution")),
        fps=_to_float(info.get("fps")),
        uploader_url=_to_str(info.get("uploader_url") or info.get("channel_url")),
        local_path=None,  # renseigné après téléchargement par core.py
        comments=[],  # renseigné par comments.py si --with-comments
    )


def normalize_profile(
    username: str,
    profile_url: str,
    scraped_at: datetime,
    playlist_info: dict | None = None,
    first_video: dict | None = None,
) -> Profile:
    """Construit le `Profile`. yt-dlp expose peu d'infos profil → beaucoup de
    `null`, c'est attendu. On pioche dans la playlist puis dans la 1re vidéo."""
    pl = playlist_info if isinstance(playlist_info, dict) else {}
    fv = first_video if isinstance(first_video, dict) else {}

    def pick(key: str) -> object:
        return pl.get(key) if pl.get(key) is not None else fv.get(key)

    return Profile(
        username=username,
        profile_url=profile_url,
        user_id=_to_str(pick("uploader_id") or pick("channel_id") or pick("id")),
        nickname=_to_str(pick("uploader") or pick("channel") or pick("playlist_uploader")),
        signature=_to_str(pick("description")),
        verified=bool(pick("channel_is_verified") or False),
        followers=_to_int(pick("channel_follower_count")),
        following=None,  # non exposé par yt-dlp
        likes_total=None,  # non exposé par yt-dlp au niveau profil
        video_count=_to_int(pl.get("playlist_count") or pick("playlist_count")),
        avatar_url=_to_str(pick("thumbnail")),
        scraped_at=scraped_at,
    )
