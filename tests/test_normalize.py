"""Tests de robustesse de `normalize.py` face à des info-dicts yt-dlp variés.

Objectif : prouver que la normalisation ne lève jamais et produit des modèles
pydantic valides, que les champs soient complets, partiels ou absents.
"""

from __future__ import annotations

from datetime import datetime, timezone

from src.models import Video
from src.normalize import normalize_profile, normalize_video, parse_date


# --- Fixture représentative : info-dict yt-dlp d'une vidéo TikTok complète ---
FULL_INFO = {
    "id": "7311111111111111111",
    "webpage_url": "https://www.tiktok.com/@starter.network/video/7311111111111111111",
    "title": "Notre nouvelle levée de fonds 🚀 #startup #tech @cofounder",
    "description": "Notre nouvelle levée de fonds 🚀 #startup #tech @cofounder",
    "timestamp": 1700000000,
    "upload_date": "20231114",
    "duration": 42,
    "view_count": 123456,
    "like_count": 7890,
    "comment_count": 321,
    "repost_count": 45,
    "track": "Original Sound",
    "artist": "starter.network",
    "thumbnail": "https://p16.tiktokcdn.com/cover.jpg",
    "thumbnails": [
        {"url": "https://p16.tiktokcdn.com/cover.jpg"},
        {"url": "https://p16.tiktokcdn.com/cover_2.jpg"},
        {"url": ""},  # filtré
    ],
    "width": 576,
    "height": 1024,
    "resolution": "576x1024",
    "fps": 30.0,
    "uploader": "starter.network",
    "uploader_id": "starter.network",
    "uploader_url": "https://www.tiktok.com/@starter.network",
    "channel_follower_count": 50000,
}

# --- Variante minimale : presque tout est absent ---
SPARSE_INFO = {"id": "7300000000000000000"}

# --- Variante cassée : types incohérents, champs None ---
BROKEN_INFO = {
    "id": 7300000000000000001,  # int au lieu de str
    "view_count": "not-a-number",
    "like_count": None,
    "duration": "42.5",
    "timestamp": "bad",
    "upload_date": "oops",
    "description": None,
    "title": "",
    "tags": ["startup", None, "tech"],
}


def test_full_info_maps_all_fields():
    v = normalize_video(FULL_INFO)
    assert isinstance(v, Video)
    assert v.id == "7311111111111111111"
    assert v.views == 123456
    assert v.likes == 7890
    assert v.comments_count == 321
    assert v.shares == 45
    assert v.duration_seconds == 42
    assert v.created_at == datetime(2023, 11, 14, 22, 13, 20, tzinfo=timezone.utc)
    assert "startup" in v.hashtags and "tech" in v.hashtags
    assert "cofounder" in v.mentions
    assert v.music.title == "Original Sound"
    assert v.cover_url.endswith("cover.jpg")
    # Champs « max data » enrichis.
    assert v.width == 576 and v.height == 1024
    assert v.resolution == "576x1024"
    assert v.fps == 30.0
    assert v.uploader_url == "https://www.tiktok.com/@starter.network"
    assert v.thumbnails == [
        "https://p16.tiktokcdn.com/cover.jpg",
        "https://p16.tiktokcdn.com/cover_2.jpg",
    ]  # url vide filtrée


def test_full_info_serializes_dates_iso8601():
    v = normalize_video(FULL_INFO)
    dumped = v.model_dump(mode="json")
    assert dumped["created_at"] == "2023-11-14T22:13:20+00:00"
    # Champs absents présents et à null (jamais omis).
    assert "local_path" in dumped and dumped["local_path"] is None


def test_sparse_info_yields_nulls_without_crashing():
    v = normalize_video(SPARSE_INFO)
    assert v.id == "7300000000000000000"
    assert v.views is None
    assert v.likes is None
    assert v.created_at is None
    assert v.hashtags == []
    assert v.mentions == []
    assert v.comments == []
    # Nouveaux champs absents → null / liste vide, sans crash.
    assert v.width is None and v.height is None
    assert v.resolution is None and v.fps is None
    assert v.uploader_url is None
    assert v.thumbnails == []


def test_broken_info_is_tolerated():
    # Ne doit pas lever, et doit produire des None/listes propres.
    v = normalize_video(BROKEN_INFO)
    assert v.id == "7300000000000000001"
    assert v.views is None  # "not-a-number" -> None
    assert v.likes is None
    assert v.duration_seconds == 42  # "42.5" -> 42 via float()
    assert v.created_at is None  # timestamp/upload_date invalides
    assert v.hashtags == ["startup", "tech"]  # None filtré


def test_empty_and_non_dict_inputs():
    assert normalize_video({}).id == "unknown"
    assert normalize_video(None).id == "unknown"  # type: ignore[arg-type]


def test_parse_date_prefers_timestamp_then_upload_date():
    assert parse_date({"timestamp": 1700000000}) == datetime(
        2023, 11, 14, 22, 13, 20, tzinfo=timezone.utc
    )
    assert parse_date({"upload_date": "20200101"}) == datetime(
        2020, 1, 1, tzinfo=timezone.utc
    )
    assert parse_date({}) is None


def test_normalize_profile_defensive():
    now = datetime.now(timezone.utc)
    p = normalize_profile(
        username="starter.network",
        profile_url="https://www.tiktok.com/@starter.network",
        scraped_at=now,
        playlist_info={"playlist_count": 12, "uploader": "Starter Network", "channel_is_verified": True},
        first_video=FULL_INFO,
    )
    assert p.username == "starter.network"
    assert p.video_count == 12
    assert p.nickname == "Starter Network"
    assert p.verified is True
    assert p.followers == 50000  # pioché dans first_video

    # Tout vide → aucun crash, champs à null.
    p2 = normalize_profile(
        username="x",
        profile_url="https://www.tiktok.com/@x",
        scraped_at=now,
    )
    assert p2.followers is None
    assert p2.video_count is None
    assert p2.verified is False
