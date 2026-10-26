# Rapport de bug fixes — pipeline de traduction de la Webui

- **Date de l'analyse :** 26/10/2026
- **Date des correctifs :** 26/10/2026
- **Périmètre :** front React de la Webui, API FastAPI, `JobManager`, pipeline local de
  traduction, relecture, invalidation, export et workflows Temporal.
- **Méthode :** revue statique du code et des tests, puis correction complète avec
  tests de non-régression (§7).
- **Statut :** 15 anomalies identifiées — **15 corrigées**, chacune couverte par un
  test qui échoue sur le comportement décrit et passe après correction. Le plan de
  correction ci-dessous (priorités, critères) est conservé comme trace ; les
  correctifs appliqués sont résumés en §7.

---

## 1. Synthèse

| ID | Priorité | Anomalie | Impact principal |
|---|---|---|---|
| BF-01 | Élevée | La pause Temporal n'arrête pas la traduction | Appels LLM et facturation après une pause affichée |
| BF-02 | Élevée | Temporal ignore `only_chapters` et `force` | Traduction de toute l'œuvre ou force sans effet |
| BF-03 | Élevée | Une pré-passe partielle est prise pour une pré-passe complète | Traduction du corpus avec une bible incomplète |
| BF-04 | Élevée | Les re-traductions forcées sont publiées `accepted` sans QA | Contournement des contrôles et du routage éditorial |
| BF-05 | Élevée | Les verrous de jobs sont incomplets et non atomiques | Étapes dépendantes concurrentes, doubles exécutions |
| BF-06 | Élevée | La relecture contourne les gardes de l'orchestrateur | Écrasements concurrents, mutations sur œuvre archivée |
| BF-07 | Moyenne | Plusieurs étapes locales ne respectent pas la pause | Pause sans effet puis job marqué `done` |
| BF-08 | Moyenne | « Relancer » ignore les options actuellement affichées | Exécution avec d'anciens paramètres |
| BF-09 | Moyenne | `stopping` n'est pas considéré actif par l'archive et la purge | Mutation ou suppression pendant un arrêt externe |
| BF-10 | Moyenne | La QA n'est visible que sur le premier segment d'une fenêtre | QA absente de la relecture et jugements LLM supplémentaires |
| BF-11 | Moyenne | L'invalidation ne contrôle qu'un hash par chapitre | Segments obsolètes non détectés après re-traduction ciblée |
| BF-12 | Moyenne | L'édition de traduction n'a pas de contrôle de version | Perte de modifications et écrasement d'une version récente |
| BF-13 | Moyenne | La recommandation suivante propose l'export après un run partiel | Export présenté comme prochaine étape d'une œuvre incomplète |
| BF-14 | Moyenne | Un filtre de chapitres invalide élargit le run à toute l'œuvre | Coût et volume d'exécution non intentionnels |
| BF-15 | Moyenne | Le coût par œuvre omet plusieurs runs de production | Métriques et extrapolations sous-estimées |

### Invariants directement menacés

- **Invariant 2 — la bible décide avant la traduction :** BF-03 et BF-05.
- **Invariant 5 — QA en deux étages :** BF-04 et BF-10.
- **Invariant 6 — invalidation et idempotence :** BF-02, BF-05 et BF-11.
- **Invariant 9 — provenance et coût exploitables :** BF-12 et BF-15.

---

## 2. Anomalies à impact élevé

### BF-01 — La pause Temporal n'arrête pas la traduction

**Constat.** `JobManager.pause()` persiste le statut `paused` puis envoie le signal
Temporal. Le signal ne fait toutefois que positionner `BookWorkflow._paused`. La Webui
lance le workflow avec `gate=False` par défaut et la boucle ne consulte cet état que
lorsque `gate` est actif ou lors d'une pause budgétaire.

**Preuves :**

- `src/factory/orchestration/manager.py:241-267` — changement de statut et signal ;
- `src/factory/orchestration/temporal.py:104-115` — `gate` faux par défaut ;
- `src/factory/temporal/book_workflow.py:53-59` — signaux `pause`/`resume` ;
- `src/factory/temporal/book_workflow.py:115-133` — attente conditionnée par `gate` ou
  le budget.

**Impact.** L'UI affiche « en pause » alors que les arcs suivants continuent à être
traduits et facturés, jusqu'à la complétion du job.

**Lacune de test.** `test_temporal_pause_resume_stop_signals` utilise un
`FakeTemporal` et vérifie seulement l'émission des signaux, pas l'arrêt effectif des
activités (`tests/orchestration/test_manager.py:626-640`).

**Critère de correction.** Après une pause demandée depuis la Webui, aucun nouveau lot
d'arcs ne doit démarrer avant la reprise. Le statut persisté, les signaux et
l'avancement réel doivent rester cohérents.

**Test de non-régression.** Test Temporal réel avec plusieurs lots, `gate=False`, une
pause entre deux lots et une assertion sur l'absence de nouvelles activités avant
`resume`.

---

### BF-02 — Temporal ignore `only_chapters` et `force`

**Constat.** Les options sont lues uniquement par `run_translate_stage()` local. Quand
`params["temporal"]` est vrai, `JobManager` dérive vers `_run_temporal()` avant ce code.
Le workflow reçoit l'œuvre, tous ses arcs, la concurrence et `gate`, mais ni la liste de
chapitres ni l'indicateur de force.

**Preuves :**

- `src/factory/orchestration/stages.py:228-253` — options du chemin local ;
- `src/factory/orchestration/manager.py:138-145` — branche Temporal ;
- `src/factory/orchestration/temporal.py:104-115` — paramètres transmis au workflow ;
- `src/factory/orchestration/temporal.py:117-145` — construction de tous les arcs ;
- `webui/src/pages/WorkPage.tsx:347-355` — options effectivement proposées par l'UI.

**Impact.**

- une demande limitée au chapitre 2 peut traduire toute l'œuvre ;
- une re-traduction forcée devient une traduction idempotente classique et peut ne rien
  refaire ;
- le coût réel peut dépasser fortement le coût attendu.

**Critère de correction.** Le mode Temporal doit soit implémenter exactement la même
sémantique que le mode local pour ces options, soit refuser explicitement leur
combinaison. Aucun paramètre accepté par l'UI ne doit être ignoré silencieusement.

**Tests de non-régression.** Vérifier les activités réellement lancées avec
`only_chapters=[2]`, puis vérifier qu'un run `force=true` re-traduit effectivement les
chapitres demandés.

---

### BF-03 — Une pré-passe partielle est prise pour une pré-passe complète

**Constat.** `run_prepass_stage()` échantillonne l'œuvre avec `chapters`, puis gèle la
bible comme après une pré-passe complète. Le manifeste ne conserve pas la couverture de
chapitres. Le pipeline complet décide de sauter la pré-passe uniquement d'après
l'existence et la date d'un manifeste gelé.

**Preuves :**

- `src/factory/orchestration/stages.py:186-207` — échantillonnage avant la pré-passe ;
- `src/factory/prepass/pipeline.py:337-379` — gel sans information de couverture ;
- `src/factory/orchestration/manager.py:174-201` — critère `_prepass_frozen_after`.

**Scénario de reproduction.**

1. lancer une pré-passe pilote sur 20 chapitres ;
2. lancer ensuite le pipeline complet ;
3. la pré-passe complète est sautée ;
4. les autres chapitres sont traduits avec une bible construite sur les 20 premiers.

**Impact.** Terminologie, résumés et détection d'entités incomplets sur le reste de
l'œuvre, en contradiction avec l'invariant 2.

**Critère de correction.** Le gel et le critère « déjà fait » doivent distinguer une
pré-passe complète d'une pré-passe échantillonnée et vérifier que la couverture existante
suffit pour le run demandé.

**Test de non-régression.** Pré-passe sur un sous-ensemble d'une œuvre de plusieurs
chapitres, puis pipeline complet : la couverture manquante doit être extraite et la bible
complète gelée avant la traduction.

---

### BF-04 — Les re-traductions forcées sont publiées `accepted` sans QA

**Constat.** `retranslate_segments()` appelle `repair_window()` puis publie chaque
résultat avec `status="accepted"`. Il n'exécute ni les contrôles déterministes, ni le
juge, ni le routage `accepted/flagged`.

**Preuves :**

- `src/factory/translation/pipeline.py:1909-2072` — publication inconditionnelle ;
- `src/factory/orchestration/stages.py:242-253` — utilisation par le mode `force` ;
- `src/factory/web/routers/review.py:897-950` — utilisation par la relecture
  segment/chapitre.

**Impact.** Un texte qui aurait été signalé pour omission, résiduel du script source,
terme incorrect ou problème de fluidité est présenté comme accepté. Le résumé force en
outre `total_flagged=0`.

**Lacune de test.** Le test de re-traduction d'un segment attend actuellement un seul
appel LLM et un statut `accepted` (`tests/web/test_review.py:301-316`) ; il entérine donc
le contournement de la QA.

**Critère de correction.** Toute nouvelle traduction machine publiée doit traverser la
même QA et le même routage que la passe normale, quel que soit son point d'entrée.

**Test de non-régression.** Une re-traduction dont le juge remonte un problème bloquant
ou significatif doit produire les résultats QA attendus et un statut `flagged`, jamais un
`accepted` automatique.

---

### BF-05 — Les verrous de jobs sont incomplets et non atomiques

**Constat 1 — dépendances absentes.** Seuls les jobs de même étape et le pipeline complet
entrent en conflit. Une pré-passe peut donc tourner pendant une traduction et un export
pendant une traduction.

**Preuve :** `src/factory/orchestration/manager.py:83-90`.

**Constat 2 — vérification non atomique.** Le contrôle des jobs actifs puis l'insertion
du nouveau job sont deux opérations distinctes. Deux requêtes simultanées peuvent lire
l'absence de conflit avant le premier commit, puis insérer deux jobs incompatibles.
Aucune contrainte SQL ne protège cet invariant.

**Preuve :** `src/factory/orchestration/manager.py:124-169`.

**Impact.**

- traduction avec une bible en cours de modification ;
- export d'un état partiellement traduit présenté comme dernier export réussi ;
- doubles traductions et écrasements de lignes ouvertes, notamment avec deux onglets,
  deux clients ou CLI + Webui.

**Lacune de test.** Un test attend actuellement qu'une pré-passe et une traduction
puissent fonctionner ensemble (`tests/orchestration/test_manager.py:746-763`). Ce test
devra être aligné sur une matrice de conflits explicitement sûre.

**Critère de correction.** Définir les dépendances entre étapes et rendre l'acquisition
du verrou atomique entre processus. Les accès concurrents ne doivent pas reposer sur un
simple état en mémoire ou une séquence lecture/insertion non protégée.

**Tests de non-régression.**

- deux lancements simultanés de la même étape : un seul job accepté ;
- pré-passe + traduction et traduction + export : conflit ou isolation démontrée ;
- mêmes scénarios depuis deux managers/processus partageant la base.

---

### BF-06 — La relecture contourne les gardes de l'orchestrateur

**Constat.** La re-traduction d'un segment et celle d'un chapitre avec `force=true`
construisent directement une passerelle LLM et appellent `retranslate_segments()`. Ces
chemins ne passent pas par les gardes de `create_job()` et, pour le chemin forcé, pas par
`manager.start()`.

**Preuves :**

- `src/factory/web/routers/review.py:882-951` — chemins directs de re-traduction ;
- `src/factory/web/routers/works.py:34-44` — export direct sans contrôle d'archivage.

**Gardes manquantes.**

- présence d'une traduction ou d'un pipeline actif ;
- état `archived_at` de l'œuvre ;
- garde-fou opérateur de budget appliqué par `create_job()`.

**Impact.**

- écrasement de traductions pendant qu'un pipeline écrit ;
- appels LLM et mutations sur une œuvre archivée ;
- contournement de la pause budgétaire manuelle depuis la relecture.

**Critère de correction.** Centraliser les autorisations et gardes d'exécution afin que
tous les points d'entrée appliquent les mêmes règles, sans dépendre du bouton utilisé
dans l'UI.

**Tests de non-régression.**

- re-traduction pendant un pipeline actif : refus ou coordination explicite ;
- re-traduction et nouvel export sur œuvre archivée : refus ;
- re-traduction pendant une pause budgétaire opérateur : refus sans appel LLM.

---

## 3. Bugs d'état, de QA et de paramètres

### BF-07 — Plusieurs étapes locales ne respectent pas la pause

**Constat.** Seules la pré-passe et la traduction reçoivent réellement
`ctx.checkpoint`. Les stages ingestion, audit, export et bench n'en ont aucun. Après le
retour du runner, `_run_local()` marque systématiquement le job `done`.

**Preuves :**

- ingestion : `src/factory/orchestration/stages.py:137-165` ;
- audit : `src/factory/orchestration/stages.py:367-414` ;
- export : `src/factory/orchestration/stages.py:509-555` ;
- bench : `src/factory/orchestration/stages.py:622-650` ;
- passage à `done` : `src/factory/orchestration/manager.py:494-495`.

**Impact.** Une pause demandée pendant l'un de ces stages ne suspend pas son exécution
et peut simplement se terminer par `done`. Dans un pipeline complet, elle ne peut
éventuellement agir qu'au checkpoint de l'étape suivante.

**Critère de correction.** Chaque stage long doit offrir des points de pause/arrêt
coopératifs et la finalisation doit revérifier l'état demandé avant d'écrire `done`.

**Test de non-régression.** Pour chaque stage, bloquer une unité, demander la pause,
puis vérifier que la progression s'arrête à la frontière prévue et que la reprise ne
duplique aucun travail.

---

### BF-08 — « Relancer » ignore les options actuellement affichées

**Constat.** Quand le dernier job d'une étape est `done`, la Webui propose uniquement
`relaunch(job)`. Cette action appelle `/jobs/{id}/rerun`, qui recopie les anciens
`job.params`. Les champs pourtant éditables dans `stageOptions` ne sont pas envoyés.

**Preuves :**

- `webui/src/pages/WorkPage.tsx:635-650` — seule action proposée pour un job terminé ;
- `src/factory/orchestration/manager.py:353-374` — recopie des anciens paramètres.

**Scénario.** Après une traduction terminée, cocher « forcer » et choisir le chapitre 2,
puis cliquer sur « Relancer », rejoue les anciens paramètres. Si l'ancien job n'avait pas
`force`, la nouvelle exécution peut ne rien retraduire.

**Critère de correction.** Distinguer clairement « rejouer avec les paramètres d'origine »
et « lancer avec les paramètres affichés », puis proposer le chemin correspondant à
l'utilisateur.

**Test de non-régression.** Modifier `force` et `only_chapters` après un job terminé et
vérifier les paramètres effectivement reçus par le nouveau job.

---

### BF-09 — `stopping` n'est pas actif pour l'archive et la purge

**Constat.** Le manager inclut volontairement `stopping` dans `ACTIVE_STATUSES`, car un
processus externe peut encore écrire. Les routeurs ne considèrent toutefois que
`pending/running/paused` comme actifs.

**Preuves :**

- `src/factory/orchestration/manager.py:44` — statuts actifs du manager ;
- `src/factory/web/routers/works.py:107-109` — `active_jobs` exposé à l'UI ;
- `src/factory/web/routers/works.py:417-421` — archivage ;
- `src/factory/web/routers/works.py:506-511` — purge.

**Impact.** Une œuvre peut être archivée puis purgée pendant qu'un arrêt externe est
encore en cours, malgré le verrou conservé par le manager.

**Critère de correction.** Utiliser une définition serveur unique des statuts actifs pour
les verrous, l'affichage, l'archivage et la purge.

**Test de non-régression.** Un job CLI ou externe en `stopping` doit bloquer l'archivage
et la purge jusqu'à son état terminal.

---

### BF-10 — La QA n'est visible que sur le premier segment d'une fenêtre

**Constat.** La traduction calcule la QA pour toute la fenêtre mais rattache les deux
résultats uniquement à `final_row_id`, correspondant au premier segment. La relecture
recharge ensuite la QA avec l'ID de traduction courant de chaque segment.

**Preuves :**

- `src/factory/translation/pipeline.py:872-898` — rattachement au premier segment ;
- `src/factory/web/routers/review.py:104-110` — chargement par `translation_id` ;
- `src/factory/web/routers/review.py:135-174` — exposition dans la liste des segments.

**Impact.**

- tous les segments sauf le premier apparaissent sans contrôle ni verdict ;
- une proposition humaine sur ces segments peut déclencher inutilement une nouvelle
  évaluation LLM de la traduction de référence, puisque la QA existante n'est pas
  retrouvée.

**Critère de correction.** Le stockage par fenêtre peut rester ancré, mais l'API de
relecture doit résoudre la QA partagée et l'associer à tous les segments concernés.

**Tests de non-régression.**

- une fenêtre de deux segments expose sa QA sur les deux lignes de relecture ;
- une proposition sur le second segment réutilise la QA de référence lorsqu'elle est
  applicable, sans nouvel appel de jugement de la baseline.

---

### BF-11 — L'invalidation ne contrôle qu'un hash par chapitre

**Constat.** `find_stale_chapters()` sélectionne un seul `context_hash`, celui de la
traduction ayant le plus grand `attempt`, puis le compare au hash courant du chapitre.
Une re-traduction ciblée peut pourtant produire un nouveau hash sur un segment tout en
laissant les autres segments à l'ancien hash.

**Preuves :**

- `src/factory/audit/invalidation.py:169-192` — sélection d'un hash unique ;
- `src/factory/translation/pipeline.py:2001-2060` — nouveau contexte et publication
  ciblée.

**Scénario.**

1. le contexte du chapitre change ;
2. un seul segment est re-traduit et reçoit le nouveau hash avec un `attempt` supérieur ;
3. les autres segments conservent l'ancien hash ;
4. l'invalidation compare seulement le nouveau hash et conclut que le chapitre est à jour.

**Impact.** Des segments obsolètes ne sont pas marqués `stale`, en contradiction avec
l'invariant 6.

**Critère de correction.** Comparer tous les hash courants du chapitre ou rétablir
explicitement l'invariant d'un hash homogène en invalidant les segments frères lors
d'une re-traduction ciblée avec changement de contexte.

**Test de non-régression.** Construire un chapitre avec deux segments à des hash
différents et vérifier que les segments obsolètes sont détectés même si le segment le
plus récent est à jour.

---

### BF-12 — L'édition de traduction n'a pas de contrôle de version

**Constat.** `SegmentEditRequest` ne contient ni `expected_translation_id` ni numéro de
version. Le serveur recharge la traduction courante au moment de la requête puis
supersedes les lignes ouvertes, sans vérifier que c'est celle affichée par l'utilisateur.

Côté React, `texte` est initialisé une seule fois et n'est pas resynchronisé après une
re-traduction.

**Preuves :**

- `src/factory/web/schemas.py:391-395` — requête sans précondition de version ;
- `src/factory/web/routers/review.py:659-747` — édition et supersession de la ligne
  courante ;
- `webui/src/pages/ReviewPage.tsx:177-180` — état local initialisé une seule fois ;
- `webui/src/pages/ReviewPage.tsx:246-257` — invalidation après re-traduction sans
  resynchronisation de `texte`.

**Impact.** Après une re-traduction ou une modification concurrente, l'éditeur peut
montrer l'ancien texte et enregistrer une tentative qui écrase silencieusement la version
courante.

**Critère de correction.** Ajouter un verrou optimiste sur l'identité/version de la
traduction éditée et resynchroniser explicitement l'état local quand la traduction change.

**Tests de non-régression.**

- soumettre une édition avec un identifiant de traduction périmé doit produire un conflit
  sans supersession ;
- après une re-traduction, l'éditeur doit afficher le nouveau texte ;
- deux éditeurs concurrents ne doivent pas se perdre mutuellement leurs modifications.

---

## 4. Bugs Webui et observabilité

### BF-13 — La recommandation suivante propose l'export après un run partiel

**Constat.** `nextStepFor()` ne recommande la traduction que si `translated === 0`. Avec
des chapitres `translated` et d'autres encore `ingested`, il tombe sur l'export.

**Preuve :** `webui/src/pages/nextStep.ts:65-80`.

**Impact.** Après une traduction partielle, interrompue ou échouée, le tableau de bord
présente l'export comme prochaine étape alors que des chapitres restent à traduire.

**Critère de correction.** Tant que des chapitres sont `ingested`, la prochaine étape de
production doit rester la traduction, en conservant les priorités déjà définies pour les
jobs actifs, les états `stale` et les flags.

**Test de non-régression.** Une œuvre contenant à la fois des chapitres `translated` et
`ingested`, sans job actif ni état prioritaire, doit recommander la traduction et non
l'export.

---

### BF-14 — Un filtre de chapitres invalide élargit le run à toute l'œuvre

**Constat.** `parseChapters()` supprime les entrées non numériques. Si toutes les entrées
sont invalides, il retourne `undefined`, ce qui supprime `only_chapters` au lieu de
signaler l'erreur.

**Preuves :**

- `webui/src/pages/WorkPage.tsx:39-47` — parsing et repli à `undefined` ;
- `webui/src/pages/WorkPage.tsx:347-356` — construction des paramètres de traduction.

**Exemples.**

- `abc` devient `undefined` : aucun filtre, donc toute l'œuvre ;
- `1,abc` devient `[1]` : l'entrée invalide est silencieusement ignorée.

**Impact.** Une faute de frappe peut déclencher un run complet et son coût LLM au lieu du
sous-ensemble voulu.

**Critère de correction.** Le parsing doit être strict : toute entrée invalide bloque le
lancement avec un message, sans transformation en absence de filtre.

**Tests de non-régression.** Vérifier `abc`, `1,abc`, les entrées vides (`,,`, `1,,2`,
`1,`) et une saisie entièrement blanche : aucune entrée mal formée ne doit créer de job
ni modifier silencieusement la portée demandée.

---

### BF-15 — Le coût par œuvre omet plusieurs runs de production

**Constat.** `_work_state()` ne totalise que les appels dont `run_id` vaut
`prepass-{work_id}` ou `translate-{work_id}`. Les coûts des runs `seam-{work_id}`,
`retranslate-{work_id}` et `review-{work_id}` sont absents.

**Preuves :**

- `src/factory/web/routers/works.py:83-90` — agrégation limitée à deux runs ;
- `src/factory/temporal/activities/audit.py:48-53` — run `seam-*` ;
- `src/factory/web/routers/review.py:778-783` — run `review-*` ;
- `src/factory/web/routers/review.py:897-950` — runs `retranslate-*`.

**Impact.** Le coût affiché dans le tableau de bord et les fiches d'œuvre est
sous-estimé. Une même opération peut être comptée ou ignorée selon qu'elle vient du
pipeline principal ou de la relecture.

**Critère de correction.** Définir un périmètre unique des runs de production par œuvre et
l'utiliser pour tous les affichages et extrapolations, sans déduplication des appels
partagés.

**Tests de non-régression.**

- une re-traduction depuis la relecture augmente le coût de l'œuvre du montant journalisé ;
- les runs `prepass-*`, `translate-*`, `seam-*`, `retranslate-*` et `review-*` sont inclus ;
- `bench-*` et les autres œuvres sont exclus, sans double comptage des appels `translate-*`.

---

## 5. Campagne de non-régression prioritaire

L'ordre suivant privilégie les bugs qui peuvent facturer des appels non demandés,
publier sans QA ou corrompre l'état courant :

1. **Temporal réel, sans fake** — BF-01 et BF-02 : pause avec `gate=False`, reprise,
   filtre de chapitres et force, avec assertions sur les activités exécutées.
2. **Pré-passe pilote puis pipeline complet** — BF-03 : preuve de couverture complète
   avant traduction.
3. **Re-traduction avec juge négatif** — BF-04 : QA persistée et statut `flagged`, pas de
   publication `accepted` automatique.
4. **Concurrence multi-clients et multi-processus** — BF-05 et BF-06 : même étape en
   double, pré-passe + traduction, traduction + export, relecture pendant un pipeline.
5. **Cycle de vie des jobs** — BF-07 et BF-09 : pause effective de chaque stage et
   protection de l'archive/purge pendant `stopping`.
6. **Relecture et invalidation** — BF-10 à BF-12 : QA visible sur tous les segments,
   hash mixtes détectés et conflit d'édition sans perte de données.
7. **Paramètres et indicateurs Webui** — BF-08 et BF-13 à BF-15 : nouveaux paramètres
   réellement appliqués, recommandation correcte, validation stricte et coût complet.

## 6. Critères de clôture du lot de bug fixes

- Les 15 entrées disposent d'un test qui échoue sur le comportement décrit puis passe
  après correction.
- Les tests Temporal vérifient les effets réels du workflow, pas seulement les signaux
  envoyés ou les statuts SQL.
- Les gardes sont validées depuis tous les points d'entrée : Webui, API directe, CLI et
  processus Temporal.
- Les invariants 2, 5, 6 et 9 restent explicitement couverts.
- Les tests existants qui entérinent un comportement fautif sont corrigés en même temps
  que le code, sans affaiblir les autres assertions.
- La suite Python, les tests Webui, le typage et le build sont exécutés avant de passer
  une entrée de « à corriger » à « corrigé ».

---

## 7. Correctifs appliqués (26/10/2026)

| ID | Correctif | Tests de non-régression |
|---|---|---|
| BF-01 | `BookWorkflow` : pause honorée aux frontières de lot (`gate=False` compris), avant **chaque couture** et avant les activités finales ; l'état de pause est porté par `continue-as-new`. | `tests/integration/test_book_workflow.py::test_pause_between_batches_stops_new_arcs`, `test_pause_between_seams_blocks_the_next_activity` (Temporal réel, pause pendant la première couture). |
| BF-02 | `build_arcs` filtre les arcs par `only_chapters`/`chapters` (mêmes options que le mode local) et refuse un périmètre vide ; `force` est porté jusqu'à `translate_chapter_activity` qui re-traduit via `retranslate_segments` (QA et routage compris). Les arcs arrivant en `dict` (désérialisation sans types) sont renormalisés. | `tests/unit/test_temporal_scope.py` (4 tests), `test_only_chapters_scope_limits_activities`, `test_force_retranslates_finalized_chapters`. |
| BF-03 | Le gel de pré-passe enregistre sa **couverture** (`runs.coverage`, migration 0019) ; `_prepass_frozen_after` exige une couverture qui couvre le périmètre traduit par le run demandé — un manifeste sans couverture (ancien) ou partiel n'est jamais « déjà fait ». `chapters` accepte entier **ou** liste d'index. | `test_pipeline_rejects_partial_prepass_coverage`, `test_pipeline_accepts_coverage_matching_restricted_run`. |
| BF-04 | `retranslate_segments` fait traverser à toute publication machine les contrôles déterministes + le juge (passes de la passe normale) et le routage : `accepted` seulement si `RoutingDecision.ACCEPTED`, sinon `flagged` ; QA persistée sur la ligne publiée ; les compteurs `accepted`/`flagged` remplacent `total_flagged: 0`. | `test_retranslate_segment_targeted` (corrigé : 4 appels tracés, QA visible), `test_retranslate_with_judge_issue_is_flagged` (juge bloquant → `flagged`). |
| BF-05 | Matrice de dépendances explicite (`STAGE_CONFLICTS`) : paires dangereuses refusées (pré-passe↔traduction, traduction↔export, doubles exécutions…), paires sûres déclarées autour d'`audit` ; acquisition **atomique** du verrou (incrémentation de `works.job_lock_seq` dans la transaction de création, migration 0019) entre processus. | `test_conflict_matrix_refuses_unsafe_stage_pairs`, `test_conflict_matrix_refuses_translate_during_export`, `test_two_managers_same_db_accept_a_single_job`, `test_pipeline_refused_while_a_stage_is_running` (API), `test_job_conflicts_endpoint_reports_the_full_lock` (alignée). |
| BF-06 | Re-traductions segment/chapitre exécutées comme de vrais jobs `translate` (`segment_ids` borné) : verrou détenu pendant toute l'opération, archivage/budget/conflits appliqués atomiquement par `start()` ; éditions et invalidation sérialisées par le verrou de travail. | `test_retranslate_holds_job_lock_until_completion` (LLM bloqué → second job refusé), `test_retranslate_refused_while_a_job_is_active`, `test_retranslate_refused_on_archived_work` (dont proposition), `test_retranslate_refused_while_budget_paused`. |
| BF-07 | Checkpoints sur ingestion/audit/export/bench ; transitions `paused`/`running` conditionnelles et finalisation atomique `UPDATE ... WHERE status='running'` (`_finish_done`) : une pause ou un arrêt concurrent ne peut plus être écrasé par `done` ; reprise idempotente. | `test_stage_checkpoints.py`, `test_finalization_honors_pending_pause`, `test_done_cannot_overwrite_concurrent_pause` (pause injectée après la revérification). |
| BF-08 | « Lancer » utilise les options affichées ; « Refaire (mêmes paramètres) » rejoue l'original. Construction des deux requêtes extraite dans `jobRequests.ts` pour tester le contrat sans runner React. | `webui/scripts/test-pure.mjs` (options nouvelles vs rerun sans substitution) et `tests/web/test_pipeline_api.py::test_job_stop_rerun_and_state_errors` (reprise serveur des paramètres d'origine). |
| BF-09 | Définition serveur unique des statuts actifs (`ACTIVE_STATUSES`, inclut `stopping`) pour les verrous, l'affichage, l'archivage et la purge. | `test_stopping_job_blocks_archive_and_purge`. |
| BF-10 | QA résolue sur la **plus récente publication** de la fenêtre (`attempt`, puis `id`), pas sur la première ancre : après re-traduction ciblée, tous les segments et les propositions sœurs utilisent le verdict courant ; brouillons/éditions humaines conservent leur QA propre. | `test_window_qa_shared_with_every_segment`, `test_targeted_retranslation_replaces_window_qa_for_every_segment`, `test_proposal_on_sibling_reuses_window_qa`. |
| BF-11 | `find_stale_chapters` compare **tous** les hash courants du chapitre au hash recomputé (plus seulement celui de la ligne la plus récente). | `test_stale_detects_mixed_hashes_in_chapter`. |
| BF-12 | Verrou de travail acquis avant lecture de la ligne courante et conservé jusqu'au commit, en plus de `expected_translation_id` : deux éditions concurrentes ne peuvent plus franchir toutes deux le contrôle ; l'éditeur React se resynchronise. | `test_edit_with_stale_expected_translation_conflicts`, `test_concurrent_edits_with_same_expected_id_only_one_wins` (un 200, un 409, une seule ligne ouverte). |
| BF-13 | `nextStepFor` recommande la traduction dès que des chapitres sont `ingested`, même après un run partiel (priorités stale/flag conservées). | `webui/scripts/test-pure.mjs` (`npm run test:pure`). |
| BF-14 | `parseChapters` strict sur les valeurs non entières **et les entrées vides** : `,,`, `1,,2`, `1,`, etc. sont refusés ; seule une saisie entièrement blanche signifie l'absence de filtre. | `webui/scripts/test-pure.mjs` (valeurs invalides, entrées vides et listes valides). |
| BF-15 | Périmètre unique des runs de production : `prepass-`/`translate-`/`seam-`/`retranslate-`/`review-`, sans compter `bench` ni les autres œuvres. Les nouveaux jobs de relecture utilisent `translate-*`, les anciens `retranslate-*` restent comptés. | `tests/web/test_review.py::test_llm_costs_endpoint` (re-traduction réelle + les cinq familles de runs, exclusions et total exact). |

### Vérifications de clôture

- Suite Python complète (`pytest tests`) : **1064 réussites, 1 test ignoré** — dont
  les tests Temporal réels (`tests/integration`), les gardes validées depuis l'API
  et le manager.
- Webui : `npm run test:pure`, `npm run i18n:check`, `npm run build` (typecheck
  `tsc --noEmit` + build) — verts.
- `mypy src --strict` : aucun problème dans 137 fichiers ; `ruff check .` : propre ;
  `git diff --check` (CRLF pris en compte) : propre.
- Tests existants qui entérinaient des comportements fautifs corrigés en même
  temps : `test_retranslate_segment_targeted` (QA contournée), les tests de
  verrou alignés sur la nouvelle matrice, `seed_frozen_prepass` (couverture).
