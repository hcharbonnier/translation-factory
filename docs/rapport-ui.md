# Rapport — refonte UI/UX de la webui

Date : 22 octobre 2026 · Statut : **livré** · Périmètre : 100 % de `webui/src`, sans
perte de fonctionnalité · Références : `docs/plan-webui.md` (W1–W8), `AGENTS.md`
(invariants), `docs/CHECKLIST.md` (W9).

## 1. Demande

L'UI existante est jugée « trop brouillonne ». Exemple symptôme : sur la fiche
d'une œuvre, **statut du pipeline, commandes et jobs sont mélangés** — il faut une
**UI unifiée où l'avancement du pipeline est directement représenté avec le statut
des jobs**. Repenser 100 % de l'UI, sans perdre une fonctionnalité, et en livrer un
rapport.

## 2. Diagnostic UX de l'UI précédente

Relevé fait à partir du code (`webui/src` à la date du 21/10) et de l'inventaire
complet des fonctionnalités (chaque écran, contrôle, appel API, dialogue).

### 2.1 Problèmes structurels

| # | Problème | Conséquence |
|---|---|---|
| D1 | **Deux systèmes visuels parallèles** : chaque page déclarait ses propres constantes `BTN` / `INPUT` / `statusClass`, ses propres ombres et ses paires `dark:` copiées à la main | Densités, rayons, couleurs d'état incohérents d'une page à l'autre ; dette de style croissante |
| D2 | **Fiche œuvre illisible** : une liste `<ol>` où chaque ligne mélange nom d'étape, badge de statut du job, barre de progression, erreur, résultat et 5 boutons contextuels, plus un tableau d'historique *en dehors* de toute étape, plus une grille d'options globale | L'utilisateur ne peut pas répondre à « où en est mon pipeline ? » d'un coup d'œil ; les commandes ne sont pas lisibles comme des conséquences de l'état |
| D3 | **Navigation par boutons** : les 6 liens de la fiche œuvre (lexique, relecture, audit, évaluation, export, provenance) étaient des boutons empilés dans l'en-tête ; chaque sous-page renvoyait par un lien « retour » | Aucun repère de position, double chemin mental, en-tête qui change de forme à chaque page |
| D4 | **En-tête global plat** : une barre supérieure unique (marque + 5 entrées + user + langue + 2 toggles + logout) sans regroupement | Hiérarchie plate, place gaspillée, contrôles de préférence mélangés à la navigation |
| D5 | **Densité inégale** : tableaux nus sans cartes, encarts d'aide colorés partout, tuiles de stats artisanales, dates formatées en `fr-FR` en dur | Sensation de « brouillon » : chaque écran ajoute son propre vocabulaire visuel |
| D6 | **Divulgation absente** : options avancées et historique complet affichés au même niveau que l'action principale | Bruit visuel permanent, même pour l'utilisateur qui n'en a pas besoin |

### 2.2 Ce qui était bon et a été conservé

- Le modèle d'aide contextuelle (infobulles épinglables, champs expliqués, dialogues
  à conséquences, mode « mots simples ») — excellent et unique.
- La couche de données : TanStack Query, SSE par œuvre, verrou de conflits calculé
  côté serveur, invalidation explicite.
- La couleur d'état sémantique (vert/bleu/ambre/rouge) — reprise, mais déclinée en
  jetons.

## 3. Principes de conception (décisions D-U1 → D-U8)

- **D-U1 — Un seul vocabulaire visuel.** Tout passe par des jetons CSS
  (`--color-*`, `--radius-*`, `--shadow-*` dans `styles.css`) et un petit jeu de
  composants (`webui/src/ui.tsx`). Plus aucune paire `dark:` dans les pages : le
  thème sombre redéfinit uniquement les variables.
- **D-U2 — Le pipeline est l'objet principal.** Sur la fiche œuvre, une **étape du
  pipeline et le job qui l'exécute sont une seule entité visuelle** (carte). Le
  statut, la progression, l'erreur, le résultat, les commandes et l'historique de
  l'étape vivent sur la même carte. Le tableau de jobs global devient une disclosure
  secondaire.
- **D-U3 — Navigation persistante.** Rail latéral global (Works / Import / Guide /
  System / Accounts) + **barre d'onglets par œuvre** (Pipeline · Vocabulary · Review ·
  Audit · Evaluation · Export · Provenance) portée par un `WorkLayout` commun.
  Les liens « retour » disparaissent : la navigation est toujours visible.
- **D-U4 — Divulgation progressive.** L'essentiel à l'ouverture (état, action
  suivante) ; les options avancées, l'historique détaillé, les payloads LLM, les
  détails techniques dans des dépliants. Rien n'est supprimé, tout est à un clic.
- **D-U5 — Une action = un endroit.** Les options par étape sont sur la carte de
  l'étape (plus de grille d'options globale) ; l'enchaînement complet (« run
  everything ») a un bandeau dédié qui consomme ces mêmes options ; le cycle de vie
  (archiver / purger) est regroupé en bas de page.
- **D-U6 — L'état avant la commande.** Chaque carte porte une pastille d'état
  textuelle (jamais la couleur seule), un identifiant de job et ses horodatages ; les
  commandes sont contextuelles et n'apparaissent que dans les états où elles sont
  valides (identique au comportement précédent, mais lisible).
- **D-U7 — Hiérarchie typographique et rythme constants.** Échelle courte
  (11 → 20 px), page max 1180 px, cartes à rayon 12 px, contrôles à 8 px, pas
  d'ombres lourdes. Les identifiants techniques sont en mono, les métadonnées en
  `ink-mute`.
- **D-U8 — Accessibilité et i18n comme contraintes de design.** Libellés textuels
  sur chaque pastille, `aria-*` conservés (dialogues, onglets, barres de
  progression), focus visible en accent, dates formatées dans la **langue de
  l'interface** (le `fr-FR` en dur de l'ancienne UI est corrigé).

## 4. Architecture d'information

```
┌──────────┬──────────────────────────────────────────────────────┐
│ tf  logo │ bandeau : budget · langue · mode guidé · thème        │
│          ├──────────────────────────────────────────────────────┤
│ BIBLIOTHÈQUE                                                   │
│   Œuvres      ┌ fiche œuvre ──────────────────────────────┐    │
│   Import      │ Titre + badges · méta · onglets            │    │
│ RÉFÉRENCE     │  Pipeline | Lexique | Relecture | Audit |  │    │
│   Guide       │  Évaluation | Export | Provenance          │    │
│ EXPLOITATION  │  ── contenu de l'onglet ──                 │    │
│   Système     └────────────────────────────────────────────┘    │
│   Comptes                                                      │
│ ────────                                                       │
│ user · rôle · logout                                           │
└──────────┴──────────────────────────────────────────────────────┘
```

- **Shell** (`components/AppShell.tsx`) : rail de navigation groupé (libellés de
  section i18n), compte utilisateur en pied de rail, préférences (langue, mode
  guidé, thème) dans le bandeau — donc disponibles **partout**, y compris depuis
  les pages d'œuvre. Le bandeau « mot de passe par défaut » reste.
- **WorkLayout** (`components/WorkLayout.tsx`) : en-tête d'œuvre commun (titre,
  badge archivé, badge « N tâches en cours », méta : id, langues, chapitres,
  version de bible, coût) + la barre d'onglets. Il porte aussi l'abonnement SSE
  (`events.ts`) : **toutes** les pages d'œuvre sont maintenant rafraîchies en direct
  (auparavant : pipeline, évaluation, export seulement).
- **Tableau de bord** : les œuvres deviennent des **cartes** (titre, badges série,
  méta, barre de répartition des chapitres avec légende, tâches actives, encart
  « Suite »). La table à 7 colonnes est remplacée par une lecture en deux zones
  (œuvre / prochaine action).

## 5. La vue pipeline unifiée (réponse à la demande)

Ancienne ligne « étape » (mélange) :

```
| Ingestion   [terminé]  [barre…] [erreur…] [résultat…]    [Lancer][Redo][Pause]… |
```

Nouvelle carte d'étape :

```
┌──────────────────────────────────────────────────────────────────┐
│ ①  Import the text   ✓ terminé   #12 · 14:02 · admin    [Redo]  │
│    (explication courte en mode guidé)                            │
│    ▓▓▓▓▓▓▓░░░  phases — 214/214                                  │
│    [chapters: 214] [segments: 12 845]                            │
│    ▸ Options et exécutions précédentes                           │
└──────────────────────────────────────────────────────────────────┘
```

Concrètement :

1. **Rail d'étapes** numéroté, dans l'ordre du pipeline (ingest → prepass →
   translate → audit → bench → export) ; pastille de progression du rail (à faire /
   en cours / terminé / en échec) + pastille d'état textuelle du job.
2. **Une carte = une étape = son job courant** : statut, `#id`, début, déclencheur,
   barre de progression (phase, `current/total`, message), erreur, puces de
   résultat, et les **commandes contextuelles exactement conformes au comportement
   antérieur** (Lancer / Redo… / Pause / Stop / Resume / Force stop, « Ouvrir » pour
   le banc d'essai qui navigue vers l'évaluation, désactivation si archivé).
3. **Dépliant par étape** : ses options avancées (concurrency/chapitres pour
   prepass, mode durable/force/chapitres pour translate, glossaire/répertoire pour
   export) + **ses exécutions précédentes** (mini-tableau avec statut, déclencheur,
   horodatages, résultat).
4. **Bandeau « enchaînement complet »** au-dessus du rail : explication
   (`work.pipeline_help`), progression du job `pipeline` en cours (phase = étape
   courante), Pause/Resume/Stop/Force stop, bouton principal « Run everything ».
   Les confirmations (5 conséquences + avertissement mode durable) sont inchangées.
5. **Synthèse des chapitres** (répartition ingested/translated/flagged/stale) en
   StatGrid : l'état global du travail, visible sans quitter la fiche.
6. **Historique global** (toutes étapes) dans un `Collapsible` en bas : le même
   tableau qu'avant (#, étape, statut, par qui, début, fin, résultat), mais
   secondaire.
7. **Cycle de vie** (archiver / purger + conséquences) dans un panneau dédié,
   sorti de la zone de travail.

## 6. Système de design

**Jetons** (`webui/src/styles.css`) : surfaces `canvas / surface / surface-2 /
surface-3`, traits `line / line-strong`, textes `ink / ink-soft / ink-mute`,
accent `accent / accent-soft / on-accent`, états `ok / run / warn / danger / idle`
(+ variantes `-soft`), rayons `card / control / pill`, ombres `card / pop`. Le
bloc `.dark` redéfinit les variables → thème sombre sans duplication de classes.

**Composants** (`webui/src/ui.tsx`) : `Button` (primary/secondary/ghost/danger/
quiet, `busy`), `buttonClass` pour les liens habillés bouton, `Panel`, `PageHeader`,
`StatusPill` (point + libellé), `Chip`, `Progress`, `Field`/`TextInput`/`TextArea`/
`Select`/`Checkbox`, `Table`/`TH`/`TD`/`TR`/`TEmpty`, `Tabs`, `Stat`/`StatGrid`,
`EmptyState`, `Collapsible`, `Disclosure`, `Toolbar`, `KeyValue`.

**Couche d'aide** (`help/index.tsx`) : API inchangée (`HelpTip`, `Term`,
`HelpField`, `HelpNote`, `ErrorNote`, `useConfirm`, `usePrompt`), habillage
reporté sur les jetons (popovers, dialogues, encarts).

**Préférences** : thème (localStorage + compte, script `theme-boot.js` conservé),
mode guidé, langue — comportement identique, présentation unifiée.

## 7. Écran par écran

| Écran | Changement |
|---|---|
| Connexion | Carte centrée avec marque, champs typés, erreur en encart tokenisé |
| Tableau de bord | Cartes d'œuvre + barre de répartition des chapitres + encart « Suite » conservé ; amorçage « premiers pas » inchangé (rehabillé) |
| Import | Formulaire structuré en 4 sections numérotées (fichier · langues/identité · règle de chapitrage + assistant · série), progression dans la ligne d'action, rapport en panneau avec tuiles + lien vers l'œuvre |
| **Fiche œuvre** | **Vue pipeline unifiée (§5)** |
| Lexique (bible) | Onglets internes (entités / matrice / relations / style) en `Tabs` soulignés ; table d'entités + éditeur en deux colonnes ; 5 familles conservées, relookées |
| Relecture | Sélecteur de chapitre dans l'en-tête du panneau ; lignes segment avec puces de version/modèle/statut ; édition en ligne et 4 commandes conservées |
| Audit | Campagne (lancement, résumé de boucle) + signalements en direct (gravité G-4) + rondes persistées (G-1) + coûts / config LLM avec test par rôle ; « corriger dans le lexique » en lien bouton |
| Évaluation | Contrôles du banc (échantillon, sondes, témoin) dans le corps, lancement dans l'en-tête ; 8 tuiles de résultat, extrapolation, sous-carte contamination, calibration + rapport |
| Export | Options + démarrage + zone de résultat (téléchargements EPUB/JSONL, compteurs, erreur) |
| Provenance | Runs + journal d'appels avec filtres, pagination et dépliage de payload (inchangés fonctionnellement) |
| Système | Santé, budget (jauge + pause/reprise/arrêt), langues d'interface (traduction LLM, ajout, suppression), sessions |
| Comptes | Création, rôle, actif, révocation, reset mot de passe, suppression — tous dialogues de conséquences conservés ; journal d'audit admin en lecture seule |
| Guide | Cartes de sujets relookées, recherche et ancres `#topic-…` conservées |

## 8. Parité fonctionnelle

Aucune fonctionnalité supprimée. Inventaire exhaustif (pages de l'interface, ~250 points
d'interaction) vérifié fichier par fichier. Seuls des **déplacements** et quelques
**corrections assumées** :

| Élément | Avant | Après |
|---|---|---|
| Options avancées des étapes | Grille globale repliée en haut de la fiche | Dépliant de **chaque** étape |
| Historique des jobs | Tableau en bas, toujours visible | Dépliant « Historique » (le contenu est identique) |
| Historique par étape | N'existait pas | Ajouté dans le dépliant de l'étape (pas de perte, un gain) |
| Commandes pipeline complet | 1ʳᵉ ligne de la liste d'étapes | Bandeau dédié avec progression |
| Archiver / purger | Boutons dans le bandeau « étapes » | Panneau « cycle de vie » en bas de page |
| Liens vers les pages d'œuvre | 6 boutons + « retour » | Barre d'onglets persistante |
| Budget | Badge sur 2 pages | Bandeau global (visible partout) |
| SSE temps réel | 3 pages | Toutes les pages d'œuvre (`WorkLayout`) |
| Dates (`toLocaleString("fr-FR")`) | Langue forcée | Langue de l'interface |
| Confirmations (lancement, reprise, arrêt externe, force stop, archive, purge, invalidation, budget stop, sessions, comptes, suppression de langue) | 11 dialogues | Inchangés (contenu + conséquences) |
| Verrouillage serveur des conflits (`/jobs/conflicts`, `stop_job_ids`) | — | Inchangé |

## 9. i18n

- Nouvelles clés dans `locales/parts/70-redesign.en.json` : 8 chaînes
  (`nav.section.*`, `work.tab.nav_aria`, `work.summary.active_jobs`,
  `work.details.*`, `work.lifecycle.*`, `dashboard.idle_jobs`) + 1 libellé
  (`work.tab.pipeline` : « Étapes » / « Pipeline » selon le mode guidé).
- Toutes les autres clés existantes sont réutilisées ; `npm run i18n:bundle`
  régénère `locales/en.json` (652 chaînes, 60 libellés, 111 sujets,
  liens d'aide vérifiés par `i18n:check`). Les autres langues sont générées
  à la demande.
- Audit automatique : chaque clé littérale `t()` / `label()` / `topic=` du front
  existe dans le bundle source (0 manquant).

## 10. Validation

- `npm run build` (i18n:bundle + `tsc --noEmit` + `vite build`) : **vert**.
- `pytest tests/web` : **128 tests verts** (contrats API et statique inchangés).
- Audit de clés i18n : 0 manquant.
- Synchronisation post-J8 (06/11) : audit G-1/G-4 (gravité, rondes persistées, lancement), réglages `audit_*`/`style_*` et journal d'audit admin ; `npm run build` et tests backend rejoués.
- Santé système (05/12, D-W5) : la page System affiche des états réels — DB par `SELECT 1`, Temporal par RPC de santé borné, chaque backend LLM par une sonde HTTP (toute réponse = joignable, échec transport = `down`, `not_configured` distinct). Le mono-conteneur sans Temporal affiche `down` au lieu d'un faux `ok` ; aide `sys.health` et carte-guide du rôle `namer` mises à jour dans le bundle anglais.
- Non-régression fonctionnelle : la logique applicative (mutations, payloads,
  confirmations, invalidations, polling d'import, SSE) n'a pas été modifiée — seuls
  le JSX et les classes ont bougé, hors déménagements listés §8.

## 11. Limites et suites possibles

- **Contraste/AA** : les jetons sont choisis pour un contraste lisible, mais un
  audit formel (axe DevTools, lecteurs d'écran) reste à faire sur les deux thèmes.
- **Responsive** : le rail passe en navigation horizontale sous `lg` ; les larges
  tableaux (provenance, journal) restent en défilement horizontal — un mode « liste »
  compacte serait un prochain pas.
- **Command palette / recherche globale d'œuvres** : non fait (hors périmètre
  « sans perdre de fonctionnalité »), mais le rail + les cartes y préparent le terrain.
- **Tests UI automatisés** : inexistants aujourd'hui (le build + `tsc` font foi) ;
  un smoke Playwright sur les 3 parcours clés (import → pipeline → export) est à
  envisager.
- **Chargement du bundle** : seul le bundle anglais est embarqué dans le chunk
  principal (> 500 kB) ; les autres langues sont générées à la demande et
  chargées depuis l'API.

## 12. Fichiers

- Nouveaux : `webui/src/ui.tsx`, `webui/src/styles.css` (jetons),
  `webui/src/components/WorkLayout.tsx`, `webui/src/components/BudgetBadge.tsx`,
  `webui/src/events.ts`, `locales/parts/70-redesign.en.json`.
- Réécrits : `components/AppShell.tsx`, `components/{Theme,SimpleMode}Toggle.tsx`,
  `help/index.tsx` (habillage), `pages/*` (composants de page), `App.tsx` (léger).
- Inchangés : `api.ts`, `auth.tsx`, `theme.ts`, `i18n/*`, `help/content.ts`,
  l'intégralité du backend.
