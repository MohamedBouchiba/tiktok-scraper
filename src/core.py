"""Cœur du scraper — yt-dlp via son API Python (`yt_dlp.YoutubeDL`).

Responsabilités, 100 % sans compte/clé/proxy :
1. Lister toutes les vidéos d'un profil (passe « métadonnées seules »).
2. Pour chaque vidéo, extraire l'info-dict complet → modèle `Video`.
3. Optionnellement télécharger le fichier vidéo dans `media/<id>.<ext>`.
4. En déduire un `Profile` (yt-dlp expose peu d'infos profil).

Conception : aucune vidéo qui échoue ne doit interrompre le reste ; toute
erreur est collectée dans `errors` (→ `meta.errors`) et le run continue.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp

from .models import Profile, Video
from .normalize import normalize_profile, normalize_video

log = logging.getLogger("ttscraper")

# username TikTok : lettres, chiffres, points et underscores.
_USERNAME_RE = re.compile(r"^[\w.]+$")


def parse_username(target: str) -> str:
    """Extrait le `username` d'une URL/handle TikTok et le renvoie nu.

    Accepte : `https://www.tiktok.com/@starter.network?lang=fr`, `@starter.network`,
    `starter.network`, des suffixes de chemin (`/video/123`), etc.
    """
    target = (target or "").strip()
    if not target:
        raise ValueError("URL/username vide.")

    candidate = target
    if "tiktok.com" in target.lower():
        path = urlparse(target if "//" in target else "https://" + target).path
        # Premier segment de chemin contenant un @, sinon premier segment.
        segments = [s for s in path.split("/") if s]
        candidate = next((s for s in segments if s.startswith("@")), segments[0] if segments else "")

    candidate = candidate.lstrip("@").strip()
    candidate = candidate.split("?")[0].split("/")[0]  # retire query/suffixes résiduels

    if not candidate or not _USERNAME_RE.match(candidate):
        raise ValueError(f"Impossible d'extraire un username TikTok valide depuis : {target!r}")
    return candidate


def canonical_url(username: str) -> str:
    return f"https://www.tiktok.com/@{username}"


@dataclass
class CoreConfig:
    output_dir: Path
    download_media: bool = True
    max_videos: int | None = None
    sleep_between: float = 1.5
    cookies_from_browser: str | None = None  # ex. "chrome", "edge" — contournement mur d'auth


@dataclass
class CoreResult:
    profile: Profile
    videos: list[Video] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def ytdlp_version() -> str:
    try:
        return yt_dlp.version.__version__
    except Exception:  # pragma: no cover - défensif
        return "unknown"


def _base_opts(cfg: CoreConfig) -> dict:
    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "skip_download": True,
        "noprogress": True,
    }
    if cfg.cookies_from_browser:
        # yt-dlp attend un tuple (browser, profile, keyring, container).
        opts["cookiesfrombrowser"] = (cfg.cookies_from_browser,)
    return opts


def _existing_media(media_dir: Path, vid: str) -> Path | None:
    """Idempotence : renvoie un fichier `media/<id>.*` déjà présent, sinon None."""
    if not media_dir.exists():
        return None
    for p in media_dir.glob(f"{vid}.*"):
        if p.is_file() and p.suffix.lower() != ".part":
            return p
    return None


class TikTokCore:
    def __init__(self, cfg: CoreConfig):
        self.cfg = cfg

    def run(self, target: str, on_progress=None) -> CoreResult:
        """Scrape le profil. `on_progress(profile, videos, errors)` est appelé
        après chaque vidéo (checkpoints / sauvegarde incrémentale)."""
        username = parse_username(target)
        url = canonical_url(username)
        profile_dir = self.cfg.output_dir / username
        media_dir = profile_dir / "media"
        profile_dir.mkdir(parents=True, exist_ok=True)

        errors: list[str] = []
        scraped_at = datetime.now(timezone.utc)

        log.info("Profil cible : %s", url)
        entries, playlist_info = self._list_entries(url, errors)
        log.info("%d vidéo(s) listée(s).", len(entries))

        videos: list[Video] = []
        first_full: dict | None = None

        # Profil provisoire (depuis la playlist) pour des checkpoints exploitables.
        provisional_profile = normalize_profile(
            username=username, profile_url=url, scraped_at=scraped_at, playlist_info=playlist_info
        )
        if provisional_profile.video_count is None:
            provisional_profile.video_count = len(entries) or None

        for idx, entry in enumerate(entries, start=1):
            video_url = entry.get("url") or entry.get("webpage_url")
            vid_hint = entry.get("id") or "?"
            if not video_url:
                # Certaines entrées flat n'ont qu'un id → reconstruire l'URL.
                if entry.get("id"):
                    video_url = f"{url}/video/{entry['id']}"
                else:
                    errors.append(f"Entrée #{idx} sans URL exploitable — ignorée.")
                    continue

            log.info("[%d/%d] Extraction %s", idx, len(entries), vid_hint)
            try:
                info = self._extract_one(video_url, media_dir if self.cfg.download_media else None)
                if info is None:
                    errors.append(f"Vidéo {vid_hint} : extraction vide (None) — ignorée.")
                    continue
                if first_full is None:
                    first_full = info
                video = normalize_video(info)
                if self.cfg.download_media:
                    self._attach_local_path(video, media_dir)
                videos.append(video)
            except Exception as exc:  # une vidéo qui casse n'arrête pas le reste
                log.warning("Vidéo %s en échec : %s", vid_hint, exc)
                errors.append(f"Vidéo {vid_hint} : {exc}")

            if on_progress is not None:
                try:
                    on_progress(provisional_profile, videos, errors)
                except Exception as exc:  # noqa: BLE001 — un checkpoint qui rate n'arrête rien
                    log.debug("Checkpoint ignoré : %s", exc)

            if idx < len(entries) and self.cfg.sleep_between > 0:
                time.sleep(self.cfg.sleep_between)

        profile = normalize_profile(
            username=username,
            profile_url=url,
            scraped_at=scraped_at,
            playlist_info=playlist_info,
            first_video=first_full,
        )
        # Si yt-dlp n'a pas donné le compte, retomber sur le nombre listé.
        if profile.video_count is None:
            profile.video_count = len(entries) or None

        return CoreResult(profile=profile, videos=videos, errors=errors)

    # --- passe 1 : liste des vidéos (métadonnées seules, extraction flat) ---
    def _list_entries(self, url: str, errors: list[str]) -> tuple[list[dict], dict | None]:
        opts = _base_opts(self.cfg)
        opts["extract_flat"] = "in_playlist"
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:
            errors.append(f"Listing du profil impossible : {exc}")
            log.error("Listing du profil impossible : %s", exc)
            return [], None

        if not info:
            errors.append("Listing du profil : réponse vide (mur d'auth ou profil introuvable ?).")
            return [], None

        raw_entries = info.get("entries") or []
        entries = [e for e in raw_entries if isinstance(e, dict)]
        if self.cfg.max_videos is not None:
            entries = entries[: self.cfg.max_videos]
        return entries, info

    # --- passe 2 : extraction complète (+ download optionnel) d'une vidéo ---
    def _extract_one(self, video_url: str, media_dir: Path | None) -> dict | None:
        opts = _base_opts(self.cfg)
        if media_dir is not None:
            vid = None
            # On résout d'abord l'info pour connaître l'id et tester l'idempotence.
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(video_url, download=False)
            if info is None:
                return None
            vid = info.get("id")
            if vid and _existing_media(media_dir, str(vid)) is not None:
                log.info("Média déjà présent pour %s — téléchargement ignoré.", vid)
                return info
            # Télécharge réellement.
            media_dir.mkdir(parents=True, exist_ok=True)
            dl_opts = _base_opts(self.cfg)
            dl_opts.update(
                {
                    "skip_download": False,
                    "outtmpl": str(media_dir / "%(id)s.%(ext)s"),
                    "overwrites": True,
                }
            )
            with yt_dlp.YoutubeDL(dl_opts) as ydl:
                info = ydl.extract_info(video_url, download=True)
            return info
        # métadonnées seules
        with yt_dlp.YoutubeDL(opts) as ydl:
            return ydl.extract_info(video_url, download=False)

    def _attach_local_path(self, video: Video, media_dir: Path) -> None:
        found = _existing_media(media_dir, video.id)
        if found is not None:
            video.local_path = str(found)
