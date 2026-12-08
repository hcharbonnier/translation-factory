Architecture — Usine de traduction littéraire multilingue (POC, référence zh→fr)
Document d'architecture v1.0 · 15 octobre 2026 · Statut : proposé, décisions tranchées
1. Contexte et objectifs
Objectif. Traduire de bout en bout, sans intervention humaine, de très grandes œuvres (web-novels, plus de 20 000 pages, de l'ordre de 10 M de tokens source) d'une langue source vers une langue cible — la paire chinoise (simplifié/traditionnel) → française étant le cas de référence — avec une qualité aussi proche que possible d'une traduction humaine.
Finalité du POC. Produire des traductions 100 % machine, traçables et reproductibles, destinées à être comparées plus tard, dans un autre cadre, à des traductions humaines.
Contraintes.
• Modèles puissants, accessibles par une API compatible OpenAI (chat completions). Aucune dépendance à un fournisseur unique.
• Reprise après panne sur des semaines de calcul, sans perte ni doublon de facturation.
• Coût maîtrisé et prévisible.
• Tout tourne via Docker Compose, avec un CLI comme point d'entrée.
Non-objectifs. Pas d'humain dans la boucle (le pipeline reste exécutable sans personne), pas de passage par une langue tierce en pivot. La webui de pilotage et de retouche (`docs/plan-webui.md`) est **optionnelle** : elle affiche les flags et permet des corrections volontaires, sans devenir un maillon obligatoire (invariant 5).
2. Registre des décisions
#
Décision
Alternatives écartées
Raison
D1
Orchestration durable avec Temporal (workers Python)
LangGraph, Celery, scripts maison
Le problème est un workflow batch de plusieurs semaines : reprise, retries, quotas, signaux (pause, budget). Un framework d'agents n'apporte rien ici.
D2
PostgreSQL 16 comme unique source de vérité (pgvector optionnel, non activé par défaut)
Neo4j, Qdrant
Les relations utiles (entités, alias, dépendances) sont relationnelles. Les noms propres se retrouvent par correspondance exacte, pas par vecteur. pgvector, non provisionné dans l'image par défaut, ne servirait que de secours optionnel (recherche de passages similaires).
D3
Pas de GraphRAG
Graphe de connaissances
Gain discutable, erreurs d'extraction, coût d'indexation énorme à 10 M de tokens. Remplacé par bible structurée plus assemblage de contexte déterministe.
D4
Traduction directe source→cible
Pivot par langue tierce
Le pivot perd les nuances (appellations, registre) et ajoute un point de dérive.
D5
Une passe de traduction forte, puis réparation ciblée
Passe « styliste » systématique
La réécriture globale lisse, fait dériver et double le coût. On ne retouche que ce que le QA signale.
D6
Passerelle LLM = client mince vers une API OpenAI-compatible **distante** (aucun hébergement LLM dans le projet ; conf en base, éditée par la webui — `docs/plan-migration-litellm.md`)
Appels directs par fournisseur
Rôles de modèles configurables, repli (fallback), journalisation de coûts, juge d'une autre famille que le traducteur. Version épinglée.
D7
Hybride parallèle : bible v0 gelée, arcs traduits en parallèle, audit global ensuite
Séquentiel pur, parallèle total
Séquentiel pur = semaines de latence. Parallèle total = incohérences sans filet.
D8
Clé d'idempotence fondée sur le hash du contexte réellement injecté
Version globale de la bible
Une version globale invaliderait tout à chaque modification. Le hash du contexte n'invalide que les segments concernés.
D9
Observabilité : table llm_calls dans Postgres + Temporal UI + Grafana en phase 2
Langfuse
Langfuse v3 impose plusieurs services supplémentaires. Pour un POC, une table SQL suffit et sert aussi à l'analyse de coûts.
D10
Stockage des artefacts : volume local adressé par contenu (SHA-256)
MinIO
Moins de pièces mobiles. Interface d'abstraction conservée pour passer en S3 plus tard.
D11
Sorties JSON schema strictes, alignées par ID de segment
Texte libre
Alignement, validation et réparation par segment.
D12
Typographie déterministe par profil de langue cible (fr = référence), hors LLM
Confiée au modèle
Reproductible et testable.
D13
Pas de notes du traducteur dans le corps ; glossaire optionnel en fin de volume
Notes de bas de page générées
Cohérence, et comparabilité avec les traductions humaines qui en usent peu.
D14
Évaluation LLM-juge confiée à une autre famille de modèles
Même famille
Limite le biais d'auto-préférence.
3. Vue d'ensemble
 CLI (translate-factory)
    │
    ▼
 Temporal (BookWorkflow → ArcWorkflow → ChapterWorkflow)
    │  activités Python (workers)
    │
    ├── 1. Ingestion         → IR segmentée (IDs stables)
    ├── 2. Pré-passe corpus  → Bible v0 + guide de style
    ├── 3. Traduction        → fenêtres de scène, contexte assemblé
    ├── 4. QA                → déterministe → juge → réparation / flag
    ├── 5. Audit par arc     → invalidation ciblée et re-traduction
    └── 6. Export            → EPUB + typographie par langue cible
    │
    ├──► API LLM distante (OpenAI-compatible, hors périmètre du projet)
    ├──► PostgreSQL 16 (pgvector optionnel)
    └──► Volume d'artefacts (content-addressed)
Conteneurs Docker Compose : temporal, temporal-ui, postgres (deux bases : temporal et factory), worker (activités LLM, concurrence réglable), cli, web. Aucun composant LLM : la connexion aux API de modèles se configure dans la webui (backends en base, `docs/plan-migration-litellm.md`) ; `.env` ne porte que la connexion par défaut des appels sans backend rattaché. Optionnel plus tard : grafana. La webui (service `web`, plan `docs/plan-webui.md`) inclut la vue bilingue de relecture ; sa page System vérifie la joignabilité réelle (DB `SELECT 1`, RPC de santé Temporal, une sonde HTTP par backend LLM configuré — pas par modèle), distingue `not_configured` de `down` et signale un statut global `degraded` (D-W5, `docs/plan-webui.md`).
4. Ingestion et représentation intermédiaire
Entrées : TXT (cas courant des web-novels) et EPUB.
Nettoyage du source, appliqué par règles déterministes puis audité :
• normalisation Unicode, conversion traditionnel→simplifié si nécessaire (OpenCC), normalisation de la ponctuation pleine largeur ;
• suppression des publicités, filigranes, liens, « demandes de votes », notes d'auteur en fin de chapitre (conservées à part dans author_notes, non traduites) ;
• détection des chapitres (第X章, numérotation arabe ou chinoise), des doublons, des trous de numérotation, des chapitres tronqués ou fusionnés. Chaque anomalie est consignée dans un rapport d'ingestion ; le pipeline n'avance pas silencieusement sur un trou.
Représentation intermédiaire (IR) :
• hiérarchie œuvre → arc → chapitre → segment ;
• segment = paragraphe, ID stable w{œuvre}.c{chapitre}.p{index} ;
• balisage conservé sous forme de jetons inline (<i>, <b>, <br/>, ancres de notes) dont l'équilibre est vérifié à la sortie ;
• chaque segment porte source_hash, type (narration, dialogue, poème, titre, système/interface) détecté par heuristique, et char_count.
Arcs. Découpage des chapitres en arcs de 50 à 100 chapitres, d'abord par frontières naturelles (changement de volume, de lieu repéré en pré-passe), sinon par taille fixe. Un arc est l'unité de parallélisme.
5. Modèle de données (PostgreSQL)
Table
Contenu essentiel
works, arcs, chapters, segments
IR, hashes, statuts d'ingestion
entities
id, type (personnage, lieu, secte, technique, objet, titre, concept de lore), nom canonique zh, first_chapter, revealed_at_chapter par fait
aliases
entity_id, forme zh (nom, surnom, titre, abréviation), plage de chapitres de validité, fréquence
term_decisions
entity_id, traduction française, stratégie (translittération, traduction, hybride, keep), justification, confiance, valid_from_chapter, valid_to_chapter, version, auteur de la décision (nomenclature, namer, council, human, inherited)
character_facts
genre, âge, statut, traits de voix, date de révélation (anti-divulgation)
address_matrix
(locuteur, interlocuteur) → tu/vous, formule d'appellation, plage de chapitres
style_guide
voix narrative, temps, registre par genre de scène, règles de ponctuation, versionné
summaries
niveau (chapitre, arc, œuvre), texte, version
segment_terms
dépendance segment ↔ entité/décision (alimente l'invalidation)
translations
segment_id, attempt, texte, context_hash, idempotency_key, statut (draft, accepted, flagged, stale)
qa_results
contrôles déterministes, scores MQM, verdict, juge utilisé
llm_calls
rôle, modèle, prompt_version, tokens (entrée, sortie, cachés), latence, coût, idempotency_key, requête et réponse archivées
runs
manifeste de run : versions de modèles, prompts, bible, configuration
Règle de versionnage : term_decisions et style_guide ne sont jamais modifiées en place. Toute modification crée une nouvelle version et déclenche l'invalidation décrite en section 10.
6. Phase 2 : pré-passe corpus
C'est l'étape la plus structurante. Une mauvaise décision ici se propage sur toute l'œuvre.
Map. Pour chaque chapitre, un appel d'extraction structurée (JSON schema) : entités et alias rencontrés, relations, faits sur les personnages, termes de lore, registre des dialogues, résumé en 5 à 10 lignes. Ces appels sont indépendants, donc parallélisables et éligibles à l'API Batch.
Reduce.
1. Résolution d'entités : regroupement des alias (même personnage sous plusieurs noms, titres changeants) par règles puis validation LLM des regroupements ambigus.
2. Fréquences et première apparition par entité.
3. Décision de traduction des termes, par ordre décroissant de fréquence, selon les trois niveaux décrits ci-dessous. Chaque décision est justifiée et enregistrée ; une entité sans décision tranchée reste explicitement non décidée.
4. Fiches personnages à date et matrice d'appellation.
5. Résumés hiérarchiques : chapitre → arc → œuvre.
6. Guide de style : voix narrative, temps verbal dominant, registre par type de scène, traitement des chengyu, de la poésie, des onomatopées, des « messages système » typiques du genre.
Nommage des entités : trois niveaux explicitement séparés (D-N1…D-N11, `docs/plan.md` §4.2) :
• Mécanique : translittération déterministe par profil source (pinyin, Hepburn, aucune) — pinyin sans marques de ton, nom de famille en premier dans le cas de référence zh→fr. Elle produit une **liste bornée de candidats** (forme par défaut en tête, variantes d'ordre et d'espacement) : **indicative, jamais une décision** dans la pré-passe normale (D-N11).
• Éditorial : décision LLM contextuelle par lots, rôle `namer` (optionnel, repli `analyst`) — conserver (`keep`), traduire, translittérer ou hybride. Le `namer` tranche **toutes** les entités encore non décidées, y compris celles qui ont un candidat mécanique (pinyin/Hepburn) ; une entité qu'il omet reste explicitement non décidée. Une translittération doit **réutiliser un candidat** : une forme hors liste est ramenée au candidat par défaut (compteur `transliteration_normalized` et log visibles). La politique de noms par œuvre est **contraignante** : `keep` est forcé déterministiquement vers la forme source, `translate` est contraignant (toute violation est routée au conseil par la revue), `meaningful` est jugé par le `namer`, `auto` ne contraint rien. Une décision n'est écrite que si elle a été tranchée : le repli « identité » n'est jamais persisté, et la conservation d'une forme source est un **choix tracé** (stratégie, justification, confiance, auteur), pas un défaut silencieux. Les principes (noms de personnes jamais traduits sauf surnom descriptif ; toponymes composés : nom propre conservé + générique traduit ; noms communs — factions, techniques, objets, titres, lieux descriptifs — : traduction sémantique stable, une seule forme, forme courte optionnelle ; cohérence entre entités composées) vivent dans le prompt versionné `prompts/v5/namer.md`, paramétré par les langues source et cible — aucune table par paire de langues dans le code. En cas de doute, la confiance est baissée plutôt que tranchée. Le seul chemin qui persiste encore une décision mécanique est le **repli dégradé visible** quand `prompts/{version}/namer.md` est absent (bilan de job explicite).
• Contrôle : relecture croisée (autre modèle, couverture complète — le plafond des 200 décisions les plus fréquentes est aboli) et routage par risque vers un appel de « conseil » sur le modèle fort : désaccord avec forme proposée, `keep` non confirmé sur un type commun, violation de la politique de noms par œuvre (un `translate` imposé non respecté), confiance sous le seuil, collision, incohérence d'entité composée. Les collisions (deux entités, même traduction ; une entité, deux traductions) et les entités composées (alias inclus par sous-chaîne, table d'alias existante) sont détectées mécaniquement ; jamais de réécriture automatique — un cas non tranché reste visible au bilan.
Les décisions sont persistées en versions append-only (`TermDecision` : stratégie, justification, confiance, auteur) ; `confidence` est renseignée par le `namer` (œuvres zh/ja après une pré-passe fraîche, périmètre complet vu par le `namer`) et reste un signal de routage par risque, pas un score calibré. Les décisions déjà persistées (`human`, `inherited`, lots précédents) ne sont jamais re-tranchées : un backfill des anciennes bibles exige `rename-entities` (job `rename`, append-only, aperçu d'impact, invalidation ciblée en fin de course) ou une nouvelle œuvre, sans rejeu automatique.
Hors nommage d'entités : les appellations de parenté et de statut (师兄, 大哥, 前辈…) sont décidées par couple de relation dans `address_matrix` (forme descriptive à la première occurrence, puis forme courte stable) ; le tu/vous par couple (locuteur, interlocuteur) et par plage de chapitres, pas par scène ; les chengyu rendus par leur sens avec le moins de glose possible, jamais d'explication entre parenthèses (guide de style).
7. Phase 3 : assemblage de contexte et traduction
7.1 Assemblage déterministe du contexte
Pour chaque fenêtre de traduction (une scène ou 2 000 à 4 000 caractères chinois, découpée sur frontières de paragraphes), l'activité construit le prompt ainsi :

**État d'implémentation (09/12)** : le traducteur découpe un chapitre en fenêtres selon le budget de sortie estimé (`translation/translator.plan_translation_windows` : plafond du rôle et du modèle, marge de sécurité, continuité par `window_tail`) ; un chapitre court reste donc une seule fenêtre, un chapitre long est subdivisé. La cible historique de 2 000–4 000 caractères n'est pas une constante de découpage : le découpage est piloté par les limites techniques et les bornes qualité. Le lotissement dynamique de la section 8.2 reste propre au juge, pas à la segmentation IR.
1. Préfixe stable (identique pour toute l'œuvre, placé en tête pour le prompt caching) : consignes, guide de style, résumé de l'œuvre (fold des résumés d'arc, tronqué au budget du préfixe), noyau de bible (personnages principaux, règles de nomenclature).
2. Bloc d'arc : résumé d'arc et glossaire de l'arc (changent peu).
3. Entités présentes : détection par correspondance exacte (Aho-Corasick) des alias dans la fenêtre ; injection des décisions de traduction, des fiches à date et des lignes de address_matrix pertinentes.
4. Continuité : résumé du chapitre précédent et dernières lignes traduites de la fenêtre précédente.
5. Fenêtre source avec IDs de segments.
Le context_hash est calculé sur les blocs 1 à 5 (refs et versions des résumés d'arc et d'œuvre compris) plus la version de prompt et la configuration du rôle. Il alimente la clé d'idempotence (D8).
7.2 Étape d'analyse de scène
Un appel court en amont produit : locuteurs et interlocuteurs de chaque réplique, registre, implicites, références culturelles, passages à risque (poésie, jeux de mots). Cette analyse est injectée dans le prompt de traduction et stockée. Si le modèle est suffisamment fort, elle peut être fusionnée avec la traduction en raisonnement interne ; elle reste séparée tant que le benchmark ne montre pas d'écart.
7.3 Traduction
• Rôle translator, raisonnement activé.
• Sortie : JSON [{id, fr}], un objet par segment source, sans fusion ni découpage de paragraphes.
• Rendu des dialogues avec guillemets droits neutres dans la sortie modèle ; la conversion typographique est faite en post-traitement (section 9).
• Interdits explicites : ajouts, omissions, explications, ajout de notes.
• Température basse. Graine fixée si le fournisseur la supporte (sans en dépendre pour la reproductibilité).
8. Phase 4 : QA et réparation
8.1 Contrôles déterministes (tous les segments)
• Alignement : un segment de sortie pour chaque segment source.
• Équilibre du balisage inline.
• Caractères CJK résiduels (hors cas autorisés).
• Ratio de longueur fr/zh dans une plage calibrée par type de segment.
• Nombres et unités présents des deux côtés.
• Noms propres : chaque alias détecté dans le source doit apparaître sous sa forme décidée dans la traduction.
• Répétitions et boucles de génération, phrases tronquées.
• Ponctuation des dialogues (guillemets ouverts/fermés).
• Détection de tu/vous incohérent avec address_matrix (heuristique sur les pronoms et formes verbales proches de la réplique).
8.2 Juge LLM
• Rôle judge, famille différente du traducteur (D14).
• Grille MQM simplifiée : exactitude (erreur, omission, ajout), terminologie, fluidité, style/registre, cohérence. Chaque erreur est localisée par ID de segment et classée par sévérité (mineure, majeure, critique).
• Score MQM **normalisé par le volume source** (poids critique 25 / majeure 5 / mineure 1 / cosmétique 0, `score_version` estampillé) ; la confiance déclarée du juge est un signal **séparé**, plus mélangé au score. Verdict **par segment**, jamais par chapitre entier.
• Agrégation multi-passes **sans perte** : clé de vote `(segment, catégorie)`, sévérité = max des passes, plancher de conservation pour un défaut critique vu par une minorité de passes, **passe de confirmation** dédiée (même rôle `judge`) avant réparation (`docs/plan.md` §4.3).
• Contrôles génériques sans LLM (copie de source, script/langue de sortie, encodage, méta-texte, délimiteurs, répétitions), gradués `blocking`/`warning` selon la doctrine du plan (§2.2).
• Estimation de qualité automatique supplémentaire (QE de type COMET) : **non planifiée**, soumise à une décision écrite (`docs/plan.md` §5/J9) ; signal indépendant du LLM, à valider sur le jeu annoté avant tout routage.
• Le juge est calibré sur un jeu annoté par un humain (≥ 60 segments par paire : 30 dev + 30 test, objectif 200), une seule fois pendant la mise au point (hors production, donc compatible avec le 100 % automatisé du run) ; seuils versionnés (`ThresholdSet`, `docs/plan.md` §2.1).

**Lotissement dynamique des appels du juge (26/10)** : les paragraphes IR et leurs IDs restent inchangés ; seuls leurs groupes d'appel varient. Chaque lot est contigu et borné simultanément par le contexte du modèle, le minimum du `max_token` du rôle et du `max_output_tokens` publié, le prompt fixe réel, une estimation conservatrice du source + candidat, une réserve de raisonnement et des bornes qualité indépendantes des maxima matériels. Les métadonnées sont épinglées dans `ModelsConfig.window_limits`, les instantanés de configuration et les manifestes ; leur absence dans un ancien manifeste est tolérée lors de la comparaison afin de préserver l'idempotence du gel au déploiement. À défaut de métadonnées, des valeurs conservatrices reproduisent approximativement l'ancien lot de 25 segments (`JUDGE_BATCH_SIZE` reste le mode fixe explicite de compatibilité). Le plan est versionné ; sa clé ne dépend que de ses paramètres et des IDs du lot, afin qu'une répartition ailleurs n'invalide pas un lot inchangé. Sur troncature structurée, tous les lots fautifs du balayage sont divisés avec de nouvelles clés ; les succès déjà obtenus sont conservés sans relecture, puis repris du cache lors d'une nouvelle invocation. Un parent déjà journalisé comme tronqué est pré-divisé sans nouvel appel, y compris si une annulation plus ancienne partage sa clé. Un paragraphe seul tronqué reste un échec explicite.

8.3 Routage
segment traduit
   ├─ échec déterministe `blocking`        → réparation ciblée (max 2 tentatives)
   ├─ défaut majeur/critique (confirmé)    → réparation ciblée (max 2 tentatives)
   ├─ échec `warning` seul / doute         → statut `flagged` + score publié
   └─ sinon                                → `accepted`
   (statut calculé **par segment** ; fenêtre = agrégat du pire segment pour la réparation)
La réparation ciblée renvoie au modèle uniquement les segments fautifs, avec l'erreur décrite par le juge et le contexte de départ. Elle ne réécrit pas la fenêtre entière. Un segment flagged est publié tel quel, avec son score : c'est une donnée pour la comparaison future, pas une demande de relecture.
9. Phase 6 : export et typographie par profil de langue cible
Post-traitement déterministe, couvert par une suite de tests unitaires :
• guillemets français « » avec espaces insécables intérieures, guillemets imbriqués “ ” ;
• conversion des citations chinoises (“ ”, 「 」, 『 』) vers la convention retenue ;
• espace insécable avant : et espace fine insécable avant ; ! ? » ;
• points de suspension, tirets, apostrophes typographiques ;
• normalisation des nombres, unités et ordinaux (1er, 2e) ;
• cohérence de la casse des titres de chapitres.
Reconstruction de l'EPUB à partir de l'IR : métadonnées, table des matières, balisage préservé, glossaire optionnel en annexe (D13), fichier bilingue d'alignement en JSONL pour la comparaison.
10. Cohérence, invalidation et reprise
10.1 Audit par arc
Après traduction d'un arc, une activité interroge la base :
• un même terme traduit de plusieurs façons (recherche des variantes dans les traductions acceptées) ;
• noms divergents ou orthographes déviantes ;
• tu/vous incohérents ;
• apparition de nouvelles entités sans décision enregistrée ;
• dérive de style mesurée sur échantillons (longueur moyenne des phrases, lexique, ponctuation).

Depuis G-1, l'audit n'est plus en lecture seule : les écarts `blocking` localisés sont invalidés au niveau du segment, re-traduits avec les mêmes garde-fous que la production puis re-audités, bornés par `audit_max_rounds` (2) et arrêtés dès que les écarts ne baissent plus. Les rondes sont persistées (`audit_findings`) ; les `warning` sont rapportés sans réécriture. G-2 ajoute la dérive stylistique : métriques déterministes par chapitre et par arc (longueur de phrase, part de dialogue, ratio cible/source, richesse lexicale, ponctuation) comparées arc à arc par z-score borné, et verdict LLM échantillonné aux frontières d'arcs (rôle `analyst`, guide de style) — les deux en `warning`, sans re-traduction automatique. G-3 date les contrôles : entités révélées et décisions valides au chapitre, matrice d'appel en vigueur, et chaque écart T-V porte son `segment_id` — il est donc rouvrable par la boucle fermée.
10.2 Invalidation façon système de build
Si une décision de bible change (nouvelle version d'un term_decision, d'une règle d'appellation, du guide de style), le système :
1. retrouve via segment_terms les segments dépendants ;
2. recalcule leur context_hash ;
3. marque stale ceux dont le hash change ;
4. met en file leur re-traduction, par priorité (impact, taille).
Seuls les segments dont le contexte injecté change sont retraités (D8). Une modification de décision sur un terme rare coûte donc très peu.
10.3 Reprise et idempotence
• Clé d'idempotence : hash(source_hash, context_hash, prompt_version, role_config).
• Avant tout appel LLM, l'activité consulte llm_calls et translations : si la clé existe avec une réponse valide, elle la réutilise sans rappel.
• Temporal assure retries avec backoff, timeouts par activité, reprise après crash du worker ou du conteneur.
• Historique Temporal borné : les workflows manipulent des IDs, jamais de gros contenus ; ChapterWorkflow est un workflow enfant, et BookWorkflow utilise continue-as-new pour éviter la saturation de l'historique sur des milliers de chapitres.
11. Parallélisme et ordonnancement
1. Pré-passe (map) : massivement parallèle, plafonné par le budget de débit. `llm_phase_concurrency` borne les unités indépendantes en vol par phase (défaut 4) ; 0 = illimité, borné seulement par le nombre d'items, `llm_max_concurrency` et le débit.
2. Gel de la bible v0 après reduce et contrôle qualité.
3. Arcs en parallèle : jusqu'à N arcs simultanés (N configurable). À l'intérieur d'un arc, les chapitres sont séquentiels pour garantir la continuité avec les dernières lignes traduites.
4. Démarrage d'un arc : puisque l'arc précédent n'est pas encore traduit, la continuité initiale vient du résumé de pré-passe et du dernier paragraphe du source de l'arc précédent. Une passe de couture retraduit après coup les deux ou trois premiers chapitres de chaque arc avec les vraies dernières lignes traduites de l'arc précédent.
5. Audit global puis re-traduction ciblée des écarts (section 10).
Contrôle de débit : file de tâches Temporal avec concurrence par worker, **limiteur applicatif d'appels par seconde par backend** (intervalle minimal strict, partagé par toutes les passerelles d'un processus — worker Temporal et gestionnaire de jobs ; portée processus-local, aucun limiteur distribué), jetons de débit (RPM/TPM) côté fournisseur/proxy externe, plafond de budget en dollars par run (signal Temporal : pause automatique à 90 %, arrêt à 100 %).
12. Passerelle LLM et rôles de modèles

> **Mise à jour 25/10** — ce chapitre décrit la passerelle `httpx` d'origine et la
> configuration par fichier. La migration LiteLLM (`docs/plan-migration-litellm.md`)
> l'a remplacée : la configuration (backends, modèles, rôles) vit **en base**,
> éditée uniquement par la webui (écran « Modèles » — `models.yaml` supprimé avec
> son repli et son import, D-M29) ; les appels passent par le SDK LiteLLM
> (params de thinking natifs, D-M21) ; le modèle de repli (`fallback`) est
> supprimé (D-M17). Les invariants (specs, manifeste, provenance, invalidation)
> sont inchangés.
Rôles configurables en base (`llm_roles`, édités dans la webui ; le `spec` effectif de chaque rôle est inclus dans le manifeste de run) :
Rôle
Exigences
extractor
Sorties structurées fiables, coût bas, parallélisable (Batch)
analyst
Raisonnement moyen, analyse de corpus (alias, types, regroupements), repli du `namer`
namer
Décisions éditoriales de nommage (optionnel), famille distincte de `reviewer` et `council`
summarizer
Résumés chapitre -> arc -> œuvre
translator
Meilleur modèle disponible, long contexte, raisonnement activé
second_chance_translator
Re-traduction des fenêtres flaggées (optionnel), strictement plus fort que `translator`
judge
Famille différente du traducteur, sorties structurées, calibrage MQM
reviewer
Relecture des décisions de bible, famille distincte du `namer`
council
Modèle le plus fort, pour les arbitrages rares
chapter_rule_generator
Assistant de règle de chapitres (appel ponctuel par œuvre)
Capacités exigées du fournisseur : API OpenAI-compatible (chat completions ou Responses), JSON schema strict, contexte d'au moins 200 000 tokens, prompt caching. Souhaitées : API Batch, graine déterministe.
Compatibilité OpenAI : les appels passent par le SDK LiteLLM, en chat completions (`litellm.acompletion`) ou en protocole Responses (`litellm.aresponses`) selon le backend configuré. Aucun appel spécifique à un fournisseur dans le code métier. Les différences (cache, raisonnement) sont encapsulées dans la passerelle (`factory/llm/client.py`) et l'adaptateur, testés par un jeu de contrats.
Raisonnement par rôle : les réglages du modèle et du rôle en base (`llm_models`, `llm_roles`, édités dans la webui) pilotent la pensée des modèles hybrides — `thinking: true|false` (bascule de la pensée par requête) et `reasoning_effort: low|mid|high|xhigh` envoyé uniquement s'il est posé (sinon le backend choisit son niveau ; « mid » normalisé vers « medium »). La bascule et l'effort sont émis dans **deux vocabulaires**, car les backends ne parlent pas la même langue : `metadata.enable_thinking` (inférence locale : vLLM/SGLang/llama.cpp) et `reasoning` (objet unifié OpenRouter : `enabled` + `effort`). Un backend qui ignore un champ inconnu ne perd rien ; `thinking: false` est ainsi réellement opérant sur les deux (mesuré : `metadata` seul est ignoré par OpenRouter, qui produisait 122 tokens de raisonnement par appel de juge ; avec `reasoning` : 0). Un endpoint qui **exige** le raisonnement (OpenRouter : « Reasoning is mandatory ») voit la requête relâchée plutôt que l'appel échouer — dégradation de livraison assumée, mémorisée par modèle. Voix synchrone et batch identiques. L'identifiant effectif du rôle (modèle + raisonnement) entre dans `context_hash`, les clés d'idempotence et le manifeste : changer un réglage re-traite le rôle, comme dans un build (D8).
Robustesse : détection des réponses vides, tronquées ou non conformes au schéma, remontées typées (`LlmResponseError`, `LlmTruncatedError`) et réparées par un appel différent (`complete_resilient`, chaque repli portant sa propre clé d'idempotence) ; aucun repli de modèle (D-M17). Les retries sont une couche **applicative** unique (D-M25 revise) : le SDK est emis avec `num_retries=0`, la passerelle rejoue les pannes transitoires avec backoff borne et `Retry-After`, et l'epuisement remonte en `LlmTransportError` (jamais `LlmResponseError`, donc aucun replay de reparation). Les reglages admin `llm_max_attempts` (1..15, defaut 3), `llm_retry_base_delay_s` (defaut 1 s) et `llm_retry_max_delay_s` (defaut 30 s) portent la politique. Le nombre de requêtes en vol vers le backend est plafonné par la passerelle (FACTORY_LLM_MAX_CONCURRENCY, 0 = illimité) : les appels en excès patientent dans une file d'attente avant émission, le limiteur étant partagé par toutes les passerelles du worker Temporal. Le **débit** est plafonné séparément (FACTORY_LLM_RATE_LIMIT_PER_SECOND, défaut 1 appel/s par backend, 0 = illimité ; surcharge nullable par backend dans `llm_backends.rate_limit_per_second`) : un intervalle minimal **strict** entre deux émissions d'un même seau, partagé par toutes les passerelles d'un processus (worker Temporal, gestionnaire de jobs), sans limiteur distribué. Chaque tentative, retries et replis de transport compris, franchit cette porte juste avant son emission. Chaque appel est borné par FACTORY_LLM_TIMEOUT (600 s par défaut, aligné sur le `request_timeout` des proxys OpenAI-compatibles courants ; connexion 10 s) : en non-streaming la réponse n'arrive qu'à la fin de la génération, la borne doit donc couvrir les fenêtres les plus lentes — c'est un levier de transport, sans effet sur les clés d'idempotence (invariant 6). La connexion et les réglages viennent de la base (`llm_backends`, `llm_models`, `llm_roles`, édités dans la webui) ; `.env` ne fournit que la connexion par défaut des appels sans backend rattaché.
13. Observabilité et coûts
• Chaque appel est journalisé dans llm_calls : rôle, modèle, version de prompt, tokens (entrée, sortie, cachés, de raisonnement), latence, coût, clé d'idempotence, charge utile archivée.
• Tableaux de bord (Grafana en phase 2, requêtes SQL d'abord) : coût par phase, par arc et par chapitre ; taux de réparation ; taux de segments flagged ; taux de succès du cache ; latence.
• Modèle de budget (à calibrer sur le pilote) : tokens traités ≈ source × [pré-passe ~1,2 + traduction (source + contexte ~0,5 + sortie ~1,5) + juge ~2,5 + réparations ~15 %]. Soit un ordre de grandeur de 8 à 10 fois le volume source, dont la majorité en entrées cacheables. Le chiffre réel dépend des tarifs et du taux de cache et doit sortir du pilote, pas de cette estimation.
• Pilote obligatoire : 20 chapitres de bout en bout avant toute montée en charge, avec extrapolation de coût et de durée.
14. Évaluation et préparation à la comparaison humaine
• Manifeste de run : modèles, prompts, versions de bible, configuration, commit Git. Toute traduction est reproductible et attribuable.
• Brouillons conservés : traduction initiale, réparations, version finale, pour mener des ablations (valeur de la pré-passe, de la scène, du juge, de la réparation).
• Banc d'essai interne : 10 à 20 extraits stratifiés (dialogues, action, poésie, lore dense, humour) pour comparer les versions de prompts et de modèles pendant le développement. Idéalement avec des références humaines publiées lorsqu'elles existent.
• Protocole de comparaison future : échantillonnage stratifié identique pour humain et machine, relecture en aveugle, grille MQM commune, accord inter-annotateurs mesuré, tests statistiques sur les écarts.
• Contamination : au moins une œuvre peu diffusée comme témoin ; une œuvre célèbre ne mesure pas seulement la traduction, mais aussi la mémorisation. Enregistrer pour chaque œuvre son degré de notoriété.
• Dérive stylistique : mesurée automatiquement (section 10.1) et par échantillons à intervalles réguliers.
15. Déploiement
• docker-compose.yml unique, variables dans .env, secrets hors dépôt.
• Images épinglées par digest ; dépendances Python verrouillées (lockfile) ; version de Temporal figée pendant un run ; le point de terminaison LLM reste externe (aucune version à figer dans ce projet).
• Volumes : pgdata, artifacts.
• Sauvegarde : pg_dump planifié et copie du volume d'artefacts ; test de restauration avant le pilote.
• CLI : translate-factory ingest|prepass|translate|audit|export|status|cost, chaque commande idempotente.
16. Aspects juridiques et éthiques
Les web-novels sont des œuvres protégées. Le POC de recherche et de comparaison reste interne : pas de publication des traductions sans autorisation des ayants droit. Vérifier aussi les conditions d'usage des fournisseurs LLM pour le contenu envoyé. Les données ne sont conservées qu'en local.
17. Risques principaux
Risque
Impact
Mitigation
Mauvaise décision de bible
Propagation sur toute l'œuvre
Contrôle croisé, invalidation ciblée, audit
Coût supérieur aux prévisions
Arrêt du projet
Pilote, plafond de budget, Batch, caching
Biais du juge LLM
QA illusoire
Famille différente, calibration, contrôles déterministes
Dérive de style longue distance
Œuvre hétérogène
Guide de style, mesures, passes de couture
Source sale ou incomplet
Erreurs structurelles
Rapport d'ingestion, arrêt sur anomalie
Limites de débit du fournisseur
Retards
Jetons de débit, backoff, fallback
Fournisseur indisponible ou changement de modèle en cours de run
Incohérence
Modèle épinglé dans le manifeste, alerte sur changement
Contamination des données d'entraînement
Mesure faussée
Œuvre témoin peu connue
18. Feuille de route
Jalon
Contenu
Critère de sortie
M0
Schéma Postgres, ingestion, IR, rapport d'anomalies
3 œuvres ingérées sans perte, tests d'alignement verts
M1
Pré-passe sur 20 chapitres, bible v0, revue croisée
Collisions résolues, décisions justifiées
M2
Traduction, QA déterministe, juge, réparation sur ces 20 chapitres
Banc d'essai passé, coût et durée extrapolés
M3
Temporal complet, idempotence, reprise sur crash, budget
Test de coupure en plein run sans doublon
M4
Parallélisme par arc, passe de couture, audit, invalidation
Run complet sur une œuvre de 1 000+ chapitres
M5
Export EPUB, typographie, JSONL d'alignement
EPUB valide, suite de tests typographiques verte
M6
Protocole de comparaison humaine, échantillonnage stratifié
Jeu d'évaluation prêt
19. Hypothèses à confirmer
• Le fournisseur retenu offre JSON schema strict, un contexte d'au moins 200 000 tokens et un cache de prompt ; sinon la section 7 et le budget (section 13) doivent être revus.
• Cas de référence : les œuvres sont en chinois (simplifié, ou traditionnel converti sans perte) et la cible est le français ; la généralisation à toute paire s'appuie sur les profils de langue (`factory/languages.py`).
• Cas de référence : le français cible est le français de France, avec la typographie de l'édition française (profil `fr`) ; les autres cibles sont identité au départ.
• L'infrastructure d'exécution est une machine unique ou un petit hôte ; la montée vers un cluster ne change que le déploiement de Temporal et de Postgres.