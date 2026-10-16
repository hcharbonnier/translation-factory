# AGENTS.md — translation-factory

## Vue d'ensemble

Pipeline de traduction automatique de web-novels chinois (simplifié/traditionnel) vers le français, piloté par un orchestrateur durable. Objectif : produire une traduction de qualité éditoriale, reproductible et comparable à une traduction humaine (provenance complète, ablations possibles).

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
    └─ 6. Export EPUB + typographie française déterministe
    │
    ▼
PostgreSQL (+ pgvector) = source de vérité  ·   stockage objet : artefacts, logs LLM
```

## Documents

- `docs/architecture.md` — architecture complète (décisions D1–D14, modèle de données, phases, risques, jalons).
- `docs/implementation-plan.md` — plan d'implémentation SOTA (structure du dépôt, stack versionnée, workflows, détail par phase, tests).
- `docs/CHECKLIST.md` — checklist d'avancement par jalon M0–M6, à mettre à jour à chaque étape.

## Invariants de conception (ne jamais violer)

1. **IDs stables, jamais de texte brut.** Tout segment, entité et terme est adressé par un ID stable généré à l'ingestion. Aucune requête, prompt ni clé de cache ne s'appuie sur du texte brut.
2. **La bible décide avant la traduction.** Les traductions des termes clés sont fixées par le pré-passe corpus (map-reduce sur toute l'œuvre, par ordre de fréquence), pas par le chapitre 1. La bible est versionnée, enrichie en continu (nouveaux termes, évolution des personnages/relations) avec un journal de décisions.
3. **Contexte déterministe, pas de RAG magique.**
   - Détection des termes/personnages par matching exact sur la table d'alias (Aho-Corasick) — plus fiable que le vectoriel pour les noms propres.
   - Fiches personnages **à date** : on ne divulgue au traducteur que ce qui est déjà révélé dans le récit.
   - Résumés hiérarchiques (chapitre → arc → œuvre) + derniers paragraphes traduits en verbatim.
   - **Préfixe stable** (guide de style + noyau de bible) en tête de prompt pour profiter du prompt caching automatique — critique au vu des volumes.
4. **Traduction directe zh→fr, sans pivot anglais.** Étape d'analyse de scène en amont (qui parle à qui, registre, implicites, références culturelles), puis traduction avec raisonnement activé, sortie structurée en JSON schema, alignement par segment. Passe de traduction forte + révisions ciblées sur les segments signalés — **pas** de réécriture « styliste » systématique (lissage, dérive, coût).
5. **QA en deux étages.**
   - Déterministe : alignement des paragraphes, nombres, noms vs bible, caractères chinois résiduels, ratio de longueur, répétitions/boucles, omissions, ponctuation des dialogues.
   - Juge LLM avec grille MQM (exactitude, terminologie, fluidité, style), **d'une autre famille de modèles que le traducteur** (biais d'auto-préférence).
   - Routage : segment mal noté → réparation ciblée avec nombre de tentatives borné → publication avec flag + score de confiance. Le flag n'implique aucun humain : c'est une donnée de comparaison.
6. **Invalidation comme dans un build.** Chaque traduction est clé sur `hash(source, version de bible, version du prompt, modèle)`. Si une décision de bible change, les segments dépendants sont invalidés et re-traduits. Reprise, idempotence, reproductibilité.
7. **Export typographique déterministe.** Reconstruction de l'EPUB depuis la représentation intermédiaire. Typographie française : espaces insécables, guillemets, conversion des citations chinoises `“ ”` / `「 」` vers la convention française des dialogues.
8. **Parallélisme hybride.** Bible v0 gelée après le pré-passe → traduction des arcs en parallèle (chacun partant de ses résumés issus du pré-passe, **pas** des traductions précédentes) → audit global → re-traduction ciblée des écarts.
9. **Provenance complète.** Versions de modèle, de prompts et de bible, brouillons intermédiaires conservés. Permet les ablations (que vaut chaque étape ?).

## Stack

| Besoin | Choix | Remarque |
|---|---|---|
| Workflow durable | Temporal | Retries, quotas, budget cap, reprise après crash |
| Passerelle LLM | Client mince ou LiteLLM | Chat completions + JSON schema (compatibilité maximale) ; rôles de modèles configurables |
| Mémoire | PostgreSQL + pgvector | Neo4j et Qdrant seulement si les requêtes de graphe deviennent réellement nécessaires |
| Observabilité | Langfuse ou OpenTelemetry | Coût, latence et prompts par étape ; log de chaque appel |
| Coût | API Batch si le fournisseur l'expose | Pas toujours couvert par la couche « OpenAI-compatible » |
| UI | Visionneuse bilingue côte à côte en lecture seule, plus tard | Pas d'Open WebUI |

## Accès LLM (développement et test)

Pour la phase de développement et de test, un modèle fonctionnel est accessible via l'API OpenAI, configurée dans le fichier `.env` du projet (hors dépôt). Les variables à utiliser sont :

- `OPENAI_APIKEY` — clé API.
- `OPENAI_URL` — URL de base de l'endpoint (API OpenAI-compatible).
- `OPENAI_MODEL` — identifiant du modèle à appeler.

Ces variables ne sont **pas** la configuration de l'application (celle-ci reste portée par les variables `FACTORY_*` et `models.yaml`) : elles servent uniquement à donner à l'agent l'accès à un modèle fonctionnel pendant le développement et les tests. Ne pas les committer, ne pas les logguer.

## Protocole d'évaluation (conçu dès maintenant)

- Échantillonnage stratifié (dialogues, action, poésie, lore dense).
- Relecture en aveugle, grille MQM identique pour humain et machine.
- **Piège de contamination** : les web-novels célèbres sont probablement dans les données d'entraînement du modèle, parfois avec leurs traductions de fans. Choisir au moins une œuvre peu diffusée comme témoin, sinon on mesure de la mémorisation plutôt que de la traduction.

## Risques à traiter tôt

- **Coût** : pilote de 100 chapitres pour extrapoler au tarif réel, avant toute mise à l'échelle.
- **Dérive stylistique** sur le long cours : mesurer par échantillons relus à intervalles réguliers.
- **Qualité de la pré-passe** : une mauvaise décision de terme se propage partout — cette étape mérite le plus gros investissement de QA.
- **Biais du juge LLM** : calibrer sur un petit jeu annoté humainement.

## Feuille de route

1. Ingestion et schéma de base de données.
2. Pré-passe et bible sur 100 chapitres.
3. Traduction, QA et métriques sur ces 100 chapitres, avec pilote de coût.
4. Orchestration durable et parallélisme par arc.
5. Audit de cohérence et invalidation.
6. Export et protocole de comparaison humaine.

## Conventions de travail

- Le code doit respecter les invariants ci-dessus ; en cas de conflit entre une idée d'implémentation et un invariant, l'invariant l'emporte — signaler le conflit plutôt que de le contourner.
- Tout appel LLM doit être journalisé (rôle, modèle, version de prompt, version de bible, coût, latence) via la couche observabilité.
- Les clés de cache et d'idempotence sont toujours calculées sur les IDs et versions, jamais sur du texte brut.
- Les tests couvrent en priorité : la déterminisme du contexte assemblé, l'invalidation par hash, la typographie française de l'export, et les checks QA déterministes.
- Pas de dépendance vectorielle pour la détection d'entités (Aho-Corasick sur la table d'alias) ; pgvector reste disponible pour les requêtes de similarité secondaires.
