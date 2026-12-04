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
entrees figees, pas des hypotheses a rejouer. Ce qui est repris de v7 est un
composant fixe : le texte des regles de severite et de localisation, et la
section "Confiance" v7 conservee a l'identique pour la comparaison P5
(section 2.2). Le champ d'acceptation par segment est nouveau.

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
(D-J29 : ECE test 0,2565 / challenge 0,2546 ; AUC 0,604 / 0,619 pour le bras
v7-1 ; bins peuples tous surestimes). La question v8 est :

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
- **H3 - ancrage trop grossier.** L'echelle de confiance v7 a quatre tranches
  (>= 0,9 ; 0,7-0,9 ; 0,5-0,7 ; < 0,5) sans exemples d'acceptation. Pour le
  nouveau champ d'acceptation, v8 utilise une echelle a 11 points, ancree sur
  l'acceptation, avec des exemples figes.
- **H4 - bruit d'une passe.** Une passe unique est bruitee ; la mediane de
  trois passes reduit la variance, et l'ecart inter-passes identifie les
  segments ou la probabilite est peu fiable.

La prediction evaluee est la conjonction H1+H2+H3+H4, jugee par la regle de
decision descriptive de la section 5.2 (pas par un test d'hypothese). Les
diagnostics de mecanisme (section 5.3) disent quelle composante porte le
resultat.

### 1.3 Predictions falsifiables

Les predictions P1 a P6 sont fixees avant l'appel. La garde de capacite est
formee par la jambe kappa (P1, seuil `kappa >= 0,30`), P2 (ECE) et la partie
BSS de P3. Le reste de P3 (AUC) et P4 a P6 sont des predictions de mecanisme :
elles affaiblissent la revendication causale si elles echouent, sans changer
seules la garde.

- **P1 - replication de la severite.** Les regles v7 etant inchangees et v8
  agregeant trois passes, le comparateur de replication est le bras v7-3
  (trois passes) : kappa majeur test 0,570 et challenge 0,452. La jambe kappa
  de la garde est `kappa >= 0,30` sur les deux ensembles. L'ecart a v7-3
  (+/-0,10) est un diagnostic de replication, pas une condition de la garde :
  un kappa v8 a 0,31 passe la garde mais signale une derive de detection. Un
  kappa < 0,30 est un echec de replication. Le kappa v7-1 (0,570 test / 0,619
  challenge) est rapporte comme reference du meilleur bras, sans servir de
  cible de replication.
- **P2 - calibration.** ECE acceptance <= 0,10 sur le test **et** sur le
  challenge.
- **P3 - signal.** BSS > 0 sur les deux ensembles, avec la regle d'intervalle
  de la section 5.2 pour le test ; AUC de `p_med` pour l'acceptation > AUC v7
  + 0,05 sur les deux (v7 : 0,604 test / 0,619 challenge, bras v7-1). Le
  seuil d'AUC est une **attente directionnelle**, pas un test statistique :
  avec n = 61 et n = 32, l'experience n'a pas la puissance de trancher un
  ecart de 0,05 ; l'AUC est rapportee avec son IC, sans decision.
- **P4 - resolution.** Au moins 80 % des lots de taille >= 2 ont un ecart-type
  intra-lot de `p_med` strictement positif. Un lot d'un seul segment est exclu
  du calcul et compte separement.
- **P5 - alignement d'evenement.** Sur les deux ensembles, l'ECE de
  `p_med` par segment est inferieure a l'ECE de `confidence` (le scalaire v7
  conserve, diffuse par lot) mesuree contre le meme evenement d'acceptation.
- **P6 - coherence.** Au plus 20 % des segments portant une issue
  `critical`/`major` ont `p_med` > 0,5, et au plus 20 % des segments portant
  une issue `minor` ont `p_med` > 0,8.

### 1.4 Ce qui refute l'hypothese

- ECE > 0,10 sur le test ou le challenge : la garde primaire echoue. Si le
  resultat reste dans la zone d'inconclusion (section 2.6), `v8-B` tranche ;
  si `v8-B` echoue ou si l'ECE depasse 0,20 sur un ensemble, la refonte
  d'elicitation ne suffit pas, aucun map post-hoc n'est applique, et la voie
  (e) (avis consultatif durable) est recommandee a l'operateur, sans fermer
  J9/R1.
- BSS <= 0, ou borne inferieure de l'IC 95 % du BSS <= 0 sur le test : la
  probabilite n'a pas de signal au-dela du taux de base ; la garde echoue meme
  si l'ECE passait numeriquement. C'est le garde-fou anti-plancher requis par
  le handover 4.1 (le map constant 0,0798 / 0,0998 ne doit pas etre le seul
  "pass"), et rendu operationnel ici par le BSS.
- Kappa < 0,30 sur le test ou le challenge : les regles de severite n'ont pas
  ete repliquees ; resultat negatif, pas de variante secondaire.
- P4, P5 ou P6 en echec : le resultat de calibration est rapporte, mais la
  revendication de mecanisme (resolution, alignement, coherence) est retiree.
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

Le prompt v8 **conserve** la section "Confiance" de v7 mot pour mot : le champ
`confidence` garde exactement la definition v7, P(verdict global correct), et
la meme echelle ancree v7 (>= 0.9 ; 0.7-0.9 ; 0.5-0.7 ; < 0.5 ; separateur
decimal au point, comme dans le prompt v7 ; la prose de ce document utilise la
virgule francaise par convention, sans changer les valeurs). C'est ce champ
inchange qui sert de comparateur a P5 ; il n'entre pas dans la garde.

Le prompt v8 **ajoute** une section "Acceptation par segment" et un champ de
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

- `confidence` est le champ v7 inchange (definition et echelle v7). Il n'entre
  pas dans la garde et ne sert qu'a la comparaison P5.
- `segment_acceptance` est le champ ajoute, avec **exactement une entree par
  segment de la fenetre**, sans doublon, sans ID inconnu, sans omission. Une
  entree manquante dans une passe n'est jamais imputee : elle reduit la
  couverture de ce segment (section 2.5). Un segment sans aucune entree sur
  les trois passes est exclu de l'ECE et compte dans le taux d'exclusion.
- `accept_probability` est dans [0, 1] et represente l'evenement de la section
  2.3.

Le schema experimental vit dans le harnais d'audit (repertoire d'artefacts
ignore par git). Le schema de production `JudgeResult` n'est pas modifie et
`prompts/` n'est pas touche.

### 2.3 Definition de l'evenement cible (identique au label, par construction)

`accept_probability` est la probabilite que le segment soit **accepte au sens
du label**, c'est-a-dire que sa classe Opus soit `accepted` (`opus_class ==
"accepted"`, aucun `repair`). Le critere n'est pas "un relecteur expert
accepterait en general" : c'est operationnellement "un relecteur expert ne
jugerait pas le segment assez defectueux pour le **reparer**". Un segment
`flagged` (defaut signale sans reparation) n'est donc **pas** accepte pour cet
evenement, exactement comme dans le label.

Le prompt v8 enonce ce critere dans sa section "Acceptation par segment", en
termes operationnels, et non en termes vagues :

- la question posee est : "si ce segment etait soumis a un relecteur expert
  independant (la meme reference que le label Opus), le segment serait-il
  `accepted` plutot que `flagged` ou `repair` ?" ;
- `accepted` = le relecteur n'aurait rien a reparer ; une simple observation
  non bloquante ne suffit pas a faire un `repair`, mais un defaut signale
  (`flagged`) n'est pas `accepted` ;
- la reponse est une probabilite que la classe du relecteur soit `accepted`.

L'evenement mesure et l'evenement demande sont donc **le meme par
construction**, pas par esperance : le prompt nomme la classe `accepted` du
relecteur de reference, et la metrique calcule `y = 1` sur
`opus_class == "accepted"`. Le texte conserve la mention que le relecteur est
un **second avis** (Opus n'est pas un or humain), sans changer le critere : le
critere est celui du label, la limite porte sur l'autorite du label, pas sur sa
definition.

Le prompt dit explicitement que :

- un segment avec une issue `critical` ou `major` doit avoir une probabilite
  basse (typiquement <= 0,2) ;
- un segment avec une issue `minor` doit avoir une probabilite intermediaire
  (typiquement <= 0,6) ;
- un segment sans issue doit avoir une probabilite haute (typiquement
  >= 0,6), sans etre force a 1,0 ;
- la probabilite n'est pas la confiance dans la severite : c'est la
  probabilite d'acceptation au sens du label.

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

Les ancrages sont generiques (pas de cas du test, pas de texte d'histoire) et
sont figes dans le prompt avant l'appel.

Convention de bin, fixee avant l'appel et identique a la section 5.1 : 10 bins
de largeur 0,1 sur [0, 1], intervalle **ferme a gauche, ouvert a droite**
(`[0.0,0.1)`, `[0.1,0.2)`, ..., `[0.8,0.9)`), sauf le dernier bin qui est
**ferme a droite** (`[0.9,1.0]`). Donc 0.0 va dans le bin 1, 0.1 dans le bin
2, 0.9 dans le bin 10 et 1.0 dans le bin 10. Un predicteur exactement sur une
borne va toujours dans le bin superieur, jamais dans les deux ; aucun segment
n'est compte deux fois.

### 2.5 Agregation multi-passes et analyse primaire 3/3

Chaque segment est juge trois fois (trois passes independantes, amorces
distinctes comme en production). Pour chaque segment :

- `p_med` = mediane des trois `accept_probability` ; c'est le predicteur
  primaire, **defini sur les trois passes** ;
- `p_min`, `p_max`, `p_range = p_max - p_min` : calcules **uniquement** quand
  les trois passes sont presentes ; pour un segment a k < 3, ils sont marques
  `not computed` (jamais imputes, jamais calcules sur un sous-ensemble) ;
- `p_mean` (diagnostic, sur les passes disponibles).

Le predicteur primaire est `p_med` a **couverture 3/3**, sans transformation,
sans map, sans seuil. Le desaccord `p_range` n'entre pas dans le predicteur
primaire ; il sert au diagnostic M4 et a la variante secondaire (qui utilise
l'unanimite des trois passes au seuil 0,5, pas `p_range`).

#### 2.5.1 Population d'analyse primaire et sensibilite

La population de l'analyse **primaire** est l'ensemble des segments dont les
**trois passes** ont abouti (couverture 3/3). Toutes les metriques de la garde
(kappa, ECE, BSS et leurs IC) sont calculees sur cette population 3/3, pour le
test et le challenge separement. Ce choix evite de melanger des predicteurs de
variance inegale (medianes a k = 1, 2, 3) et evite qu'une perte de passe
correlee a la difficulte biaise silencieusement l'ECE, le BSS ou le kappa.

Regle de couverture, fixee avant l'appel :

- si la couverture 3/3 est **>= 0,95** sur le test **et** sur le challenge, le
  primaire est evalue sur la population 3/3 ;
- si la couverture 3/3 est **< 0,95** sur le test **ou** sur le challenge, le
  resultat primaire est declare **inconclusif** (section 2.6) : le run ne
  bascule pas silencieusement sur une autre population. Le resultat de
  sensibilite (>= 1 passe) est rapporte separement, et l'operateur decide ;
- le seuil de 0,95 porte sur la fraction de segments a 3/3, pas sur le nombre
  d'appels ; il est rapporte avec le denominateur exact.

Le taux d'exclusion totale (segments a 0/3) est rapporte ; au dela de 5 % sur
un ensemble d'evaluation, le run est invalide (regle d'arret, section 6).

#### 2.5.2 Analyse de sensibilite (>= 1 passe, non primaire)

Une analyse de sensibilite est **toujours** rapportee, separement et
etiquetee comme telle : `p_med` sur les passes disponibles des qu'il en reste
au moins une (couverture 1/3 ou 2/3 incluse), sur tous les segments couverts.
Elle sert a mesurer l'effet de la perte de passe, pas a decider la garde. Elle
ne peut ni sauver un primaire inconclusif ni le remplacer : si le primaire est
inconclusif pour couverture insuffisante, l'analyse de sensibilite est
rapportee mais le verdict reste inconclusif.

Ce choix est explicite : la passe unique est le bras v7 le plus solide
(D-J28), donc la sensibilite a une passe reste informative ; mais exclure
mecaniquement un segment des qu'une passe manque transformerait une panne de
transport connue (deux passes perdues sur une fenetre v7) en invalidation
automatique du run. La tolerance de transport est donc une **regle de
sensibilite**, pas la regle primaire : le primaire exige 3/3, et la
sensibilite documente ce que la perte de passe changerait.

### 2.6 Variante secondaire et classement du resultat

Une seule variante secondaire est autorisee, `v8-B`. La regle de classement du
resultat primaire est fixee avant tout appel. Un prealable de couverture
s'applique d'abord :

- **Prealable de couverture** : si la couverture 3/3 est < 0,95 sur le test ou
  sur le challenge (section 2.5.1), le resultat est **inconclusif de
  couverture**. Aucune variante n'est executee (`v8-B` ne restaure pas des
  passes perdues) ; l'analyse de sensibilite et la couverture exacte sont
  rapportees, et l'operateur decide.

Si le prealable de couverture est satisfait, le resultat primaire tombe dans
exactement un des trois cas suivants, qui partitionnent l'espace des
resultats :

- **Succes** : la garde de la section 5.2 passe (trois conditions sur le test
  et le challenge, avec sa regle d'intervalle). Aucune variante n'est
  executee ; le resultat peut etre promu apres approbation de l'operateur
  (section 6).
- **Inconclusif de calibration** : la jambe kappa (>= 0,30 sur les deux) et la
  jambe BSS (BSS > 0 sur les deux, avec la regle d'intervalle de la section
  5.2) sont acquises, mais l'ECE est > 0,10 sur au moins un ensemble et
  <= 0,20 sur les deux. `v8-B` est execute une seule fois.
- **Negatif clair** : tout le reste. En particulier kappa < 0,30 sur un
  ensemble ; BSS <= 0, ou borne inferieure de l'IC du BSS <= 0 sur le test ;
  ECE > 0,20 sur un ensemble. Aucune variante n'est executee.

Un `v8-B` execute et reussi ne transforme pas un primaire inconclusif en
succes automatique : il produit un resultat secondaire qui est rapporte et
soumis a l'operateur, avec sa couverture. Un `v8-B` execute et echoue est un
negatif final.

`v8-B` est une calibration selective, pas un map de probabilite :

- pour chaque segment, chaque passe est convertie en classe binaire
  d'acceptation avec le seuil fixe 0,5 (`p >= 0,5` = accepte, sinon non) ;
- on retient les segments ou les trois passes sont **unanimes** sur cette
  classe ;
- on calcule l'ECE, le BSS et le kappa sur l'ensemble retenu, avec les memes
  definitions et les memes bins que la garde primaire ;
- `v8-B` n'est eligible que si la couverture (retenus / population d'analyse
  3/3) est >= 0,70 sur le test et le challenge, si le kappa sur l'ensemble
  retenu reste >= 0,30, si l'ECE sur l'ensemble retenu est <= 0,10 sur les
  deux ensembles, et si le BSS sur l'ensemble retenu est > 0 sur les deux ;
  sinon la couverture insuffisante ou l'echec est rapporte et le resultat
  secondaire vaut negatif.

`v8-B` teste si le desaccord inter-passes identifie les cas mal calibres. Il
ne transforme aucune probabilite et ne peut pas fabriquer un signal absent :
il n'est execute que si le primaire a deja montre un BSS positif et une ECE
au plus a 0,20. `v8-B` est calcule sur la meme population d'analyse 3/3 que le
primaire (section 2.5.1), en ne retenant que les segments ou les trois passes
sont unanimes au seuil 0,5 ; la couverture de `v8-B` (retenus / population
3/3) est mesuree et doit rester >= 0,70 comme indique ci-dessus.

## 3. Prompt, modele et parametres d'appel

- Modele : `deepseek/deepseek-v4.1-flash-1017`, fournisseur `openrouter`,
  meme backend que le juge de production. Aucun changement de modele, aucune
  inscription en base de production.
- Prompt : `v8-experimental`, derive de `prompt_v7.md` (sha256
  `90196345c1fc5b2f75446985a65ab878590a0b845cfdb42e516ddaec18520999`), qui
  conserve la section "Confiance" v7 a l'identique et ajoute la section
  "Acceptation par segment" et le champ `segment_acceptance` (section 2.2). Le
  fichier vit dans le repertoire d'artefacts ignore par git ; `prompts/` n'est
  pas modifie.
- Le hash du prompt v8 et le hash des payloads sont figes dans le manifeste
  d'execution avant le premier appel. Le hash du prompt entre dans la cle
  d'idempotence de chaque appel, comme en production.
- Parametres : `temperature=0.0`, `max_tokens=65536` (identique a v7 et a
  l'enrichissement v2, pour ne pas introduire un confond de troncature),
  `output:json_schema` strict, 3 passes, concurrence <= 5, timeout 1800 s,
  graine d'audit 20261203 journalisee mais non transmise au fournisseur (meme
  convention que v7). Au plus 2 tentatives par appel sur erreur de
  transport/5xx ou sortie invalide ; aucun changement de prompt entre les
  tentatives.
- Troncature ou schema invalide : le lot est divise par deux et rejoue, comme
  en production ; un lot reduit a un segment qui echoue encore leve une
  erreur reelle, jamais masquee. Une passe perdue pour un segment est traitee
  en section 2.5.1 (population primaire 3/3, seuil de couverture 0,95) et en
  section 2.5.2 (sensibilite) ; le taux d'exclusion (0/3) est rapporte par
  ensemble.
- Lots : reconstruits avec la meme regle deterministe que v7 (panel : 40 lots ;
  challenge : 16 lots de 1 a 4 cas ; enrichi : 107 lots). La composition
  exacte est figee dans le manifeste avant l'appel.

## 4. Jeux de donnees

Tous les cas sont re-scorees avec le prompt v8. Les labels Opus 5.5 existants
sont reutilises tels quels ; aucun nouveau label n'est necessaire pour la
garde. Aucun texte brut d'histoire n'est commite : les payloads qui en
contiennent restent dans le repertoire d'artefacts ignore par git.

### 4.1 Dev de diagnostic (union, pas un ensemble disjoint)

- Le jeu de dev diagnostique est l'**union** de deux ensembles disjoints :
  39 cas du panel dev (v7) et 587 cas enrichis de `positive-enrichment-v2`,
  soit **626 cas**. Ce n'est pas un cinquieme ensemble : c'est l'union de
  `panel_dev` et `enriched`.
- Repartition des labels Opus : 422 acceptes / 204 non acceptes (67,4 %
  acceptes) ; 20 repairs (2 panel dev + 18 enrichis).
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

- 32 cas de production en cas-temoin : 16 controles, 9 mineurs, 7 severes.
  Le label Opus donne 13 acceptes, 13 `flagged`, 6 `repair`. Les 16 controles
  ne sont donc **pas** tous acceptes par Opus : le controle est "juge
  accepte", pas "Opus accepte", et Opus a rejete ou signale une partie des
  controles.
- Source : paquet aveugle D-J26 et cle de reponse figee.
- Ce n'est pas un echantillon de prevalence ; il n'est jamais mis en commun
  avec le panel. Sa composition est **case-control par construction** (16
  controles + 16 positifs juge, dont 9 mineurs et 7 severes), donc ni
  naturelle ni prevalence-representative : les positifs sont sur-representes.
  La garde s'y applique quand meme (kappa et ECE), et le BSS y est rapporte
  avec son IC sans exiger que la borne inferieure exclue 0 (n = 32,
  cas-temoin).

### 4.4 Enrichissement et equilibrage

Le jeu enrichi est celui de `eval-judge-positive-enrichment-v2` : 607 cas
cles, 587 scores, 20 manquants (une tentative par lot, sans retry). Il apporte
18 repairs Opus, contre 3 dans le test et 6 dans le challenge. Il est utilise
comme :

- ensemble de developpement pour les diagnostics et la coherence (avec
  `panel_dev`, il forme le jeu de dev diagnostique de la section 4.1) ;
- ensemble de controle large pour la calibration sur les positifs (section
  5.3), avec l'avertissement cas-temoin ;
- source du second annotateur optionnel (section 4.6).

Il n'entre pas dans la garde primaire. Aucun cas du test ou du challenge n'est
ajoute au jeu enrichi, et inversement.

### 4.5 Etancheite et hashes

Les quatre ensembles de base sont `panel_dev` (39), `test` (61), `challenge`
(32) et `enriched` (587). L'intersection est verifiee avant tout appel : ces
quatre ensembles sont disjoints deux a deux, chaque ensemble a des
`segment_id` uniques, et le jeu de dev diagnostique (section 4.1) est l'union
`panel_dev` + `enriched`, pas un ensemble supplementaire. Les hashes des
entrees figees sont ceux de la calibration v2 :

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
d'hypothese. Le passage de la garde est necessaire mais non suffisant
(section 5.2), et la promotion reste une decision explicite de l'operateur.
Aucun nouveau label humain n'est produit pour la garde ; un or
humain reste hors perimetre et hors budget. Aucun equilibrage de classes n'est
applique au test ni au challenge : chacun garde sa composition figee. Le test
suit la prevalence du panel (26 acceptes / 61) ; le challenge reste
case-control (16 controles / 16 positifs) et n'est jamais une estimation de
prevalence.

### 4.6 Annotation optionnelle (second annotateur)

Un second annotateur n'est execute que si le resultat primaire est proche de
la garde : ECE a moins de 0,02 du seuil sur un ensemble, ou borne inferieure
de l'IC du BSS a moins de 0,02 de 0. Sinon, il est explicitement omis.

- 60 cas : 20 acceptes, 20 `flagged`, 20 `repair`, tires de maniere
  deterministe dans `challenge` + `enriched` (jamais dans `test` ni dans
  `panel_dev`), graine 20261203. Comme `enriched` fait partie du dev
  diagnostique, ces 60 cas sont par construction dans le dev ; ils ne servent
  qu'a mesurer le bruit de label, jamais a ajuster le prompt, un seuil ou une
  variante.
- Modele d'une autre famille que le juge et qu'Opus (modele fixe avant
  l'appel, non enregistre en production), paquet aveugle identique a Opus,
  sans verdict ni issue du juge.
- Sortie : classe accepte / `flagged` / `repair` ; kappa de Cohen a trois
  classes et kappa binaire `repair` contre Opus.
- Budget separe plafonne a 5 USD. Le resultat est un diagnostic de bruit de
  label, jamais une condition de la garde.

## 5. Metriques et garde de capacite

### 5.1 Metriques primaires

Toutes les metriques primaires sont calculees sur la **population d'analyse
3/3** de la section 2.5.1, separement pour le test et pour le challenge.

- **kappa majeur** : Cohen, positif = Opus `repair`, negatif = Opus
  `accepted` ou `flagged` ; positif machine = au moins une issue retenue
  `critical`/`major`. Meme definition que v7.
- **ECE acceptance** : 10 bins de largeur 0,1 sur [0, 1], intervalle ferme a
  gauche et ouvert a droite sauf le dernier bin ferme a droite (section 2.4) ;
  `y = 1` si Opus `accepted`, sinon 0 ; predicteur = `p_med` ; ECE = somme
  ponderee des ecarts |moyenne(p) - moyenne(y)|. Le critere `y = 1` est
  **identique par construction** a l'evenement demande au prompt (section
  2.3) : les deux designent `opus_class == "accepted"` (aucun `repair`).
- **BSS** : `1 - BS_modele / BS_ref`, avec `BS = moyenne((p - y)^2)` et
  `p_ref` = taux d'acceptation de la **population d'analyse effectivement
  utilisee pour la metrique** (population 3/3 du test, ou population 3/3 du
  challenge), calcule sur les labels de cette population. `p_ref` est donc
  recalcule pour chaque population rapportee, y compris la population de
  sensibilite et l'enrichi ; il n'est jamais emprunte a un ensemble plus
  large. Un predicteur constant a ce taux a `BSS = 0` exactement ; son ECE
  peut rester non nulle (residu de binning) mais il ne porte aucun signal.
  C'est le plancher de prevalence que la garde v8 exclut.

### 5.2 Garde v8 (regle de decision descriptive)

La garde est evaluee separement sur la **population d'analyse 3/3** du test et
celle du challenge. Les trois conditions sont :

```
kappa majeur >= 0,30
ET ECE acceptance <= 0,10
ET BSS > 0
```

La regle d'intervalle de reference du BSS est definie ici ; les sections 1.4
et 6 y renvoient sans la modifier :
sur le test, la borne inferieure de l'IC 95 % du BSS doit aussi etre > 0 ; sur
le challenge (n = 32, cas-temoin), le BSS doit etre > 0 et son IC est rapporte,
sans exiger que la borne inferieure exclue 0. L'IC du BSS est calcule par le
bootstrap **test-only** (ou challenge-only) de la section 5.4 ; aucun
reechantillonnage stratifie dev/test n'entre dans le chemin de la garde.

La garde passe seulement si les trois conditions sont vraies sur **les deux**
ensembles, avec la regle d'intervalle ci-dessus pour le BSS. La garde
kappa/ECE historique est conservee ; le BSS est un garde-fou anti-plancher
ajoute avant l'appel, aligne sur l'exigence du handover 4.1 (le map constant
0,0798 / 0,0998 ne doit pas etre le seul "pass").

**Nature de la garde (a lire avant tout resultat).** La garde est une **regle
de decision descriptive pre-enregistree**, pas un test d'hypothese et pas une
inference sur une population. Elle est calculee sur au plus n = 61 (test) et
au plus n = 32 (challenge), apres restriction a la couverture 3/3, avec 3 et 6
repairs Opus : les IC sont larges et l'experience n'a pas la puissance de
trancher un effet fin. Un passage de la garde est
**necessaire mais non suffisant** pour une promotion : il ne prouve pas que le
juge est calibre en population, il montre seulement que sur ces deux
ensembles figes les trois criteres sont satisfaits. La promotion exige en plus
une **decision explicite de l'operateur** (section 6), qui doit peser la
petitesse des ensembles, la nature cas-temoin du challenge, le statut d'Opus
comme second avis et non or humain, et les diagnostics de mecanisme. Aucune
partie de ce document ne revendique un statut de test d'hypothese.

### 5.3 Metriques secondaires et diagnostics

- AUC de `p_med` pour `y = 1` (accepte), comparee a l'AUC de la confiance v7
  pour le meme evenement (0,604 test / 0,619 challenge, bras v7-1).
- Brier score avant/apres (le "avant" est `confidence`, le scalaire v7) ; log
  loss.
- Table de fiabilite par bin : n, moyenne(p), taux observe, ecart.
- Confusion, sensibilite, specificite, PPV, NPV, prevalence.
- kappa a trois classes (`accepted`/`flagged`/`repair`) ; accord exact et QWK
  de severite ; localisation exacte et floue (P/R/F1) : replication de v7.
- Diagnostics de mecanisme :
  - M1 : ecart-type intra-lot de `p_med` ; fraction des lots de taille >= 2
    avec ecart-type > 0 (prediction P4).
  - M2 : ECE de `p_med` contre ECE de `confidence` (le scalaire v7 conserve,
    diffuse par lot) contre le meme evenement d'acceptation (prediction P5).
  - M3 : coherence issue/probabilite (prediction P6).
  - M4 : calibration par strate de `p_range` (<= 0,1 ; 0,1-0,3 ; > 0,3),
    descriptive.
- Calibration sur le jeu enrichi (587 cas, cas-temoin) : ECE, BSS, AUC,
  table de fiabilite, avec l'avertissement de prevalence. Le predicteur
  "avant" sur l'enrichi est la confiance v5, faute de confiance v7 sur ces
  segments (approximation divulguee, D-J29). **L'enrichi est purement
  diagnostique et ne gate rien** : il n'existe ni veto, ni seuil, ni condition
  de promotion sur ce jeu. La raison est explicite : sa composition est
  cas-temoin (taux de base non representatif) et son predicteur "avant" est
  v5, donc un echec de calibration y est ininterpretable comme une
  invalidation. Il est rapporte pour situer le comportement sur un grand jeu,
  jamais pour decider.

### 5.4 Intervalles de confiance et tables de fiabilite

- Bootstrap 95 % par percentiles, 1000 reechantillonnages, graine de base
  20261203, offsets deterministes par bras et par ensemble.
- **Test** : bootstrap **test-only**. On reechantillonne avec remise les
  segments de la population d'analyse 3/3 du test (au plus n = 61), 1000 fois,
  graine 20261203 ; l'IC du BSS, de l'ECE et du kappa est l'intervalle des
  percentiles 2,5 et 97,5 de la statistique recalculee a chaque reechantillon.
  Aucun segment de dev n'entre dans ce reechantillonnage : le chemin de la
  garde est test-only.
- **Challenge** : bootstrap **challenge-only**, meme procedure, meme nombre de
  reechantillons, meme graine de base avec un offset deterministe distinct ;
  population 3/3 du challenge (au plus n = 32).
- **Dev et enrichi** : bootstrap descriptif separe, jamais melange au test ni
  au challenge, et jamais utilise dans la garde.
- Pour le BSS, le taux de base de reference `p_ref` est recalcule dans chaque
  reechantillon a partir des labels de la population reechantillonnee (le BSS
  reste une skill score propre).
- Les tables de fiabilite sont produites pour la population 3/3 du test, celle
  du challenge et l'enrichi, avant et apres. La version "avant" est
  `confidence` (le scalaire v7) sur le panel et le challenge ; sur l'enrichi,
  ou aucune confiance v7 n'existe, c'est la confiance v5 (approximation
  divulguee, D-J29).

### 5.5 Plancher de prevalence

Deux planchers sont rapportes :

- constante au taux de base de la population d'analyse (3/3) : BSS = 0 ;
- constante au taux de base de l'ajustement v2 (0,5061), pour la continuite
  avec D-J29 : ECE test 0,0798 / challenge 0,0998, BSS negatif attendu.

Aucun des deux n'est eligible. Le premier est exclu par BSS > 0 ; le second
par BSS < 0. Un resultat qui ne passe que par un de ces planchers est un
echec. Les deux planchers sont calcules sur la population d'analyse 3/3 du
test et du challenge, pas sur le jeu enrichi (dont le taux de base n'est pas
une prevalence).

## 6. Garde-fous et regles d'arret

- Le prompt, le modele, les passes (3), la temperature, `max_tokens`, le
  schema, les lots, les ensembles, les bins, la graine et la garde sont figes
  apres le premier appel. Toute modification ulterieure est une nouvelle
  experience, avec un nouveau document et un nouveau commit.
- Aucun reglage sur le test ou le challenge : pas de choix de bin, de seuil,
  de prompt, de passe ou de variante apres avoir vu les resultats.
- Le dev ne sert qu'aux diagnostics et a la verification du harnais. Aucun
  map n'est ajuste ; le design primaire est a zero ajustement.
- `production_eligible = true` seulement si les trois conditions de la garde
  passent sur les deux ensembles (test et challenge), **et** apres une
  **decision explicite de l'operateur**. Le passage de la garde est
  **necessaire mais non suffisant** (section 5.2) : l'operateur pese la
  petitesse des ensembles, le statut cas-temoin du challenge et le statut
  d'Opus comme second avis. Aucune promotion n'est faite par cette unite ni par
  l'unite d'execution.
- Arrets :
  - si 10 appels consecutifs rendent un schema invalide ou une troncature
    systemique, arret et rapport FAILED (probleme de harnais, pas resultat
    scientifique) ;
  - si le cout cumule atteint 80 % du plafond de la phase avant la fin, arret
    et rapport BLOCKED avec le cout et les appels restants ; le plafond absolu
    n'est jamais depasse, l'arret a 80 % est un point de controle budgetaire ;
  - si la couverture 3/3 est < 0,95 sur le test ou le challenge, resultat
    inconclusif de couverture (section 2.5.1), pas de variante, sensibilite
    rapportee ; l'operateur decide ;
  - si le taux d'exclusion (segments a 0/3) depasse 5 % sur un ensemble
    d'evaluation, run invalide ;
  - si kappa < 0,30 sur le test ou le challenge, negatif clair, pas de
    variante secondaire ;
  - si BSS <= 0, ou borne inferieure de l'IC du BSS <= 0 sur le test, negatif
    clair, pas de variante secondaire ; recommandation (e), sans fermer
    J9/R1 ;
  - si ECE > 0,20 sur un ensemble, negatif clair, pas de variante secondaire ;
    recommandation (e), sans fermer J9/R1 ;
  - si le primaire est inconclusif de calibration (section 2.6), executer
    `v8-B` une seule fois ; si `v8-B` echoue, negatif final. Un inconclusif de
    couverture n'execute pas `v8-B` ;
- Un seul `v8-B` est autorise par experience. Un resultat primaire inconclusif
  suivi d'un echec de `v8-B` est un negatif final et declenche la
  recommandation (e) a l'operateur. La decision finale reste a l'operateur.

## 7. Budget

Tarifs utilises : 0,05 USD/M tokens d'entree, 0,90 USD/M tokens de sortie
(carte du modele). Le cout est derive des campagnes comparables, pas d'une
regle inventee : D-J28 (rubrique v7) a coute 0,91677705 USD pour 224 appels
(panel 100 cas + challenge 32 cas, bras 1 et 3 passes, meme modele et meme
prompt de base) et l'enrichissement v2 a coute 0,7918389 USD pour 107 appels
juge a 1 passe sur 587 cas. Les appels v8 sont sur les memes lots et le meme
modele, avec un prompt plus long (le champ `segment_acceptance` ajoute) ;
l'estimation majore le cout observe par appel.

| Phase | Cas | Lots | Passes | Appels | Cout observe comparable | USD estime |
|---|---:|---:|---:|---:|---|---:|
| Dev + test (panel) | 100 | 40 | 3 | 120 | v7-3 : 0,519437 | 0,55 |
| Challenge | 32 | 16 | 3 | 48 | v7c-3 : 0,186839 | 0,20 |
| Enrichi | 587 | 107 | 3 | 321 | v2 1 passe : 0,791839 | 2,40 |
| Total juge | 719 | 163 | 3 | 489 | | 3,15 |
| Enveloppe x2,5 | | | | | | 7,88 |
| Second annotateur (optionnel) | 60 | 15 | 1 | 15 | non mesure | <= 5,00 |
| Plafond dur total | | | | | | 30,00 |

Verification arithmetique, phase par phase :

- panel : 40 lots x 3 passes = 120 appels ; cout observe v7-3 0,519437, majore
  a 0,55 pour le prompt v8 plus long (moyenne 0,00458 par appel) ;
- challenge : 16 lots x 3 passes = 48 appels ; cout observe v7c-3 0,186839,
  majore a 0,20 (moyenne 0,00417 par appel) ;
- enrichi : 107 lots x 3 passes = 321 appels ; cout observe 107 appels a 1
  passe 0,791839, triple a 2,375517 puis majore a 2,40 (moyenne 0,00748 par
  appel, plus elevee car les lots d'enrichissement sont plus gros) ;
- total : 120 + 48 + 321 = 489 appels, 40 + 16 + 107 = 163 lots, et
  0,55 + 0,20 + 2,40 = 3,15 USD (moyenne 0,00644 par appel) ;
- les 719 cas sont 100 (panel) + 32 (challenge) + 587 (enrichi), sans double
  comptage, puisque dev et test sont les deux plis des memes 100 cas du panel.

Le dev et le test partagent les 40 lots du panel : un lot peut contenir des cas
des deux plis. Le budget est donc exprime par groupe de lots, pas par pli ; il
n'y a pas de sous-total d'appels propre au dev ou au test. Les lots du challenge
et de l'enrichi sont separes et ne partagent aucun cas avec le panel.

- Plafond de la phase juge : **25 USD**. Plafond du second annotateur :
  **5 USD**. Plafond dur total : **30 USD**.
- Pire cas borne par `max_tokens=65536` : 489 x 65 536 = 32,05 M tokens de
  sortie x 0,90/M = 28,84 USD, plus l'entree. Ce pire cas theorique depasse le
  plafond juge de 25 USD ; le garde-fou est donc le compteur de cout reel, pas
  la borne theorique : le runner s'arrete avant tout appel dont le cout
  projete depasserait 25 USD et rapporte BLOCKED. Le cout observe de reference
  (0,91677705 USD pour 224 appels v7 a `max_tokens=65536`) montre que la borne
  theorique est tres au-dessus du cout reel ; elle n'est pas une prevision.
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
   explicite sur les trois conditions de la garde et sur les deux ensembles.

## 9. Integrite du pre-enregistrement

- Ce document est commite **avant** le premier appel LLM de l'experience v8.
  Le hash du commit est inscrit dans le manifeste d'execution.
- Sont figes apres le premier appel et ne peuvent plus changer : le texte et
  le hash du prompt v8 ; le modele, le fournisseur et le backend ; la
  temperature, `max_tokens`, le schema, les passes (3) et la concurrence ; la
  regle de lots ; les ensembles `panel_dev`, `test`, `challenge`, `enriched`
  et leurs hashes, ainsi que la regle d'union du dev diagnostique ; la
  definition de kappa, ECE, BSS et des bins (y compris la convention de borne
  de la section 2.4) ; la definition de l'evenement d'acceptation (identique au
  label `accepted`, section 2.3) et de `p_med` ; la population d'analyse
  primaire 3/3 et son seuil de couverture 0,95, avec la regle de repli
  inconclusif ; la regle de couverture et d'exclusion ; le bootstrap test-only
  et challenge-only (1000 reechantillons, graine 20261203, percentiles) ; la
  regle `p_ref` par population d'analyse ; la garde et sa regle d'intervalle ;
  la regle d'inconclusion et `v8-B` ; les regles d'arret ; les plafonds de
  budget.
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
4. la decision de promouvoir un resultat passant les trois conditions de la
   garde sur les deux ensembles, ou de conserver l'avis consultatif comme etat
   durable si le resultat est negatif.

Sans cette approbation, aucun appel n'est lance et l'experience reste
pre-enregistree mais non executee.
