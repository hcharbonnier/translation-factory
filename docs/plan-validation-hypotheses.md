# Plan — Validation automatique des hypothèses ◇ de `plan-qualite-pipeline.md`

**Date** : 26/10/2026 · **Statut** : **en cours** — `V-1` à `V-7` et `V-11` livrés le
27/10 (dont `_git_commit` déplacé dans `factory/provenance.py`) ; `V-8`, `V-9`, `V-10`
et `V-12` (différé) restent à implémenter.
**Objet** : remplacer chaque « à mesurer avant d'agir » (◇) par un **mécanisme exécutable**
qui tranche l'hypothèse automatiquement, en CI ou en commande dédiée.
**Principe directeur** : une hypothèse n'est **pas** toujours testable de la même façon.
Promettre « un test auto » pour tout serait malhonnête. Le plan classe donc chaque ◇ selon
**ce qui peut réellement la prouver**, et dit explicitement ce qui **ne peut pas** être
automatisé.

---

## 1. Classification des hypothèses ◇

Trois natures, trois mécanismes. La nature détermine **où** la vérification vit et **ce
qu'elle peut conclure**.

| Classe | Ce qui prouve | Mécanisme | Vit où | Conclut |
|---|---|---|---|---|
| **P — Propriété du code** | une propriété mathématique d'une fonction pure (idempotence, déterminisme, invariance) | **test de propriété** (génération d'entrées) + cas dorés | `tests/unit/`, CI à chaque commit | un contre-exemple établit un défaut (**définitif**) ; son absence **lève le doute sur l'espace exploré** (pas une preuve générale) |
| **M — Mesure sur corpus** | un **taux** ou un **effet** sur des données (ou un corpus synthétique contrôlé) | **harnais de mesure** déterministe, **sans LLM** quand c'est possible | `src/factory/evaluation/` + `tests/unit/` pour la logique, commande CLI pour les données réelles | un **nombre** comparé à un **seuil fixé avant mesure** |
| **J — Jugement** | l'avis d'un humain ou d'un modèle sur une qualité | jeu **annoté** + accord (kappa) via `calibration.py` | commande dédiée, **hors CI** (coût, LLM réel) | un **accord** juge/humain ; **jamais** une preuve seule |

| # | Hypothèse ◇ (plan-qualité) | Classe | Automatisable en CI ? |
|---|---|---|---|
| H1 | Idempotence NBSP/U+202F avant `»` (V6) | **P** | **Oui** — contre-exemple **prouve** un défaut ; absence de contre-exemple = « levé sur l'espace exploré » |
| H2 | Effet du plafond de 100 fusions de variantes (P5) | **M** (sans LLM) | **Oui** — la logique est pure ; **sur `example/` (20 chapitres) le plafond ne sera probablement pas atteint** : la preuve reste le test synthétique (§3.6) |
| H3 | Fuites d'alias à date : l'alias « révélé » apparaît trop tôt (D-1, Q10) | **P** puis **M** | **Oui** — propriété ; fréquence réelle = commande |
| H4 | Textes de résumés non hachés : `context_hash` stable à version égale (V5) | **P** | **Oui** — le trou est **prouvé** par un cas concret ; la garde ne couvre que les champs énumérés |
| H5 | Faux positifs de `check_ratio` (A7) | **M** | **Oui pour zh→en** grâce à `example/` (mesure par chapitre) ; **toujours pas pour zh→fr** (aucun corpus fr) — voir §3.6 |
| H6 | Faux positifs de `check_tu_vous` (A10) | **M** | **Partiel** — corpus synthétique contrôlé oui, taux réel = corpus |
| H7 | Part de `risks` qui déclenche l'escalade (T9) | **M** | **Oui** — déterministe sur une bible |
| H8 | Biais de longueur du juge en sélection de candidats (T8) | **J** | **Non en CI** — nécessite un LLM réel |
| H9 | Confiance du juge auto-déclarée mal calibrée (A12) | **J** | **Non en CI** — nécessite jeu annoté ; **outil existe** |
| H10 | Fréquence de « Quoi? » émis par le modèle (Q8) | **M** | **Logique en CI, taux réel = commande** (`typography_delta` sur traductions déjà publiées, **sans LLM**) ; **sans objet pour la correction** |

**Lecture honnête** :
- **Tranchées par un test en CI** : H1, H3 (partie propriété), H4 — un **contre-exemple prouve
  un défaut** ; l'absence de contre-exemple **lève le doute sur l'espace exploré**, sans le
  démontrer absolument (§8). H2 et H7 sont **exactement calculables** (fonctions pures sur
  un corpus donné).
- **Outil prouvé en CI, taux réel à la demande** : H5, H6, H10 — la **logique** de mesure est
  vérifiée sur corpus synthétique ; le **taux réel** exige des données (corpus parallèle
  pour H5, traductions publiées pour H10) ou un banc de cas construits (H6).
- **Non tranchables en CI** : H8, H9 — elles exigent un modèle réel et/ou un jeu annoté
  humain. Ce plan ne prétend pas les faire disparaître : il les **encadre** (mesure
  reproductible, seuil fixé avant, `skipped` explicite) pour qu'elles ne bloquent pas le
  reste.

## 2. Classe P — Tests de propriété (un contre-exemple prouve ; l'absence de contre-exemple rassure)

### 2.1 Dépendance à ajouter

`hypothesis` n'est **pas** dans `pyproject.toml` (groupe `dev` : `pytest`, `pytest-asyncio`,
`ruff`, `mypy`, `types-PyYAML`). Le plan qualité (E-3) la citait comme acquise : ce n'est pas
le cas.

- Ajouter `hypothesis>=6.100` au groupe `dev`, **épinglée dans `uv.lock`**.
- Profil Hypothesis **déterministe** pour la CI : `derandomize=True`, `database=None`,
  `max_examples=200` — une propriété qui échoue doit **échouer à chaque exécution**, pas une
  fois sur dix. Les échecs trouvés en exploration (profil `explore`, `max_examples=5000`,
  hors CI) sont **recopiés** en cas dorés (`@example`) pour ne jamais régresser.
- `tests/conftest.py` : enregistrer les profils `ci` (défaut) et `explore` (variable
  `HYPOTHESIS_PROFILE`).

### 2.2 H1 — Idempotence de la typographie, par profil

**Hypothèse** : `apply_typography(apply_typography(x)) == apply_typography(x)` pour tout `x`.
**État de la lecture** : l'analyse de `typography.py` montre que le cas `« x »` avec NBSP est
stable (le `»` existant est copié tel quel, `typography.py:81-83`, et `_THIN_BEFORE` ne remplace
que l'espace ASCII U+0020). Le doute ne porte donc que sur des **entrées mixtes** — c'est
exactement ce qu'un générateur explore.

```python
# tests/unit/test_typography_properties.py
from hypothesis import given, settings, strategies as st, example
from factory.export import typography as typ

# Alphabet ciblé : les caractères qui interagissent (espaces de toutes sortes,
# ponctuation haute, guillemets de toutes conventions, apostrophes, tirets, balisage).
_ALPHABET = st.sampled_from(
    list('aé 0:;!?»«"\'.-—–…<>/') + ["\u00a0", "\u202f", "\u2019", "\u201c", "\u201d",
                                      "「", "」", "\n", "<i>", "</i>", "<br/>"]
)
_text = st.lists(_ALPHABET, max_size=40).map("".join)

@settings(max_examples=200, derandomize=True, deadline=None)
@given(_text)
@example('« x »')                       # cas étudié à la main : doit rester vert
@example('x\u00a0»')                     # NBSP déjà posé
@example('Quoi ? Oui ; non !')
def test_fr_idempotent(text: str) -> None:
    once = typ.apply_typography(text, language="fr")
    assert typ.apply_typography(once, language="fr") == once

@given(_text)
def test_fr_title_idempotent(text: str) -> None:
    once = typ.apply_typography(text, language="fr", is_title=True)
    assert typ.apply_typography(once, language="fr", is_title=True) == once
```

- **Paramétrage par profil (E-3)** : quand `TypographyProfile` existe, la même propriété est
  paramétrée `@pytest.mark.parametrize("language", REGISTERED_PROFILES)` où
  `REGISTERED_PROFILES` est **dérivé du registre** (`languages.REGISTRY`), pas d'une liste
  écrite à la main : **un profil ajouté au registre est testé automatiquement**, un profil
  non testable (sans typographie déclarée) fait **échouer** le test d'inventaire.
- **Propriétés additionnelles** (mêmes générateurs) :
  1. **Préservation du balisage** : `INLINE_TAG_RE.findall(out) == INLINE_TAG_RE.findall(x)`
     (les jetons `<i>`, `</i>`, `<b>`, `</b>`, `<br/>` sont inchangés). La regex est
     **dupliquée trois fois** (`qa/deterministic.py:47`, `export/epub.py:48`,
     `ingestion/segmenter.py:24`) : le test importe celle de `qa/deterministic.py` **et**
     vérifie l'égalité des trois (test d'inventaire), pour qu'une divergence future soit
     détectée plutôt que subie.
  2. **Préservation du contenu alphabétique** : la suite des caractères `str.isalnum()` est
     identique avant/après (la typographie ne change **que** espaces et ponctuation) — attrape
     toute règle qui supprimerait ou inventerait une lettre.
  3. **Indépendance vis-à-vis du modèle (E-2)** : pour les quatre variantes d'espace
     `["", " ", "\u00a0", "\u202f"]` insérées avant `? ! ; :`, **le résultat est identique**.
     C'est la propriété qui traduit « la typographie ne dépend pas de ce que le LLM émet ».
  4. **Garde** : `://`, `\d:\d` (horodatage) et nombres ne reçoivent **jamais** d'espace
     insérée.
- **Verdict automatique** : si une propriété échoue, Hypothesis fournit un **contre-exemple
  minimal** ; il devient un `@example` (régression) **et** déclenche la correction (◇ → ✘,
  défaut **prouvé** par un cas concret). Si toutes les propriétés passent à
  `max_examples=5000` (profil `explore`, exécuté une fois à l'écriture du lot E), le doute
  est **levé pour l'espace exploré** (◇ → ✔ « aucun contre-exemple trouvé »), **pas** réfuté
  au sens strict : un test de propriété ne démontre pas l'absence de défaut hors de son
  générateur (voir §8). La formulation retenue dans le plan est donc « idempotent sur
  5000 entrées générées incluant tous les cas connus », jamais « prouvé idempotent ».

### 2.3 H4 — Le `context_hash` couvre-t-il le texte des résumés ?

**Hypothèse** : le hash ne dépend que de `(ref, version)` des résumés (`assembler.py:736-746`),
donc deux textes différents à version égale donnent le **même** hash.
**C'est déterministe et décidable** : on construit deux contextes identiques sauf le texte du
résumé.

```python
# tests/unit/test_context_hash_coverage.py
def test_summary_text_change_changes_hash_same_version() -> None:
    a = assemble(arc_summary=ArcSummary(ref="arc0", version=1, text="Le héros part."))
    b = assemble(arc_summary=ArcSummary(ref="arc0", version=1, text="Le héros reste."))
    assert a.context_hash != b.context_hash          # ÉCHOUE aujourd'hui → prouve le trou
```

- **Test d'exhaustivité générique** (le plus précieux, car il détecte **tous** les trous
  futurs) : *« tout ce que le prompt rend change le hash »*. Méthode **par mutation
  d'entrée** :
  1. assembler un contexte de base ;
  2. pour **chaque champ d'entrée** (alias, texte de résumé d'arc/œuvre/précédent,
     décision, fait, règle d'appel, relation, risque, guide de style, `last_translated`,
     version de prompt, modèle) : produire une **variante** qui change **uniquement** ce
     champ ;
  3. **assertion croisée** : `rendu(base) != rendu(variante)` **⇒** `hash(base) !=
     hash(variante)`. Autrement dit : *si le prompt change, le hash change*.
  Le test **énumère les champs par introspection** de `Bible` / `Continuity` (pydantic
  `model_fields`) : **un champ ajouté au modèle sans être couvert** fait échouer le test
  d'inventaire (« champ `X` non classé : rendu ou non rendu ? »).
- **Contre-propriété (sur-invalidation)** : si `rendu(base) == rendu(variante)` **alors**
  `hash(base) == hash(variante)` (évite de re-traduire pour rien — cf. V5 : « toute
  nouvelle décision invalide toute l'œuvre » est un **coût**, pas seulement un défaut de
  couverture). Ce test **mesure** la sur-invalidation au lieu de la supposer.
- **Verdict automatique** : le test rouge de départ **est** la preuve du trou (un cas concret
  suffit à établir un défaut) ; le lot A-1 le fait passer au vert. Il reste ensuite en CI
  comme **garde permanente** contre les régressions de l'invariant 6. **Limite assumée** :
  le test d'exhaustivité par mutation ne détecte que les trous parmi les champs
  **énumérés** (par introspection pydantic) ; un élément rendu dans le prompt **sans passer
  par un champ du modèle** (ex. une chaîne codée en dur dans `_block_*`) lui échappe. Le
  test d'inventaire couvre donc les **données**, et le **rendu** reste couvert par
  `CONTEXT_RENDER_VERSION` (revue de code à chaque changement de `_block_*`).

### 2.4 H3 (partie propriété) — Anti-spoiler à date

**Propriété** : *pour tout chapitre `c` et toute entité `e`, le rendu du contexte du chapitre
`c` ne contient aucun alias de `e` dont `from_chapter > c`, ni aucun fait dont
`revealed_at_chapter > c`.* Test par génération : un `Bible` synthétique avec des alias à
`from_chapter` aléatoires ; pour chaque `c`, `assemble_context(...)` ; assertion sur le **texte
rendu** (pas sur l'objet). Cette propriété **échoue aujourd'hui** pour les alias (constat P4)
et passe pour les faits : le test **isole** exactement ce qui fuit.

## 3. Classe M — Harnais de mesure sans LLM

### 3.1 Structure commune

Nouveau module `src/factory/evaluation/probes.py` — une **sonde** est une fonction pure
`(corpus) -> ProbeResult` où `ProbeResult` porte `name`, `value`, `threshold`, `verdict`
(`ok | alert`), `n`, et les **cas fautifs** (pour l'audit). Les sondes :
- sont **déterministes** (mêmes entrées → même sortie) ;
- ne font **aucun appel LLM** ;
- sont exposées par la CLI `translate-factory probe <name> --work <id>` **et** testées par
  des tests unitaires sur des **corpus synthétiques** (la logique est vérifiée en CI ; les
  **données réelles** sont mesurées à la demande) ;
- écrivent un rapport JSON dans `artifacts/` (provenance, invariant 9) avec la version de la
  sonde et du seuil.

Réutilise `evaluation/bench.py` (`sample_stratified`, `segment_stratum`) pour l'échantillonnage
stratifié ; **pas** de second mécanisme d'échantillonnage.

### 3.2 H2 — Effet du plafond de 100 fusions

**Fait établi par la lecture** : `variant_candidates` (`reduce.py:180-201`) est **pure et
déterministe** et le plafond est un simple `candidates[:_MAX_VARIANT_VALIDATIONS]`
(`reduce.py:291-292`). L'effet est donc **calculable exactement sans LLM**.

Sonde `variant_cap` :
```python
def probe_variant_cap(groups) -> ProbeResult:
    candidates = reduce.variant_candidates(groups)           # fonction réelle, pas une copie
    cap = reduce._MAX_VARIANT_VALIDATIONS
    dropped = candidates[cap:]
    # Pondération : une paire écartée vaut son rang de fréquence ; on mesure ce qu'on perd.
    return ProbeResult(
        name="variant_cap",
        value=len(dropped) / max(1, len(candidates)),         # part de paires jamais examinées
        n=len(candidates),
        detail={"dropped": len(dropped), "max_freq_dropped": ...},
        threshold=0.0,                                        # défaut = toute perte est signalée
    )
```
- **Corpus synthétique contrôlé** (test CI) : générer `N` entités à noms composés
  (« Zhang San » / « Zhang » / « Zhang Laoda »…) avec `N` croissant ; **vérifier la loi** :
  `dropped == max(0, len(candidates) - 100)` et que `dropped` est **toujours** le sous-ensemble
  de plus faible fréquence (propriété de tri). Cela **prouve** le comportement documenté.
- **Données réelles** : `translate-factory probe variant-cap --work w009` imprime le nombre
  exact de paires écartées. **Verdict automatique** : `value > 0` ⇒ `alert` (le plafond coupe
  quelque chose) ; l'opérateur voit **quelles** paires sont perdues, triées par fréquence
  (donc si la perte est dans la longue traîne anodine ou sur des personnages importants).
- **Lien avec A-8** : cette sonde **est** le « bilan du reliquat » promis par A-8 ; elle
  s'exécute à chaque pré-passe et écrit dans le bilan du job — plus besoin de la lancer à la
  main.

### 3.3 H7 — Part des `risks` qui déclenchent l'escalade

`is_hard_window` (`assembler.py:318-328`) est pure : `any(seg.type in HARD_SEGMENT_TYPES)` **ou**
`bool(window_risk_notes(window, bible))`. Sonde `hard_window_rate` : sur **toutes** les
fenêtres d'une œuvre ingérée + pré-passée, calculer la **part** escaladée et **la cause**
(`type`, `risk_note`, les deux). Verdict : `value > seuil` (fixé avant, ex. 0,5) ⇒ `alert`
(« la moitié des chapitres sont escaladés : le signal ne discrimine plus »). Test CI : bible
synthétique avec `k` risques sur `n` fenêtres ⇒ `value == k/n`.

### 3.4 H5 — Faux positifs de `check_ratio`

**Ce qui est automatisable** : la **logique** de seuil, sur un corpus parallèle **synthétique
contrôlé** dont le ratio vrai est connu par construction. **Ce qui ne l'est pas** : le taux
réel de faux positifs sur de la traduction humaine, qui exige un **corpus parallèle réel**.

- **Sonde `ratio_calibration`** : entrée = JSONL de paires `(source, traduction_humaine,
  paire_de_langues)` ; sortie = quantiles 1 %/99 % du ratio par **famille de scripts** et le
  **taux de faux positifs** = part de **traductions humaines correctes** que `check_ratio`
  signale avec les bornes **actuelles** (`_DEFAULT_RATIO`) et avec les bornes **proposées**.
  Une traduction humaine n'est pas fautive par définition : tout signalement est un faux
  positif — la mesure est donc **sans ambiguïté** dès qu'un corpus existe.
- **Corpus** : le dossier `example/` fournit un corpus parallèle **réel** (voir §3.6 pour sa
  mesure et ses limites) : 20 chapitres zh↔en d'une même œuvre. **Il calibre la paire
  `zh→en`, pas `zh→fr`** (la paire de référence du projet, seule calibrée dans
  `RATIO_BOUNDS`) : il permet donc de mesurer le comportement de `_DEFAULT_RATIO` sur une
  paire **non calibrée**, ce qui est exactement le cas à risque visé par H5, mais **ne
  produit aucune borne zh→fr**. Pour la paire de référence ou d'autres paires, la sonde est
  livrée **prête à consommer n'importe quel JSONL** ; le choix d'un corpus supplémentaire
  (domaine public, OPUS) reste une **décision d'opérateur**.
- **Limite d'étalon** : la traduction anglaise de `example/` est une **traduction de fans**
  (crédits « Translator: … Editor: … », formulations approximatives). Elle fournit un
  **ratio de longueur plausible**, pas une référence de **qualité**. Pour la sonde de ratio
  c'est acceptable (on mesure des longueurs, pas un style) ; pour toute mesure de qualité
  (classe J) elle **ne remplace pas** l'annotation humaine MQM.
- **Verdict automatique** : `faux_positifs > 5 %` (seuil **fixé avant mesure**) ⇒ `alert` et
  la sonde **propose** les quantiles à reporter dans `LanguageProfile` (jamais de mutation
  automatique du code, comme `calibration.py`).
- **Test CI** (corpus synthétique) : générer des paires dont le ratio est tiré d'une loi
  connue (log-normale de paramètres fixés) ; vérifier que la sonde **retrouve** les quantiles
  à la tolérance statistique près (graine fixe). Cela prouve que **l'outil de mesure** est
  juste, indépendamment des données.

### 3.5 H6 — Faux positifs de `check_tu_vous`

Même structure que H5, avec une différence : un **corpus synthétique contrôlé** est ici
**plus informatif** qu'un corpus réel, car on peut **construire** les cas ambigus connus
(`ton` nom commun, `te` ambigu, deux couples de règles différentes dans une fenêtre,
règle future).

- **Banc de cas construits** (`tests/unit/test_tu_vous_cases.py`) — chaque cas porte son
  **verdict attendu** et la raison :

  | Cas | Texte | Règles | Attendu | Défaut visé |
  |---|---|---|---|---|
  | nom commun | « Un ton froid. » | A↔B `vous` | **pas de violation** | `_FR_TU_RE` matche `ton` |
  | deux couples | A↔B `vous` + A↔C `tu` dans la fenêtre | — | **pas de violation** | union des marqueurs |
  | règle future | règle `vous` à partir du ch. 50, fenêtre ch. 3 | — | **pas de violation** | règles sans filtre de chapitre |
  | vraie violation | « Tu es là, monsieur ? » | A↔B `vous` | **violation sur le bon segment** | `segment_ids` absent |

  Les cas dont le verdict attendu est « pas de violation » **échouent aujourd'hui** : le
  banc **mesure** exactement le taux de faux positifs sur les cas connus (ex. 3/4), et le
  lot B-9 doit le ramener à 0 **sans** perdre la vraie violation (rappel).
- **Métriques** : précision et **rappel** sur le banc (un contrôle qui ne signale plus rien
  aurait 0 faux positif et 0 rappel : le rappel est la garde contre la sur-correction).
- **Taux réel sur œuvre** : la sonde `tu_vous_rate` exécute le contrôle sur les traductions
  existantes et rapporte le **taux de fenêtres signalées** ; un taux anormalement haut
  (> seuil fixé avant) est un **indice** de faux positifs, pas une preuve (aucune vérité
  terrain sans humain — d'où la classe **J** pour la confirmation).

### 3.6 Le corpus de référence `example/` : ce qu'il permet, ce qu'il ne permet pas

**Contenu mesuré** (26/10, lecture directe des deux archives, aucune modification) :
*Forty Millenniums of Cultivation* (修真四万年), chapitres 1-20, en deux EPUB :

| | Chinois (`修真四万年_第1-20章.epub`) | Anglais (`Forty Millenniums of Cultivation CH 1-20.epub`) |
|---|---|---|
| Structure | `OEBPS/ch001.xhtml` … `ch020.xhtml` | `OEBPS/Text/0001_Chapter_1.xhtml` … `0020_Chapter_20.xhtml` |
| Paragraphes `<p>` (20 chapitres) | **990** | **1038** (+48, +4,8 %) |
| Volume | ~45 400 caractères CJK | — |
| Titre de chapitre | `第1章 法宝坟墓` (numéro + titre) | `Chapter 1` (numéro seul, **pas de titre**) |
| Origine | texte source | **traduction de fans** (crédits « Translator: Strivon, Ash  Editor: Geoffrey_, Lancent ») |

**Deux faits mesurés qui bornent l'usage** :

1. **L'alignement n'est pas 1:1 par index.** Après retrait de l'en-tête de crédits (+1 par
   chapitre, présent sur les 20), l'écart résiduel est de +1 à +4 paragraphes par chapitre
   (chap. 7 : zh 38 / en 43). La comparaison paragraphe à paragraphe du chapitre 7 montre des
   **fusions et scissions** côté anglais (ZH 8 et 9 ↔ EN 9, 11 ; une ligne EN vide) : un
   appariement par index **décale** tout dès le ~8ᵉ paragraphe. **Conséquence** : toute sonde
   qui compare « paragraphe i ↔ paragraphe i » serait **fausse**. Il faut soit un **aligneur**
   (dynamique, monotone), soit un appariement **au niveau du chapitre**.
2. **La référence est une traduction de fans, en anglais.** Elle ne contient ni terminologie
   décidée par un humain éditeur, ni langue cible `fr`. Elle sert de **mesure de longueur et
   de structure**, pas d'étalon de **qualité** ni de **terminologie**.

**Usage retenu, hypothèse par hypothèse** (aucune promesse au-delà de ce tableau) :

| Hyp. | Usage de `example/` | Valeur | Réserve |
|---|---|---|---|
| **H5** `ratio` | quantiles du ratio zh→en **au niveau du chapitre** (robuste à l'alignement) puis du paragraphe via aligneur | **Forte** : mesure `_DEFAULT_RATIO` sur une paire **non calibrée** (la raison d'être de H5) | **Ne calibre pas zh→fr** (seule paire calibrée) ; 20 chapitres d'**une seule œuvre** : variance de style non couverte |
| **A5** copie de source (plan-qualité B-5) | banc de segments « copie de la source » **fabriqués** à partir du chinois (cible = source) + vraies traductions anglaises | **Forte** : zh→en rend la copie triviale à détecter (script CJK) **et** fournit de vrais négatifs | **Ne valide pas le cas dur** : en→fr (latin→latin), où `residual_re=None` et où le ratio ≈ 1 — le corpus ne contient **pas** de latin→latin |
| **Cas « Lake Rusty. »** | segment réel `铁锈湖。` ↔ `Lake Rusty.` (chap. 1, 1ᵉʳ paragraphe) | **Très forte** : reproduit **exactement** la situation du plan nommage | ne couvre que **ce** cas ; un seul exemple n'est pas un taux |
| **H2** plafond de 100 | nombre de candidats de fusion produits par la pré-passe sur ces 20 chapitres | **Faible** | l'extraction est un appel LLM : sans pré-passe exécutée, **aucune donnée** ; et ~45 400 caractères ne produiront probablement **pas** > 100 candidats — attendu : `ok`, **sans valeur démonstrative** (le test synthétique §3.2 reste la preuve) |
| **H7** `risks` | aucun | **Nulle** | exige une bible pré-passée (LLM) |
| **H6** `tu_vous` | aucun | **Nulle** | cible `fr` requise ; le corpus n'a pas de français |
| **H1, H3, H4** | aucun | **Sans objet** | propriétés du code, pas des données |

**Deux défauts du pipeline que ce corpus révèle** (non vus avant lecture des données ; ils
ne sont **pas** des hypothèses mais des **constats** à traiter dans `plan-qualite-pipeline.md`) :

- **C-1 — Crédits ingérés comme récit.** `parse_epub` (`parser.py:396-399`) conserve tout le
  corps du document : le paragraphe `Translator: Strivon, Ash  Editor: Geoffrey_, Lancent`
  devient un **segment narratif** de l'IR anglais (présent dans les 20 chapitres). Si l'anglais
  est pris pour **source** d'un pipeline en→fr, ce paragraphe serait **traduit**, extrait
  comme entités (« Strivon », « Ash », « Geoffrey_ ») et entrerait dans la bible. Le profil
  `en` n'a **aucune** règle d'`author_note` (`cleaner=None`, `languages.py:527`) ; seul `zh`
  en a. C'est le cas général « paratexte de traducteur/éditeur » des web-novels traduits par
  des fans, **très fréquent** dans la cible d'usage du projet.
- **C-2 — Alignement inter-versions.** Le projet n'a **aucun** aligneur : tout besoin de
  comparer deux versions d'une œuvre (corpus de référence, comparaison humaine, ablations
  d'AGENTS.md « relecture en aveugle ») bute sur le même obstacle. À construire une fois,
  réutilisable.

**Contrainte d'architecture — `example/` est ignoré par git** (`.gitignore:51`). Un clone
propre **n'a pas ce dossier** ; la CI y est donc aveugle. Règles :

1. **Aucun test de la classe P ni test unitaire ne dépend de `example/`** (sinon la suite est
   rouge sur tout clone propre). Les tests CI utilisent des **corpus synthétiques** et des
   **extraits minimaux versionnés** (quelques paragraphes, ex. `Lake Rusty.` + les 3 premiers
   paragraphes du chapitre 1, **dans la limite de la citation courte** — l'œuvre est
   protégée ; ne **pas** versionner les chapitres entiers).
2. Les sondes **sur données réelles** (§5, niveau 2) lisent `example/` **quand il existe** et
   rendent **`skipped`** sinon — jamais `ok` (règle anti-faux-vert du §5).
3. Le chemin du corpus est un **paramètre** (`--corpus-dir`, défaut `example/`), pas une
   constante : un opérateur peut pointer vers un autre corpus sans toucher au code.
4. **Droits** : ces EPUB sont des œuvres sous droit d'auteur (texte source chinois, traduction
   de fans). Ils servent à la **mesure locale** ; ils ne sont **ni versionnés, ni publiés,
   ni envoyés à un service tiers** par une sonde (les sondes de la classe M sont **sans LLM**,
   donc sans fuite ; les sondes de la classe J envoyant du texte à un modèle exigent une
   décision explicite de l'opérateur).

**Plan de construction minimal** (peu coûteux, réutilise l'ingestion existante) :

- **V-11** `src/factory/evaluation/parallel_corpus.py` : `load_parallel(zh_path, en_path)`
  qui **réutilise** `ingestion.parser.parse_epub` (pas de second parseur) pour obtenir les
  chapitres des deux versions ; retire le **paratexte de crédits** de manière
  **configurable** (pas codée en dur pour « Translator: ») ; appariement **par chapitre**
  (clé = index de chapitre résolu par le parseur) ; sortie = JSONL `{chapter, zh_chars,
  en_chars, zh_paragraphs, en_paragraphs}` — c'est tout ce dont H5 a besoin au niveau
  chapitre, **sans aligneur**.
- **V-12** (optionnel, **différé**) aligneur paragraphe monotone (programmation dynamique sur
  longueurs, type Gale–Church) pour descendre au niveau paragraphe ; **uniquement** si la
  mesure par chapitre se révèle trop grossière — décision prise **sur les données de V-11**,
  pas avant (éviter de construire un aligneur par anticipation).

## 4. Classe J — Jugement : ce qui ne peut pas être automatisé en CI

Ces hypothèses exigent un modèle réel ou un humain. Le plan ne ment pas : il les **encadre**.

### 4.1 H9 — Confiance du juge mal calibrée (A12)

**Outil existant** : `evaluation/calibration.py` (kappa de Cohen, balayage de seuil,
`MIN_ANNOTATED = 30`). **Il manque** le jeu annoté. **Attention à une confusion facile** :
le corpus `example/` est un corpus **parallèle** (source + une traduction), **pas un jeu
annoté** — il ne porte **aucune** décision humaine `accepted | flagged | repair`, ni issues
MQM. Il ne comble donc **pas** ce manque. Il peut seulement fournir les **segments à
annoter** (échantillon stratifié via `bench.sample_stratified`) ; l'annotation humaine en
aveugle, elle, reste à faire (AGENTS.md : grille MQM identique pour humain et machine).
Extension (peu coûteuse, **sans LLM**) :

- **Diagramme de fiabilité** (`reliability_table`) : regrouper les segments par tranche de
  confiance déclarée (`[0.0,0.2)…[0.8,1.0]`), et pour chaque tranche la **part réellement
  `accepted` selon l'humain**. Un juge calibré a `part ≈ confiance` ; l'hypothèse « les LLM
  donnent massivement 0,85–0,95 » se **lit directement** : si 90 % des segments tombent dans
  la dernière tranche, la confiance **ne discrimine pas** et `CONFIDENCE_THRESHOLD = 0.6`
  est **inopérant**. Fonction pure, testée en CI sur des annotations synthétiques.
- **ECE** (erreur de calibration attendue) : un nombre unique, comparé à un seuil fixé avant.
- **Alternative proposée** (plan-qualité A12/B-8) : l'**accord inter-passes** comme signal.
  Mesurable **sans humain**, **mais pas sur les données actuelles** : `JudgePass`
  (`judge.py:290-307`) ne persiste par passe que `confidence` et `issue_count`, **pas les
  issues** ; `_persist_qa` (`pipeline.py:545-552`) ne stocke que les issues **agrégées**. Le
  nombre d'issues `major+` **par segment et par passe** est donc **irrécupérable** après
  coup. **Prérequis (V-8a)** : persister dans `JudgePass` les clés d'issues
  `(segment_id, category, severity)` de chaque passe (pas les descriptions : le volume reste
  borné), **avant** d'écrire la sonde. Une fois persisté, la sonde `judge_agreement` calcule,
  par segment, la **fraction de passes d'accord** sur la présence d'un défaut `major+`
  (distribution) ; sa **corrélation** avec la décision humaine n'est mesurable que quand le
  jeu annoté existe. Sans V-8a, la sonde rend `skipped`, **jamais** `ok`.
- **Ce qui reste hors CI** : constituer le jeu annoté (≥ 30 segments par paire, relecture en
  aveugle). **Aucun test ne remplace cela** ; l'invariant « grille MQM identique pour humain
  et machine » (AGENTS.md) l'impose.

### 4.2 H8 — Biais de longueur du juge en sélection de candidats (T8)

Hypothèse : le juge préfère le candidat plus verbeux. **Non prouvable sans LLM réel**, mais
**mesurable** par une **expérience contrôlée automatisable hors CI** :

- **Test de perturbation** : prendre des traductions jugées `accepted`, produire une variante
  **allongée sans changement de sens** (insertion de redondances déterministes : ajout d'un
  adverbe neutre, reformulation par gabarit), soumettre **les deux** au juge, et mesurer
  `P(score_allongé > score_original)`. Sous l'hypothèse nulle (pas de biais), `P ≈ 0,5`
  ou inférieure (les ajouts devraient être **pénalisés** comme `accuracy: addition`). Un
  écart significatif (test binomial, seuil **fixé avant**) **prouve** le biais.
- **Commande** : `translate-factory probe judge-length-bias --work <id> --n 40` ; coût borné
  (`n × 2 × passes` appels), **budget plafonné** (réutilise `Budget`) ; **hors CI**, lancé à
  la demande ou en nightly.
- **Garde en CI** (sans LLM) : un **transport stub** qui implémente un juge **biaisé par
  construction** (score croissant avec la longueur) et un juge **neutre** ; la sonde doit
  **détecter** le premier et **ne pas accuser** le second. Cela prouve que **l'outil de
  mesure** discrimine, ce qui est la seule chose démontrable sans modèle réel.

### 4.3 H10 — Taux de « Quoi? » émis par le modèle

**Sans objet pour la décision** : E-2 rend la typographie indépendante de la sortie du
modèle (propriété 3 de H1). La fréquence reste **utile à titre informatif** (mesurer
combien de corrections le post-traitement apporte) mais **ne conditionne aucune
correction**. Sonde optionnelle `typography_delta` : sur les traductions publiées, part des
segments modifiés par `apply_typography` — **déterministe, sans LLM, déjà possible** dès
maintenant sur n'importe quelle base. C'est la **seule** manière d'obtenir cette fréquence
sans échantillon séparé : la différence `texte` vs `published` (cf. `epub.py:202`).

## 5. Intégration : trois niveaux d'exécution

| Niveau | Contenu | Déclencheur | Coût | Bloquant ? |
|---|---|---|---|---|
| **1 — CI (chaque commit)** | classe **P** (propriétés, profil `ci` dérandomisé) ; logique des sondes **M** sur corpus synthétiques ; garde de transport stub (H8) | `pytest` | secondes, **0 LLM** | **Oui** : rouge = pas de merge |
| **2 — Commande à la demande** | sondes **M** sur œuvre réelle (`probe variant-cap`, `hard-window-rate`, `typography-delta`, `ratio-calibration`, `tu-vous-rate`) | `translate-factory probe …` | secondes à minutes, **0 LLM** | **Non** : produit un rapport JSON + verdict |
| **3 — Hors CI, LLM réel** | classe **J** : `judge-length-bias`, calibration sur jeu annoté, `judge-agreement` corrélé à l'humain | commande + budget plafonné, ou nightly | **$** borné | **Non** : décision d'opérateur |

- **Rapport unique** : `artifacts/probes/<work>/<date>.json` (provenance : version de sonde,
  de seuil, git commit), consultable par la webui. Deux précisions vérifiées : (1)
  `_git_commit()` est **privé** à `prepass/pipeline.py:43` — il doit être **déplacé** dans un
  module partagé (ex. `factory/provenance.py`) avant d'être réutilisé, pas importé tel quel ;
  (2) l'écran Évaluation existant couvre le **banc d'essai** et la **calibration**
  (`tests/web/test_evaluation.py:1`), **pas les sondes** : l'ajout d'un onglet « Sondes »
  est un travail à part entière (V-10), pas un simple branchement.
- **Verdict machine-lisible** : chaque sonde rend `ok | alert | skipped` ; `skipped` si le
  corpus manque, **jamais** `ok` par défaut (une sonde sans données ne valide rien — règle
  anti-faux-vert).
- **Critère d'arrêt de chaque ◇** : une hypothèse est **retirée du plan** (◇ → ✔ ou ✘)
  **seulement** quand son mécanisme a produit un verdict **avec données** ; `skipped` la
  laisse ouverte. Le plan-qualité §9 renvoie vers ce tableau.

## 6. Seuils : fixés **avant** mesure (règle d'AGENTS.md)

| Sonde | Seuil | Justification | Révisable après mesure ? |
|---|---|---|---|
| `variant_cap` | `value == 0` | toute paire non examinée est une fusion potentiellement manquée | **Non** |
| `hard_window_rate` | `≤ 0,5` | au-delà, l'escalade ne discrimine plus | **Non** |
| `ratio_calibration` | faux positifs `≤ 5 %`, **par paire de langues mesurée** (aujourd'hui : `zh→en` via `example/`) | un contrôle `blocking` qui se trompe 1 fois sur 20 dégrade plus qu'il ne protège ; **un verdict `ok` sur zh→en n'établit rien sur zh→fr** | **Non** |
| `tu_vous` (banc construit) | précision = rappel = 100 % sur les cas construits | cas à verdict connu par construction | **Non** |
| calibration juge | ECE `≤ 0,10`, kappa ≥ valeur de `calibration.py` | cf. `MIN_ANNOTATED` | **Non** |
| `judge-length-bias` | `p > 0,05` (binomial bilatéral) pour **ne pas** conclure à un biais | seuil classique | **Non** |

Les seuils vivent dans `Settings` avec la **date** de fixation (provenance, invariant 9) ;
**changer un seuil change la clé de comparaison** (même règle que `score_version`).

## 7. Travail

- **V-1** Dépendance `hypothesis` (`dev`, épinglée), profils `ci`/`explore` dans
  `tests/conftest.py`.
- **V-2** `tests/unit/test_typography_properties.py` (H1) — **à écrire avant** le lot E, pour
  que le test rouge/vert **guide** la correction ; inventaire des profils depuis le registre.
- **V-3** `tests/unit/test_context_hash_coverage.py` (H4) — **à écrire avant** le lot A-1 :
  test d'exhaustivité par mutation + inventaire des champs par introspection pydantic.
- **V-4** `tests/unit/test_alias_anti_spoiler.py` (H3, propriété) — avant D-1.
- **V-5** `src/factory/evaluation/probes.py` (+ `ProbeResult`) et sondes `variant_cap`,
  `hard_window_rate`, `typography_delta` ; tests unitaires sur corpus synthétiques.
- **V-6** Banc `tests/unit/test_tu_vous_cases.py` (H6) — avant B-9.
- **V-7** Sonde `ratio_calibration` + test de loi connue (H5) ; **livrée prête à consommer**
  un JSONL. Premier jeu de données réel : `example/` (zh→en) via V-11 ; `skipped` si le
  dossier est absent (il est ignoré par git, §3.6).
- **V-11** `src/factory/evaluation/parallel_corpus.py` : chargeur de corpus parallèle qui
  **réutilise** `parse_epub` ; paratexte de crédits retiré de façon **configurable** ;
  appariement **par chapitre** ; JSONL `{chapter, zh_chars, en_chars, zh_paragraphs,
  en_paragraphs}`. Tests CI sur **extraits minimaux versionnés** (jamais les chapitres
  complets : œuvre protégée), pas sur `example/`.
- **V-12** (**différé**) aligneur paragraphe monotone ; décidé **sur les données de V-11**
  seulement si la mesure par chapitre est trop grossière.
- **V-8a** `JudgePass` persiste les clés d'issues `(segment_id, category, severity)` par
  passe (prérequis de l'accord inter-passes ; sans lui, la sonde est `skipped`). Compatibilité :
  champ **optionnel**, anciennes lignes lisibles (même régime que `batching_version`,
  `judge.py:305-306`) ; entre dans `to_dict()` donc dans la provenance (invariant 9).
- **V-8** `calibration.py` : `reliability_table` + `ece` (H9), tests sur annotations
  synthétiques ; sonde `judge_agreement` (dépend de V-8a).
- **V-9** Sonde `judge-length-bias` + transport stub biaisé/neutre (H8) ; commande CLI
  `probe` (`cli.py`), budget plafonné.
- **V-10** Rapport JSON `artifacts/probes/…`, exposition webui (écran Évaluation),
  mise à jour de la CHECKLIST et du plan-qualité §9 (◇ → renvoi vers ce plan).

**Ordre** : V-1 → V-2/V-3/V-4/V-6 (**tests écrits avant les corrections**, ils sont la
spécification exécutable des lots A, B, D, E) → V-5 → V-11 → V-7/V-8 → V-9 → V-10
(V-12 seulement si V-11 le justifie).

## 8. Ce que ce plan **ne** garantit **pas**

- **Aucune** sonde ne mesure la **qualité de traduction** : elles mesurent des propriétés de
  code, des taux de contrôles déterministes, et la calibration d'un juge. La qualité
  éditoriale reste jugée par **humain en aveugle** (grille MQM, AGENTS.md).
- Un test de propriété qui passe **ne prouve pas** l'absence de défaut hors de son
  générateur : l'alphabet ciblé couvre les interactions **connues** ; les profils
  d'exploration (`explore`) et l'ajout des contre-exemples en `@example` réduisent ce risque
  sans l'annuler.
- Les sondes sur corpus synthétique prouvent que **l'outil de mesure est juste**, pas que les
  **données réelles** ont le même comportement : d'où la séparation des niveaux 1 et 2.
- H8 et H9 **ne sont pas prouvables en CI** (LLM réel et/ou jeu annoté humain). Les encadrer
  (mesure reproductible, seuil fixé avant, `skipped` explicite) évite qu'elles bloquent, mais
  **n'équivaut pas** à les trancher. H10 relève de la classe M (logique en CI, taux réel par
  commande) et ne conditionne aucune correction.
- **Le seul corpus parallèle disponible est `example/`** : une œuvre, 20 chapitres,
  **zh→en**, référence **de fans**. Il ne valide **ni** zh→fr (paire de référence), **ni**
  en→fr (le cas dur de la détection de copie de source), **ni** aucune qualité éditoriale.
  Un verdict `ok` obtenu sur ce corpus **ne se généralise pas** à d'autres paires, d'autres
  œuvres ni d'autres genres (20 chapitres d'un même auteur ne couvrent pas la variance de
  style). Ajouter des corpus (autres paires, autres œuvres, dont **au moins une peu
  diffusée** pour le piège de contamination d'AGENTS.md) reste une décision d'opérateur.
- **`example/` est ignoré par git** : tout ce qui en dépend est **hors CI** par construction
  (`skipped` sur un clone propre) ; la CI ne s'appuie que sur du synthétique et des extraits
  minimaux versionnés.
- **Droits** : œuvre protégée ; mesure **locale** uniquement, jamais publiée ni envoyée à un
  tiers par une sonde.

## 9. Fichiers touchés

| Fichier | Changement |
|---|---|
| `pyproject.toml` / `uv.lock` | `hypothesis` (dev, épinglée) |
| `tests/conftest.py` | profils Hypothesis `ci` / `explore` |
| `tests/unit/test_typography_properties.py` | **nouveau** (H1, E-3) |
| `tests/unit/test_context_hash_coverage.py` | **nouveau** (H4, exhaustivité par mutation) |
| `tests/unit/test_alias_anti_spoiler.py` | **nouveau** (H3 propriété) |
| `tests/unit/test_tu_vous_cases.py` | **nouveau** (H6 banc construit) |
| `tests/unit/test_probes.py` | **nouveau** (logique des sondes sur corpus synthétiques) |
| `src/factory/evaluation/probes.py` | **nouveau** : `ProbeResult`, sondes `variant_cap`, `hard_window_rate`, `typography_delta`, `ratio_calibration`, `tu_vous_rate`, `judge_agreement`, `judge_length_bias` |
| `src/factory/evaluation/parallel_corpus.py` | **nouveau** (V-11) : chargeur zh↔en réutilisant `parse_epub`, crédits retirés de façon configurable, appariement par chapitre |
| `tests/fixtures/…` (extraits minimaux) | **nouveau** : quelques paragraphes versionnés (dont `铁锈湖。` ↔ `Lake Rusty.`), **jamais** les chapitres complets |
| `src/factory/evaluation/calibration.py` | `reliability_table`, `ece` |
| `src/factory/cli.py` | commande `probe` |
| `src/factory/config.py` | seuils des sondes (+ date de fixation) |
| `src/factory/web/routers/…evaluation…` + `webui` | affichage des rapports de sondes |
| `docs/plan-qualite-pipeline.md` §9, `docs/CHECKLIST.md`, `AGENTS.md` | renvois |
