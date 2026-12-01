# Déploiement de la webui — reverse proxy et durcissement

Annexe du plan webui (W5) · 18 octobre 2026

## Topologie

```
Internet ──► reverse proxy (TLS, rate limiting, durcissement réseau)
                 │
                 └──► web:8000 (FastAPI : API + assets `webui/dist`)
                          │
                          └──► postgres (source de vérité) · temporal (traduction durable)
```

Répartition des responsabilités (plan webui §7) :

| Couche | Application (`factory/web/`) | Reverse proxy |
|---|---|---|
| HTTPS / TLS | cookies `Secure`, `SameSite=Lax` | ✓ |
| Rate limiting (login, API) | — | ✓ |
| Authentification | ✓ (argon2, sessions révocables) | — |
| Autorisation (rôles) | ✓ (par endpoint, matrice §5) | — |
| CSRF | ✓ (double-submit lié à la session) | — |
| Validation des entrées | ✓ (pydantic, bornes de taille, 413 au-delà de 64 KiB) | second rideau |
| En-têtes de sécurité | ✓ (CSP, `nosniff`, `Referrer-Policy`, `X-Frame-Options`, `Permissions-Policy`) | complément |
| Traçabilité | ✓ (`audit_log` + `llm_calls`) | logs d'accès |
| Secrets | `.env` hors dépôt | — |

## Démarrage

  ```bash
  docker compose up -d postgres
  uv run translate-factory migrate    # migrations PostgreSQL (idempotent)
  docker compose up -d web
  uv run translate-factory web-user admin --role admin --password <nouveau>
  ```

Le seed `admin`/`admin` n'est créé qu'au tout premier démarrage (aucun autre compte
par défaut) ; le changement de mot de passe est forcé à la première connexion.
`translate-factory web-user` (W5) crée ou met à jour des comptes hors UI
(seeds, migration de rôles, révocation de sessions en cas de réinitialisation).

## Exemple Caddy

```caddyfile
# /etc/caddy/Caddyfile
example.com {
    encode zstd gzip

    # Rate limiting en amont (login et API) — via `rate-limit` (Caddy ≥ 2.8) ou
    # un module externe ; complément de la validation applicative.
    @api path /api/*
    handle @api {
        reverse_proxy web:8000
    }

    handle {
        # SPA : assets servis par FastAPI (webui/dist) ; le proxy ne fait que
        # transmettre (TLS + compression ici).
        reverse_proxy web:8000
    }

    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Content-Type-Options "nosniff"
        Referrer-Policy "no-referrer"
        X-Frame-Options "DENY"
    }
}
```

## Exemple nginx

```nginx
server {
    listen 443 ssl http2;
    server_name example.com;

    ssl_certificate     /etc/ssl/certs/example.com.pem;
    ssl_certificate_key /etc/ssl/private/example.com.key;

    # Rate limiting : zone partagée, appliquée au login et à l'API.
    limit_req_zone $binary_remote_addr zone=api:10m rate=10r/s;

    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Referrer-Policy "no-referrer" always;
    add_header X-Frame-Options "DENY" always;

    client_max_body_size 64k;   # cohérent avec la borne applicative (413)

    location /api/ {
        limit_req zone=api burst=20 nodelay;
        proxy_pass         http://web:8000;
        proxy_set_header   Host $host;
        proxy_set_header   X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_buffering    off;   # requis pour le flux SSE (progression des jobs)
    }

    location / {
        proxy_pass       http://web:8000;
        proxy_set_header Host $host;
    }
}
```

## Langues de l'interface

L'interface est multilingue, **anglais par défaut**. Une langue = un fichier
JSON (`locales/<code>.json`, `FACTORY_LOCALES_DIR`, copié dans l'image) ;
l'anglais (`locales/en.json`) est la langue source.

- La liste des langues et la lecture des bundles sont **publiques** (l'écran de
  connexion choisit sa langue avant toute authentification) ; aucun secret n'y figure.
- Ajout d'une langue depuis **Système → langues de l'interface** (rôle éditeur+) :
  le bundle source est traduit par le modèle configuré (rôle `translator`),
  par lots, puis écrit dans `locales/<code>.json`. L'opération dure quelques
  minutes, coûte quelques appels au modèle (visibles dans le journal de coût)
  et reprend les appels déjà payés si elle est relancée. La suppression d'une
  langue générée est réservée à l'administrateur.
- Les bundles sont **lus/écrits** par le service `web` : le volume
  `locales/` doit donc être persistant si vous voulez conserver les langues
  ajoutées entre deux rebuilds de l'image (sinon elles sont écrites dans la
  couche conteneur et perdues au `--build`).

## Points de vigilance

- **LLM distant** : aucun composant LLM n'est opéré par ce projet ; la connexion aux
  API de modèles se configure **uniquement** dans la webui (écran « Modèles » :
  backends avec clés chiffrées en base, D-M29 — aucun fichier de configuration de
  modèles). La webui (**Audit → Configuration LLM**) affiche la conf résolue (clé
  masquée) et permet de **tester** chaque rôle par un appel minimal tracé ; la
  modification est un changement de configuration en base (journalisé, versionné).
- **SSE** (`/api/works/{id}/events`) : désactiver le buffering proxy (`proxy_buffering off`
  nginx ; Caddy le gère nativement) et ne pas poser de timeouts courts sur `/api/`.
- **Cookies** : `FACTORY_WEB_COOKIE_SECURE` est vrai par défaut — HTTPS obligatoire
  côté proxy ; en dev local (`translate-factory web` sur 127.0.0.1), les navigateurs
  acceptent `Secure` sur `localhost`.
- **Première connexion** : changer immédiatement `admin`/`admin`, puis désactiver ou
  supprimer tout compte de seed inutile (`/api/users` ou `web-user`).
- **Base** : en production, `translate-factory migrate` (équivalent `alembic upgrade head`,
  URL de `FACTORY_DB_URL`) avant le démarrage des services ; `web` et `worker` appliquent
  aussi les migrations à leur démarrage (idempotent, verrou advisory PostgreSQL) — une
  base en retard sur le code est mise à niveau, jamais source de 500. `ensure_schema`
  (create_all) n'est prévu que pour le dev SQLite ; après une mise à jour du code,
  redémarrer les services (`docker compose up -d --build`) suffit.
- **Variables `FACTORY_*`** : la configuration applicative (budget, timeouts,
  concurrence, passes du juge, logs...) vit dans `app_settings`, édités par la
  webui (écran « Modèles → Réglages », D-M23). Une variable d'environnement
  éventuelle ne vaut que comme **défaut de base** tant qu'aucun réglage n'est
  renseigné : `docker-compose.yml` propage encore explicitement des variables
  héritées (`FACTORY_LLM_BASE_URL` / `_API_KEY` / `_TIMEOUT`,
  `FACTORY_BUDGET_USD`, `FACTORY_LLM_MAX_CONCURRENCY`, `FACTORY_ARC_CONCURRENCY`,
  `FACTORY_LOG_LEVEL`...), mais la base prime toujours. En particulier, la
  connexion LLM ne se configure plus par ces variables : backends, modèles et
  rôles se règlent dans la webui (écran « Modèles », D-M29) ; les variables de
  connexion résiduelles ne servent que d'appel par défaut sans backend rattaché.
  Le fichier `.env` de l'hôte n'est **pas** injecté tel quel : toute nouvelle
  variable destinée à servir de défaut de base doit être ajoutée au bloc
  `environment` des services.
- **Logs** : `web`, `worker` et `migrate` branchent la racine `logging` sur la
  console standard (`factory/logging.py`, niveau `FACTORY_LOG_LEVEL`, `INFO` par
  défaut) et uvicorn tourne sans configuration propre (`log_config=None`) — avec
  `PYTHONUNBUFFERED=1`, `docker compose logs -f web worker` (ou
  `scripts/deploy.sh --logs`) montre les logs applicatifs, Temporal, alembic et
  l'accès HTTP au fil de l'eau.
