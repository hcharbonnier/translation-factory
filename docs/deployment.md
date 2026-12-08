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

L'interface est livrée **en anglais uniquement**. Une langue = un fichier
JSON (`locales/<code>.json`, `FACTORY_LOCALES_DIR`, copié dans l'image) ;
l'anglais (`locales/en.json`) est la langue source, seul bundle livré. Les
autres langues sont générées à la demande depuis l'écran Système.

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

## Sauvegarde et restauration de la base

PostgreSQL est la source de verite du pipeline. Les deux operations s'appuient
sur `pg_dump` / `pg_restore` (paquet `postgresql-client`) : pas de copie a chaud
des fichiers du serveur.

Utiliser un client de meme version majeure que le serveur. Un `pg_dump` 18
produit un `SET transaction_timeout` que PostgreSQL 16 refuse, ce qui fait
echouer la restauration (`--single-transaction` annule tout). Sur un serveur 16,
placer le client 16 en tete du `PATH` (par exemple
`export PATH=/usr/lib/postgresql/16/bin:$PATH`) ou installer
`postgresql-client-16` depuis le depot PGDG. Verifier avec `pg_dump --version`
avant le drill.

### Sauvegarde

```bash
# FACTORY_DB_URL, destination par defaut artifacts/backups
bash scripts/backup_db.sh

# Base et destination explicites
bash scripts/backup_db.sh --database-url "$FACTORY_DB_URL" --dest /srv/backups/factory

# Verification a blanc : chemin absolu et commande, sans creer ni ecrire
bash scripts/backup_db.sh --dest /srv/backups/factory --dry-run
```

Le dump est au format custom, horodate en UTC (`factory-YYYYmmddTHHMMSSZ.dump`),
et son chemin absolu est affiche en derniere ligne. Le script refuse d'ecraser
un fichier existant, cree le fichier avec `umask 077` et masque le mot de passe
de l'URL dans ses messages ; il echoue proprement si `pg_dump` est absent ou si
le dump rate.

Programmation quotidienne par timer systemd (recommandee : le secret reste dans
un fichier d'environnement hors depot). Les unites pretes a l'emploi sont dans le
depot :

- `deploy/factory-backup.service` : execute `scripts/backup_db.sh` depuis
  `FACTORY_BACKUP_REPO_DIR` (defaut `/opt/translation-factory`) et ecrit dans
  `FACTORY_BACKUP_DEST` (defaut `/srv/backups/factory`) ; `FACTORY_DB_URL` est
  lu dans `/etc/factory/backup.env` (URL libpq `postgresql://...`, sans suffixe
  SQLAlchemy `+psycopg`) et n'apparait ni dans l'unite ni dans les journaux (le
  script masque le mot de passe) ;
- `deploy/factory-backup.timer` : tous les jours a 03:17 UTC, avec
  `Persistent=true` (rattrapage apres arret) et un delai aleatoire ;
- `deploy/README.md` : installation, verification et rappel de retention.

Installation : copier les deux unites dans `/etc/systemd/system/`, creer le
compte systeme `factory` (ou ajuster `User=` dans le service), creer le
repertoire de destination en 0700 pour ce compte, creer
`/etc/factory/backup.env` en mode 0600 contenant `FACTORY_DB_URL`, puis :

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now factory-backup.timer
```

Verification : `systemctl list-timers factory-backup.timer`, puis
`sudo systemctl start factory-backup.service` et
`journalctl -u factory-backup.service`.

Equivalent cron (l'environnement est source avec `set -a` pour exporter les
variables vers le script, jamais recopie dans la crontab) :

```cron
17 3 * * * set -a; . /etc/translation-factory/env; set +a; cd /opt/translation-factory && bash scripts/backup_db.sh --dest /srv/backups/factory >>/var/log/factory-backup.log 2>&1
```

Retention : garder par exemple 14 sauvegardes quotidiennes et 6 a 12
mensuelles, avec une copie hors site. Les dumps contiennent toute la base (dont
les cles LLM chiffrees) : permissions 0600, repertoire non servi et jamais
commite (`artifacts/` et `*.dump` sont deja ignores). Purge type :

```bash
find /srv/backups/factory -maxdepth 1 -name 'factory-*.dump' -mtime +30 -delete
```

La retention et l'integrite se verifient par un exercice de restauration, pas
seulement par la presence des fichiers.

### Restauration et exercice de reprise

```bash
bash scripts/restore_db.sh /srv/backups/factory/factory-20261201T031700Z.dump \
  --target-url "$DRILL_DB_URL"
```

La cible est obligatoire et doit deja exister. Le script refuse de restaurer
dans une base dont les tables coeur (`works`, `arcs`, `chapters`, `segments`,
`entities`) sont non vides ou dont le schema coeur est incomplet, sauf avec
`--force` (qui ajoute `--clean --if-exists`). L'archive est validee avant tout
acces en ecriture ; la restauration est atomique (`--single-transaction`) et
ignore proprietaires et privileges du dump.

Exercice de reprise sur une base jetable :

Verification du 02/12/2026 : l'exercice a ete execute sur une instance PostgreSQL 16 jetable
(image `postgres:16-alpine`, supprimee ensuite). L'hote doit fournir `postgresql-client`
(`pg_dump`/`pg_restore`/`psql`) ou, a defaut, les scripts s'executent via une enveloppe
`docker exec` dans un conteneur PostgreSQL (memes binaires) -- c'est ce shim qui a servi sur
l'hote `ai`, qui n'a pas de client PostgreSQL systeme.

1. Creer une base dediee sur une instance de test, jamais sur la production :
   `createdb --maintenance-db="$ADMIN_URL" factory_drill`.
2. Restaurer le dump le plus recent :
   `bash scripts/restore_db.sh <dump> --target-url "$DRILL_DB_URL"`.
3. Valider les volumes et les migrations :
   `psql "$DRILL_DB_URL" -c "SELECT count(*) FROM works;"` puis
   `psql "$DRILL_DB_URL" -c "SELECT version_num FROM alembic_version;"`.
4. Optionnellement, demarrer une instance applicative pointee sur cette base
   pour un controle de sante, puis supprimer la base jetable
   (`dropdb --dbname="$DRILL_DB_URL"`).
5. Consigner la date, le dump teste et le resultat ; refaire l'exercice a
   intervalle regulier et apres tout changement de version de PostgreSQL.

Checklist operateur pour chaque exercice :

- [ ] dump recent present, lisible et non vide ;
- [ ] base jetable creee sur une instance de test, URL cible distincte de la
      production ;
- [ ] restauration terminee sans erreur avec `--target-url` explicite ;
- [ ] comptages `works`, `chapters`, `segments` coherents avec la production ;
- [ ] `alembic_version` conforme a la version attendue ;
- [ ] base jetable supprimee ;
- [ ] date, dump teste et resultat consignes.

Secrets : `FACTORY_DB_URL` et les URL cible restent dans un fichier
d'environnement 0600 ou un coffre de secrets, jamais dans la crontab, un ticket
ou un log. Les scripts masquent systematiquement le mot de passe (`***`) avant
d'afficher une URL ; les dumps eux-memes restent sensibles.

## Santé des services (D-W5)

`GET /api/system/health` (écran **Système**) répond avec trois services et un
statut global `degraded` dès qu'un service n'est pas `ok` :

- **DB** : `SELECT 1` réel ; l'échec est rapporté avec un message court et sans
  secret.
- **Temporal** : RPC de santé du `WorkflowService`, client éphémère et timeout
  court (`TEMPORAL_PROBE_TIMEOUT_S`, 3 s). `factory web` construit **toujours** le
  pont Temporal réel, donc un serveur absent affiche `down`, jamais un faux `ok`.
- **LLM** : **une sonde HTTP par backend configuré**, pas par modèle, en
  parallèle et sans envoyer de secret. Toute réponse HTTP, y compris 401/403/404,
  prouve que l'API est joignable ; seuls DNS/TCP/TLS/timeout/transport valent
  `down`. Aucun backend configuré vaut `not_configured`, distinct de `down`. L'UI
  affiche le détail par backend (statut HTTP, latence, message court).

L'endpoint est **borné** et ne sonde pas en arrière-plan : il effectue ses sondes
à la demande, sans polling ni état persistant. Le **mode durable** exige
Temporal, un worker et une base partagée (voir `docker-compose.yml`) ; un
déploiement mono-conteneur sans Temporal reste utilisable en local, mais la santé
affiche honnêtement Temporal `down` (ce n'est pas une panne de la base ni du LLM).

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

## Identifiants par defaut (developpement uniquement)

Deux couples d'identifiants par defaut existent et sont reserves au
developpement local ; ils doivent etre changes dans tout deploiement reel :

- `admin` / `admin` : compte de seed de la webui. Le changer immediatement a la
  premiere connexion, puis desactiver ou supprimer tout compte de seed inutile
  (`/api/users` ou `web-user`).
- `factory` / `factory` : identifiants par defaut de la base de developpement.
  En production, utiliser un role et un mot de passe dedies, non triviaux, et
  restreindre les privileges au strict necessaire.

Ne jamais exposer un deploiement accessible avec ces valeurs par defaut.
