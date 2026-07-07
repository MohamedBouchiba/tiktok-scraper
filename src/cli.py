"""Point d'entrée CLI (argparse — stdlib uniquement, aucune dépendance hors cœur).

Usage :
    uv run python -m src.cli "https://www.tiktok.com/@starter.network"
    uv run python -m src.cli "https://www.tiktok.com/@starter.network" --no-media
    uv run python -m src.cli "https://www.tiktok.com/@starter.network" --with-comments
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from .core import CoreConfig, TikTokCore, parse_username, ytdlp_version
from .models import Comment, Meta, ScrapeResult

log = logging.getLogger("ttscraper")


def _reconfigure_utf8() -> None:
    """La console Windows (cp1252) plante sur les emojis : on force l'UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass


def _setup_logging(profile_dir: Path) -> None:
    profile_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("ttscraper")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%dT%H:%M:%S%z")

    file_handler = logging.FileHandler(profile_dir / "run.log", encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    console = logging.StreamHandler(sys.stderr)
    console.setLevel(logging.INFO)
    console.setFormatter(fmt)
    logger.addHandler(console)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tiktok-scraper",
        description="Scrape un profil TikTok → JSON structuré (cœur gratuit basé yt-dlp).",
    )
    p.add_argument("url", help="URL de profil TikTok (ou @username / username).")
    p.add_argument("--no-media", action="store_true", help="Ne pas télécharger les vidéos (plus rapide).")
    p.add_argument(
        "--with-comments",
        action="store_true",
        help="Récupérer le texte des commentaires (best-effort, nécessite Playwright).",
    )
    p.add_argument("--max-videos", type=int, default=None, metavar="N", help="Limiter au N premières vidéos.")
    p.add_argument("--max-comments", type=int, default=30, metavar="N", help="Commentaires max par vidéo.")
    p.add_argument("--output-dir", type=Path, default=Path("output"), help="Dossier de sortie (défaut: output).")
    p.add_argument(
        "--cookies-from-browser",
        default=None,
        metavar="BROWSER",
        help="Contournement mur d'auth : réutiliser les cookies d'un navigateur (chrome, edge, firefox…).",
    )
    p.add_argument(
        "--ms-token",
        default=None,
        metavar="TOKEN",
        help="Cookie `msToken` de tiktok.com (contourne la détection bot pour les commentaires).",
    )
    p.add_argument(
        "--comments-cookies-from-browser",
        default=None,
        metavar="BROWSER",
        help="Extrait automatiquement le ms_token des commentaires depuis un navigateur (chrome, edge…).",
    )
    p.add_argument(
        "--comments-only",
        action="store_true",
        help="Relancer SEULEMENT les commentaires sur un JSON déjà produit (pas de re-scrape métadonnées).",
    )
    return p


def _enrich_with_comments(
    result: ScrapeResult, max_comments: int, json_path: Path, ms_token: str | None
) -> None:
    """Enrichit chaque vidéo avec ses commentaires via UNE session Playwright.

    Isolé : jamais fatal. Sauvegarde incrémentale toutes les ~10 vidéos.
    """
    from . import comments as comments_mod  # import tardif (volet optionnel)

    # Idempotence : les commentaires déjà présents (réappliqués depuis un JSON
    # antérieur AVANT la passe métadonnées) sont conservés ; on ne récupère QUE
    # les vidéos encore vides → un nouveau passage (msToken frais) accumule.
    todo = [v for v in result.videos if not v.comments]
    log.info(
        "Commentaires : %d/%d vidéo(s) déjà couvertes, %d à récupérer.",
        len(result.videos) - len(todo), len(result.videos), len(todo),
    )
    if not todo:
        return

    by_url = {v.url: v for v in todo}
    seen_errors: set[str] = set()
    counter = {"done": 0}

    def on_each(url: str, fetched: list, err: str | None) -> None:
        counter["done"] += 1
        if err and err not in seen_errors:  # éviter de noyer meta.errors de doublons
            seen_errors.add(err)
            result.meta.errors.append(err)
        video = by_url.get(url)
        if video is not None and fetched:
            video.comments = fetched
            log.info("Vidéo %s : %d commentaire(s).", video.id, len(fetched))
        if counter["done"] % 10 == 0:
            result.meta.run_finished_at = datetime.now(timezone.utc)
            _write_output(result, json_path)

    comments_mod.fetch_comments_batch(
        [v.url for v in todo],
        max_comments=max_comments,
        on_each=on_each,
        ms_token=ms_token,
    )


def _load_existing_comments(json_path: Path) -> dict:
    """Charge `{video_id: [Comment]}` depuis un JSON antérieur (commentaires non vides)."""
    if not json_path.exists():
        return {}
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    out: dict = {}
    for v in data.get("videos", []):
        cmts = v.get("comments") or []
        if cmts:
            try:
                out[v.get("id")] = [Comment.model_validate(c) for c in cmts]
            except Exception:  # noqa: BLE001 — un JSON ancien malformé ne doit pas bloquer
                continue
    return out


def _resolve_ms_token(args) -> str | None:
    """ms_token explicite (`--ms-token`) ou extrait du navigateur, sinon None."""
    if args.ms_token:
        return args.ms_token
    if args.comments_cookies_from_browser:
        from .comments import ms_token_from_browser

        return ms_token_from_browser(args.comments_cookies_from_browser)
    return None


def _run_comments_only(args, json_path: Path, profile_dir: Path) -> int:
    """Charge un JSON existant et ne (re)lance QUE la passe commentaires (cumulatif)."""
    if not json_path.exists():
        print(f"Erreur : aucun JSON existant à {json_path} pour --comments-only.", file=sys.stderr)
        return 2
    try:
        result = ScrapeResult.model_validate_json(json_path.read_text(encoding="utf-8"))
    except (ValidationError, OSError, ValueError) as exc:
        print(f"Erreur : JSON existant illisible ({exc}).", file=sys.stderr)
        return 2

    result.meta.comments_enabled = True
    result.meta.errors = []  # on repart propre pour cette passe
    log.info("=== Passe commentaires seule sur %d vidéo(s) ===", len(result.videos))
    _enrich_with_comments(result, args.max_comments, json_path, _resolve_ms_token(args))
    result.meta.run_finished_at = datetime.now(timezone.utc)
    _write_output(result, json_path)

    n_done = sum(1 for v in result.videos if v.comments)
    print(
        f"OK : commentaires sur {n_done}/{len(result.videos)} vidéo(s) -> {json_path}"
        + (f"  ({len(result.meta.errors)} erreur(s), voir {profile_dir / 'run.log'})" if result.meta.errors else ""),
        file=sys.stderr,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    _reconfigure_utf8()
    args = _build_parser().parse_args(argv)

    try:
        username = parse_username(args.url)
    except ValueError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 2

    profile_dir = args.output_dir / username
    _setup_logging(profile_dir)

    run_started = datetime.now(timezone.utc)
    log.info("=== Démarrage du scrape : %s ===", username)

    cfg = CoreConfig(
        output_dir=args.output_dir,
        download_media=not args.no_media,
        max_videos=args.max_videos,
        cookies_from_browser=args.cookies_from_browser,
    )

    json_path = profile_dir / f"{username}.json"
    ver = ytdlp_version()

    # Passe commentaires SEULE sur un JSON déjà produit (pas de re-scrape métadonnées).
    if args.comments_only:
        return _run_comments_only(args, json_path, profile_dir)

    # Capturer les commentaires d'un run antérieur AVANT que la passe métadonnées
    # n'écrase le JSON (idempotence/accumulation des commentaires entre passages).
    prior_comments = _load_existing_comments(json_path) if args.with_comments else {}

    # Checkpoint : réécrit le JSON partiel toutes les ~25 vidéos pendant la passe
    # métadonnées, pour ne rien perdre sur un run long (~375 vidéos).
    cp = {"n": 0}

    def on_progress(profile, videos, errors) -> None:
        cp["n"] += 1
        if cp["n"] % 25 != 0:
            return
        partial = ScrapeResult(
            profile=profile,
            videos=list(videos),
            meta=Meta(
                total_videos=len(videos),
                comments_enabled=args.with_comments,
                ytdlp_version=ver,
                run_started_at=run_started,
                run_finished_at=datetime.now(timezone.utc),
                errors=list(errors),
            ),
        )
        _write_output(partial, json_path)
        log.info("Checkpoint : %d vidéo(s) écrite(s).", len(videos))

    core = TikTokCore(cfg)
    core_result = core.run(args.url, on_progress=on_progress)

    result = ScrapeResult(
        profile=core_result.profile,
        videos=core_result.videos,
        meta=Meta(
            total_videos=len(core_result.videos),
            comments_enabled=args.with_comments,
            ytdlp_version=ver,
            run_started_at=run_started,
            run_finished_at=datetime.now(timezone.utc),
            errors=list(core_result.errors),
        ),
    )
    # Réappliquer les commentaires déjà collectés lors d'un run précédent.
    if prior_comments:
        applied = 0
        for v in result.videos:
            if prior_comments.get(v.id):
                v.comments = prior_comments[v.id]
                applied += 1
        log.info("Commentaires réappliqués depuis le run précédent : %d vidéo(s).", applied)
    _write_output(result, json_path)  # JSON métadonnées complet avant les commentaires

    if args.with_comments:
        log.info("Récupération des commentaires (best-effort, session Playwright unique)…")
        _enrich_with_comments(result, args.max_comments, json_path, _resolve_ms_token(args))
        result.meta.run_finished_at = datetime.now(timezone.utc)
        _write_output(result, json_path)

    n_err = len(result.meta.errors)
    print(
        f"OK : {result.meta.total_videos} vidéo(s) -> {json_path}"
        + (f"  ({n_err} erreur(s), voir {profile_dir / 'run.log'})" if n_err else ""),
        file=sys.stderr,
    )
    return 0


def _write_output(result: ScrapeResult, json_path: Path) -> None:
    """Validation pydantic finale puis écriture. En cas d'échec : dump *.raw.json."""
    try:
        # Re-valider via le modèle racine (garantit la conformité au schéma).
        validated = ScrapeResult.model_validate(result.model_dump())
        payload = validated.model_dump(mode="json")  # sans exclude_none → null jamais omis
    except ValidationError as exc:
        raw_path = json_path.with_suffix(".raw.json")
        raw_path.write_text(
            json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        log.error("Validation pydantic échouée — dump de debug : %s\n%s", raw_path, exc)
        return

    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("JSON écrit : %s", json_path)


if __name__ == "__main__":
    raise SystemExit(main())
