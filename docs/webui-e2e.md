# Smoke test E2E de la webui (Playwright)

Test de fumée navigateur : **import d'un fichier → liste / vue pipeline → export
et téléchargement de l'artefact**. Il vérifie que l'interface se pilote de bout en
bout sans backend, sans base de production et sans appel LLM.

## Principe

- Le test lance le serveur de développement Vite avec une configuration dédiée
  (`webui/e2e/vite.config.e2e.ts`) sur `127.0.0.1:4173`. Cette configuration
  reprend React, Tailwind et l'alias des bundles de langue, mais **n'a aucun
  proxy `/api`** : un appel API qui échapperait aux mocks ne peut pas atteindre
  un backend réel.
- Tous les appels `/api/**` sont interceptés par Playwright (`webui/e2e/apiMock.ts`)
  et servis avec un jeu de données synthétique déterministe.
- Le test bloque aussi toute requête HTTP(S) hors `127.0.0.1` / `localhost`.
- Aucun backend n'est démarré, aucune base n'est ouverte et aucun appel LLM
  (payant ou non) n'est émis. Un endpoint non prévu est enregistré puis fait
  échouer le test : il ne peut donc pas contacter un service réel par
  inadvertance.
- La fixture source est `webui/e2e/fixtures/smoke-book.txt` : un texte
  synthétique de deux chapitres, sans contenu d'une œuvre réelle.

Fichiers :

- `webui/playwright.config.ts` — configuration (Chromium, 1 worker, port dédié).
- `webui/e2e/vite.config.e2e.ts` — configuration Vite de test, sans proxy `/api`.
- `webui/e2e/webui-smoke.spec.ts` — scénario import → liste/pipeline → export.
- `webui/e2e/apiMock.ts` — mocks API, données de test et garde-fou d'endpoint.
- `webui/e2e/fixtures/smoke-book.txt` — fixture TXT synthétique.

## Prérequis sur `ai`

Node.js et npm ne sont pas dans le `PATH` par défaut ; utiliser l'installation
déjà provisionnée :

```bash
export PATH="<remote-workspace>/nodejs/bin:$PATH"
node --version   # >= 20
npm --version
```

Le navigateur Chromium de Playwright doit être installé une fois :

```bash
cd webui
npm run e2e:install
# équivalent : npx playwright install chromium
```

Le téléchargement du navigateur se fait dans `~/.cache/ms-playwright`. Si
l'installation du navigateur est bloquée (réseau, permissions), le test ne peut
pas démarrer : rapporter le blocage exact plutôt que de le contourner.

## Commandes exactes

Depuis `webui/` sur `ai` :

```bash
export PATH="<remote-workspace>/nodejs/bin:$PATH"
npm ci --no-audit --no-fund
npm run build
npx playwright install chromium
npm run e2e
```

Exécution ciblée du seul smoke test :

```bash
npm run e2e -- e2e/webui-smoke.spec.ts
```

Exécution locale (poste de développement, mêmes commandes sans le `PATH` de
`ai`) :

```bash
cd webui
npm ci
npm run e2e:install
npm run e2e
```

## Ce que le test vérifie

1. Import : dépôt de `smoke-book.txt`, clic sur le bouton primaire d'import, et
   vérification que le corps multipart contient bien la partie fichier avec le
   nom `smoke-book.txt`. Le rapport d'import doit exposer le lien structurel vers
   l'œuvre.
2. Liste et pipeline : le mock renvoie une liste `/works` vide avant l'import,
   puis l'œuvre apparaît sur le tableau de bord ; la vue pipeline s'ouvre avec
   son titre et son onglet pipeline.
3. Export : aucun lien d'artefact avant le déclenchement ; après le clic sur le
   bouton primaire d'export, le lien de téléchargement apparaît et le fichier
   téléchargé est vérifié (`smoke-work.epub`).

Les sélecteurs sont structurels (`main h1`, `main a[href=...]`, bouton primaire
`bg-accent`, entrée de fichier) et ne dépendent ni du mode simple/technique ni
des libellés traduits.

## Dépannage

- **Port 4173 occupé** : le test échoue volontairement (`reuseExistingServer:
  false`). Libérer le port ; ne pas réutiliser un serveur existant.
- **Proxy `/api`** : ne pas lancer le test avec `npm run dev` seul ; Playwright
  utilise obligatoirement `e2e/vite.config.e2e.ts`, qui ne proxifie rien.
- **Chromium ne démarre pas (bibliothèques système manquantes)** : exécuter
  `npx playwright install --with-deps chromium` si `sudo` est autorisé. Sur `ai`,
  `sudo` n'est pas accordé au compte `<ai-user>` : dans ce cas, rapporter le
  blocage et les bibliothèques manquantes.
- **Trace d'échec** : conservée dans `webui/e2e/test-results/` (ignoré par Git).
  La relancer avec `npx playwright show-trace <fichier>.zip`.
