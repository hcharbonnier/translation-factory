# Smoke test E2E de la webui (Playwright)

Test de fumée navigateur : **import d'un fichier → liste / vue pipeline → export
et téléchargement de l'artefact**. Il vérifie que l'interface se pilote de bout en
bout sans backend, sans base de production et sans appel LLM.

## Principe

- Le test lance le serveur de développement Vite (`npm run dev`) sur
  `127.0.0.1:4173`.
- Tous les appels `/api/**` sont interceptés par Playwright (`webui/e2e/apiMock.ts`)
  et servis avec un jeu de données synthétique déterministe.
- Aucun backend n'est démarré, aucune base n'est ouverte et aucun appel LLM n'est
  émis. Un endpoint non prévu est enregistré puis fait échouer le test : il ne
  peut donc pas contacter un service réel par inadvertance.
- La fixture source est `webui/e2e/fixtures/smoke-book.txt` : un texte
  synthétique de deux chapitres, sans contenu d'une œuvre réelle.

Fichiers :

- `webui/playwright.config.ts` — configuration (Chromium, 1 worker, port dédié).
- `webui/e2e/webui-smoke.spec.ts` — scénario import → pipeline → export.
- `webui/e2e/apiMock.ts` — mocks API et données de test.
- `webui/e2e/fixtures/smoke-book.txt` — fixture TXT synthétique.

## Prérequis sur `ai`

Node.js et npm ne sont pas dans le `PATH` par défaut ; utiliser l'installation
déjà provisionnée :

```bash
export PATH=<remote-workspace>/nodejs/bin:$PATH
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
export PATH=<remote-workspace>/nodejs/bin:$PATH
npm install --no-audit --no-fund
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
npm install
npm run e2e:install
npm run e2e
```

## Ce que le test vérifie

1. Import : dépôt de `smoke-book.txt`, clic sur « Import the book », rapport
   d'import visible avec 2 chapitres.
2. Liste et pipeline : l'œuvre apparaît sur le tableau de bord, puis la vue
   pipeline s'ouvre avec son titre et ses onglets.
3. Export : clic sur « Run the export », puis téléchargement de l'artefact EPUB ;
   le nom de fichier téléchargé est vérifié.

## Dépannage

- **Port 4173 occupé** : le test échoue volontairement (`reuseExistingServer:
  false`). Libérer le port ; ne pas réutiliser un serveur existant.
- **Chromium ne démarre pas (bibliothèques système manquantes)** : exécuter
  `npx playwright install --with-deps chromium` si `sudo` est autorisé. Sur `ai`,
  `sudo` n'est pas accordé au compte `<ai-user>` : dans ce cas, rapporter le
  blocage et les bibliothèques manquantes.
- **Trace d'échec** : conservée dans `webui/e2e/test-results/` (ignoré par Git).
  La relancer avec `npx playwright show-trace <fichier>.zip`.
