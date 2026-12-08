# Handover - bible/glossaire : traduction et flags (etat au 2026-12-05)

## 0. Objet et regle de lecture

Ce document est le point d'entree autonome pour reprendre le sujet, volontairement
parque, de la traduction et des flags affiches dans la bible/glossaire. Il ne
remplace ni `docs/plan.md` ni `docs/CHECKLIST.md` ; en cas de divergence, ces deux
fichiers font foi. Il suit la structure de `docs/handover-judge.md`.

Regle de lecture : le sujet est **ouvert mais parque**. Il a ete mis de cote a la
demande de l'operateur ("n'investigue pas ce sujet ici"). Ne pas le re-investiguer
dans la session courante ; ne pas toucher la base live, ne pas appeler de LLM, ne
pas modifier de code. Ce handover compile uniquement des preuves deja etablies par
trois sessions de lecture seule. Il doit rester **independant** des travaux de
deploiement en cours (transactions longues, retries, pool de connexions).

Contrainte de redaction : ASCII uniquement, pas d'accent, pas d'emdash, pas de
caractere unicode. Le signe "numero" de l'original est rendu "no", les fleches
"->", les guillemets sont droits. Le terme source CJK est donne sous forme de
references numeriques et de points de code (voir section 2).

## 1. Contexte et deploiement

- Date de reference : 2026-12-05.
- Branche de reference : `litellm`, HEAD `4c909b5` au moment du handover.
- Image deployee sur `ai` : `translation-factory:litellm-4c909b5`.
- Machine : `ai` (`ssh '<ai-user>@<ai-host>'`), conteneur `tf-web`.
- Base : SQLite, `<remote-workspace>/translation-factory-data/db/factory.db` sur l'hote,
  montee dans le conteneur sous `/data/db` (donc `/data/db/factory.db` dans `tf-web`).
- Nature du probleme : affichage / extraction cote Review (ou Bible), **pas** le pool
  de connexions, **pas** les retries, **pas** les transactions longues.
- Aucune modification de code, aucune ecriture en base, aucun appel LLM dans ce
  handover.

## 2. Symptome et chaine exacte observee

Sur le deploiement `ai`, l'operateur a signale que dans la bible/glossaire le terme
source (CJK, voir plus bas) apparaissait avec une traduction du type :

```text
Centre de traitement special des dechets no 23 de la Flag reason 3 reason(s) Translation flagged Check failed: gender_agreement Check failed: names
```

Remarques de fidelite :

- L'original utilise le signe "numero" et des accents francais ; ils sont rendus
  ici en ASCII ("no", sans accents) conformement a la contrainte du document.
- Le terme source CJK exact n'est pas ecrit en clair pour rester ASCII. Il est
  donne ci-dessous en points de code Unicode et en glose.

Terme source, points de code (14 caracteres) :

```text
U+8054 U+90A6 U+7B2C U+4E8C U+5341 U+4E09 U+53F7 U+7279 U+79CD U+5783 U+573E U+5904 U+7406 U+573A
```

Glose : "federal no. 23 special waste treatment facility".

Le point surprenant pour l'operateur est que des libelles de flags ("Flag reason",
"reason(s)", "Translation flagged", "Check failed: ...") semblent colles a la fin
de la traduction. L'objet de ce handover est de montrer que ces libelles ne sont
**pas** du texte stocke, et d'identifier ce qu'il reste a verifier.

## 3. Investigations anterieures et artefacts (sessions)

Trois sessions de lecture seule, le 2026-12-05 :

- `ses_db8d859c0ffeqQ0NIiO9A9GuY5` (18:01) "Investigate polluted bible translation"
  (sous-agent `@explore`).
- `ses_db8d53b83ffeuxtSwR6WGzf4Q3` (18:05) "Inspect polluted glossary row on ai"
  (sous-agent `@general`).
- `ses_db8d39291ffeNz4LJAx0bmAgIt` (18:07) "Pinpoint translation+flags display
  artifact" (sous-agent `@explore`).

Une quatrieme tentative a 18:18 a ete interrompue a la demande de l'operateur
("n'investigue pas ce sujet ici"). Aucun rapport `.kilo/reports/` n'est cite ici
comme source de verite ; les constats ci-dessous sont ceux deja etablis par ces
sessions et confirmes par lecture des fichiers du depot (file:line en section 8).

## 4. Constats etablis

### 4.1 La base de donnees sur `ai` est propre

Le glossaire/terme a ete confirme propre en base :

- `target_form` v2 :
  `Centre de traitement special des dechets no 23 de la Federation de l'Eclat Stellaire`.
- `target_form` v1 : `... de la Federation` (version anterieure, plus courte).

Le texte stocke ne contient **pas** les libelles de flags. Autrement dit, la chaine
"Flag reason ... Check failed: ..." n'est pas persistee comme traduction.

### 4.2 Les fragments sont des libelles i18n du bloc de flags

Les fragments "Flag reason", "{count} reason(s)", "Translation flagged" et
"Check failed: {name}" sont des libelles front-end du bloc de raisons de flag de
l'ecran Review, pas du texte de traduction :

- `locales/parts/50-review.en.json` (et le fichier genere `locales/en.json`) :
  - `review.flag_reason.title` -> "Flag reason" (ligne 158-162) ;
  - `review.flag_reason.count` -> "{count} reason(s)" (ligne 163-167) ;
  - `review.flag_reason.status` -> "Translation flagged" (ligne 173-177) ;
  - `review.flag_reason.deterministic` -> "Check failed: {name}" (ligne 178-182).
- `webui/src/pages/ReviewPage.tsx`, composant `FlagReasons` (ligne 145-202),
  appele dans la cellule QA (ligne 633-644).

### 4.3 Mecanique d'affichage : cellule traduction et cellule QA adjacentes

Dans la ligne de segment de l'ecran Review, il y a cinq cellules `<td>` soeurs,
dans cet ordre :

1. index (`ReviewPage.tsx` ligne 531) ;
2. source (`max-w-md`, ligne 532-539) ;
3. traduction (`max-w-md`, ligne 540-632) ;
4. QA/flags (`text-xs`, ligne 633-644) ;
5. actions (ligne 645 et suivantes).

Le tableau est `w-full border-collapse` (`webui/src/ui.tsx` ligne 466-472, table a
la ligne 469). La cellule `TD` n'a qu'un `border-b` et du `px-3`
(`webui/src/ui.tsx` ligne 493-503, td a la ligne 499) : **aucun separateur vertical**
entre la cellule traduction et la cellule QA.

La cellule traduction et son paragraphe n'ont **aucune** troncature CSS :
pas de `truncate`, pas d'`ellipsis`, pas de `line-clamp`, pas d'`overflow-hidden`
sur la cellule (ligne 540) ni sur le paragraphe (ligne 608-610). Le texte passe a
la ligne normalement. Il n'y a pas non plus d'action "copier" applicative dans
`ReviewPage`. Une extraction par `textContent`, par selection ou par
accessibilite concatene donc des cellules adjacentes **sans separateur**, ce qui
produit exactement la chaine observee.

### 4.4 `target_form` et flags ne sont jamais dans le meme element

`target_form` et les flags ne partagent ni element ni ligne :

- `target_form` apparait dans la ligne de contexte depliable de `ReviewPage.tsx`
  (ligne 705-844 ; formes cibles aux lignes 741-743 et 780) ;
- ou sur l'ecran Bible (`BiblePage.tsx` ligne 1013-1024), en entier et avec retour
  a la ligne (`max-w-full flex-wrap whitespace-normal break-words`) ;
- `BibleFamilies.tsx` ligne 55 tronque la forme cible avec `truncate`
  (`max-w-[10rem]`), mais sans aucun flag a proximite.

### 4.5 La coupure a "de la " n'est pas un artefact CSS

La coupure visible apres "de la " n'est pas due au CSS : la cellule traduction
n'est pas tronquee (section 4.3). Comme la base stocke la chaine v2 complete
(section 4.1), la coupure vient du **cote extraction** (selection, `textContent`,
OCR ou accessibilite ne prenant que la premiere ligne repliee), et non de la fin
du texte stocke.

## 5. Questions ouvertes (non investiguees)

- Les checks deterministes `gender_agreement` et `names` sont-ils legitimes ou des
  faux positifs pour ce nom de lieu ? Inspecter leurs implementations (probablement
  `src/factory/qa/*`) et les `qa_results` du segment.
- Le check `names` compare-t-il le nom traduit au `target_form` du glossaire de
  facon exacte ? La difference v1/v2 ("Federation" vs "Federation de l'Eclat
  Stellaire") est-elle la cause du flag ?
- Le check `gender_agreement` flagge-t-il "de la Federation" ou la grammaire
  environnante ? Citer la logique exacte et ses parametres.
- Quel ecran l'operateur a-t-il reellement regarde / copie : Review, Bible, ou un
  panneau glossaire/terme ?
- La traduction du segment stockee est-elle complete et correcte ?

## 6. Prochaines etapes (lecture seule)

Toutes les etapes ci-dessous sont en lecture seule. Ne rien ecrire en base, ne pas
lancer d'appel LLM. Travailler sur une copie ou avec `PRAGMA query_only=ON` /
`-readonly` si possible.

### 6.1 Interroger la base live sur `ai`

Base dans le conteneur : `/data/db/factory.db`. Exemple d'acces read-only :

```sh
ssh '<ai-user>@<ai-host>' 'docker exec tf-web sqlite3 -readonly /data/db/factory.db ".tables"'
```

1. Decisions de terme / entites / alias pour le terme source (remplacer le
   placeholder par le terme CJK reconstruit depuis les points de code) :

```sql
SELECT e.id, e.canonical_form, d.version, d.target_form, d.auteur,
       d.strategie, d.confidence, d.valid_from, d.valid_to
FROM entities e
JOIN term_decisions d ON d.entity_id = e.id
WHERE e.canonical_form = '<terme source CJK>'
ORDER BY d.version;
```

```sql
SELECT * FROM aliases WHERE form = '<terme source CJK>';
```

2. Traductions des segments dont la source contient le terme :

```sql
SELECT t.id, t.segment_id, t.attempt, t.status, t.texte
FROM translations t
JOIN segments s ON s.id = t.segment_id
WHERE s.source_text LIKE '%<terme source CJK>%'
ORDER BY t.segment_id, t.attempt;
```

3. Resultats QA (JSON `checks`) des segments concernes :

```sql
SELECT q.segment_id, q.translation_id, q.checks
FROM qa_results q
JOIN segments s ON s.id = q.segment_id
WHERE s.source_text LIKE '%<terme source CJK>%';
```

4. Preuve d'absence de pollution stockee : rechercher les libelles dans toutes les
   colonnes texte. Ebaucher la liste des colonnes texte, puis faire des `LIKE` :

```sql
SELECT name FROM sqlite_master WHERE type = 'table';
```

Puis, pour chaque colonne texte candidate (par exemple `translations.texte`,
`term_decisions.target_form`, `segments.source_text`), verifier :

```sql
SELECT ... WHERE col LIKE '%Flag reason%'
   OR col LIKE '%reason(s)%'
   OR col LIKE '%Translation flagged%'
   OR col LIKE '%Check failed%';
```

Attendu : zero ligne. Cela confirme que la pollution n'est pas persistee.

### 6.2 Lire et reproduire les checks deterministes

Lire `src/factory/qa/*` pour `gender_agreement` et `names` :

```sh
rg -n "gender_agreement|names" src/factory/qa
```

Reproduire les checks sur la source et la traduction exactes du segment, en
lecture seule, puis rapporter :

- la chaine de raison exacte produite pour chaque check ;
- si `names` compare a `target_form` v1 ou v2, et si la difference de version
  explique le flag ;
- si `gender_agreement` porte sur "de la Federation" ou sur la grammaire autour ;
- si ce sont des faux positifs pour ce nom de lieu.

### 6.3 Decider le plus petit correctif, seulement apres confirmation

Si les preuves le justifient, choisir le plus petit correctif :

- un separateur visuel ou un libelle entre la cellule traduction et la cellule QA
  (ou empiler les flags sous la traduction) pour eviter la concatenation ;
- et/ou un ajustement du check QA concerne.

Aucune modification de code tant que l'evidence n'est pas confirmee. Ne pas
melanger ce sujet avec les correctifs de deploiement (transactions longues,
retries, pool).

### 6.4 Independence

Garder ce sujet separe du travail de deploiement en cours. Le probleme rapporte
concerne l'affichage Review/Bible, pas la base de connexions ni les retries.

## 7. Pieges

- Ne pas traiter les libelles i18n de flags comme du texte de traduction stocke.
- Une extraction par `textContent` ou par selection concatene des `<td>` adjacents ;
  un Ctrl+C natif peut inserer des tabulations ou des retours a la ligne.
- La cellule traduction n'est pas tronquee par CSS ; le texte passe a la ligne.
  L'absence de bordure verticale fait paraitre la boite QA adjacente.
- Le terme est long (84 caracteres) ; traduction et QA sont alignees en haut
  (`align-top`), donc la premiere ligne de la traduction et le haut de la boite de
  flags partagent une meme bande visuelle.
- La difference v1/v2 du `target_form` peut tromper un check de noms ; verifier
  quelle version la traduction du segment a utilisee.
- Ne pas investiguer ce sujet dans la session courante ; l'operateur le fera plus
  tard.
- Ne pas confondre ce sujet avec le pool de connexions, les retries ou les
  transactions longues.

## 8. References

Fichiers et lignes (confirmes par lecture) :

- `locales/parts/50-review.en.json` : lignes 158-182 (libelles de flags) ;
  fichier genere `locales/en.json` pour la version bundlee.
- `webui/src/pages/ReviewPage.tsx` :
  - `FlagReasons` ligne 145-202 ;
  - ligne de segment : index 531, source 532-539, traduction 540-632,
    QA/flags 633-644, actions 645+ ;
  - paragraphe traduction ligne 608-610 ;
  - ligne de contexte depliable 705-844 ; formes cibles 741-743 et 780.
- `webui/src/ui.tsx` : `Table` ligne 466-472 (table `w-full border-collapse`
  ligne 469) ; `TD` ligne 493-503 (td ligne 499, `border-b` + `px-3`, `align-top`).
- `webui/src/pages/BiblePage.tsx` : `target_form` ligne 1013-1024.
- `webui/src/pages/BibleFamilies.tsx` : troncature `truncate` ligne 50 et 55.

Sessions (lecture seule, 2026-12-05) :

- `ses_db8d859c0ffeqQ0NIiO9A9GuY5` (18:01) "Investigate polluted bible translation".
- `ses_db8d53b83ffeuxtSwR6WGzf4Q3` (18:05) "Inspect polluted glossary row on ai".
- `ses_db8d39291ffeNz4LJAx0bmAgIt` (18:07) "Pinpoint translation+flags display
  artifact".
- Quatrieme tentative a 18:18 interrompue par l'operateur.

Deploiement :

- Branche `litellm`, HEAD `4c909b5`, image `translation-factory:litellm-4c909b5`.
- Base SQLite `<remote-workspace>/translation-factory-data/db/factory.db` (hote),
  `/data/db/factory.db` (conteneur `tf-web`, mount `/data/db`).

## 9. Statut final de ce handover

> Mis a jour le 2026-12-08 : voir la section 10 (reprise) ; elle tranche la cause
> et le statut du correctif a HEAD. Les constats de la section 4 restent valides.

- Sujet : **ouvert, parque**. Non investigue dans la session courante.
- Base `ai` : confirmee propre (aucun libelle de flag stocke).
- Cause immediate de la chaine observee : concatenation cote extraction de la
  cellule traduction et de la cellule QA adjacentes (libelles i18n du bloc de
  flags), sans separateur vertical ; pas de troncature CSS.
- Reste a verifier : legitimite des checks `gender_agreement` et `names`
  (faux positifs ?), role de la difference v1/v2 du `target_form`, ecran
  reellement utilise par l'operateur, completude de la traduction stockee.
- Aucun correctif decide ; aucun code modifie ; aucun commit ; aucune ecriture en
  base ; aucun appel LLM.
- Ne pas melanger avec le travail de deploiement (transactions longues, retries,
  pool).

## 10. Mise a jour - reprise du 2026-12-08

- Branche de reprise : `fix/bible-flag-cell-display`, base HEAD `b701d59`.
- Reproduction : impossible a HEAD. L'image deployee `litellm-4c909b5`
  (2026-12-05 19:09) est anterieure aux correctifs ; la concatenation venait
  bien de deux cellules `<td>` adjacentes sans frontiere textuelle ni visuelle.

### 10.1 Cause confirmee et deja corrigee a HEAD

- Le bloc de flags n'est rendu que par `FlagReasons` dans l'ecran Review
  (`webui/src/pages/ReviewPage.tsx`), jamais dans `BiblePage`/`BibleFamilies`.
  L'ecran "bible/glossaire" du signalement est donc la ligne de Review (ou son
  contexte d'expression), pas la page Bible.
- Correctifs deja presents dans l'historique de HEAD :
  - `b881a20` (2026-12-05 19:37) : cellule QA isolee par `border-l border-line`,
    avec libelle de portee ("Window-level QA" / "Segment QA") avant les flags ;
  - `4de948b` (2026-12-05 19:42) : separateur textuel explicite " | " dans la
    cellule QA et sur l'entete de colonne.
- Test de non-regression : `webui/tests/review-flag-reasons.test.tsx`. Il couvre
  la forme signalee (traduction longue + trois raisons : statut,
  `gender_agreement`, `names`), les deux portees (fenetre et segment), le cas
  sans flag ni QA (aucun separateur parasite), et des traductions CJK et RTL. Il
  verifie que la cellule traduction ne contient aucun libelle QA, que " | "
  precede le libelle QA dans la ligne, et que ce " | " est decoratif
  (`aria-hidden`) tandis que le libelle de portee reste accessible.
- Conclusion : aucune modification de code necessaire a HEAD ; le defaut etait
  un artefact d'extraction/selection de deux cellules sans separateur.

### 10.2 Difference v1/v2 du target_form

- Le `target_form` (v1/v2) n'est pas rendu dans la ligne de Review a cote des
  flags : il apparait dans le contexte depliable (`expr.target_form`,
  `usageTarget`) et sur la page Bible. La difference v1/v2 n'est donc pas la
  cause de la concatenation traduction+flags.
- Elle reste pertinente pour le check `names` (comparaison a la decision
  courante), traitee en 10.3.

### 10.3 Checks restant a verifier (non bloquants pour ce correctif)

- `gender_agreement` et `names` sont `warning` (`src/factory/qa/deterministic.py`,
  `check_names` ligne 1135 et suivantes, `check_gender_agreement` ligne 1768 et
  suivantes) : ils signalent, ils ne declenchent pas de reparation automatique.
- Legitimite pour ce nom de lieu non tranchee : verifier sur les `qa_results` du
  segment si l'echec porte sur "de la Federation" ou sur la grammaire
  environnante, et si `names` compare la forme v1 ou v2. Non investigue ici
  (pas d'acces a la base live depuis la reprise ; aucune ecriture en base).
- Completude de la traduction stockee (coupure a "de la " dans l'extrait) non
  tranchee : question de donnees, hors correctif d'affichage.
- Copie de la seule cellule traduction : les puces de metadonnees (version,
  modele, statut) restent collees au texte dans `textContent`
  ("... Stellaireversion 1 ..."). Ce n'est pas le bloc QA et cela reste hors du
  correctif signale ; a traiter separement si la copie du seul texte est exigee.

### 10.4 Verification executee

- `npx vitest run` : 24 fichiers, 197 tests, tout passe.
- `npm run build` : `tsc --noEmit` + `vite build` OK.
- `npm run i18n:check` : bundles a jour.
- Note : la machine `ai` etait injoignable (host unreachable) pendant la
  reprise ; tests et build ont donc ete lances localement, avec `jsdom@26`
  installe localement sans modification de `package.json` ni du lock.
