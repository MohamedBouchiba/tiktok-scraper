"""Module commentaires — OPTIONNEL, best-effort, totalement isolé.

yt-dlp ne récupère PAS le texte des commentaires. Ce module utilise `TikTokApi`
(davidteather, basé Playwright) pour le faire, mais c'est un volet fragile :
TikTok change régulièrement son site et peut casser cette extraction.

Garanties (impératives — cf. brief) :
- Aucune dépendance dure : l'import de `TikTokApi` est paresseux et protégé.
- `fetch_comments` ne lève JAMAIS. En cas d'échec (Playwright absent, TikTok a
  changé, timeout…), elle renvoie `([], "<message d'erreur>")`. L'appelant met
  le message dans `meta.errors`, laisse `comments: []`, et termine le run.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from .models import Comment, Reply

log = logging.getLogger("ttscraper")

_INSTALL_HINT = (
    "Module commentaires indisponible. Installez-le avec : "
    "`uv sync --extra comments` puis `playwright install chromium`."
)

_BOT_HINT = (
    "TikTok bloque la récupération des commentaires (détection bot). "
    "Fournissez un ms_token valide : `--ms-token <valeur>` (cookie `msToken` de "
    "tiktok.com depuis un navigateur connecté) ou `--comments-cookies-from-browser chrome`."
)


def ms_token_from_browser(browser: str) -> str | None:
    """Lit le cookie `msToken` de tiktok.com depuis un navigateur. Ne lève jamais."""
    try:
        import browser_cookie3  # type: ignore
    except ImportError:
        log.warning("browser_cookie3 absent : `uv sync --extra comments`.")
        return None
    try:
        loader = getattr(browser_cookie3, browser.lower(), None)
        if loader is None:
            log.warning("Navigateur inconnu pour les cookies : %s", browser)
            return None
        jar = loader(domain_name="tiktok.com")
        for cookie in jar:
            if cookie.name == "msToken" and cookie.value:
                log.info("ms_token extrait depuis %s.", browser)
                return cookie.value
        log.warning("Aucun cookie msToken trouvé dans %s (TikTok déjà visité/connecté ?).", browser)
        return None
    except Exception as exc:  # noqa: BLE001
        log.warning("Extraction ms_token depuis %s échouée : %s", browser, exc)
        return None


def _to_int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _to_dt(epoch: object) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(epoch), tz=timezone.utc)  # type: ignore[arg-type]
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _username_of(d: dict) -> str | None:
    user = d.get("user") or {}
    if isinstance(user, dict):
        return user.get("unique_id") or user.get("nickname") or None
    return None


def _comment_from_dict(d: dict) -> Comment:
    return Comment(
        id=str(d.get("cid")) if d.get("cid") is not None else None,
        username=_username_of(d),
        text=d.get("text"),
        created_at=_to_dt(d.get("create_time")),
        likes=_to_int(d.get("digg_count")),
        replies=[],
    )


def _reply_from_dict(d: dict) -> Reply:
    return Reply(
        id=str(d.get("cid")) if d.get("cid") is not None else None,
        username=_username_of(d),
        text=d.get("text"),
        created_at=_to_dt(d.get("create_time")),
        likes=_to_int(d.get("digg_count")),
    )


async def _fetch_one(api, video_url: str, max_comments: int) -> list[Comment]:
    """Commentaires d'une vidéo via une session `api` déjà ouverte."""
    out: list[Comment] = []
    video = api.video(url=video_url)
    async for comment in video.comments(count=max_comments):
        try:
            d = comment.as_dict
            model = _comment_from_dict(d)
            # Réponses (best-effort, plafonnées) — un échec ici n'est pas fatal.
            if d.get("reply_comment_total"):
                try:
                    async for reply in comment.replies(count=20):
                        model.replies.append(_reply_from_dict(reply.as_dict))
                except Exception as exc:  # noqa: BLE001
                    log.debug("Réponses indisponibles pour %s : %s", model.id, exc)
            out.append(model)
        except Exception as exc:  # noqa: BLE001
            log.debug("Commentaire ignoré : %s", exc)
        if len(out) >= max_comments:
            break
    return out


# Stratégies de session essayées dans l'ordre : TikTok détecte souvent Chromium
# headless comme un bot ; webkit (headless puis fenêtré) évade généralement mieux.
_STRATEGIES = [
    ("chromium", True),
    ("webkit", True),
    ("webkit", False),
]


async def _open_working_session(api, probe_url: str, max_comments: int, ms_token: str | None):
    """Ouvre une session qui répond réellement sur `probe_url`.

    Essaie les stratégies de `_STRATEGIES` jusqu'à ce que l'une renvoie une
    réponse exploitable (pas de détection bot). Renvoie `(comments_de_la_sonde)`
    de la vidéo-sonde, ou lève la dernière exception si toutes échouent.
    """
    ms_tokens = [ms_token] if ms_token else None
    last_exc: Exception | None = None
    for browser, headless in _STRATEGIES:
        try:
            await api.create_sessions(
                num_sessions=1,
                sleep_after=3,
                browser=browser,
                headless=headless,
                ms_tokens=ms_tokens,
            )
            probe = await _fetch_one(api, probe_url, max_comments)
            log.info("Session commentaires OK (browser=%s, headless=%s).", browser, headless)
            return probe
        except Exception as exc:  # noqa: BLE001 — détection bot / navigateur absent / timeout
            last_exc = exc
            log.warning("Stratégie (browser=%s, headless=%s) échouée : %s", browser, headless, exc)
    if last_exc is not None:
        raise last_exc
    return []


# Un ms_token statique (gratuit, sans proxy) s'épuise après quelques dizaines de
# requêtes : TikTok renvoie alors « empty response » en boucle. Au-delà de ce
# seuil d'échecs consécutifs, on s'arrête (le jeton est mort) plutôt que de
# gâcher des minutes sur des centaines d'échecs garantis.
_MAX_CONSECUTIVE_FAILURES = 15


async def _fetch_batch_async(video_urls, max_comments, on_each, ms_token, sleep_between) -> None:
    """Une SEULE session Playwright, réutilisée pour toutes les vidéos."""
    from TikTokApi import TikTokApi  # type: ignore  # import paresseux

    if not video_urls:
        return

    async with TikTokApi() as api:
        # 1) Trouver une stratégie de session qui marche (sonde = 1re vidéo).
        probe_comments = await _open_working_session(api, video_urls[0], max_comments, ms_token)
        on_each(video_urls[0], probe_comments, None)

        # 2) Réutiliser cette session pour le reste, avec arrêt anticipé si le
        #    jeton est épuisé (échecs consécutifs).
        consecutive_failures = 0
        remaining = video_urls[1:]
        for i, url in enumerate(remaining):
            if sleep_between > 0:
                await asyncio.sleep(sleep_between)
            try:
                comments = await _fetch_one(api, url, max_comments)
                on_each(url, comments, None)
                consecutive_failures = 0
            except Exception as exc:  # noqa: BLE001 — une vidéo qui casse n'arrête pas le reste
                msg = f"Commentaires indisponibles pour {url} : {exc}"
                log.warning(msg)
                on_each(url, [], msg)
                consecutive_failures += 1
                if consecutive_failures >= _MAX_CONSECUTIVE_FAILURES:
                    still_left = remaining[i + 1 :]
                    note = (
                        f"ms_token épuisé après {consecutive_failures} échecs consécutifs "
                        f"(rate-limit TikTok) — {len(still_left)} vidéo(s) non traitées. "
                        "Relancez avec un nouveau msToken : les vidéos déjà faites seront conservées."
                    )
                    log.warning(note)
                    for left in still_left:
                        on_each(left, [], note)
                    return


def fetch_comments_batch(
    video_urls,
    max_comments: int = 30,
    on_each=None,
    ms_token: str | None = None,
    sleep_between: float = 0.7,
) -> str | None:
    """Récupère les commentaires de PLUSIEURS vidéos via une session unique.

    `on_each(url, comments, err)` est appelé après chaque vidéo (permet la
    sauvegarde incrémentale côté appelant). `ms_token` (cookie `msToken`) aide à
    contourner la détection bot de TikTok. Ne lève jamais.

    Renvoie `None` en cas de succès global, ou un message d'erreur global si la
    session n'a pas pu être créée (auquel cas `on_each` a déjà été notifié pour
    chaque vidéo avec ce message).
    """
    urls = list(video_urls)
    if on_each is None:
        on_each = lambda *_: None  # noqa: E731

    try:
        import TikTokApi  # noqa: F401
    except ImportError:
        log.warning(_INSTALL_HINT)
        for url in urls:
            on_each(url, [], _INSTALL_HINT)
        return _INSTALL_HINT

    # Évite que les ResourceWarning de teardown Playwright/asyncio (proactor
    # Windows) polluent stderr en fin de run — purement cosmétique.
    _silence_unraisable()

    try:
        asyncio.run(_fetch_batch_async(urls, max_comments, on_each, ms_token, sleep_between))
        return None
    except Exception as exc:  # noqa: BLE001 — échec global (création de session, etc.)
        detail = _BOT_HINT if "empty response" in str(exc).lower() and not ms_token else str(exc)
        msg = f"Module commentaires en échec (session Playwright) : {detail}"
        log.warning(msg)
        for url in urls:
            on_each(url, [], msg)
        return msg


def fetch_comments(
    video_url: str, max_comments: int = 30, ms_token: str | None = None
) -> tuple[list[Comment], str | None]:
    """Variante mono-vidéo (rétro-compat) — réutilise le batch. Ne lève jamais.

    Renvoie `(comments, None)` en cas de succès, sinon `([], message)`.
    """
    captured: dict = {"comments": [], "err": None}

    def _on_each(_url, comments, err):
        captured["comments"] = comments
        captured["err"] = err

    global_err = fetch_comments_batch([video_url], max_comments, _on_each, ms_token)
    return captured["comments"], captured["err"] or global_err


def _silence_unraisable() -> None:
    """Ignore les ResourceWarning 'I/O operation on closed pipe' au GC (Windows)."""
    import sys
    import warnings

    warnings.filterwarnings("ignore", category=ResourceWarning)

    def _hook(unraisable):
        exc = getattr(unraisable, "exc_value", None)
        if isinstance(exc, ValueError) and "closed pipe" in str(exc):
            return
        sys.__unraisablehook__(unraisable)

    sys.unraisablehook = _hook
