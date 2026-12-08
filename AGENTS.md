# AGENTS.md — translation-factory

## Vue d'ensemble

Pipeline de traduction automatique de web-novels, de toute langue source vers toute langue cible, piloté par un orchestrateur durable. La paire chinoise (simplifié/traditionnel) → française est le cas de référence ; les profils de langue (`factory/languages.py`) généralisent les règles d'ingestion, de QA et d'export à toute autre paire. Objectif : produire une traduction de qualité éditoriale, reproductible et comparable à une traduction humaine (provenance complète, ablations possibles).

```
CLI / API
    │
    ▼
Orchestrateur durable (Temporal)  ◄──►  Passerelle LLM (API OpenAI-compatible)
    │                                      rôles : extracteur · traducteur · juge
    ├─ 1. Ingestion → représentation intermédiaire segmentée (IDs stables)
    ├─ 2. Pré-passe corpus → Bible v0 + guide de style
    ├─ 3. Traduction par fenêtre (contexte assemblé automatiquement)
    ├─ 4. QA déterministe + juge → réparation ciblée ou flag
    ├─ 5. Audit de cohérence par arc → invalidation / re-traduction
    └─ 6. Export EPUB + typographie déterministe par langue cible
    │
    ▼
PostgreSQL 16 = source de vérité (pgvector optionnel, non activé par défaut)  ·   stockage objet : artefacts, logs LLM
```

## Documents

- `docs/architecture.md` — architecture complète (décisions D1–D14, modèle de données, phases, risques, jalons).
- `docs/implementation-plan.md` — plan d'implémentation SOTA (structure du dépôt, stack versionnée, workflows, détail par phase, tests).
- `docs/plan.md` — **plan unique en vigueur** pour tout le travail restant (qualité du pipeline, nommage, validation des hypothèses, évaluation) : doctrines transverses (seuils, graduation des contrôles, versions de rendu), registre des constats, décisions acquises, feuille de route par jalons J1–J9, protocole d'évaluation. Remplace `plan-qualite-pipeline.md`, `plan-validation-hypotheses.md` et `plan-nommage-entites.md` (supprimés le 27/10).
- `docs/CHECKLIST.md` — checklist d'avancement **unique** (état, à mettre à jour à chaque étape ; suit `docs/plan.md`).
- `docs/rapport.md` — **rapport consolidé** : état technique, décisions acquises, contradictions tranchées (fusion des anciens rapports d'analyse, supprimés).
- `docs/plan-webui.md` — web UI de pilotage et de retouche (décisions D-W1–D-W5, écrans, jalons W1–W5).
- `docs/rapport-ui.md` — refonte UI/UX de la webui (design system, vue pipeline unifiée,
  parité 100 %) : fait foi pour la structure des écrans, devant la §4 de `plan-webui.md`.
- `docs/plan-ingestion-txt.md` — ingestion TXT multilingue (encodage déterministe, replis « jamais 0 chapitre », assistant de règle de chapitres).
- `docs/plan-migration-litellm.md` — migration de la configuration LLM vers l'écosystème LiteLLM SDK (base de vérité, admin webui, suppressions assumées) : **terminée**, fait foi pour la couche LLM ; son suivi est fondu dans `docs/CHECKLIST.md` §9.
- `docs/deployment.md` — déploiement (reverse proxy, durcissement, service `web`).
- `docs/handover-judge.md` : handover de l'investigation du juge (état au 04/12/2026, décisions D-J19 à D-J30, hypothèses ouvertes, artefacts et pièges) ; point d'entrée pour reprendre sans refaire les expériences closes.
- `docs/preregistration-judge-confidence-v8.md` : protocole pré-enregistré de l'expérience v8 (refonte de la confiance par segment, sévérité v7 conservée, jeu enrichi), gelé avant tout appel ; non exécuté sans approbation opérateur.
- `docs/preregistration-judge-v8.1-payload-repair.md` : protocole pré-enregistré de la réparation de payload v8.1 (17 lignes source candidate-only sur 11 lots, 33 payloads repares, 456 identiques), gelé avant tout appel.

## Invariants de conception (ne jamais violer)

1. **IDs stables, jamais de texte brut.** Tout segment, entité et terme est adressé par un ID stable généré à l'ingestion. Aucune requête, prompt ni clé de cache ne s'appuie sur du texte brut.
2. **La bible décide avant la traduction.** Les traductions des termes clés sont fixées par le pré-passe corpus (map-reduce sur toute l'œuvre, par ordre de fréquence), pas par le chapitre 1. La bible est versionnée, enrichie en continu (nouveaux termes, évolution des personnages/relations) avec un journal de décisions. **Une décision n'existe que si elle a été tranchée** : le repli « identité » n'est jamais persisté comme décision (une entité sans règle déterministe reste explicitement non décidée), la translittération mécanique (pinyin/Hepburn) n'est qu'un **candidat** borné (forme indicative et variantes, jamais une décision), le `namer` tranche **toutes** les entités encore non décidées (une translittération doit réutiliser un candidat), et la politique de noms par œuvre est **contraignante** (`keep` forcé, `translate` routé au conseil). Le seul repli mécanique persisté est la dégradation visible quand le prompt du namer est absent. La conservation d'une forme source (`keep`) est un **choix tracé** — stratégie, justification, confiance, auteur — pas un défaut silencieux. Dans une **série littéraire** (`work_relations` : `sequel` / `same_universe` / `prequel`), la bible d'un tome est pré-amorcée par **copie** depuis la bible de l'œuvre de référence (`auteur="inherited"`, provenance `origin_work_id`/`origin_ref_id`) — les décisions héritées ne sont jamais re-tranchées, une divergence locale est assumée et jamais écrasée ; les résumés sont **lus à travers** (jamais copiés) et le résumé de l'œuvre précédente entre dans le `context_hash`.
3. **Contexte déterministe, pas de RAG magique.**
   - Détection des termes/personnages par matching exact sur la table d'alias (Aho-Corasick) — plus fiable que le vectoriel pour les noms propres.
   - Fiches personnages **à date** : on ne divulgue au traducteur que ce qui est déjà révélé dans le récit.
   - Résumés hiérarchiques (chapitre → arc → œuvre) + derniers paragraphes traduits en verbatim.
   - **Préfixe stable** (guide de style + noyau de bible) en tête de prompt pour profiter du prompt caching automatique — critique au vu des volumes.
4. **Traduction directe source→cible, sans pivot intermédiaire.** Étape d'analyse de scène en amont (qui parle à qui, registre, implicites, références culturelles), puis traduction avec raisonnement activé, sortie structurée en JSON schema, alignement par segment. Passe de traduction forte + révisions ciblées sur les segments signalés — **pas** de réécriture « styliste » systématique (lissage, dérive, coût).
5. **QA en deux étages.**
    - Déterministe : alignement des paragraphes, nombres, noms vs bible, résiduel du script source, ratio de longueur (par paire de langues), répétitions/boucles, omissions, ponctuation des dialogues.
   - Juge LLM avec grille MQM (exactitude, terminologie, fluidite, style), **d'une autre famille de modeles que le traducteur** (biais d'auto-preference). **Depuis la migration LiteLLM (D-M9), ce garde-fou n'est plus detecte ni bloque par le code** : il est porte par l'admin, rappele par la carte-guide du role `judge` - la responsabilite est assumee et tracee.
   - Juge **consultatif** (D-J30, dans la ligne de D-J27) : ses verdicts ne font que **signaler et scorer** (`flagged`) ; ils ne declenchent **jamais** de reparation automatique. Seuls les **controles deterministes bloquants** autorisent une reparation ciblee ; un echec deterministe `warning` signale sans reparer. Le flag n'implique aucun humain : c'est une donnee de comparaison.
6. **Invalidation comme dans un build.** Chaque traduction est clé sur `hash(source, version de bible, version du prompt, modèle)` — la « version du prompt » est le nom de version **et** l'empreinte de **contenu** du prompt effectif (`prompt_fingerprint`) : toute édition en place d'un fichier de `prompts/{version}/` re-joue exactement l'étape concernée, jamais servie depuis le cache. Si une décision de bible change, les segments dépendants sont invalidés et re-traduits. Reprise, idempotence, reproductibilité.
7. **Export typographique déterministe.** Reconstruction de l'EPUB depuis la représentation intermédiaire. Typographie pilotée par le profil de langue cible : le profil `fr` (espaces insécables, guillemets `« »`, conversion des citations chinoises `“ ”` / `「 」`) est le profil de référence ; les autres profils sont identité au départ. Le déterminisme et l'idempotence (hors LLM) s'appliquent à tous les profils.
8. **Parallélisme hybride.** Bible v0 gelée après le pré-passe → traduction des arcs en parallèle (chacun partant de ses résumés issus du pré-passe, **pas** des traductions précédentes) → audit global → re-traduction ciblée des écarts. La boucle est fermée depuis G-1 (06/11) : l'audit rouvre les segments `blocking` localisés (invalidation ciblée, jamais le chapitre), les re-traduit et re-audite, borné par `audit_max_rounds` (2) et arrêté dès que les écarts ne baissent plus ; chaque ronde est persistée dans `audit_findings`. L'audit de dérive stylistique est livré (G-2, 06/11) : métriques stylométriques déterministes par arc (z-score borné) et verdict LLM échantillonné aux frontières d'arcs, tous deux `warning` — une dérive s'instruit, elle ne se re-traduit pas automatiquement. Le tu/vous et les noms sont audités **à date** et **par segment** (G-3, 06/11 : matrice d'appel datée, `segment_id` sur les écarts T-V, décisions `valid_from/to` respectées). G-4 (06/11) centralise la gravité : seuls les `blocking` localisés rouvrent, les `warning` sont rapportés, un type d'audit inconnu reste `warning`. J8 est terminé.
9. **Provenance complète.** Versions de modèle, de prompts et de bible, brouillons intermédiaires conservés. Permet les ablations (que vaut chaque étape ?).

## Stack

| Besoin | Choix | Remarque |
|---|---|---|
| Workflow durable | Temporal | Retries, quotas, budget cap, reprise après crash |
| Passerelle LLM | **SDK LiteLLM (`litellm==1.106.3`, épinglé)** — enveloppe `factory/llm/client.py` | `acompletion` / `responses` ; retries, timeouts, mapping d'erreurs, usage et coût natifs ; multi-providers ; **aucun hébergement LLM dans ce projet**. La configuration (backends, modèles, rôles) vit **en base**, éditée par la webui (D-M1) ; `.env` se réduit à `FACTORY_DB_URL` + `FACTORY_SECRET_KEY` |
| Mémoire | PostgreSQL 16 (pgvector optionnel, non provisionné dans l'image par défaut) | Neo4j et Qdrant seulement si les requêtes de graphe deviennent réellement nécessaires |
| Observabilité | Langfuse ou OpenTelemetry | Coût, latence et prompts par étape ; log de chaque appel |
| Coût | Carte du SDK (`model_cost`) | Hors carte / local = 0 $ assumé ; pas de tarif maison |
| UI | Web UI de pilotage et de retouche (FastAPI + React/TS/Vite, `webui/`) | Pas d'Open WebUI ; vue bilingue de relecture intégrée (W4) ; interface multilingue (W8) : un bundle JSON par langue (`locales/`), **anglais par défaut et langue source**, traduit par le modèle configuré depuis l'écran Système |

## Accès LLM (développement et test)

La configuration LLM vit **en base** (migration LiteLLM, D-M1) : backends (adresse
+ clé chiffrée), modèles et rôles s'éditent **uniquement** dans la partie admin de
la webui (écran « Modèles ») — il n'existe aucun fichier de configuration de
modèles (`models.yaml` supprimé avec son repli et son import, D-M29). Pour le
dev/test, le fichier `.env` (hors dépôt, au format de `.env.example`) porte
`FACTORY_DB_URL` et `FACTORY_SECRET_KEY` ; les anciennes variables de connexion
(`FACTORY_LLM_BASE_URL` / `FACTORY_LLM_API_KEY`, ou `OPENAI_URL` /
`OPENAI_APIKEY`) ne sont plus un chemin de configuration : elles ne restent lues
que comme connexion par défaut des appels sans backend rattaché (affichage,
tests). Ce fichier reste fonctionnel pour tout test nécessitant un accès réel au
LLM (fumée de bout en bout, calibration du juge). Ne pas le committer, ne pas
logguer son contenu.

Débit LLM : `llm_rate_limit_per_second` (réglage admin, défaut 1 appel/s, 0 =
illimité) impose un intervalle minimal **strict** entre deux émissions réelles,
par backend, avec surcharge nullable `llm_backends.rate_limit_per_second`. Le
registre est **processus-local** : partagé par toutes les passerelles d'un
processus (worker Temporal, gestionnaire de jobs), jamais distribué (pas de
Redis/DB). Les retries sont **applicatifs** (D-M25 revise) : le SDK est emis
avec `num_retries=0` et chaque tentative, retries et replis compris, franchit
cette porte. Ce n'est pas la borne de concurrence (`llm_max_concurrency`).
`llm_phase_concurrency` (défaut 4, 0 = illimité) lance les unités indépendantes
d'une phase ; la borne réelle reste `llm_max_concurrency` et la porte de débit.

## Rôles LLM (config en base, carte-guide par rôle — annexe 2 du plan LiteLLM)

| Rôle | Tâche | Remarque |
|---|---|---|
| `extractor` | extraction structurée par chapitre (map) | rôle le plus appelé ; sortie structurée fiable avant tout |
| `analyst` | analyse de corpus (alias, types, regroupements) | repli du `namer` |
| `namer` | décisions de nommage éditoriales (niveaux 2 et 3 de l'invariant 2) | **optionnel** (D-N9), repli `analyst` ; autre famille que `reviewer` et `council` |
| `summarizer` | résumés chapitre → arc → œuvre | fenêtre utile vérifiée, pas seulement annoncée |
| `translator` | traduction des fenêtres | rôle pivot : changer son modèle invalide tout le corpus traduit |
| `second_chance_translator` | re-traduction des fenêtres flaggées | optionnel (gate `second_chance_enabled`), strictement plus fort que `translator` |
| `judge` | notation MQM multi-passes + confirmation des défauts conservés hors majorité | autre famille que `translator` (D-M9 : porté par l'admin, pas par le code) |
| `reviewer` | relecture des décisions de bible | autre famille que le `namer` |
| `council` | arbitrage des points à trancher (conseil) | saisi seulement par routage par risque |
| `chapter_rule_generator` | assistant de règle de chapitres | appel ponctuel par œuvre |

## Protocole d'évaluation (conçu dès maintenant)

- Échantillonnage stratifié (dialogues, action, poésie, lore dense).
- Relecture en aveugle, grille MQM identique pour humain et machine.
- **Piège de contamination** : les web-novels célèbres sont probablement dans les données d'entraînement du modèle, parfois avec leurs traductions de fans. Choisir au moins une œuvre peu diffusée comme témoin, sinon on mesure de la mémorisation plutôt que de la traduction.

## Risques à traiter tôt

- **Coût** : pilote de 20 chapitres pour extrapoler au tarif réel, avant toute mise à l'échelle.
- **Dérive stylistique** sur le long cours : mesurer par échantillons relus à intervalles réguliers.
- **Qualité de la pré-passe** : une mauvaise décision de terme se propage partout — cette étape mérite le plus gros investissement de QA.
- **Biais du juge LLM** : calibrer sur un petit jeu annoté humainement.

## Feuille de route

1. Ingestion et schéma de base de données.
2. Pré-passe et bible sur 20 chapitres.
3. Traduction, QA et métriques sur ces 20 chapitres, avec pilote de coût.
4. Orchestration durable et parallélisme par arc.
5. Audit de cohérence et invalidation.
6. Export et protocole de comparaison humaine.

## Conventions de travail

- Le code doit respecter les invariants ci-dessus ; en cas de conflit entre une idée d'implémentation et un invariant, l'invariant l'emporte — signaler le conflit plutôt que de le contourner.
- Tout appel LLM doit être journalisé (rôle, modèle, version de prompt, version de bible, coût, latence) via la couche observabilité.
- Les clés de cache et d'idempotence sont toujours calculées sur les IDs et versions, jamais sur du texte brut.
- Les tests couvrent en priorité : la déterminisme du contexte assemblé, l'invalidation par hash, la typographie de l'export (par profil de langue cible), et les checks QA déterministes.
- Pas de dépendance vectorielle pour la détection d'entités (Aho-Corasick sur la table d'alias) ; pgvector reste une capacité optionnelle (non provisionnée dans l'image par défaut) pour les requêtes de similarité secondaires.
- Tous les tests et controles couteux se lancent sur la machine distante `ai` (voir `.kilo/rules/remote-build-and-test.md`).
