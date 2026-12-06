# Handover - investigation du juge (etat au 2026-12-06)

## 0. Objet et regle de lecture

Ce document est un point d'entree autonome pour reprendre l'investigation du juge
sans refaire les experiences closes. Il resume l'etat, les mesures, les decisions
D-J19 a D-J37, ce qui est exclu, les hypotheses encore ouvertes, les artefacts et
les pieges. Il ne remplace ni `docs/plan.md` ni `docs/CHECKLIST.md` : en cas de
divergence, ces deux fichiers font foi.

Regle de lecture : les experiences D-J19 a D-J32 sont closes, D-J33 acte
l'avis consultatif comme etat cible durable, D-J34 a D-J36 documentent trois
changements de code, et D-J37 l'hygiene/statut du juge ; tous sont fusionnes mais
**non deployes**. Ne pas les relancer pour "verifier"
un resultat deja etabli. Aucune nouvelle experience juge ne doit demarrer sans
une decision operateur explicite ; le cas echeant, elle devra etre
pre-enregistree, sur une hypothese nouvelle, avec un budget et un critere de
succes fixes avant tout appel LLM.

## 1. Contexte et etat courant

- Date de reference : 2026-12-06.
- Branche de reference : `litellm`, commit `8cea1ad` (merge des lots du 06/12 :
  sequence pipeline, plan equilibre, QA multilingue, hygiene/statut du juge,
  bible/qualite).
- Image deployee : `translation-factory:litellm-1f9265e` (anterieure au HEAD ;
  elle contient le plan v2 et l'editeur avance, pas les lots du 06/12).
  **HEAD `8cea1ad` n'est pas deploye** : le conteneur `tf-web` tourne l'image
  precedente. Aucune migration, aucun changement de configuration de
  production n'a ete applique pour D-J34 a D-J37.
- Conteneur : `tf-web` sur la machine distante `ai`
  (`ssh <ai-user>@<ai-host>`), port `0.0.0.0:8000`, HTTP 200.
- Donnees preservees lors du deploiement : base
  `<remote-workspace>/translation-factory-data/db/factory.db` inchangee
  (5 341 184 octets avant et apres), volume artefacts inchange, `secret_key`
  mode 0600 inchange, comptes identiques (1 admin, 1 user, 1 work, 1 010
  segments, 827 traductions, 871 `llm_calls`). Aucun nettoyage, aucun merge.
- Juge de production : `deepseek/deepseek-v4.1-flash-1017`, famille DeepSeek,
  thinking coupe, `max_token:32768`, `output:json_schema`, prompt v5.
- Passes de production : 3 par defaut, 10 en mode renforce
  (`src/factory/qa/judge.py`), seuils de capacite `kappa >= 0.30` et
  `ECE <= 0.10`.
- Etat de production cible : juge en **avis consultatif seulement** (D-J27),
  applique au routage par D-J30 et confirme comme **etat cible durable** par
  D-J33 (05/12/2026), pas un repli temporaire. Le juge signale et score
  (`flagged`), il ne
  declenche **jamais** de reparation. Seuls les controles deterministes
  bloquants autorisent `repair`; un echec deterministe `warning` signale sans
  reparer. `qa/routing.repair_targets` ignore les issues du juge
  (`src/factory/qa/routing.py`).
- Reference de calibration et d'adjudication : `anthropic/claude-opus-5.5`
  depuis D-J24, pour le juge uniquement. Le proxy `anthropic/claude-sonnet-5.5`
  reste la reference des autres usages (D-P2, D-J4, labels du jeu annote, E.6).
- Statut : **J9/R1 restent ouverts**, **parques par D-J33**. Aucune decision de
  ce handover ne les cloture. Le backlog juge de `docs/CHECKLIST.md` (section 10)
  est OPEN mais parke ; aucune autre experience juge n'est sur la feuille de
  route sans une nouvelle decision operateur explicite.
- Seconde chance : mecanisme differe distinct, gate `second_chance_enabled`
  toujours ferme par defaut. D-J30 ne l'a pas modifie.

## 2. Journal des decisions et mesures (D-J19 a D-J37)

### 2.1 Panel de requalification (meme protocole, 1 passe documentee par lot; reserve de l'audit de protocole plus bas)

Le jeu est inchange : 100 segments apparies (wpilot 60 + wwitness 40, dev 39 /
test 61), labels proxy `anthropic/claude-sonnet-5.5` fixes, 20 fenetres
(wpilot ch. 1-6, 9-18, 20; wwitness ch. 1-3). Chaque ligne donne le kappa majeur
test, l'exactitude test, le kappa E.6 test et l'ECE.

| Decision | Juge | kappa majeur test | exactitude test | kappa E.6 test | ECE | Verdict |
|---|---|---:|---:|---:|---:|---|
| D-J19 (02/12/2026) | `deepseek/deepseek-v4.1-flash-1017` | 0.138 | 0.754 | 0.076 | 0.715 | PAS eligible |
| D-J20 (02/12/2026) | `google/gemini-3.1-pro-preview` | 0.041 | 0.787 | 0.087 | 0.847 | PAS eligible |
| D-J21 (02/12/2026) | `openai/gpt-6.1-sol` | -0.011 | 0.754 | 0.061 | 0.693 | PAS eligible |
| D-J23 (02/12/2026) | `z-ai/glm-5.3-flash` (juge = traducteur, diagnostic) | -0.059 | 0.787 | 0.076 | 0.746 | PAS eligible |

Details utiles du panel :

- D-J19 : kappa majeur dev -0.066 (exactitude 0.872); 32 appels juge (31 ok, 1
  troncature divisee), cout juge 0.0457 USD + analyste 0.1888 USD = 0.2345 USD,
  plafond 5 USD.
- D-J20 : kappa majeur dev -0.040 (exactitude 0.897); 42 appels (40 ok, 2
  erreurs retentees), cout 5.4827 USD + analyste 0.2539 USD = 5.7367 USD,
  plafond 8 USD.
- D-J21 : kappa majeur dev -0.040 (exactitude 0.897); E.6 dev 0.198
  (exactitude 0.590); 38 appels tous ok, analyses de scene rejouees du cache
  gemini (0 appel analyste), cout 1.3551 USD, plafond 8 USD.
- D-J23 : E.6 dev 0.091; sur le pli test, prevalence humaine `repair` 11/61 =
  0.180, machine `repair` 2/61, TP 0 / FN 11 / FP 2 / TN 48, sensibilite 0.0,
  specificite 0.96, acceptation machine 59/61 = 0.967. Le juge glm n'emet aucun
  defaut majeur sur les 14 segments `repair` du jeu complet. Cout 0.0914 USD,
  plafond 8 USD. Ce n'est pas un defaut de mapping : c'est l'effet d'une classe
  rare avec un juge tres laxiste.
- D-J22 n'apparait pas dans le registre. `hy4-flash` a ete arrete par decision
  operateur, sans chiffres; `tencent/hy4` n'a deliberement pas ete lance. Ne pas
  relancer hy4 ni tencent/hy4.

### 2.2 Autres unites et decisions

- **Ablation du nombre de passes (03/12/2026, non-production)** : bras 1 / 3 /
  10, 60 segments, 20 lots, 280 appels, cout 0.3815 USD (capture totale 0.7860
  USD, pire cas 1.9782 USD, plafond 25 USD). Kappa majeur contre proxy :
  -0.037 / 0.144 / 0.064; kappa E.6 semantique : -0.016 / 0.015 / 0.006. Le
  delta primaire 1 -> 10 est +0.023 (IC [-0.013, 0.071]), non materiel. 3 passes
  est le coude : meilleur F1 exact contre Kimi (0.426 contre 0.298 et 0.304) et
  meilleur kappa majeur binaire (0.144). A 10 passes, 72.8 % des occurrences
  sont des doublons, le rendement unique tombe a 5.3 %, et l'accord avec Kimi
  baisse de 0.130 a 0.039 (delta -0.091, IC [-0.242, -0.002]). Le nombre de
  passes n'explique pas le kappa; il deplace le point de fonctionnement vers
  plus de severite et multiplie cout et latence.
- **Coherence des prompts traducteur / juge (03/12/2026, non-production)** :
  audit externe Kimi sur 2 cas rejoues, verdict `partially_explains`. Quatre
  asymetries plausibles : typographie avant/apres post-traitement, scene
  complete contre scene compacte (les `Implicites` manquent au juge), severites
  critical/major qui se recouvrent, NOYAU DE LA BIBLE absent du juge. Limite
  majeure : le texte rejoue differe du texte historique, donc pas de claim
  causal sur le kappa historique. Cout total 0.61202394 USD, plafond 10 USD.
- **Audit de protocole (03/12/2026, lecture seule, sans LLM)** : la production
  est bien configuree 3 / 10 passes. Le panel est documente a 1 passe par lot,
  mais les seules sorties brutes survivantes sont a 3 passes et reproduisent
  exactement les valeurs GPT publiees. Sur ce fichier, 1 passe donne kappa test
  -0.106 et 3 passes -0.011, avec 2 changements de verdict : le nombre de passes
  change la mesure, pas l'arithmetique. L'arithmetique du recalcul est valide,
  mais l'interpretation "le panel mesure le juge de production" ne l'est pas.
  C'est cet audit qui a declenche l'ablation 1 / 3 / 10.
- **D-J24 (04/12/2026, reference Opus 5.5)** : `anthropic/claude-opus-5.5`
  devient la reference humaine designee pour la calibration et l'adjudication
  du juge. A N = 60 : kappa majeur juge 0.302 (IC [-0.050, 0.792]), ECE 0.281
  (IC [0.163, 0.399]), sensibilite 0.500, specificite 0.948, TP 1 / FN 1 / FP 3
  / TN 55; bras 1 / 3 / 10 kappa 0.366 / 0.294 / 0.222 et ECE 0.251 / 0.229 /
  0.244; Kimi kappa 0.302, ECE 0.405. Kappa test seul 0.278, ECE test 0.343;
  le bras 1 passe le kappa test (0.453) mais echoue l'ECE test (0.302). Cout de
  l'adjudication Opus 0.706964 USD, plafond 30 USD.
- **Amendement D-J24 (N = 100)** : l'or Opus etendu a 100 cas supersede le
  0.302 sur 60 cas pour le juge et le proxy. Juge kappa 0.115 (IC [-0.078,
  0.424]), ECE 0.319 (IC [0.228, 0.419]), proxy kappa -0.080, 5 repairs Opus
  dont le juge en attrape 1 et le proxy 0. Test seul : kappa 0.168 / ECE 0.375;
  eligibles seuls N = 94 : kappa 0.155 / ECE 0.310. Cout de l'enrichissement
  Opus 0.350456 USD, plafond 20 USD.
- **D-J25 (04/12/2026, alignement de prompt)** : aligner la requete du juge sur
  celle du traducteur (typographie, scene complete, desambiguisation
  critical/major, NOYAU) est negatif. aligned-1 kappa 0.414 contre baseline
  0.474 (delta -0.060, IC [-0.402, 0.237]); aligned-3 -0.023 contre 0.366
  (delta -0.389, IC [-0.771, 0.000]); ECE 0.234 / 0.277, toujours > 0.10. Le
  kappa a trois classes et le QWK de severite baissent. 80 appels, cout 0.4061
  USD, plafond 25 USD.
- **D-J26 (04/12/2026, positifs de production)** : audit cas-temoin aveugle Opus
  5.5 sur un instantane de production. Le snapshot porte 17 lignes QA juge / 16
  segments flagges distincts, dont 7 severes (6 major + 1 critical) et 9
  mineurs, pas 15 severes. N = 32 (16 flagges + 16 controles), 8 appels, 0
  erreur, cout 0.413704 USD, plafond 20 USD. Les positifs severes sont 7/7
  reels a mineur ou pire, 4/7 confirmes major/critical (PPV 57.1 %, Wilson
  25.0-84.2 %), 3/7 reels mais degrades en mineur, 0 fabrique. Les mineurs sont
  6/9 reels, 3/9 fausses alertes. Les controles donnent 1/16 faux negatif
  major/critical (C024) et 6/16 mineur ou pire, 10/16 propres. Kappa binaire
  0.518, trois classes 0.367, severite 0.285; categorie exacte 10/16. Reparer
  chaque major du juge sur-reparerait 3/7 severes; accepter sur son acceptation
  manquerait 1 major + 5 mineurs sur 16 controles. Le juge est un triage utile,
  pas une porte autonome.
- **D-J27 (04/12/2026, avis consultatif comme etat cible)** : le juge reste
  avis consultatif seulement en production cible. Aucune porte autonome, aucune
  reparation automatique, aucune acceptation automatique sur la base de son
  verdict. La relecture humaine/Opus et les controles deterministes bloquants
  restent autoritaires. Seuils (`kappa >= 0.30`, `ECE <= 0.10`), modele
  (`deepseek/deepseek-v4.1-flash-1017`), prompt et passes (3 / 10) inchanges
  jusqu'a un remplacement mesure approuve. Tout changement futur doit etre une
  rubrique experimentale avec jeu enrichi pre-enregistre, split test/challenge,
  garde de capacite et approbation explicite de l'operateur.
- **D-J28 (04/12/2026, rubrique v7)** : 100 cas panel (39 dev / 61 test) + 32
  cas de production en cas-temoin (16 controles / 9 mineurs / 7 severes), en 1
  et 3 passes, 224 appels, 0.91677705 USD, plafond 25 USD, 2 erreurs de passe
  sur une fenetre. Le kappa a la barre majeure s'ameliore nettement : panel v5
  0.115 -> v7 0.469; test 0.168 -> 0.570; challenge 0.518 -> v7-1 0.619. La
  precision majeure challenge passe de 0.571 a 1.000 (v7-1); C008/C011/C029 sont
  degrades en mineur; zero faux positif sur la barre majeure du challenge
  (v7-1); 3/6 repairs Opus manques; QWK plus bas; localisation exacte non
  amelioree.
  L'ECE acceptance reste 0.26-0.36 partout : panel 0.317 / 0.260; test 0.358 /
  0.292; held-out 0.351 / 0.304; challenge 0.345 / 0.362. La garde echoue
  partout; 3 passes ne corrigent pas l'ECE et degradent le kappa challenge
  (0.452 contre 0.619); 1 passe est le meilleur bras. Verdict : negative pour
  l'eligibilite (ECE), positive pour le design de severite; pas de promotion.
- **D-J29 (04/12/2026, calibration de confiance v2)** : jeu d'ajustement enrichi
  de 626 cas (39 dev + 587 labels Opus, 20 positifs dont 18 enrichis); test 61
  et challenge 32 inchanges, disjoints, zero recouvrement. Verdict combine FAIL
  pour v7-1 (ECE test 0.2565 / challenge 0.2546) et v7-3 (ECE 0.2331 / 0.2605);
  kappa inchange et bon (0.570 / 0.619 pour v7-1). L'AUC brute de la confiance
  est 0.604 / 0.619; tous les bins peuples restent surestimes. Le seul map qui
  passe numeriquement est une constante sans competence au taux de base
  (0.0798 / 0.0998), explicitement non eligible et rapportee seulement comme
  plancher de prevalence. `judge_calibration_v7.json` est un enregistrement de
  reproductibilite (`production_eligible = false`). La calibration post-hoc est
  close negative.
- **Calibration de confiance v1 (04/12/2026)** : map monotone ajuste sur dev
  seul, sans nouvel appel LLM. v7-1 : ECE test 0.1436 / challenge 0.1554;
  v7-3 : ECE test 0.0959 / challenge 0.1491; kappa inchange. Le bras v7-3 passe
  le test au point mais echoue le challenge; l'IC du test inclut 0.10. Verdict
  combine FAIL. Un leak exploratoire (valeurs test/challenge vues avant le
  gel du protocole) est divulgue; la conclusion negative ne depend pas de ce
  leak.
- **D-J30 (04/12/2026, avis consultatif applique au routage)** :
  `qa/routing.route` ne renvoie plus `repair` sur un defaut critical/major du
  juge; ces defauts produisent `flagged` (score conserve). Seuls les controles
  deterministes bloquants autorisent `repair`; un echec deterministe `warning`
  signale sans reparer. `qa/routing.repair_targets` n'accepte plus les issues du
  juge; sans cible deterministe, la liste est vide et la fenetre se publie
  `flagged`. Le comparateur operationnel de l'audit juge suit la meme regle.
  Seuils, score, statuts par segment, prompts, modele, passes et seconde chance
  inchanges. Tests : `tests/unit/test_routing.py`,
  `tests/unit/test_repair_targets.py`,
  `tests/integration/test_translation_pipeline.py`,
  `tests/unit/test_audit_judge_metrics.py`.
- **D-J31 (05/12/2026, experience v8 close `run_invalide`)** : l'experience
  pre-enregistree v8 (refonte de la confiance par segment, severite v7
  conservee) a ete executee sur `deepseek/deepseek-v4.1-flash-1017` (backend
  `bk_f00815c91768`, `openrouter`), protocole `3ec03a0`, harnais
  `scripts/audit/judge_v8.py` commit `c6c9667`. **Verdict fige
  `run_invalide`** : la regle d'exclusion est declenchee (test 12/61 = 19,67 %
  de segments a 0/3, seuil 5 %) et la couverture 3/3 test est 34/61 = 55,74 %
  (< 95 %). Aucun `v8-B`, aucun second annotateur, aucune promotion ; les
  metriques sont rapportees mais non interpretables (population primaire
  invalide). **Cause racine** : le modele ne renvoyait `segment_acceptance` que
  pour les segments presents dans la fenetre source et omettait les segments
  presents uniquement dans la traduction candidate ; `ParsedOutput.valid`
  etant tout-ou-rien, une omission invalide la passe entiere. 10/40 lots du
  panel ont perdu au moins une passe, 5 lots les trois ; 25 segments (12 test,
  13 dev) sont a 0/3. Aucune panne transport/5xx/troncature ; les 23 payloads
  en erreur sont des `segment_acceptance` invalides apres 2 tentatives. C'est
  une interaction harnais/payloads figes, pas une defaillance modele/backend,
  non modifiee en cours de run. **Metriques (non interpretables)** : test n=34
  3/3, kappa majeur indefini (0 repair Opus dans la population survivante), ECE
  0,401765 [0,253162, 0,560588], BSS -0,580058 [-1,612730, -0,139131], AUC
  0,656140 ; challenge n=32 kappa 0,452055, ECE 0,310938, BSS -0,233684, AUC
  0,710526 ; enrichi ECE 0,171738, BSS -0,067539 ; panel_dev ECE 0,214583.
  Predictions : P1 echoue (kappa test indefini), P2 echoue, P3 echoue (BSS),
  P4/P6 passent, P5 echoue test/dev/enrichi. **Appels/cout** : 489/489 payloads,
  519 tentatives HTTP, 466 ok, 23 erreur, 0 split, 0 not_run ; 1,16308054 USD
  sur plafond 25, point de controle 80 % non atteint, `consecutive_failures` 0.
  **Note d'environnement d'execution** : `tf-web` a ete recree en externe
  pendant le run avec l'image `translation-factory:litellm-94cbaaf` le
  `2026-12-05T00:49:47Z`, a la demande de l'operateur, par un autre agent ; le
  harnais n'a pas ecrit dans la base de production. **Suite** : v8 est close
  comme **run invalide, pas comme negatif scientifique** ; le protocole ne doit
  pas etre rejoue tel quel. Prochaine etape : un pre-enregistrement **v8.1**
  corrigeant l'interaction segments candidate-only / validite tout-ou-rien
  (construction des payloads et completude de la sortie par segment) et
  definissant la detection de ce defaut de harnais avant tout run payant ;
  v8.1 n'est ni concu ni execute par cette unite, sur approbation de
  l'operateur. J9/R1 restent ouverts ; seuils, modele et passes inchanges.
- **D-J32 (05/12/2026, experience v8.1 close `negatif_clair`)** : la reparation
  de payload pre-enregistree v8.1 (17 lignes source candidate-only sur 11 lots)
  a ete executee sur `deepseek/deepseek-v4.1-flash-1017` (backend
  `bk_f00815c91768`, `openrouter`), protocole `5f2bc5a`, harnais `5eba140`
  (protocole v8 `3ec03a0`, harnais v8 `c6c9667` en provenance). **Reparation
  deterministe** (`network_calls = 0`) : 489 payloads en entree, 33 modifies,
  456 identiques octet pour octet, 11 lots, 17 lignes source inserees (51
  occurrences), hash `dcf52c42...` -> `e0e6d9ff...` ; fusion 33 ecartes / 456
  conserves / 33 nouveaux / 489, idempotente. **Couverture** : test 61/61 a
  3/3, challenge 32/32 a 3/3, panel_dev 39/39, enrichi 587/587 ; 0 exclu.
  **Verdict fige `negatif_clair`** : test kappa 0,375427 (`>= 0,30`, passe),
  ECE 0,373934 (`> 0,10`, echec), BSS -0,510058 (echec, IC [-1,158970,
  -0,166370]), AUC 0,668132 ; challenge kappa 0,452055 (passe), ECE 0,310938
  (echec), BSS -0,233684 (echec, IC [-1,192677, 0,217834]), AUC 0,710526.
  L'ECE depasse 0,20 sur les deux jeux. Reference v7 sur la meme population et
  le meme evenement : ECE 0,358115 / 0,345313, AUC 0,604396 / 0,619433 ; v8.1
  est plus surestime que v7 sur le test et a un BSS negatif sur les deux jeux.
  Predictions : P1 passe la jambe kappa mais le test 0,375 est 0,195 sous v7-3
  0,570 (hors +/-0,10), challenge replique 0,452 ; P2 echoue ; P3 echoue sur le
  BSS malgre l'AUC directionnelle (+0,064 / +0,092) ; P4/P6 passent ; P5 echoue
  test/dev/enrichi, passe challenge. **Aucun `v8-B`, aucun second annotateur,
  aucune promotion** ; J9/R1 restent ouverts. **Appels/cout** : 33/33 payloads,
  34 tentatives HTTP, 33 ok, 0 erreur, 0 split, 0,07148361 USD. Le protocole
  v8.1 prevoyait un plafond de 5 USD / arret 4 USD, mais le harnais a utilise
  le `CostGuard` v8 (25 / 20 USD) : ecart de harnais a corriger avant tout run
  plafonne futur, pas un echec du run. **Conclusion** : la voie d'elicitation
  de confiance v8/v8.1 est close negative et ne doit pas etre rejouee telle
  quelle ni par variantes cosmetiques ; prochaine etape = decision operateur
  entre (c) jeu enrichi/or avec second annotateur et (e) avis consultatif comme
  etat durable, les deux laissant J9/R1 ouverts. **Lecon durable** : le defaut
  latent des payloads du panel v7 est repare dans le harnais (segments
  candidate-only + fenetre d'union) et affectait l'interpretation de v7 (pas de
  regle de couverture par segment) ; ce n'est pas un bug propre a v8. Artefacts
  sur `ai` (reference de chemin seulement, contenu non copie) :
  `<remote-workspace>/workspaces/wt-kilo-worktrees-chore-judge-v8-1-run-c40f-157b127b1b/artifacts/audit/2026-12-05-judge-v8.1-run`.
  Seuils, modele et passes inchanges ; juge en avis consultatif seulement.
- **D-J33 (05/12/2026, avis consultatif comme etat cible durable)** : decision
  operateur. Le juge est **avis consultatif seulement de facon durable**, etat
  cible assume et non repli temporaire. Production inchangee :
  `deepseek/deepseek-v4.1-flash-1017`, 3 passes par defaut (10 en renforce),
  seuils `kappa >= 0.30` / `ECE <= 0.10` ; les verdicts signalent et scorent
  (`flagged`) et ne declenchent **jamais** de reparation automatique ; seuls les
  controles deterministes bloquants reparent (D-J27/D-J30). **Justification** :
  v8 close `run_invalide` (D-J31, defaut de payload latent herite de v7, pas un
  negatif scientifique) ; v8.1 close `negatif_clair` (D-J32) avec ECE
  0,373934 test / 0,310938 challenge (> 0,10 et > 0,20), BSS -0,510058 /
  -0,233684 (< 0) malgre kappa 0,375427 / 0,452055 et AUC 0,668132 / 0,710526 ;
  severite v7 utilisable, confiance non calibree, aucune porte autonome
  justifiee ; la relecture humaine / Opus reste autoritaire. **Avenues closes** :
  elicitation de confiance v8/v8.1, panel de modeles (deepseek/gemini/gpt/glm),
  ablations de passes 1/3/10, calibration v1/v2, re-runs de la rubrique v7.
  **Statut** : J9/R1 restent **OUVERTS mais parques** (cette decision ne les
  cloture pas) ; tout travail futur sur le juge exige une **nouvelle decision
  operateur explicite** et une **nouvelle hypothese pre-enregistree** ; ne pas
  rejouer v8/v8.1 ni leurs variantes cosmetiques. Reference D-J31/D-J32.
- **D-J34 (05/12/2026, raisonnement effectif resolu avant le `spec`)** : fonction
  pure `resolve_effective_reasoning` (`src/factory/llm/roles.py`), appliquee
  **avant** le calcul de `.spec` (provenance et cles d'idempotence) dans la
  resolution de configuration, la reconstruction de la surcharge dev et l'apercu
  d'impact. Quand un role porte un profil de raisonnement sans borne explicite :
  - profil `budget_tokens` sans budget -> defaut = **20 %** de
    `min(max_output_tokens publie, max_token du role)`, borne par `[min, max]`
    publies puis ramene **strictement sous** le plafond (headroom) ; sans plafond
    connu ou si le minimum publie ne laisse aucun headroom, aucun defaut invente ;
  - profil `effort` sans effort -> **plus bas palier publie par rang** (l'ordre
    publie n'est pas garanti), un palier autre que `none` prefere ;
  - profil `toggle`/inconnu -> aucun defaut (on/off seulement) ;
  - `thinking: false` -> aucun levier (kill-switch, nettoyage defensif) ;
  - une valeur **explicite** de l'utilisateur n'est jamais ecrasee.
  Planificateurs alignes : la reserve du juge est exactement le budget effectif
  (`JudgeBatchPlan.reasoning_reserve`) et le fenetrage traducteur deduit la
  reserve quand un budget est pose (un profil `effort` garde le comportement
  historique sans reserve). **Rayon d'action live sur la configuration courante :
  0 role change.** Tests : `tests/unit/test_effective_reasoning.py`,
  `test_config_store.py`, `test_judge_batching.py`, `test_translate_windowing.py`.
  Fusionne dans `litellm` (`9aedb16`), **non deploye**.
- **D-J35 (05/12/2026, garde de raisonnement de l'admin Modeles)** : source
  unique `ReasoningCompatibility` (`roles.reasoning_compatibility`), partagee par
  la validation de sauvegarde (`config_store._check_reasoning_choice`), le
  catalogue et l'API web (`reasoning_compatibility` exposee par modele). Regles :
  `budget_tokens` -> **compatible**, borne dure ; `effort` -> **indicative**,
  borne douce (le role reste utilisable) ; `toggle` -> compatible **sauf** si le
  provider refuse la desactivation (`mandatory` lu par verite, `can_disable:
  false`, `disable: false`) -> incompatible `reasoning_mandatory` ; profil absent
  ou inconnu -> incompatible `unknown`. La sauvegarde d'un role est **bloquee**
  avec un message profile-aware des qu'un raisonnement est demande sur un modele
  non bornable ; un raisonnement **impose** est toujours bloque. `thinking: None`
  (heritage du provider) reste **autorise** sur profil inconnu - choix de
  compatibilite delibere pour ne pas casser les affectations existantes qui
  n'activent rien ; l'UI badge neanmoins le modele. UI : badges
  "compatible"/"indicative"/"non compatible", explication, avertissement
  `cannot_disable`, bouton Enregistrer desactive. Tests :
  `tests/unit/test_roles.py`, `test_catalog.py`, `test_config_store.py`,
  `tests/web/test_llm_config.py`,
  `webui/tests/models-reasoning-guardrail.test.tsx`. Fusionne dans `litellm`
  (`9aedb16`), **non deploye**.
- **D-J36 (05/12/2026, resilience a la troncature du juge)** : sur
  `LlmTruncatedError`, le juge **ne divise plus le lot par longueur**. Il fait
  **exactement un** rejeu avec `thinking=False` (meme requete, schema identique),
  sur une cle d'idempotence derivee dediee au repli, avec provenance
  `without_thinking` ; ce rejeu est **memoise** (`_known_truncation`) : une
  reprise ne rejoue ni ne refacture l'appel nominal ni le repli. Si le repli
  echoue, `JudgeUnavailableError` borne (`truncated`, `schema` ou `response`,
  jamais de texte brut). La **division de schema** des lots divisibles est
  conservee (`LlmSchemaError`) ; un **singleton** qui la reproduit devient
  indisponible. Le pipeline continue avec `judge_result=None`, persiste la
  traduction, ecrit `score=None` (jamais de `1.0` fabrique) et une marque bornee
  `{"unavailable": "<raison>"}` ; l'UI affiche `judge_unavailable` en
  `warning`. `routing.is_better` ne laisse **jamais** un candidat non note
  remplacer une reference notee (seconde chance) ; un re-juge reussi **remplace**
  la marque (la paire QA est remplacee, jamais dupliquee). La passe de
  confirmation suit le meme repli borne ; en cas d'echec, le defaut est
  **conserve** (jamais bloquant). Les pannes **transport/5xx/auth propagent**
  (`LlmTransportError` n'est pas absorbe) ; seules les degradations de reponse
  du juge sont converties en indisponibilite. Tests :
  `tests/unit/test_judge_batching.py`, `test_judge.py`, `test_routing.py`,
  `test_flag_reasons.py`, `tests/web/test_review.py`,
  `tests/integration/test_translation_pipeline.py`,
  `webui/tests/review-flag-reasons.test.tsx`. Fusionne dans `litellm`
  (`9aedb16`), **non deploye**.
- **D-J37 (06/12/2026, hygiene et statut du juge)** : `QaIssue.is_defect` devient
  un champ structurel du schema v5 (propriete requise par le decodeur strict,
  defaut `true`) ; une charge legacy sans champ vaut `true` et une entree `false`
  est retiree a l'analyse. Une passe **vide** (`confidence <= 0.0` et aucune
  issue reelle) est `unavailable="empty"` : aucun vote, aucun score, exclue de
  l'agregation et du desaccord ; un lot tout-vide leve
  `JudgeUnavailableError("empty")` et le pipeline persiste `score=None` avec la
  marque bornee. `derive_flag_severity` ne renvoie `blocking` que pour un
  controle deterministe bloquant en echec ; un flag juge seul (meme `critical`),
  un warning, une faible confiance ou une indisponibilite restent `warning` — le
  juge reste consultatif (D-J30). `flag_severity` est expose par
  `list_segments` et `segment_view`, et l'UI affiche `blocking flag` /
  `warning flag` ; `translations.status` reste binaire. Une tentative
  `superseded` n'est jamais courante et ne fournit aucune raison de flag ; un
  texte `stale` reste visible avec son statut mais sans flag courant. Aucune
  migration. Tests : `tests/unit/test_judge.py`, `test_flag_reasons.py`,
  `tests/web/test_review.py`, `tests/integration/test_translation_pipeline.py`,
  `webui/tests/review-flag-reasons.test.tsx`. Fusionne dans `litellm`
  (`8cea1ad`), **non deploye**.

### 2.3 Questions ouvertes apres D-J34 a D-J37

- **Deploiement** : les quatre changements ne sont pas sur `ai` ; le conteneur
  tourne encore `translation-factory:litellm-1f9265e`. Le rayon d'action nul
  (0 role change) est mesure sur la configuration courante ; a reconfirmer apres
  deploiement et apres toute edition de role.
- **Bornes douces** : `budget_tokens` est un plafond de raisonnement demande,
  pas une garantie que le provider ne depassera pas ; `effort` est **indicatif**
  et n'a aucun montant de tokens. La fraction 20 % n'a pas ete mesuree pour la
  qualite, seulement choisie pour laisser l'essentiel de la fenetre a la reponse.
- **`thinking: None` sur profil inconnu** : politique de compatibilite
  deliberee ; elle peut laisser passer un raisonnement non borne sur un modele
  sans metadonnees. Surveiller les modeles manuels/locaux ; l'UI le badge.
- **Troncature** : un lot volumineux qui tronque n'est plus divise ; il devient
  indisponible si le repli `thinking=False` echoue. Mesurer le taux
  d'indisponibilite (`unavailable`) en production avant de considerer un
  ajustement de taille de lot.
- **Singleton en degradation de schema** : devient indisponible plutot que
  bloque ; c'est le prix de l'avis consultatif. A rapprocher du taux reel.
- **J9/R1** : restent ouverts et parques par D-J33 ; D-J34 a D-J37 ne changent ni
  les seuils, ni le modele, ni les passes, ni le statut consultatif.

## 3. Ce qui est exclu, avec preuves

### 3.1 Bug arithmetique

Exclu. L'audit externe `eval-judge-audit-recompute` (03/12/2026, lecture seule,
sans LLM) a recalcule les 9 valeurs du panel GPT avec une implementation propre :
les valeurs concordent a l'arrondi pres (par exemple kappa majeur test -0.01105,
kappa E.6 test 0.060635), avec 0 discrepance arithmetique. L'injection
deterministe sans LLM (16 cas) donne sensibilite et specificite 1.000, ce qui
valide l'appareil de mesure, pas la qualite semantique du juge. Le probleme est
dans les donnees, les labels et le comportement du juge, pas dans le calcul.

### 3.2 Nombre de passes

Exclu comme correctif. L'ablation 1 / 3 / 10 (03/12/2026) ne montre aucun gain
materiel de kappa (delta primaire 1 -> 10 +0.023, IC [-0.013, 0.071]); 3 passes
est le coude; a 10 passes, 72.8 % des occurrences sont des doublons et l'accord
avec Kimi baisse de 0.130 a 0.039. La rubrique v7 confirme : 3 passes ne
corrigent pas l'ECE (0.260 contre 0.317 sur le panel, environ 0.266 hors
artefact de fenetre echouee) et degradent le kappa challenge (0.452 contre
0.619). Le nombre de passes deplace le point de fonctionnement vers plus de
severite, il n'ameliore pas l'accord avec la reference.

### 3.3 Juge = traducteur (meme modele)

Exclu. Le diagnostic D-J23 (glm-5.3-flash comme juge, violation volontaire de
D-M9 dans une copie de base) donne kappa majeur test -0.059, exactitude 0.787,
E.6 kappa 0.076, ECE 0.746, sensibilite 0.0 (0/11), acceptation 96.7 %. Ce n'est
pas un defaut de mapping : c'est une classe rare plus un juge tres laxiste. Le
meme modele ne bat aucun juge d'une autre famille et ne doit pas etre utilise en
production.

### 3.4 Alignement du prompt juge / traducteur

Exclu. D-J25 : aligned-1 kappa 0.414 contre baseline 0.474 (delta -0.060),
aligned-3 -0.023 contre 0.366 (delta -0.389), ECE 0.234 / 0.277. Les quatre
alignements testes (typographie, scene complete, severites, NOYAU) n'ameliorent
pas l'accord avec Opus; ils le degradent. L'audit de coherence des prompts
(03/12/2026) avait identifie ces asymetries comme plausibles, mais le test
controle les exclut comme correctif suffisant.

### 3.5 Calibration post-hoc de la confiance

Exclue. v1 (map monotone sur dev) et v2 (jeu enrichi de 626 cas) echouent toutes
deux la garde combinee test + challenge. v2 : ECE 0.2565 / 0.2546 pour v7-1 et
0.2331 / 0.2605 pour v7-3, kappa inchange. L'AUC brute de la confiance est
0.604 / 0.619, donc le signal discriminant est faible. Le seul map qui passe
numeriquement est une constante sans competence au taux de base (0.0798 /
0.0998), non eligible. La confiance brute est surestimee dans tous les bins
peuples; une transformation monotone ne peut pas creer le signal qui manque.

### 3.6 Modele plus fort (Kimi / Opus) comme correctif direct

Exclu comme drop-in. Kimi K3.1 Pro est un second rater independant, pas un juge
de production : a N = 60, kappa majeur 0.302 mais ECE 0.405, donc non eligible.
Opus 5.5 est la reference designee (D-J24), pas un candidat juge; son or etendu
montre que le juge de production tombe a kappa 0.115 / ECE 0.319 a N = 100. Le
panel deepseek / gemini / gpt / glm est clos : aucun modele teste ne passe la
garde. Un modele plus fort ou d'une autre famille ne suffit pas sans refonte de
la definition de severite et de la sortie de confiance.

### 3.7 Saturation comme explication unique

Exclue comme explication unique. Le second rater Kimi (03/12/2026) montre que
le juge et Kimi concordent sur 56/60 decisions majeures, alors que chacun n'est
d'accord avec le proxy que sur 45/60. Les comptes par fenetre sont uniformes
(5 repair / 10 flagged / 5 accepted), mais Kimi sous-appelle aussi les positifs
proxy : la saturation ne suffit donc pas a expliquer l'ecart. La lecture retenue
est un label proxy unique en outlier, plus une composante de mapping
severite/localisation; ni la saturation, ni la capacite brute ne suffisent.

### 3.8 Ce qui reste

- La **severite et la definition** du defaut juge : v7 corrige l'inflation de
  severite (kappa majeur 0.115 -> 0.469 sur le panel, 0.168 -> 0.570 sur le
  test, 0.518 -> 0.619 (v7-1) sur le challenge) mais laisse l'ECE a 0.26-0.36.
- La **qualite de la reference et des labels** : le proxy sonnet-5.5 est un
  outlier (kappa -0.080 contre l'or Opus etendu); Opus est un LLM, pas un humain;
  le panel n'a que 5 repairs Opus, le jeu enrichi 18, et l'echantillon primaire
  random n'a aucun repair (0/98, IC 95 % 0.000-0.03772).
- La **sortie de confiance** : elle n'a pas de signal discriminant suffisant
  (AUC 0.604 / 0.619) et reste surestimee dans tous les bins peuples.

## 4. Voies instruites et decision

Les voies (a) et (b) ont ete instruites par v8/v8.1 et closent negative
l'elicitation de confiance par segment. D-J33 a tranche (e) : l'avis consultatif
est l'etat cible durable. Les voies (c) et (d) sont differees ; aucune nouvelle
experience juge n'est engagee sans une nouvelle decision operateur explicite.

**Etat apres v8.1 (05/12/2026).** La voie (a)/(b) a ete tentee par l'experience
v8 (confiance par segment, severite v7 conservee), close `run_invalide` pour un
defaut de harnais (segments presents uniquement dans la candidate omis, validite
tout-ou-rien de la passe), puis par la reparation de payload v8.1 sur les 33
payloads affectes. **v8.1 est un negatif clair** : population reparee a 100 %,
BSS negatif sur test et challenge, ECE > 0,20 sur les deux jeux ; la probabilite
par segment est plus surestimee que le scalaire v7 sur le test. La voie de
l'elicitation de confiance par segment est donc **close negative** et ne doit
pas etre rejouee telle quelle ni par variantes cosmetiques. **D-J33 (05/12/2026)
a tranche la decision operateur : (e) est la decision.** L'avis consultatif est
l'etat cible durable, la production n'attend pas de porte autonome, la relecture
humaine / Opus reste autoritaire et J9/R1 restent ouverts mais parques. Les
voies (a) a (d) sont closes ou differees ; aucune n'est sur la feuille de route
sans une nouvelle decision operateur explicite.

### (a) Refondre la sortie de confiance (pas un map post-hoc)

C'est la voie la plus directement soutenue par les echecs v1/v2. La confiance
actuelle est un scalaire auto-declare, surestime et faiblement discriminant.
Une refonte doit changer la **facon dont le juge produit** la confiance, pas
transformer apres coup un scalaire existant : par exemple demander une
probabilite d'acceptation avec une echelle ancree et des exemples, separer la
confiance de la severite, ou utiliser un signal d'ensemble / desaccord entre
passes. Toute variante doit etre pre-enregistree et testee sur les memes
familles de cas, avec un fit sur dev uniquement et une evaluation sur test et
challenge.

### (b) Garder le design de severite v7 et refondre la confiance

v7 est une preuve positive pour la severite : inflation corrigee, precision
majeure challenge 1.000 (v7-1), C008/C011/C029 degrades en mineur, zero faux
positif sur la barre majeure du challenge (v7-1). Son seul defaut bloquant est
l'ECE. La voie
la plus econome est donc de conserver les regles de severite v7 et de remplacer
uniquement l'elicitation / la calibration de confiance. Ne pas rejouer v7 tel
quel : l'experience est close.

### (c) Enrichir les positifs ou construire un or humain / Opus equilibre

Le manque de positifs est reel : 5 repairs Opus dans le panel, 18 dans
l'enrichissement, 0/98 dans l'echantillon primaire random. Une suite doit
augmenter le nombre de positifs, equilibrer les classes et, si possible, ajouter
un second annotateur pour un kappa inter-annotateurs. Un or humain (ou un
protocole Opus avec adjudication humaine d'un sous-ensemble) reduirait la
dependance a un proxy unique. Attention : plus de donnees ne corrige pas a elle
seule l'AUC de 0.60; l'enrichissement doit etre combine a (a) ou (b).

### (d) Autres modeles / familles, seulement apres (a) et (b)

Le panel deepseek / gemini / gpt / glm est clos et aucun modele ne passe. Kimi
et Opus ne sont pas des drop-in. Un nouveau modele ne se justifie qu'apres avoir
corrige la definition et la confiance, avec le meme protocole pre-enregistre et
la meme garde. Ne pas enregistrer de modele en production pour un test.

### (e) Accepter l'avis consultatif

**Decision D-J33 (05/12/2026) : etat cible durable, pas un repli temporaire.**
C'est l'etat de production actuel (D-J27, D-J30). Le juge est un triage utile :
7/7 positifs severes reels, 4/7 confirmes major/critical, mais 3/7 sur-repares
et 1/16 faux negatif major/critical dans les controles. Accepter l'avis
consultatif ne ferme pas J9/R1; cela signifie que la production n'attend pas de
porte autonome et que la relecture humaine / Opus reste autoritaire.

### 4.1 Ce qui compte comme succes

Un succes doit etre **pre-enregistre avant tout appel** et evalue sur **test +
challenge**, sans fuite ni reglage sur le test :

- kappa >= 0.30 **et** ECE <= 0.10 sur le test **et** sur le challenge;
- IC et tables de fiabilite rapportes;
- verification du plancher de prevalence (le map constant 0.0798 / 0.0998 ne
  doit pas etre le seul "pass");
- aucun changement de verdict, seuil ou modele en cours d'evaluation;
- artefact de calibration marque `production_eligible = true` seulement si les
  deux jambes passent sur les deux jeux;
- approbation explicite de l'operateur avant toute promotion.

### 4.2 Decisions operateur necessaires

- Approuver le protocole pre-enregistre et le budget de la nouvelle experience.
- Autoriser les appels LLM supplementaires (et, si (d), l'usage d'un modele non
  enregistre, sans inscription en base de production).
- Decider si un resultat passant les deux jambes est promu, ou si l'avis
  consultatif reste l'etat cible.
- Si aucune voie ne passe, acter formellement l'avis consultatif comme etat
  durable, sans fermer J9/R1.

## 5. Artefacts et reproduction

### 5.1 Rapports locaux (`.kilo/reports/`)

Ces rapports sont la trace locale durable. `.kilo` est local et ignore par git;
ils peuvent ne pas exister dans un clone frais.

- `eval-judge-rubric-v7.md`
- `eval-judge-opus-adjudication.md`
- `eval-judge-opus-enrichment.md`
- `eval-judge-opus-reference.md`
- `eval-judge-positive-enrichment-v2.md`
- `eval-judge-confidence-calibration.md`
- `eval-judge-confidence-calibration-v2.md`
- `eval-judge-production-positives.md`
- `eval-judge-passes-ablation.md`
- `eval-judge-prompt-alignment.md`
- `eval-judge-protocol-audit.md`
- `eval-judge-translator-prompt-consistency.md`
- `eval-judge-audit-recompute.md`
- `eval-judge-second-rater-kimi.md`
- `eval-judge-human-packet.md`
- `judge-same-model-diagnostic.md`
- `judge-requalification-gpt.md`
- `judge-requalification-gemini.md`
- `eval-translation-latency-growth.md` (preuve des passes de production 3 / 10)
- `docs-judge-advisory-decision.md`
- `docs-judge-d-j24-update.md`
- `docs-judge-d-j26.md`
- `docs-judge-d-j28.md`
- `docs-judge-d-j29.md`
- `judge-v8-run.md`
- `judge-v8-results-docs.md`
- `judge-v8.1-run.md`
- `judge-v8.1-results-docs.md`
- `docs-judge-backlog-entry.md`
- `fix-judge-advisory-routing.md`
- `deploy-litellm-a4707c0.md`

### 5.2 Artefacts d'audit (gitignores, dans les worktrees)

Les chemins sont relatifs a la racine du depot. Ces repertoires sont dans
`artifacts/audit/` (ignore par git) et vivent dans les worktrees respectifs; ils
peuvent ne pas exister dans un clone frais.

- `artifacts/audit/2026-12-04-rubric-v7/` : `prompt_v5.md`, `prompt_v7.md`,
  `prompt_diff.md`, `protocol.md`, `build_v7.py`, `run_v7.py`, `score_v7.py`,
  `payloads_panel.jsonl`, `payloads_challenge.jsonl`, `raw_panel_1.jsonl`,
  `raw_panel_3.jsonl`, `raw_challenge_1.jsonl`, `raw_challenge_3.jsonl`,
  `calls.json`, `cases_panel.csv`, `cases_challenge.csv`, `metrics.json`,
  `metrics.md`, `build_manifest.json`.
- `artifacts/audit/2026-12-03-opus-adjudication/` : `packet.md`, `protocol.md`,
  `responses.jsonl`, `score.json`, `summary.md`, `disagreements_summary.md`.
- `artifacts/audit/2026-12-04-opus-enrichment/` : `expanded-summary.md`,
  `expanded-metrics.json`, `expanded-cases.csv`, `responses.jsonl`,
  `heldout-answer-key.json`, `protocol.md`, `run_summary.json`.
- `artifacts/audit/2026-12-04-positive-enrichment-v2/` : `protocol.md`,
  `sample.json`, `judge_raw.jsonl`, `judge_verdicts.jsonl`, `blind_packet.json`,
  `answer_key.json`, `labels.jsonl`, `score.json`, `summary.md`, `manifest.json`,
  `extension2/`.
- `artifacts/audit/2026-12-04-confidence-calibration/` : `protocol.md`,
  `judge_calibration_v7.json`, `metrics.json`, `metrics.md`,
  `predictions_panel.csv`, `predictions_challenge.csv`, `calibrate_v7.py`,
  `verification.md`.
- `artifacts/audit/2026-12-04-confidence-calibration-v2/` : `protocol.md`,
  `labels_manifest.json`, `maps.json`, `judge_calibration_v7.json`,
  `metrics.json`, `metrics.md`, `predictions_fit.csv`,
  `predictions_panel.csv`, `predictions_challenge.csv`,
  `calibrate_v7_enriched.py`, `verification.md`.
- `artifacts/audit/2026-12-04-production-positives/` : `protocol.md`,
  `blind_packet.json`, `answer_key.json`, `score.json`, `summary.md`,
  `provenance.md`, `responses.jsonl`.
- `artifacts/audit/2026-12-03-judge-passes/` : `protocol.md`, `sample.jsonl`,
  `payloads_arms.jsonl`, `raw_arm1.jsonl`, `raw_arm3.jsonl`,
  `raw_arm10.jsonl`, `calls.json`, `summary.json`, `summary.md`,
  `input-kimi/`.
- `artifacts/audit/2026-12-03-prompt-consistency/` : `protocol.md`,
  `case-*-translation.json`, `case-*-judge.json`, `kimi-*.json`,
  `kimi_summary.json`, `replay_summary.json`, `report.md`.
- `artifacts/audit/2026-12-03-judge-protocol/` : `evidence.md`.
- `artifacts/audit/2026-12-04-prompt-alignment/` : `protocol.md`,
  `prompt_v5.md`, `prompt_v6_experimental.md`, `prompt_diff.md`,
  `payloads_aligned.jsonl`, `raw_aligned_1.jsonl`, `raw_aligned_3.jsonl`,
  `metrics.json`, `summary.md`.
- `artifacts/audit/2026-12-04-opus-reference/` : `metrics.json`, `summary.md`,
  `cases.csv`, `inputs.json`.
- `artifacts/audit/2026-12-04-judge-v8/` : `manifest.json`, `metrics.json`,
  `metrics.md`, `raw.jsonl`, `payloads.jsonl`, `prompt_v8.md`, `dry_run.json`,
  `backend.json`, `run.log`. Vit dans le worktree
  `wt-kilo-worktrees-chore-judge-v8-run-606759-61ffc09808` sur `ai`
  (`<remote-workspace>/workspaces/wt-kilo-worktrees-chore-judge-v8-run-606759-61ffc09808/artifacts/audit/2026-12-04-judge-v8`) ;
  contient du texte d'histoire, ne jamais committer. Note d'environnement : le
  conteneur `tf-web` a ete recree en externe pendant ce run avec l'image
  `translation-factory:litellm-94cbaaf` le `2026-12-05T00:49:47Z` (demande de
  l'operateur, autre agent) ; le harnais n'a pas ecrit la base de production.
- `artifacts/audit/2026-12-05-judge-v8.1-run/` : `repair/` (manifest, report,
  `payloads_repair.jsonl`), `repair/run/` (33 payloads, journal, `run.log`),
  `raw_merged.jsonl`, `metrics.json`, `metrics.md`, `manifest.json` du score.
  Vit dans le worktree `wt-kilo-worktrees-chore-judge-v8-1-run-c40f-157b127b1b`
  sur `ai`
  (`<remote-workspace>/workspaces/wt-kilo-worktrees-chore-judge-v8-1-run-c40f-157b127b1b/artifacts/audit/2026-12-05-judge-v8.1-run`) ;
  contient du texte d'histoire, ne jamais committer. Les entrees v8 et v7 sont
  lues en reference, non modifiees.

### 5.3 Scripts cles

Dans le depot (`scripts/audit/`) :

- `judge_passes_ablation.py`
- `judge_second_rater.py`
- `opus_adjudication.py`
- `opus_enrichment.py`
- `opus_reference_metrics.py`
- `positive_enrichment_v2.py`
- `production_positives.py`
- `judge_v8.py`
- `latency_growth.py`

Les scripts de la rubrique v7 (`build_v7.py`, `run_v7.py`, `score_v7.py`,
`prepare_key_v7.py`, `run_remote_v7.sh`) et de la calibration
(`calibrate_v7.py`, `calibrate_v7_enriched.py`) vivent uniquement dans leurs
repertoires d'artefacts gitignores, pas dans `scripts/audit/`.

### 5.4 Exception d'audit propre

Les campagnes n'ont pas suivi le chemin de production :

- Kimi K3.1 Pro n'a jamais ete enregistre en base; il a ete appele sur un chemin
  jetable.
- Opus 5.5 a ete appele via OpenRouter (provider Google pour les appels
  reussis), jamais enregistre comme role de production.
- Les bases de production ont ete copiees en lecture seule (copie SQLite
  jetable, `mode=ro`, `PRAGMA query_only=ON`); le chemin live est refuse par les
  scripts.
- Aucune ligne n'a ete ecrite dans les tables de production, et aucun appel
  d'audit n'apparait dans `llm_calls` de production.
- Aucun secret ni texte brut d'histoire n'a ete commite; les cles temporaires
  etaient en mode 0600 et supprimees apres usage.

### 5.5 Budgets (audit uniquement)

| Campagne | Depense USD | Plafond USD |
|---|---:|---:|
| Kimi second rater | 0.54948057 | 20 |
| Opus adjudication N = 60 | 0.706964 | 30 |
| Opus enrichment N = 100 | 0.350456 | 20 |
| Production positives | 0.413704 | 20 |
| Passes ablation | 0.3815 (capture totale 0.7860; pire cas 1.9782) | 25 |
| Rubrique v7 | 0.91677705 | 25 |
| Positive enrichment v2 | 8.0960749 (juge 0.7918389 + Opus 2.909248 + extension2 4.394988) | 30 (sous-plafond juge 20) |
| Experience v8 | 1.16308054 | 25 |
| Experience v8.1 (reparation) | 0.07148361 | 25 (garde v8 ; plafond protocole 5 non applique) |

Autres depenses d'audit, pour memoire : D-J19 0.2345 USD (plafond 5), D-J20
5.7367 USD (plafond 8), D-J21 1.3551 USD (plafond 8), D-J23 0.0914 USD (plafond
8), coherence des prompts 0.61202394 USD (plafond 10), alignement de prompt
0.4061 USD (plafond 25). Les calibrations v1/v2 n'ont fait aucun appel LLM.

Aucune de ces campagnes n'a engage de depense de production au-dela de ces
plafonds d'audit. Les plafonds sont des plafonds d'audit, pas des budgets de
production.

### 5.6 Reproduction

- Les branches d'experience existent dans le depot (`eval/judge-*`,
  `docs/judge-*`); les commits d'artefacts sont souvent des marqueurs vides avec
  le trailer `Assisted-by: Kilo`, les artefacts eux-memes etant gitignores.
- Les scripts d'audit s'executent sur `ai`, dans un workspace synchronise par
  `.kilo/scripts/ai-sync.sh`; ne pas les lancer en local.
- Les prompts v5/v7 et les payloads sont figes dans les artefacts; ne pas
  rejouer une experience close pour "reproduire" un chiffre sans nouvelle
  autorisation.
- Les rapports `.kilo/reports/` donnent les hashs, les comptes d'appels, les
  plafonds et les chemins exacts; ils sont la reference de reproduction.

## 6. Contraintes et pieges pour le prochain agent

- **Ne pas relancer les experiences closes** : D-J19 a D-J33, panel
  deepseek/gemini/gpt, diagnostic glm, ablation 1/3/10, alignement de prompt,
  calibration v1/v2, rubrique v7, experience v8, experience v8.1. D-J34 a D-J37
  sont des changements de code, pas des experiences a rejouer. Un nouveau
  travail doit etre une hypothese nouvelle, pre-enregistree, et n'est engage
  qu'apres une nouvelle decision operateur explicite (D-J33).
- **Ne pas changer la production** : aucun prompt, seuil, passe, modele, role,
  routage, UI, migration ou configuration de production. Le juge reste
  `deepseek/deepseek-v4.1-flash-1017`, 3 / 10 passes, avis consultatif.
- **Ne pas ecrire dans les tables de production** : `llm_calls`, `qa_results`,
  `translations`, `works`, `jobs`, `runs`, `settings` et tables juge. Utiliser
  des copies en lecture seule.
- **Ne pas enregistrer de modele** : aucun modele d'audit (Kimi, Opus, autre)
  ne doit etre inscrit en base de production.
- **Pas de secrets ni de texte brut d'histoire dans les commits** : pas de cle,
  pas de `Bearer`, pas de citation de roman. Les artefacts qui contiennent du
  texte restent gitignores.
- **Tous les appels LLM sur `ai`** : jamais en local. Les tests couteux, lint,
  mypy, builds et conteneurs passent par `ai`.
- **Script local LF + `scp` + un seul appel SSH** : pour toute commande distante
  non triviale, ecrire un script local en LF (`set -euo pipefail`), le copier,
  puis l'executer en une seule commande SSH simple. Ne pas imbriquer des quotes
  complexes dans SSH.
- **Tests distants** : via `ai-sync.sh` puis la commande de tests distante
  habituelle (`remote-tf-tests`). Ne pas lancer pytest/ruff/mypy lourds en
  local.
- **CRLF** : `git diff --check` peut signaler du bruit CRLF. Ne pas normaliser
  tout le fichier pour faire taire l'outil; ne corriger que les vraies lignes
  ajoutees.
- **SQLite dev** : le chemin SQLite utilise `create_all` +
  `SQLITE_COLUMN_PATCHES` (`src/factory/db/engine.py`), sans table
  `alembic_version`. Ne pas ajouter de stamp Alembic ni supposer une migration
  Alembic sur cette instance.
- **Seconde chance** : mecanisme differe distinct du juge, gate
  `second_chance_enabled` ferme par defaut. Ne pas le confondre avec la
  reparation juge; D-J30 ne l'a pas modifie.
- **Juge consultatif par code** : `src/factory/qa/routing.py` ne renvoie plus
  `repair` sur un defaut juge; seuls les controles deterministes bloquants
  reparent. Ne pas "corriger" ce comportement sans decision operateur.
- **Raisonnement effectif (D-J34)** : le resolveur ne remplit que les bornes
  **absentes** ; ne jamais ecraser une valeur explicite, ne pas le contourner
  pour "forcer" un budget. Il s'applique avant le `spec` : changer ce point
  changerait les cles d'idempotence.
- **Bornes douces (D-J34/D-J35)** : `effort` est **indicatif**, pas une borne
  de tokens ; `budget_tokens` est un montant demande, pas une garantie
  d'execution. Ne pas presenter l'un comme l'autre.
- **`thinking: None` sur profil inconnu (D-J35)** : heritage autorise par choix
  de compatibilite ; l'UI le badge. Ne pas le transformer en blocage sans
  decision operateur.
- **Troncature du juge (D-J36)** : ne pas retablir la division de lot par
  longueur ; le repli borne unique `thinking=False` + indisponibilite est la
  politique. Ne pas absorber les pannes transport/5xx/auth : elles doivent
  propager.
- **Hygiene/statut du juge (D-J37)** : `is_defect` est structurel et une entree
  `false` est retiree ; une passe vide (0.0, zero issue) est
  `unavailable="empty"` (aucun vote ni score) ; `blocking` reste reserve aux
  controles deterministes bloquants en echec ; `superseded` n'est jamais
  courante et un `stale` visible ne porte pas de flag courant. Ne pas
  re-fabriquer un score sur une passe vide.
- **Ne pas toucher aux notes existantes** : D-J19 a D-J37, les notes
  XLSum/Gutenberg et les notes de calibration de `docs/plan.md` et
  `docs/CHECKLIST.md` restent intactes. Ce handover les resume, il ne les
  remplace pas.
- **Ne pas fermer J9/R1** : aucune experience de ce handover ne les cloture ;
  D-J33 les laisse ouverts mais parques.
- **Pas de merge, pas de changement de branche, pas de contact en ecriture avec
  `litellm`, `master` ou un autre worktree** pendant une unite d'audit.

## 7. Demarrage pour le prochain agent

1. Lire `AGENTS.md` (invariants, roles, stack, conventions).
2. Lire `docs/plan.md`, section 4.5 (decisions D-J19 a D-J33 ; pointeur B-4 pour
   la troncature D-J36), puis ce handover pour D-J34 a D-J37.
3. Lire `docs/CHECKLIST.md`, section 10, backlog juge (statut OPEN mais parke
   par D-J33).
4. Lire ce handover en entier, puis les rapports des unites pertinentes dans
   `.kilo/reports/`.
5. Ne pas demarrer de nouvelle experience juge : (e) est la decision (avis
   consultatif durable) et les voies (a) a (d) sont closes ou differees. Une
   nouvelle experience exige d'abord une nouvelle decision operateur explicite.
6. Si et seulement si une telle decision est prise, pre-enregistrer le protocole
   avant tout appel : hypothese, modele/prompt, jeu d'ajustement, test,
   challenge, metriques, garde, regles d'arret, budget.
7. Verifier que le protocole ne reutilise pas le test pour choisir une methode,
   un bin, un seuil ou un prompt.
8. Faire valider le budget et, si necessaire, l'usage d'un modele non enregistre
   par l'operateur.
9. Executer sur `ai` via `ai-sync.sh` et un script LF + `scp` + un seul SSH.
10. Rapporter les resultats avec IC, tables de fiabilite, plancher de prevalence
    et verdict explicite sur les deux jambes.
11. Ne pas promouvoir, ne pas changer la production, ne pas fermer J9/R1 sans
    decision operateur explicite.

Ne pas repartir du panel. Le panel est clos. v8.1 a ete execute et clos
`negatif_clair` ; ne pas rejouer l'elicitation de confiance par segment. D-J33
a tranche (e) : l'avis consultatif est l'etat cible durable, la production
n'attend pas de porte autonome, et J9/R1 restent ouverts mais parques. Aucune
nouvelle experience juge n'est engagee sans une nouvelle decision operateur
explicite, et aucun changement de production n'est autorise sans approbation
explicite.

## 8. Statut final de ce handover

- J9/R1 : ouverts, parques par D-J33.
- Decision D-J33 : l'avis consultatif est l'**etat cible durable** (pas un
  repli temporaire) ; production inchangee ; aucune reparation automatique sur
  verdict du juge ; seuls les controles deterministes bloquants reparent.
- D-J34 : raisonnement effectif resolu avant le `spec` (budget/effort par
  defaut, valeurs explicites preservees, 0 role change sur la configuration
  courante) ; planificateurs juge/traducteur alignes.
- D-J35 : garde profile-aware de l'admin Modeles (badge, sauvegarde bloquee sur
  modele non bornable, raisonnement impose toujours bloque, `thinking: None`
  autorise sur profil inconnu par choix de compatibilite).
- D-J36 : troncature du juge -> un seul repli `thinking=False` memoise, puis
  indisponibilite bornee (`score=None`, marque `unavailable`, avertissement UI) ;
  plus de division de lot par longueur, division de schema conservee ; un
  candidat non note ne remplace jamais une reference notee ; un re-juge reussi
  remplace la marque ; les pannes transport propagent.
- D-J37 : hygiene/statut du juge (`is_defect` structurel, `false` retire, passe
  vide = indisponible `empty` sans vote ni score, `blocking` reserve aux
  controles deterministes bloquants en echec, `superseded` jamais courante,
  `stale` visible sans flag courant, `flag_severity` sur les deux lectures) ;
  aucune migration.
- **Deploiement** : D-J34 a D-J37 sont fusionnes dans `litellm` a HEAD
  `8cea1ad` mais **non deployes** ; `tf-web` tourne toujours
  `translation-factory:litellm-1f9265e`. Aucune migration ni configuration de
  production modifiee.
- Experience v8 : close `run_invalide` (defaut de harnais, pas negatif
  scientifique) ; protocole non rejouable tel quel.
- Experience v8.1 : close `negatif_clair` (BSS < 0 sur test et challenge, ECE >
  0,20) ; la voie d'elicitation de confiance par segment est close negative et
  ne doit pas etre rejouee. Avenues closes : elicitation de confiance v8/v8.1,
  panel de modeles, ablations de passes, calibration v1/v2, re-runs de la
  rubrique v7.
- Aucune nouvelle experience juge sur la feuille de route sans une nouvelle
  decision operateur explicite et une nouvelle hypothese pre-enregistree.
- Juge de production : inchange, avis consultatif seulement.
- Seuils : inchanges (`kappa >= 0.30`, `ECE <= 0.10`).
- Passes : inchangees (3 par defaut, 10 en renforce).
- Modele : inchange (`deepseek/deepseek-v4.1-flash-1017`).
- Aucun merge, aucun changement de branche, aucun contact en ecriture avec
  `litellm`, `master` ou un autre worktree.
