# Pre-enregistrement - juge v8.1 : reparation du payload (defaut latent v7)

- Unite : `judge-v8.1-repair`
- Branche : `feat/judge-v8.1-repair`
- Date de gel : 2026-12-05, avant le premier appel LLM de v8.1. L'heure exacte
  de gel est celle du commit de ce document ; ce commit est inscrit dans le
  manifeste de reparation avant tout appel.
- Statut : protocole experimental de reparation seulement. Aucun changement de
  production, aucun modele enregistre, aucun appel LLM dans cette unite. Le juge
  de production reste `deepseek/deepseek-v4.1-flash-1017`, en avis consultatif
  seulement (D-J27, D-J30). J9/R1 restent ouverts.

## 0. Portee et relation au protocole v8

Ce document ne remplace pas `docs/preregistration-judge-confidence-v8.md`
(ci-apres "le protocole v8"), qui reste fige et inchange. Il ajoute une
**reparation de payload** rendue necessaire par un defaut latent des payloads
v7, decouvert apres le run v8 (D-J31).

- Le protocole v8 reste la reference pour l'hypothese, la grille de severite,
  la section d'acceptation, le modele, la garde, les bins, les graines, les
  populations et le code de metrique.
- v8.1 ne change **que** le contenu du bloc source des payloads des lots
  affectes. Le prompt, les seuils, les populations et les metriques sont
  identiques.
- En cas de conflit entre ce document et le protocole v8, le protocole v8
  l'emporte, sauf pour la reparation de payload explicitement decrite ici.
- Le run v8 est `run_invalide` (D-J31) : il n'est pas reinterprete. v8.1 est un
  nouveau run, avec ses propres artefacts, qui rejoue uniquement les payloads
  repares et reutilise les resultats v8 non affectes.

## 1. Defect latent

Le prompt v7 definit la fenetre a evaluer comme l'**union** des identifiants
source et des identifiants de la traduction candidate. Dans les payloads v7
figes, le bloc `== FENETRE SOURCE (a traduire) ==` ne rendait une ligne source
que pour **83 des 100 identifiants** du panel. Dans **11 des 40 lots** du panel,
au moins un identifiant present dans `== TRADUCTION CANDIDATE ==` etait absent
du bloc source (segment "candidate-only").

Le modele a alors omis ces identifiants dans `segment_acceptance`. Comme
`ParsedOutput.valid` est tout-ou-rien, une seule entree omise invalide la passe
entiere. Les 17 identifiants candidate-only ont fait tomber 25 segments a 0/3
(12 test, 13 dev), ce qui declenche la regle d'exclusion a 5 % (19,67 % sur le
test) et rend le run v8 `run_invalide`.

Le defaut etait latent en v7 : v7 signalait deja des issues sur les
identifiants candidate-only, mais il n'avait pas de regle de couverture par
segment, donc l'omission ne changeait pas le verdict de la passe.

Les lots challenge et enriched n'ont aucun segment candidate-only.

## 2. Correctif fige

Pour chaque lot affecte, le bloc source est complete avec les lignes source
manquantes, lues dans une copie en lecture seule de la base pilote
`<remote-workspace>/workspaces/wt-main-ed3e86bd42/pilot.db` (table `segments`,
colonnes `id`, `source_text`, `source_hash`, `type`).

Regle d'insertion, figee avant tout appel :

1. identifier les identifiants **candidate-only** d'un lot : identifiants
   presents dans le bloc `== TRADUCTION CANDIDATE ==` et absents du bloc
   `== FENETRE SOURCE (a traduire) ==` ;
2. lire pour chacun `source_text`, `type` et `source_hash` dans la copie
   lecture seule de la base pilote ;
3. verifier `sha256(source_text.encode("utf-8")) == segments.source_hash` ;
   toute incoherence ferme le run avec une erreur (aucun payload ecrit) ;
4. inserer une ligne `[<id>|<type>] <source_text>` par identifiant manquant,
   dans l'ordre croissant des identifiants `Sxxxx` : chaque ligne est placee
   avant la premiere ligne source existante dont l'identifiant numerique est
   superieur, sinon apres la derniere ligne source existante. Les lignes
   existantes gardent leur ordre relatif ;
5. ne reecrire que les payloads des lots affectes.

Consequences figees :

- exactement **33 payloads** changent (11 lots x 3 passes) ;
- les **456 payloads non affectes** sont **octet pour octet identiques** ;
- **17 lignes source** sont inserees au total ;
- le bloc source couvre alors tous les identifiants candidate-only, donc tous
  les identifiants attendus de `segment_acceptance` ;
- aucun texte de prompt ne change, aucun seuil ne change, aucune population ne
  change.

## 3. Inventaire exact des 17 segments et 11 lots

Repartition : **9 identifiants en test** (6 lots) et **8 en dev** (5 lots).
Trois sont des `repair` Opus : **2 en test** et **1 en dev**.

Lot `6e79df4f9cefb3f4` (dev) :
- `wpilot.c0018.p00044` ; flagged ; narration ;
  sha256 `517556c1fca61bdfafe97ef6d64649e7011ff5896b911845d6659f9aace3e3eb`

Lot `de8856eb93ca4561` (dev) :
- `wwitness.c0003.p00012` ; accepted ; narration ;
  sha256 `ae66e1457db613c6ae81523ee9e572b79c7635bd421960f0e688ef712dd05860`
- `wwitness.c0003.p00014` ; flagged ; narration ;
  sha256 `dde6d5b8ab51d5588dd35dd699be1538890188d6840c6e90cfc74dba2856827b`
- `wwitness.c0003.p00017` ; flagged ; dialogue ;
  sha256 `48e53d37676c3c25b173c4c047e4ef9b9560c09b25a3a0780b1e0d3d2293f22c`

Lot `77cf7070002ab577` (test) :
- `wwitness.c0001.p00026` ; accepted ; dialogue ;
  sha256 `827fd88d62ec004c511439baf4d0ea78c13ef5fa71eba3e67c26322285fdda2a`
- `wwitness.c0001.p00031` ; flagged ; dialogue ;
  sha256 `641144a7393ae47dedb42aee94233f79653443d8e6a7cb6ac985b25a08def281`

Lot `8c819328ebeb5eff` (test) :
- `wwitness.c0001.p00057` ; flagged ; dialogue ;
  sha256 `6f491c2c6805c53ee348becde30e5a65703cd97733db8146e3b180c6db5421f7`
- `wwitness.c0001.p00059` ; flagged ; dialogue ;
  sha256 `350ec9c76627f290398c0c4d7b440514246907bb33d99560f5d896b6c9bbfce0`

Lot `6d495707d5c48879` (dev) :
- `wwitness.c0003.p00031` ; accepted ; narration ;
  sha256 `a2d000f527b34cc570f51e8abc4d3edc5c21899add381ab86d330ea31234bde4`
- `wwitness.c0003.p00033` ; accepted ; narration ;
  sha256 `ab22d6093ade00209e66fda18cfb2295207a6b017b3c3f8752078a5fc9b86368`

Lot `14cf5e3457e91708` (test) :
- `wwitness.c0002.p00015` ; **repair** (major) ; dialogue ;
  sha256 `811c79b719bd59e30d748365634719aaa2771f00e99fb86a96bc112048520f17`

Lot `5fe9ce66112eeb3a` (test) :
- `wwitness.c0001.p00087` ; accepted ; narration ;
  sha256 `ea6ffedaea0c7f1f0526b2b78145596c09cbcc7770d474b3c326104f82d56459`
- `wwitness.c0001.p00091` ; accepted ; narration ;
  sha256 `a48d63bd6245173843cbab4df70c594324b86637c3f41f1890edb9cfa0faf1d0`

Lot `e3cd209b27a8b33c` (test) :
- `wwitness.c0001.p00027` ; accepted ; dialogue ;
  sha256 `3ce0ac79475c1f61c30a4c1dfd0859984e3cff5eff14d2c958b9e0d435e8aae1`

Lot `2be9d1e2ff2fc0ed` (test) :
- `wwitness.c0002.p00004` ; **repair** (major) ; narration ;
  sha256 `eeee521976be35222ebc8c9eb9a361045a507346c18a7a7ab38126eeca36cfb4`

Lot `e70246d2d9d714fb` (dev) :
- `wwitness.c0003.p00016` ; flagged ; dialogue ;
  sha256 `14f51393cfe90b4225bc5d6de5ee8a55550fa476e69fcc722cee4295ad6ae73c`

Lot `656d3e85728b2767` (dev) :
- `wpilot.c0015.p00043` ; **repair** (major) ; dialogue ;
  sha256 `826a1c448a51d053e86a20e4edb8e271f539c5a40811a24a540e743dc14e2fc8`

Hashes des artefacts d'entree figes :

- payloads v8 prepares (entree de la reparation) :
  `dcf52c427ccd051a90b86a0a68f48d612c8157074cc177637ca737fad275751a`
- prompt v8 :
  `ee36508fd98ccf82216894676ecd48f9c0b5cba3f65772d1a099ea90e5e1417e`
- prompt v7 :
  `90196345c1fc5b2f75446985a65ab878590a0b845cfdb42e516ddaec18520999`

## 4. Populations inchangees

Identiques au protocole v8 :

| Ensemble | n | repairs Opus | identifiants affectes | repairs affectes |
|---|---:|---:|---:|---:|
| test | 61 | 3 | 9 | 2 |
| challenge | 32 | 6 | 0 | 0 |
| panel_dev | 39 | 2 | 8 | 1 |
| enriched | 587 | 18 | 0 | 0 |

Les labels Opus, les plis dev/test, la composition des lots et la regle
d'union du dev diagnostique (`panel_dev` + `enriched`) ne changent pas. Aucun
cas n'est ajoute, retire ou re-labellise.

## 5. Plan d'execution fige

1. Reconstruire les **489** payloads v8 avec la reparation du bloc source.
   Verifier : 33 payloads changes, 456 octet pour octet identiques, 17 lignes
   inserees, `network_calls=0`.
2. Jeter **tous** les resultats v8 des 11 lots affectes, y compris les passes
   qui avaient abouti. Conserver les **456** resultats v8 non affectes.
3. Rejouer **uniquement les 33 payloads repares** (11 lots x 3 passes), avec le
   prompt v8, le modele, le backend, la temperature, `max_tokens`, le schema,
   les graines et les 3 passes figes.
4. Fusionner les 456 resultats conserves et les 33 nouveaux, puis scorer avec
   le **meme code de metrique** que v8, sans modification.
5. **Exactement 33 appels payants** sont attendus. Aucun autre appel.

La fusion doit exclure les anciens resultats des 11 lots affectes, y compris
les passes reussies, et ne garder que les nouveaux resultats de ces lots. Un
lot affecte ne peut donc pas melanger anciennes et nouvelles passes.

## 6. Budget

- Cout observe v8 : `1.16308054 USD` pour 489 appels, soit environ
  `0.0024 USD/appel`.
- Cout attendu v8.1 : 33 x 0.0024 = **environ 0.08 USD**.
- Plafond dur : **5 USD**. Arret a **80 % = 4 USD** ; au-dela, arret et rapport
  BLOCKED avec le cout et les appels restants.
- Aucun second annotateur. `v8-B` n'est execute que si le verdict primaire est
  `inconclusif_calibration`, comme fige en v8.
- Aucune inscription de modele, aucun changement de tarif.

## 7. Garde-fous et regles d'arret

- Ce document est commite **avant** le premier appel v8.1 ; le hash du commit
  est inscrit dans le manifeste de reparation.
- Le hash des payloads repares et le hash source de chacun des 17 segments sont
  enregistres dans le manifeste de reparation.
- Le run est execute **une seule fois**, sans reglage, sans reprise selective
  et sans rejeu des lots non affectes.
- Si un lot repare omet encore des entrees, ou si la couverture 3/3 est
  `< 0,95` sur le test ou le challenge, le resultat est `run_invalide` ou
  negatif et le run s'arrete ; aucun ajustement n'est fait.
- Aucune selection pilotee par les cas du test ou du challenge : le correctif
  est determine par le defaut de payload, pas par les labels.
- Le protocole v8 n'est pas edite ; toute modification est une nouvelle
  experience.
- Aucun merge, aucun changement de production, aucune ecriture en base de
  production, aucun appel LLM dans l'unite de reparation.

## 8. Criteres de succes

Identiques au protocole v8 :

- garde : `kappa majeur >= 0,30` ET `ECE acceptance <= 0,10` ET `BSS > 0` sur
  le test **et** le challenge ; sur le test, borne inferieure de l'IC 95 % du
  BSS `> 0` ; sur le challenge, BSS `> 0` et IC rapporte ;
- populations inchangees (test 61, challenge 32, panel_dev 39, enriched 587 ;
  repairs 3/6/2/18) ;
- rapport avec IC, tables de fiabilite, planchers de prevalence, couverture,
  exclusions, P1 a P6 et cout ;
- aucune promotion automatique : le passage de la garde reste necessaire mais
  non suffisant et exige une decision explicite de l'operateur.

## 9. Integrite : elements figes apres ce commit

Ne peuvent plus changer apres le commit de ce document :

- le protocole v8 et son hash ;
- le texte et le hash du prompt v8 ;
- le modele `deepseek/deepseek-v4.1-flash-1017`, le fournisseur `openrouter`
  et le backend `bk_f00815c91768` ;
- `temperature=0.0`, `max_tokens=65536`, le schema strict, les 3 passes, la
  concurrence et les graines (`20261203`, offsets `+1000`, `+2000`, `+3000`) ;
- les bins, les definitions de kappa, ECE, BSS, `p_med` 3/3 et la regle de
  couverture ;
- les populations, les labels Opus et les hashes des entrees figees ;
- la garde et sa regle d'intervalle, la regle `v8-B`, les plafonds budgetaires ;
- les 17 identifiants, les 11 lots, les 17 textes source et leurs hashes, la
  regle d'insertion de la section 2 ;
- les 456 payloads non affectes et le code de metrique.

Toute modification apres ce commit est une **nouvelle experience**, avec un
nouveau document, un nouveau commit et un nouveau manifeste.

## 10. Hors perimetre et non-actions

- Pas de modification de `src/`, `prompts/`, `webui/`, des migrations, de la
  configuration de production ou de `.env`.
- Pas d'appel LLM dans l'unite de reparation.
- Pas d'ecriture en base de production ; la base pilote est lue en lecture
  seule.
- Pas de nouveau label humain, pas de second annotateur.
- Pas de merge, pas de deploiement, pas de fermeture de J9/R1.
