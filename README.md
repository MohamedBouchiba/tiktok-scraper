# tiktok-scraper

Récupère un **profil TikTok** entier (`https://www.tiktok.com/@<username>`) et produit un **JSON structuré** : profil + toutes les vidéos avec description, date, vues, likes, partages, nombre de commentaires, musique, hashtags — et le fichier vidéo téléchargé. Le **texte des commentaires** est récupérable en option.

Le **cœur** repose entièrement sur [`yt-dlp`](https://github.com/yt-dlp/yt-dlp) : open source, **sans compte, sans clé API, sans proxy**. Le volet commentaires (optionnel) utilise [`TikTokApi`](https://github.com/davidteather/TikTok-Api) + Playwright et reste *best-effort* : s'il casse, le run principal aboutit quand même.

---

## Architecture

| Module             | Rôle |
|--------------------|------|
| `src/models.py`    | Modèles **pydantic v2** = le schéma JSON (fait foi). |
| `src/core.py`      | **yt-dlp** : liste les vidéos du profil, extrait les métadonnées, télécharge. |
| `src/normalize.py` | Mappe l'info-dict yt-dlp → modèles, **défensivement** (aucun champ obligatoire). |
| `src/comments.py`  | **TikTokApi** : commentaires (optionnel, isolé, best-effort). |
| `src/cli.py`       | Point d'entrée `argparse`. |

Le cœur (`core` + `normalize` + `models` + `cli`) ne dépend **que** de `yt-dlp` et `pydantic`. Le module `comments` n'est importé que si `--with-comments` est passé.

---

## Installation

Prérequis : **Python ≥ 3.11** et [`uv`](https://docs.astral.sh/uv/).

```bash
# Cœur seul (suffit pour profil + vidéos + métadonnées + download)
uv sync
```

Pour activer le **texte des commentaires** (optionnel) :

```bash
uv sync --extra comments
uv run playwright install chromium
```

---

## Usage

```bash
# Base — gratuit, sans compte : métadonnées + téléchargement des vidéos
uv run python -m src.cli "https://www.tiktok.com/@starter.network"

# Métadonnées seules, sans télécharger les vidéos (beaucoup plus rapide)
uv run python -m src.cli "https://www.tiktok.com/@starter.network" --no-media

# Avec le texte des commentaires (best-effort ; nécessite Playwright + un ms_token, voir plus bas)
uv run python -m src.cli "https://www.tiktok.com/@starter.network" --with-comments --comments-cookies-from-browser chrome

# Limiter le nombre de vidéos (pratique pour tester)
uv run python -m src.cli "https://www.tiktok.com/@starter.network" --no-media --max-videos 5
```

### Arguments

| Argument                  | Défaut     | Description |
|---------------------------|------------|-------------|
| `url` (positionnel)       | —          | URL de profil, `@username` ou `username`. |
| `--no-media`              | off        | Ne pas télécharger les vidéos (métadonnées seules). |
| `--with-comments`         | off        | Récupérer le texte des commentaires (Playwright requis). |
| `--max-videos N`          | toutes     | Limiter aux N premières vidéos. |
| `--max-comments N`        | 30         | Commentaires max par vidéo. |
| `--output-dir DIR`        | `output`   | Dossier de sortie. |
| `--cookies-from-browser B`| —          | Contournement du mur d'auth yt-dlp (voir ci-dessous). |
| `--ms-token TOKEN`        | —          | Cookie `msToken` de TikTok pour débloquer les commentaires (voir ci-dessous). |
| `--comments-cookies-from-browser B` | — | Extrait automatiquement le `msToken` depuis un navigateur (chrome, edge, firefox…). |

### Sortie

```
output/<username>/
├── <username>.json     # le JSON structuré (schéma ci-dessous)
├── media/<id>.mp4      # vidéos téléchargées (sauf --no-media)
└── run.log             # progression, vidéos traitées, erreurs
```

Relancer la commande **écrase** proprement le JSON et **réutilise** les médias déjà téléchargés (idempotent, pas de doublon).

---

## Schéma JSON

```jsonc
{
  "profile": {
    "username": "starter.network",
    "profile_url": "https://www.tiktok.com/@starter.network",
    "user_id": "string | null",
    "nickname": "string | null",
    "signature": "string | null",
    "verified": false,
    "followers": "int | null",
    "following": "int | null",         // non exposé par yt-dlp → souvent null
    "likes_total": "int | null",       // idem
    "video_count": "int | null",
    "avatar_url": "string | null",
    "scraped_at": "2026-06-09T12:00:00+00:00"
  },
  "videos": [
    {
      "id": "string",
      "url": "string",
      "description": "string | null",
      "created_at": "ISO-8601 | null",
      "duration_seconds": "int | null",
      "views": "int | null",
      "likes": "int | null",
      "comments_count": "int | null",
      "shares": "int | null",
      "hashtags": ["string"],
      "mentions": ["string"],
      "music": { "title": "string | null", "author": "string | null", "url": "string | null" },
      "cover_url": "string | null",
      "local_path": "string | null",
      "comments": []                   // rempli seulement avec --with-comments
    }
  ],
  "meta": {
    "total_videos": 0,
    "comments_enabled": false,
    "ytdlp_version": "string",
    "run_started_at": "ISO-8601",
    "run_finished_at": "ISO-8601",
    "errors": ["string"]
  }
}
```

Toutes les dates sont en **ISO-8601 UTC**. Un champ manquant vaut `null` (jamais omis). Une vidéo en échec n'interrompt pas le reste : l'erreur va dans `meta.errors`.

---

## Commentaires (`--with-comments`) — best-effort

Le texte des commentaires passe par `TikTokApi` + Playwright. **TikTok détecte agressivement
les navigateurs automatisés** : sans jeton de session, l'API renvoie une réponse vide
(« detecting you're a bot »). Pour récupérer réellement les commentaires, fournissez un
**`msToken`** — un cookie présent dans n'importe quel navigateur ayant visité `tiktok.com` :

```bash
# Le plus simple : laisser l'outil lire le cookie msToken de votre navigateur
uv run python -m src.cli "https://www.tiktok.com/@starter.network" \
    --no-media --with-comments --comments-cookies-from-browser chrome

# Ou coller le jeton manuellement (DevTools → Application → Cookies → tiktok.com → msToken)
uv run python -m src.cli "https://www.tiktok.com/@starter.network" \
    --no-media --with-comments --ms-token "PASTE_LE_MSTOKEN_ICI"
```

Le scraper essaie plusieurs stratégies de navigateur (chromium headless → webkit headless →
webkit fenêtré) et réutilise **une seule** session pour toutes les vidéos. Si rien n'aboutit
(TikTok a changé, IP bloquée, pas de `msToken`), le run **se termine quand même** avec toutes
les métadonnées, `comments: []`, et l'erreur consignée dans `meta.errors` + `run.log`. Le JSON
est **sauvegardé de façon incrémentale**, donc un run long n'est jamais perdu.

> Volet fragile par nature : TikTok modifie régulièrement son site, ce module peut casser sans
> préavis. Le cœur (métadonnées + vidéos via yt-dlp) reste, lui, parfaitement fiable.

### Couverture des commentaires & passes multiples (accumulation)

Un `msToken` **gratuit et statique** s'épuise vite : TikTok rate-limite après ~**40 vidéos**, puis
renvoie « empty response » en boucle. Le scraper **s'arrête alors automatiquement** (après 15 échecs
consécutifs) pour ne pas gâcher de temps, et marque les vidéos restantes en erreur.

Pour couvrir un gros compte, les commentaires sont **idempotents et cumulatifs** : à chaque
relance avec `--with-comments`, les commentaires déjà récupérés sont **conservés** et seules les
vidéos encore vides sont retentées. Il suffit donc de **rejouer la commande avec un `msToken`
frais** (rafraîchir la page TikTok regénère le cookie) autant de fois que nécessaire :

```bash
# Passe 1, 2, 3… : chaque run ajoute ~40 vidéos, sans refaire celles déjà couvertes
uv run python -m src.cli "<url>" --no-media --with-comments --max-comments 50 --ms-token "<NOUVEAU_TOKEN>"
```

Couverture complète d'un compte de plusieurs centaines de vidéos = quelques passes successives.
Sans cette contrainte (token rotatif / proxy résidentiel), impossible de tout récupérer d'un coup
en mode gratuit.

## Combien de vidéos ? (limite de pagination)

Sans connexion, le listing web de TikTok ne pagine pas l'intégralité d'un gros compte : yt-dlp
peut n'énumérer qu'une **partie** des vidéos (`meta.total_videos` < `profile.video_count`). Pour
aller plus loin, fournissez une session via `--cookies-from-browser`.

## Mur d'authentification / blocage IP

Si TikTok renvoie un mur d'auth (réponse vide, profil « introuvable »), yt-dlp peut réutiliser les cookies d'un navigateur **déjà connecté** :

```bash
uv run python -m src.cli "https://www.tiktok.com/@starter.network" --cookies-from-browser chrome
```

Navigateurs supportés : `chrome`, `edge`, `firefox`, `brave`, `chromium`, `safari`… Cette option n'est **pas** activée par défaut : le cœur fonctionne sans.

---

## Coût — 100 % gratuit

Ce projet est **entièrement gratuit et sans inscription** : `yt-dlp` est open source et n'exige ni compte, ni clé API, ni proxy. Le module commentaires (`TikTokApi` + Playwright) est gratuit lui aussi. **Aucune carte bancaire, aucun service tiers payant.**

---

## Conformité

- Les données récupérées (descriptions, commentaires) contiennent des **données personnelles de tiers**. En contexte UE : définissez une **finalité légitime**, une **base légale**, et une **durée de conservation limitée** (RGPD). Ne rediffusez pas ces données.
- Le scraping reste **contraire aux conditions d'utilisation de TikTok** ; un usage trop intensif depuis une même IP peut entraîner un **blocage temporaire** — gardez des délais (le scraper attend ~1,5 s entre vidéos) et un volume raisonnable.
- Pour une seule page consultée ponctuellement à débit modéré, le risque pratique est faible, mais **la responsabilité de l'usage des données vous incombe**.

---

## Tests

```bash
uv run pytest -q
```

`tests/test_normalize.py` vérifie que la normalisation est robuste aux champs manquants, incohérents ou absents (elle ne lève jamais).
