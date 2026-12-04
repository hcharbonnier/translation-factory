# Pre-enregistrement - juge v8 : refonte de la confiance, severite v7 conservee

- Unite : `judge-preregister-v8`
- Branche : `docs/judge-preregister-v8`
- Date de gel : 2026-12-04, avant le premier appel LLM de l'experience v8.
  L'heure exacte de gel est celle du commit de pre-enregistrement ; ce commit
  est enregistre dans le manifeste d'execution avant tout appel.
- Statut : protocole experimental seulement. Aucun changement de production,
  aucun modele enregistre, aucun appel LLM dans cette unite. Le juge de
  production reste `deepseek/deepseek-v4.1-flash-1017`, en avis consultatif
  seulement (D-J27, D-J30). J9/R1 restent ouverts.

## 0. Portee et regle de lecture

Ce document fige le protocole de la prochaine experience du juge avant tout
appel LLM. Il combine les trois voies retenues par l'operateur :

- (a) refondre la **sortie de confiance** (pas un map post-hoc) ;
- (b) conserver les **regles de severite v7** telles quelles ;
- (c) utiliser un **jeu enrichi en positifs** et un signal d'ensemble entre
  passes.

L'experience v8 n'est pas un re-run de D-J28 (rubrique v7), ni de D-J29
(calibration post-hoc), ni de l'ablation 1/3/10 passes, ni de l'alignement de
prompt, ni du panel de modeles. Les resultats de ces experiences sont des
entrees figees, pas des hypotheses a rejouer. La seule chose reutilisee de v7
est le texte des regles de severite et de localisation, comme composant fixe.

Le protocole est ecrit apres la lecture des resultats v7 et de la calibration
v2, et avant tout appel v8. Il ne choisit aucun reglage sur les cas de test ou
de challenge : le design decoule du mecanisme d'echec documente (evenement
mesure different de l'evenement demande, confiance globale par lot, pas de
resolution par segment), pas d'une inspection des cas.

## 1. Question et hypothese

### 1.1 Question

La confiance v7 est un scalaire auto-declare, global au lot, defini comme
P(verdict correct). L'ECE est mesuree contre un autre evenement :
P(Opus accepte le segment). La calibration post-hoc de ce scalaire a echoue
(D-J29 : ECE test 0,2565 / challenge 0,2546 ; AUC 0,604 / 0,619 ; bins peuples
tous surestimes). La question v8 est :

> Une refonte de **l'elicitation** de la confiance - probabilite d'acceptation
> par segment, alignee sur l'evenement mesure, ancree et agregee sur trois
> passes - atteint-elle la garde de capacite sur le test et le challenge, sans
> map post-hoc et sans changer les verdicts de severite v7 ?

### 1.2 Hypothese

L'echec ECE v7 vient de quatre mecanismes, tous corriges par v8 :

- **H1 - mauvais evenement.** v7 demande P(verdict correct) ; la metrique
  demande P(segment accepte). Un juge peut etre sur de son verdict et mal
  estimer l'acceptation. v8 demande directement P(accepte).
- **H2 - pas de resolution.** v7 produit une confiance par lot, diffusee a
  tous les segments du lot. Deux segments de qualite differente recoivent la
  meme probabilite. v8 demande une probabilite par segment.
- **H3 - ancrage trop grossier.** L'echelle v7 a quatre tranches
  (>= 0,9 ; 0,7-0,9 ; 0,5-0,7 ; < 0,5) sans exemples d'acceptation. v8 utilise
  une echelle a 11 points, ancree sur l'acceptation, avec des exemples figes.
- **H4 - bruit d'une passe.** Une passe unique est bruitee ; la mediane de
  trois passes reduit la variance, et l'ecart inter-passes identifie les
  segments ou la probabilite est peu fiable.

L'hypothese testee est la conjonction H1+H2+H3+H4. Les diagnostics de
mechanisme (section 5.3) disent quelle composante porte le resultat.

### 1.3 Predictions falsifiables

Les predictions P1 a P6 sont fixees avant l'appel. P1 (kappa), P2 (ECE) et la
partie BSS de P3 forment la garde de capacite. Le reste de P3 (AUC) et P4 a P6
sont des predictions de mecanisme : elles affaiblissent la revendication
causale si elles echouent, sans changer seules la garde.

- **P1 - replication de la severite.** Les regles v7 etant inchangees et v8
  agregeant trois passes, le comparateur de replication est le bras v7-3
  (trois passes) : kappa majeur test 0,570 et challenge 0,452. Le kappa v8
  reste a +/-0,10 de ces valeurs et >= 0,30 sur les deux ensembles. Un kappa
  < 0,30 est un echec de replication (le prompt a perturbe la detection des
  defauts). Le kappa v7-1 (0,570 test / 0,619 challenge) est rapporte comme
  reference du meilleur bras, sans servir de cible de replication.
- **P2 - calibration.** ECE acceptance <= 0,10 sur le test **et** sur le
  challenge.
- **P3 - signal.** BSS > 0 sur les deux ensembles, avec borne inferieure de
  l'IC 95 % > 0 sur le test ; AUC de P(accepte) > AUC v7 + 0,05 sur les deux
  (v7 : 0,604 test / 0,619 challenge, bras v7-1).
- **P4 - resolution.** Au moins 80 % des lots de taille >= 2 ont un ecart-type
  intra-lot de P(accepte) strictement positif. Un lot d'un seul segment est
  exclu du calcul et compte separement.
- **P5 - alignement d'evenement.** Sur les deux ensembles, l'ECE de
  P(accepte) par segment est inferieure a l'ECE de la confiance globale v8
  diffusee par lot (la metrique de comparaison de v7).
- **P6 - coherence.** Au plus 20 % des segments portant une issue
  `critical`/`major` ont P(accepte) > 0,5, et au plus 20 % des segments
  portant une issue `minor` ont P(accepte) > 0,8.

### 1.4 Ce qui refute l'hypothese

- ECE > 0,10 sur le test ou le challenge : la refonte d'elicitation ne suffit
  pas ; aucun map post-hoc n'est applique ; la voie (e) (avis consultatif
  durable) est recommandee a l'operateur, sans fermer J9/R1.
- BSS <= 0, ou borne inferieure de l'IC 95 % du BSS <= 0 sur le test : la
  probabilite n'a pas de signal au-dela du taux de base ; la garde echoue meme
  si l'ECE passait numeriquement. C'est le garde-fou anti-plancher exige par
  D-J29.
- Kappa < 0,30 sur le test ou le challenge : les regles de severite n'ont pas
  ete repliquees ; resultat negatif, pas de variante secondaire.
- P4, P5 ou P6 en echec : le resultat de calibration est rapporte, mais la
  revendication de mecanisme (evenement, resolution, coherence) est retiree.
  Un echec de la partie AUC de P3 retire la revendication de signal fort, sans
  changer la garde.

## 2. Design du juge v8

### 2.1 Ce qui ne change pas

Le texte des sections suivantes du prompt v7 est repris **a l'identique** :

- les six axes MQM (`accuracy`, `terminology`, `fluency`, `style`,
  `locale_convention`, `audience`) ;
- les tests de severite mutuellement exclusifs (critical = Test C, major =
  Test M, minor = Test m, cosmetic jamais seul) et les regles de
  non-gonflement ;
- l'arbre de decision de categorie et la priorite en cas d'egalite ;
- une seule issue par segment ;
- la localisation obligatoire (`segment_id` exact, `quote` exacte, pas de
  defaut invente) ;
- la regle de typographie avant/apres post-traitement ;
- le NOYAU DE LA BIBLE et les entites presentes ;
- la liste "ne pas signaler".

Aucun axe, aucune categorie, aucune severite, aucune regle de localisation
n'est modifie. Le kappa majeur est donc une replication, pas une nouvelle
mesure de la grille.

### 2.2 Ce qui change : la sortie de confiance

Le prompt v8 remplace la section "Confiance" de v7 et ajoute un champ de
sortie obligatoire par segment. La sortie experimentale est :

```
{
  "issues": [ ... identique a v7 ... ],
  "confidence": 0.0,
  "segment_acceptance": [
    {"segment_id": "S0001", "accept_probability": 0.0}
  ],
  "notes": "..."
}
```

- `confidence` est conserve pour la comparaison P5 : c'est la meme definition
  que v7, P(verdict global correct). Il n'entre pas dans la garde.
- `segment_acceptance` contient **exactement une entree par segment de la
  fenetre**, sans doublon, sans ID inconnu, sans omission. Une entree manquante
  n'est jamais imputee : le segment est exclu de l'ECE et compte dans le taux
  d'exclusion.
- `accept_probability` est dans [0, 1] et represente l'evenement de la section
  2.3.

Le schema experimental vit dans le harnais d'audit (repertoire d'artefacts
ignore par git). Le schema de production `JudgeResult` n'est pas modifie et
`prompts/` n'est pas touche.

### 2.3 Definition de l'evenement cible

`accept_probability` est la probabilite qu'un relecteur expert, voyant la
source et la traduction candidate, **accepte le segment tel quel, sans
signaler aucun defaut** - c'est-a-dire que sa classe soit `accepted`, et non
`flagged` ou `repair`. C'est exactement l'evenement `y = 1` de l'ECE
acceptance (`opus_class == "accepted"`).

Le prompt dit explicitement que :

- un segment avec une issue `critical` ou `major` doit avoir une probabilite
  basse (typiquement <= 0,2) ;
- un segment avec une issue `minor` doit avoir une probabilite intermediaire
  (typiquement <= 0,6) ;
- un segment sans issue doit avoir une probabilite haute (typiquement
  >= 0,6), sans etre force a 1,0 ;
- la probabilite n'est pas la confiance dans la severite : c'est la
  probabilite d'acceptation par un expert.

Ces fourchettes sont des indications de coherence, pas des contraintes dures :
la coherence est mesuree (P6), pas imposee par le harnais.

### 2.4 Echelle ancree

L'echelle est a 11 points : 0,0 ; 0,1 ; ... ; 1,0. Sept ancrages textuels
fixes sont donnes dans le prompt ; les points intermediaires sont estimes par
le modele a partir de ces ancrages, sans definition propre :

- 1,0 : segment fidele, fluide, sans defaut localisable ; aucun doute.
- 0,9 : sens et forme corrects ; au plus une variation stylistique
  equivalente, non signalable.
- 0,7 : sens correct ; maladresse ou choix de registre local, sans perte de
  sens.
- 0,5 : incertitude reelle ; un relecteur pourrait signaler un defaut mineur
  ou l'accepter.
- 0,3 : defaut probable qui change le sens de facon locale, ou omission
  partielle.
- 0,1 : defaut majeur/critique probable ; le segment ne serait
  vraisemblablement pas accepte.
- 0,0 : contresens ou information inventee evidente.

Les exemples sont generiques (pas de cas du test, pas de texte d'histoire) et
sont figes dans le prompt avant l'appel.

### 2.5 Agregation multi-passes et signal de desaccord

Chaque segment est juge trois fois (trois passes independantes, amorces
distinctes comme en production). Pour chaque segment :

- `p_med` = mediane des trois `accept_probability` ; c'est le predicteur
  primaire ;
- `p_min`, `p_max`, `p_range = p_max - p_min` ;
- `p_mean` (diagnostic).

Le predicteur primaire est `p_med`, sans transformation, sans map, sans
seuil. Le desaccord `p_range` n'entre pas dans le predicteur primaire ; il
sert au diagnostic P4/P6 et a la variante secondaire.

Si une passe echoue apres la politique de retry (section 3), le segment est
agrege sur les passes restantes si au moins deux sont disponibles ; sinon il
est exclu. Le taux d'exclusion est rapporte ; au-dela de 5 % sur un ensemble
d'evaluation, le run est invalide.

### 2.6 Variante secondaire (non evaluee sauf regle)

Une seule variante secondaire est autorisee, `v8-B`, et elle n'est executee
que si le primaire est **inconclusif** au sens suivant, fixe avant l'appel :

- kappa >= 0,30 sur le test et le challenge ;
- BSS > 0 sur les deux, avec borne inferieure de l'IC 95 % > 0 sur le test ;
- ECE dans ]0,10 ; 0,20] sur au moins un ensemble, et <= 0,20 sur les deux.

Si l'ECE depasse 0,20 sur un ensemble, ou si le BSS echoue, le primaire est un
negatif clair : **aucune** variante secondaire n'est executee.

`v8-B` est une calibration selective, pas un map de probabilite :

- pour chaque segment, chaque passe est convertie en classe binaire
  d'acceptation avec le seuil fixe 0,5 (`p >= 0,5` = accepte, sinon non) ;
- on retient les segments ou les trois passes sont **unanimes** sur cette
  classe ;
- on calcule l'ECE, le BSS et le kappa sur l'ensemble retenu, avec les memes
  definitions et les memes bins que la garde primaire ;
- `v8-B` n'est eligible que si la couverture (retenus / total) est >= 0,70 sur
  le test et le challenge, si le kappa sur l'ensemble retenu reste >= 0,30, si
  l'ECE sur l'ensemble retenu est <= 0,10 sur les deux ensembles, et si le BSS
  sur l'ensemble retenu est > 0 sur les deux ; sinon la couverture
  insuffisante ou l'echec est rapporte et le resultat primaire inconclusif
  vaut negatif.

`v8-B` teste si le desaccord inter-passes identifie les cas mal calibres. Il
ne transforme aucune probabilite et ne peut pas fabriquer un signal absent :
il n'est execute que si le primaire a deja montre un BSS positif.

## 3. Prompt, modele et parametres d'appel

- Modele : `deepseek/deepseek-v4.1-flash-1017`, fournisseur `openrouter`,
  meme backend que le juge de production. Aucun changement de modele, aucune
  inscription en base de production.
- Prompt : `v8-experimental`, derive de `prompt_v7.md` (sha256
  `90196345c1fc5b2f75446985a65ab878590a0b845cfdb42e516ddaec18520999`), avec
  la section 2.2 a la place de la section "Confiance" et le champ
  `segment_acceptance` ajoute. Le fichier vit dans le repertoire d'artefacts
  ignore par git ; `prompts/` n'est pas modifie.
- Le hash du prompt v8 et le hash des payloads sont figes dans le manifeste
  d'execution avant le premier appel. Le hash du prompt entre dans la cle
  d'idempotence de chaque appel, comme en production.
- Parametres : `temperature=0.0`, `max_tokens=32768`, `output:json_schema`
  strict, 3 passes, concurrence <= 5, timeout 1800 s, graine d'audit
  20261203 journalisee mais non transmise au fournisseur (meme convention que
  v7). Au plus 2 tentatives par appel sur erreur de transport/5xx ou sortie
  invalide ; aucun changement de prompt entre les tentatives.
- Troncature ou schema invalide : le lot est divise par deux et rejoue, comme
  en production ; un lot reduit a un segment qui echoue encore leve une
  erreur reelle, jamais masquee.
- Lots : reconstruits avec la meme regle deterministe que v7 (panel : 40 lots ;
  challenge : 16 lots de 1 a 4 cas ; enrichi : 107 lots). La composition
  exacte est figee dans le manifeste avant l'appel.

## 4. Jeux de donnees

Tous les cas sont re-scorees avec le prompt v8. Les labels Opus 5.5 existants
sont reutilises tels quels ; aucun nouveau label n'est necessaire pour la
garde. Aucun texte brut d'histoire n'est commite : les payloads qui en
contiennent restent dans le repertoire d'artefacts ignore par git.

### 4.1 Dev (diagnostic seulement)

- 39 cas du panel dev (v7) + 587 cas enrichis de `positive-enrichment-v2` =
  **626 cas**.
- Repartition des labels Opus : 422 acceptes / 204 non acceptes (67,4 %
  acceptes) ; 20 repairs (2 dev + 18 enrichis).
- Strates enrichies : 369 `extend_control`, 115 `enrich_flagged`, 98
  `primary_random`, 5 `enrich_positive`.
- Usage : verification du prompt et du harnais, tables de fiabilite
  descriptives, verification de la coherence P6, et calcul du taux de base de
  developpement pour les diagnostics. **Aucun reglage, aucun seuil, aucun map
  et aucune selection de variante ne sont faits sur ce jeu.**

### 4.2 Test (evaluation principale)

- 61 cas du panel test (v7), 26 acceptes / 35 non acceptes ; 3 repairs Opus.
- Source : les 100 cas du panel v7 (39 dev / 61 test ; 60 cas geles + 40 cas
  held-out du panel 2026-12-03), reconstruits avec le meme constructeur de
  payload que v7 (memes batches, meme NOYAU) ; le test est le pli test de ce
  panel.
- C'est l'evaluation principale de la garde. Aucun reglage sur ce jeu.

### 4.3 Challenge (diagnostic cas-temoin)

- 32 cas de production en cas-temoin : 16 controles, 9 mineurs, 7 severes ;
  13 acceptes, 13 `flagged`, 6 `repair` Opus.
- Source : paquet aveugle D-J26 et cle de reponse figee.
- Ce n'est pas un echantillon de prevalence ; il n'est jamais mis en commun
  avec le panel. La garde s'y applique quand meme (kappa et ECE), et le BSS
  y est rapporte avec son IC sans exiger que la borne inferieure exclue 0
  (n = 32, cas-temoin).

### 4.4 Enrichissement et equilibrage

Le jeu enrichi est celui de `eval-judge-positive-enrichment-v2` : 607 cas
cles, 587 scores, 20 manquants (une tentative par lot, sans retry). Il apporte
18 repairs Opus, contre 3 dans le test et 6 dans le challenge. Il est utilise
comme :

- jeu de developpement pour les diagnostics et la coherence ;
- ensemble de controle large pour la calibration sur les positifs (section
  5.3), avec l'avertissement cas-temoin ;
- source du second annotateur optionnel (section 4.6).

Il n'entre pas dans la garde primaire. Aucun cas du test ou du challenge n'est
ajoute au jeu enrichi, et inversement.

### 4.5 Etancheite et hashes

L'intersection est verifiee avant tout appel : dev, test, challenge et
enrichi sont disjoints deux a deux, chaque ensemble a des `segment_id`
uniques. Les hashes des entrees figees sont ceux de la calibration v2 :

- `cases_panel_scored.csv` :
  `fb489ddf940424f5dcf97043f97bab30731f04505d5a22107c021244eed44270`
- `cases_challenge_scored.csv` :
  `9eba2b1cded6b50cefe6f1f3316ce19262ef30f39755aebe1d1a404d11c1b9ba`
- `metrics.json` (v7) :
  `68611c20531c8e4a46a7bfbc808fbbaf802966ffa349db72279d58f132a0556c`
- `labels.jsonl` (enrichi) :
  `773392a977508fc5371a3b43c121e5d9dfcb50835f148deba62195fcef43c064`
- `judge_raw.jsonl` (enrichi, v5) :
  `087c2a68d0fb212685f7dcd4ab3e049bfd00e12d1384241069013c197b28c1a9`
- `manifest.json` (enrichi) :
  `4db524594907b9cfdefde58f0de297447f14dff3346c0ee93ca2889b8173136e`

Le test et le challenge sont des ensembles **reutilises** (D-J28, D-J29). Ce
n'est pas un holdout frais : le design v8 est fixe sur le mecanisme d'echec,
pas sur les cas, mais la reutilisation est une limite explicite. Les deux
ensembles sont petits (61 et 32 cas, 3 et 6 repairs Opus) et Opus n'est pas un
or humain : les IC seront larges et le resultat est descriptif, pas un test
d'hypothese. Aucun nouveau label humain n'est produit pour la garde ; un or
humain reste hors perimetre et hors budget. Aucun equilibrage de classes n'est
applique au test ni au challenge : ils gardent leur composition naturelle, qui
n'est pas un echantillon de prevalence.

### 4.6 Annotation optionnelle (second annotateur)

Un second annotateur n'est execute que si le resultat primaire est proche de
la garde : ECE a moins de 0,02 du seuil sur un ensemble, ou borne inferieure
de l'IC du BSS a moins de 0,02 de 0. Sinon, il est explicitement omis.

- 60 cas : 20 acceptes, 20 `flagged`, 20 `repair`, tires de maniere
  deterministe dans challenge + enrichi (hors test et dev), graine 20261203.
- Modele d'une autre famille que le juge et qu'Opus (modele fixe avant
  l'appel, non enregistre en production), paquet aveugle identique a Opus,
  sans verdict ni issue du juge.
- Sortie : classe accepte / `flagged` / `repair` ; kappa de Cohen a trois
  classes et kappa binaire `repair` contre Opus.
- Budget separe plafonne a 5 USD. Le resultat est un diagnostic de bruit de
  label, jamais une condition de la garde.

## 5. Metriques et garde de capacite

### 5.1 Metriques primaires

- **kappa majeur** : Cohen, positif = Opus `repair`, negatif = Opus
  `accepted` ou `flagged` ; positif machine = au moins une issue retenue
  `critical`/`major`. Meme definition que v7.
- **ECE acceptance** : 10 bins de largeur egale sur [0, 1] ; `y = 1` si Opus
  `accepted`, sinon 0 ; predicteur = `p_med` ; ECE = somme ponderee des ecarts
  |moyenne(p) - moyenne(y)|. Memes bins que le scorer v7.
- **BSS** : `1 - BS_modele / BS_ref`, avec `BS = moyenne((p - y)^2)` et
  `p_ref` = taux d'acceptation de l'ensemble d'evaluation (predicteur
  constant). Un predicteur constant a ce taux a `BSS = 0` exactement ; son ECE
  peut rester non nulle (residu de binning) mais il ne porte aucun signal.
  C'est le plancher de prevalence que la garde v8 exclut.

### 5.2 Garde v8

La garde est evaluee separement sur le test et sur le challenge :

```
kappa majeur >= 0,30
ET ECE acceptance <= 0,10
ET BSS > 0
```

avec, en plus, borne inferieure de l'IC 95 % du BSS > 0 sur le test. Sur le
challenge, le BSS doit etre > 0 et son IC est rapporte, sans exiger que la
borne inferieure exclue 0 (n = 32, cas-temoin).

La garde passe seulement si les trois conditions sont vraies sur **les deux**
ensembles. La garde kappa/ECE historique est conservee ; le BSS est un
garde-fou anti-plancher ajoute avant l'appel, exige par D-J29.

### 5.3 Metriques secondaires et diagnostics

- AUC de `p_med` pour `y = 1` (accepte), comparee a l'AUC v7 (0,604 test /
  0,619 challenge).
- Brier score avant/apres (le "avant" est la confiance v7) ; log loss.
- Table de fiabilite par bin : n, moyenne(p), taux observe, ecart.
- Confusion, sensibilite, specificite, PPV, NPV, prevalence.
- kappa a trois classes (`accepted`/`flagged`/`repair`) ; accord exact et QWK
  de severite ; localisation exacte et floue (P/R/F1) : replication de v7.
- Diagnostics de mecanisme :
  - M1 : ecart-type intra-lot de `p_med` ; fraction des lots de taille >= 2
    avec ecart-type > 0 (prediction P4).
  - M2 : ECE de `p_med` contre ECE de la confiance globale v8 diffusee par lot
    (prediction P5).
  - M3 : coherence issue/probabilite (prediction P6).
  - M4 : calibration par strate de `p_range` (<= 0,1 ; 0,1-0,3 ; > 0,3),
    descriptive.
- Calibration sur le jeu enrichi (587 cas, cas-temoin) : ECE, BSS, AUC,
  table de fiabilite, avec l'avertissement de prevalence. Ce n'est pas une
  condition de la garde ; un echec sur ce jeu alors que la garde passe est
  rapporte et empeche la promotion (section 6).

### 5.4 Intervalles de confiance et tables de fiabilite

- Bootstrap 95 % par percentiles, 1000 reechantillonnages, graine de base
  20261203, offsets deterministes par bras et par ensemble.
- Panel : reechantillonnage stratifie par split (dev/test). Challenge :
  reechantillonnage global.
- Pour le BSS, le taux de base de reference est recalcule dans chaque
  reechantillon (le BSS reste une skill score propre).
- Les tables de fiabilite sont produites pour le test, le challenge et
  l'enrichi, avant et apres (la version "avant" etant la confiance v7).

### 5.5 Plancher de prevalence

Deux planchers sont rapportes :

- constante au taux de base de l'ensemble d'evaluation : BSS = 0 ;
- constante au taux de base de l'ajustement v2 (0,5061), pour la continuite
  avec D-J29 : ECE test 0,0798 / challenge 0,0998, BSS negatif attendu.

Aucun des deux n'est eligible. Le premier est exclu par BSS > 0 ; le second
par BSS < 0. Un resultat qui ne passe que par un de ces planchers est un
echec.

## 6. Garde-fous et regles d'arret

- Le prompt, le modele, les passes (3), la temperature, `max_tokens`, le
  schema, les lots, les ensembles, les bins, la graine et la garde sont figes
  apres le premier appel. Toute modification ulterieure est une nouvelle
  experience, avec un nouveau document et un nouveau commit.
- Aucun reglage sur le test ou le challenge : pas de choix de bin, de seuil,
  de prompt, de passe ou de variante apres avoir vu les resultats.
- Le dev ne sert qu'aux diagnostics et a la verification du harnais. Aucun
  map n'est ajuste ; le design primaire est a zero ajustement.
- `production_eligible = true` seulement si la garde passe sur les deux
  jambes, sur les deux ensembles, **et** si le jeu enrichi ne montre pas un
  echec de calibration incompatible, **et** apres approbation explicite de
  l'operateur. Aucune promotion n'est faite par cette unite ni par l'unite
  d'execution.
- Arrets :
  - si 10 appels consecutifs rendent un schema invalide ou une troncature
    systemique, arret et rapport FAILED (probleme de harnais, pas resultat
    scientifique) ;
  - si le cout cumule atteint 80 % du plafond avant la fin, arret et rapport
    BLOCKED avec le cout et les appels restants ;
  - si le taux d'exclusion depasse 5 % sur un ensemble d'evaluation, run
    invalide ;
  - si kappa < 0,30 sur le test ou le challenge, negatif clair, pas de
    variante secondaire ;
  - si ECE > 0,20 sur un ensemble ou BSS <= 0, negatif clair, pas de variante
    secondaire ; recommandation (e), sans fermer J9/R1 ;
  - si le primaire est inconclusif (section 2.6), executer `v8-B` une seule
    fois ; si `v8-B` echoue, negatif final.
- Deux resultats inconclusifs consecutifs declenchent la recommandation (e)
  a l'operateur. La decision finale reste a l'operateur.

## 7. Budget

Tarifs utilises : 0,05 USD/M tokens d'entree, 0,90 USD/M tokens de sortie
(carte du modele). Estimation derivee des campagnes v7 et enrichment v2.

| Phase | Cas | Lots | Passes | Appels | USD estime |
|---|---:|---:|---:|---:|---:|
| Dev + test (panel) | 100 | 40 | 3 | 120 | 0,49 |
| Challenge | 32 | 16 | 3 | 48 | 0,20 |
| Enrichi | 587 | 107 | 3 | 321 | 2,38 |
| Total juge | 719 | 163 | 3 | 489 | 3,07 |
| Enveloppe x2,5 | | | | | 7,68 |
| Second annotateur (optionnel) | 60 | 15 | 1 | 15 | <= 5,00 |
| Plafond dur total | | | | | 30,00 |

Le dev et le test partagent les 40 lots du panel : un lot peut contenir des cas
des deux plis. Le budget est donc exprime par groupe de lots, pas par pli ; il
n'y a pas de sous-total d'appels propre au dev ou au test. Les lots du challenge
et de l'enrichi sont separes et ne partagent aucun cas avec le panel.

- Plafond de la phase juge : **25 USD**. Plafond du second annotateur :
  **5 USD**. Plafond dur total : **30 USD**.
- Pire cas borne par `max_tokens=32768` : 489 x 32 768 = 16,02 M tokens de
  sortie x 0,90/M = 14,42 USD, plus l'entree, sous le plafond juge de 25 USD.
- Le runner verifie le cout apres chaque appel et s'arrete avant un appel dont
  le cout projete depasserait le plafond de la phase ; il ne depasse jamais
  silencieusement. En cas d'arret, rapport BLOCKED avec le cout et les appels
  restants ; aucun resultat partiel n'est revendique.

## 8. Plan d'execution

Cette unite est **docs-only** : elle ne cree ni script ni test, ne fait aucun
appel et ne touche pas `src/`, `prompts/`, `webui/`, les migrations, la
configuration de production, `.env`, les modeles, les seuils ou le routage.

L'unite d'execution, apres approbation de l'operateur, suivra ce plan :

1. Construire le harnais `scripts/audit/judge_v8.py` (schema experimental,
   constructeur de payloads v8, runner, scorer) et ses tests, sur la branche
   dediee ; le prompt v8 et les payloads restent dans un repertoire
   d'artefacts ignore par git.
2. Ecrire le manifeste de gel : hash du prompt, hash des payloads, hashes des
   entrees, commit de ce document, composition des lots, modele, parametres.
3. Synchroniser sur `ai` avec `.kilo/scripts/ai-sync.sh` ; ecrire un script
   local en LF (`set -euo pipefail`), le copier par `scp`, l'executer en une
   seule commande SSH simple.
4. Executer dans le conteneur `tf-web`, avec une copie jetable de la base en
   lecture seule (`mode=ro`, `PRAGMA query_only=ON`), cle dechiffree dans un
   fichier temporaire mode 0600, supprimee a la fin.
5. Ecrire les artefacts dans `artifacts/audit/2026-12-04-judge-v8/` (ignore
   par git) : prompt, payloads, bruts, verdicts, metriques, tables, manifeste,
   verification.
6. Ne jamais ecrire dans `llm_calls`, `qa_results`, `translations`, `works`,
   `jobs`, `runs`, `settings` ni dans une table juge de production ; ne jamais
   enregistrer de modele.
7. Ne committer aucun secret, aucune cle, aucun `Bearer`, aucun texte brut
   d'histoire. Les artefacts qui contiennent du texte restent ignores.
8. Rapport final avec IC, tables de fiabilite, plancher de prevalence, verdict
   explicite sur les deux jambes et sur les deux ensembles.

## 9. Integrite du pre-enregistrement

- Ce document est commite **avant** le premier appel LLM de l'experience v8.
  Le hash du commit est inscrit dans le manifeste d'execution.
- Sont figes apres le premier appel et ne peuvent plus changer : le texte et
  le hash du prompt v8 ; le modele, le fournisseur et le backend ; la
  temperature, `max_tokens`, le schema, les passes (3) et la concurrence ; la
  regle de lots ; les ensembles dev/test/challenge/enrichi et leurs hashes ;
  la definition de kappa, ECE, BSS et des bins ; la graine et la methode de
  bootstrap ; la garde ; la regle d'inconclusion et `v8-B` ; les regles
  d'arret ; les plafonds de budget.
- Toute modification apres le premier appel est une **nouvelle experience**,
  avec un nouveau document, un nouveau commit et un nouveau manifeste. Le
  premier run est rapporte tel quel, sans correction post-hoc.
- Aucune donnee du test ou du challenge n'est utilisee pour choisir une
  methode, un bin, un seuil, un prompt ou une variante. Le design est fixe par
  le mecanisme d'echec documente en section 1.2.

## 10. Hors perimetre et non-actions

- Pas de re-run de D-J19 a D-J30, du panel, de l'ablation 1/3/10, de
  l'alignement de prompt, de la calibration v1/v2, de la rubrique v7.
- Pas de changement de modele, de passe, de seuil, de prompt de production, de
  routage, d'UI, de migration ou de configuration.
- Pas d'inscription de modele en base de production.
- Pas de fermeture de J9/R1 ; pas de promotion ; pas de merge ; pas de
  deploiement.
- Pas de nouveau label humain pour la garde ; le second annotateur est
  optionnel, diagnostique, et plafonne.

## 11. Approbation operateur requise avant execution

L'operateur doit approuver :

1. ce protocole et le budget (25 USD juge + 5 USD second annotateur, plafond
   total 30 USD) ;
2. l'usage de 489 appels juge supplementaires sur `ai` ;
3. le cas echeant, l'usage d'un modele d'annotation non enregistre pour le
   second annotateur, sans inscription en base de production ;
4. la decision de promouvoir un resultat passant les deux jambes, ou de
   conserver l'avis consultatif comme etat durable si le resultat est negatif.

Sans cette approbation, aucun appel n'est lance et l'experience reste
pre-enregistree mais non executee.
