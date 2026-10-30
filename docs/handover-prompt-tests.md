# Handover — campagne de tests de prompts (variants × thinking)

> Document **autonome** pour un agent au contexte vierge : il ne couvre que cette
> campagne. Ne pas confondre avec `docs/plan.md` (doctrine générale) — les seules
> sections utiles ici sont listées en §2.

## 1. Objectif

Comparer **6 configurations** de prompt de traduction sur `xiaomi/mimo-v2.6-pro`
(rôle `translator`, le pivot du pipeline) :

| Config | Variante de prompt | Thinking |
|---|---|---|
| A-on | A (optimisation itérative par raisonnement) | activé |
| A-off | A | désactivé |
| B-on | B (rubrique guidée + auto-vérification) | activé |
| B-off | B | désactivé |
| C-on | C (combinaison A+B) | activé |
| C-off | C | désactivé |

Critère de victoire (pré-enregistré) : **baisse des défauts majeurs** (proxy,
barre majeure) **sans augmentation du coût d'inférence** — le plafond de coût
acceptable est fixé par l'opérateur (« X % » à demander avant le lancement si
non encore donné). Le coût se mesure par le journal `llm_calls`
(`input_tokens`, `output_tokens`, `reasoning_tokens`, `cost_usd`) — les tokens
de raisonnement **sont facturés** : « sans augmenter le coût » se prouve, il ne
se suppose pas.

## 2. Lecture minimale avant de commencer

1. `AGENTS.md` — les 9 invariants (ils priment sur toute idée d'implémentation).
2. `docs/plan.md` **§2.1** (valeurs décidées avant mesure, ThresholdSet) et
   **§2.2** (gradation des contrôles) — la discipline de mesure.
3. `docs/plan.md` **§4.5 (D-J7…D-J10, 30/10)** — la **barre majeure** (D-J8) :
   la règle E.6 « tout minor → flagged » sature à 90 %+ de refus et ne mesure
   rien ; l'axe de qualité est le **majeur** (`repair`).
4. Ce document.

## 3. État au départ

- Branche `litellm`, HEAD `e9a860e` ; **arbre de travail** : `docs/handover-prompt-tests.md`
  + correctifs d'affichage du coût (§6) — **non commités, aval opérateur requis
  avant tout commit** (règle posée le 30/10 : aucun commit sans aval explicite).
- Compteur faisant foi : **1403 tests verts (1 skip)**, ruff vert, mypy 153 fichiers,
  i18n:check (917 chaînes) + build webui verts.
- Base pilote : `pilot.db` (git-ignorée) — `wpilot` (20 chapitres, bible v88),
  `wwitness` (3 chapitres, bible v6). Rôle translator = `xiaomi/mimo-v2.6-pro`.
- Commandes dans PowerShell 5.1 : pas de `&&`, pas de heredoc ; `$env:PYTHONIOENCODING="utf-8"`
  pour l'affichage ; **`$env:FACTORY_DB_URL = "sqlite+aiosqlite:///./pilot.db"` requis
  à chaque commande**.

## 4. Les trois variants de prompt (textes de l'opérateur)

Les variants remplacent **la section stratégique** de `prompts/v5/translate.md`
uniquement. Ils doivent tous conserver le jeton `__TRANSLATE_CONSTRAINTS__`
(fragment partagé `translate-constraints.md`, aussi utilisé par `repair.md` —
leçon F2 : la comparaison doit varier la stratégie, jamais les contraintes).
La sortie reste le schéma structuré `TranslationOutput` (IDs de segments) :
la réflexion itérative vit dans le **raisonnement** (caché), jamais dans la
sortie. Adapter les mentions « fournis uniquement la traduction finale » en
« fournis uniquement la sortie structurée finale ».

### Variante A — TRADUCTION : OPTIMISATION ITÉRATIVE PAR RAISONNEMENT APPROFONDI

> En tenant compte de l'intégralité du contexte fourni, produis la meilleure
> traduction possible du texte source.
>
> Mobilise pleinement tes capacités de compréhension, de raisonnement et de
> génération pour rechercher une traduction de qualité littéraire exceptionnelle.
>
> Évalue ta traduction selon les cinq critères suivants :
> 1. Fidélité au texte source.
> 2. Naturel et fluidité dans la langue cible.
> 3. Respect du style littéraire de l'auteur.
> 4. Précision sémantique et conservation des nuances.
> 5. Équilibre entre fidélité, naturel et élégance.
>
> Après avoir produit une première traduction, engage un processus approfondi
> d'auto-évaluation et d'amélioration itérative.
>
> Examine les possibilités de reformulation, compare les alternatives
> linguistiques pertinentes, identifie les faiblesses éventuelles et explore
> différentes manières d'améliorer le résultat.
>
> **Répète ce processus une fois** (une passe de révision bornée — le coût doit
> rester comparable entre configs).
>
> Ne te contente pas de corriger les erreurs manifestes : recherche également
> les possibilités d'amélioration stylistique, idiomatique et sémantique, même
> lorsque la première traduction est déjà satisfaisante.
>
> La fidélité au texte source demeure une exigence fondamentale : aucune
> amélioration stylistique ne doit entraîner de modification injustifiée du sens
> original, **ni ajout, ni retranchement de contenu**.
>
> Effectue un dernier contrôle approfondi avant de fournir le résultat.
>
> **FORMAT DE SORTIE :** fournis uniquement la sortie structurée finale, sans
> exposer tes réflexions, tes évaluations intermédiaires ni tes versions.

*(Deux écarts assumés par rapport au texte d'origine : révision bornée à une
passe — « jusqu'au maximum » rend le coût non borné et non comparable ; et
l'interdiction explicite d'ajout, qui répond au profil de défauts observé :
le proxy a documenté des ajouts de contenu induits par l'embellissement.)*

### Variante B — Rubric-Guided Generation with Self-Verification

> Produis la traduction en respectant les critères indépendants suivants, puis
> vérifie chacun d'eux dans ton raisonnement avant de rendre le résultat :
> 1. **Fidélité sémantique** : conserver exactement le sens du texte original.
> 2. **Exhaustivité** : ne perdre aucune information, nuance ou négation.
> 3. **Précision terminologique** : employer les termes de la bible et les
>    noms propres conformes aux décisions fournies.
> 4. **Fluidité** : produire un texte naturel dans la langue cible.
> 5. **Cohérence** : maintenir les mêmes choix de vocabulaire, de registre et
>    de temporalité d'un segment à l'autre.
>
> Pour chaque critère, effectue une vérification concrète sur ta traduction,
> corrige les défauts détectés, puis produis la sortie structurée finale.

*(Le JSON « par critère » d'origine est écarté de la sortie : il gonflerait les
tokens de sortie et casserait le schéma `TranslationOutput`. La décomposition
agit dans le raisonnement — c'est là que le budget de vérification doit être
dépensé.)*

### Variante C — combinaison A + B

> En tenant compte de l'intégralité du contexte fourni, produis la meilleure
> traduction possible du texte source, en recherchant une qualité littéraire
> exceptionnelle.
>
> Dans ton raisonnement : (1) produis une première traduction ; (2) vérifie-la
> critère par critère — fidélité sémantique, exhaustivité (aucune information,
> nuance ou négation perdue), précision terminologique (décisions de bible),
> fluidité, cohérence (vocabulaire, registre, temporalité) ; (3) compare les
> reformulations pertinentes et corrige les faiblesses détectées ; (4) une passe
> de révision finale bornée.
>
> La fidélité au texte source est absolue : aucune amélioration n'ajoute ni ne
> retranche de contenu, ni ne modifie le sens original.
>
> **FORMAT DE SORTIE :** fournis uniquement la sortie structurée finale.

*(Rédaction proposée — l'opérateur peut la retoucher avant lancement ; dans ce
cas, re-hacher les fichiers de variant et le rapport porte leurs empreintes.)*

## 5. Protocole (pré-enregistré avant tout lancement)

1. **Matériaux** : les fichiers de variant sont matérialisés hors de
   `prompts/v5/` (jamais toucher aux prompts de production en campagne — toute
   édition re-clé les appels, invariant 6). Emplacement suggéré :
   `prompts/lab/variant-a.md`, `variant-b.md`, `variant-c.md` (chaque fichier
   porte `__TRANSLATE_CONSTRAINTS__`).
2. **Étape 1 — fumée** : 1-2 chapitres aux mauvais résultats pour un signal
   préliminaire. Proposition (vérifier dans `artifacts/annotations/major/`) :
   `wwitness --chapters 1` (25 segments du jeu annoté, 8 majeurs publiés) et
   `wpilot --chapters 2` (7 segments du jeu). 6 configs × 2 fenêtres ≈ rapide.
   **Biais assumé** : sélectionner les chapitres faibles est un biais — utilisable
   pour la fumée, jamais pour la décision.
3. **Étape 2 — protocole apparié** (si la fumée montre du signal) : mêmes
   segments que le jeu annoté (`artifacts/annotations/zh-fr.*.jsonl`), barre
   **majeure**. Discipline : régler sur `dev`, vérifier sur `test` **une seule
   fois** ; un variant qui gagne sur dev et perd sur test est écarté — jamais
   ré-essayé sous d'autres formes (surapprentissage : le jeu ne fait que
   100 segments).
4. **Sortie attendue** : un tableau 6 lignes —
   `config | majeurs (repair) | refus E.6 | tokens in/out/raisonnement | coût USD (≥6 décimales)` ;
   comparaison appariée par segment (améliorations/dégradations) comme le fait
   déjà `translator-ab`.
5. **Coût** : le stockage est en **pleine précision** (`Float` = double IEEE754 ;
   `sdk_cost` et la journalisation n'arrondissent pas — pas de migration
   requise). Les **affichages** sont à 6 décimales (correctif de ce handover :
   `pilot_report.py` `ROUND(…, 6)`/`:.6f`, webui `toFixed(6)` sur tous les
   champs de coût). Le rapport de campagne doit afficher **≥ 5 décimales** —
   6 retenues partout.

## 6. Instrumentation à construire (petite)

Le banc existant couvre 90 % du besoin : `evaluation/translator_ab.py` +
CLI `translator-ab` traduit les segments du jeu avec un candidat (le candidat
**est** le rôle `translator` du gateway — D-M17, le routage est par rôle),
les fait étiqueter par le proxy (`fill_candidates_proxy`, clé = empreinte du
texte candidat, rejeu gratuit) et compare par segment. Extensions requises :

1. `--prompt <fichier>` : charger le variant (avec expansion du jeton
   `__TRANSLATE_CONSTRAINTS__`, cf. `translator.expand_constraints`) au lieu de
   `prompts/{version}/translate.md`.
2. `--thinking / --no-thinking` : bascule le `thinking` du `RoleConfig` candidat
   (le spec change → les clés d'idempotence sont distinctes par config ✓).
3. `--label <tag>` : `run_id = ab-<tag>` pour **attribuer le coût par config**
   (les appels se mélangent sinon) ; le rapport agrège
   `input_tokens/output_tokens/reasoning_tokens/cost_usd` depuis `llm_calls`
   par `run_id`.
4. Champs de coût du rapport : floats pleine précision, affichage ≥ 6 décimales.

Étiquetage : `fill_candidates_proxy` (grille E.6) suffit — les **majeurs** se
lisent dans la classe `repair` (la barre majeure = `repair` vs `accepted`) ;
pas besoin de `--rule major` pour cette campagne.

## 7. Pièges connus (vécus le 30/10)

- **Re-clé** : la version ET l'empreinte de contenu du prompt entrent dans les
  clés ; un `thinking` basculé aussi. Les appels des 6 configs sont donc
  isolés naturellement — mais **aucune édition de `prompts/v5/`** en cours de
  campagne.
- **Routage par rôle** (D-M17) : `translate_window` appelle
  `gateway.complete(role="translator")` — le candidat doit être le rôle du
  gateway, jamais un swap silencieux (déjà câblé dans `translator-ab`).
- **Sortie structurée** : ne jamais demander du texte libre en sortie ; les
  modèles renvoient parfois les IDs entre crochets (`[id]`) — toléré par
  `normalize_segment_id` (commit `e9a860e`, aussi dans `repair_window`).
  Variante observée `[id|type]` (non tolérée) : absorbée par le retry
  d'alignement, à surveiller.
- **SQLite** : un writer non committé bloque les autres (« database is
  locked ») — `translator_ab` commit entre traduction et étiquetage ;
  ne pas lancer deux écritures concurrentes sur `pilot.db`.
- **Runs longs** : en arrière-plan, jamais de timeout court (gemini ~3 min/
  fenêtre, mimo ~10-660 s) ; `llm_timeout_s=1800` par appel ; les appels
  interrompus journalisent `canceled` et se rejouent.
- **Proxy** : les étiquettes sont **machine** (`anthropic/claude-sonnet-5.5`,
  décision E.6 mécanique dans `human_decision`) ; les appels déjà faits
  rejouent du cache (clé = segment + ligne publiée + modèle + empreinte) —
  re-labelliser un même texte est gratuit.
- **Ne pas juger sur le refus E.6 brut** : il sature (90 %+) ; l'axe est le
  majeur (`repair`). Le tableau comparatif doit séparer les deux.

## 8. Commandes

```powershell
uv sync
uv run ruff check src/factory tests scripts; uv run mypy src/factory   # 153 fichiers
uv run pytest tests -q                                                  # 1403 attendus (1 skip)
$env:FACTORY_DB_URL = "sqlite+aiosqlite:///./pilot.db"; $env:PYTHONIOENCODING="utf-8"

# Exemple d'invocation par config (après ajout de --prompt/--thinking/--label) :
uv run translate-factory translator-ab wwitness xiaomi/mimo-v2.6-pro `
  artifacts/annotations/zh-fr.dev.jsonl artifacts/annotations/zh-fr.test.jsonl `
  --chapters 1 --prompt prompts/lab/variant-a.md --thinking --label A-on

# Étiquetage/comparaison : le rapport écrit artifacts/eval/translator-ab-wwitness.json
# (copier/renommer par label pour ne pas l'écraser entre configs).
# Coût par config : SELECT role, COUNT(*), SUM(input_tokens), SUM(output_tokens),
#   SUM(reasoning_tokens), ROUND(SUM(cost_usd), 6) FROM llm_calls
#   WHERE run_id = 'ab-A-on' GROUP BY role;
```

## 9. En une phrase

Campagne de 6 configs de prompt (A/B/C × thinking on/off) sur
`xiaomi/mimo-v2.6-pro`, mesurées à la barre majeure par le banc apparié existant
(extensions `--prompt/--thinking/--label` + coût par `run_id` à 6 décimales),
fumée sur 2 chapitres faibles puis protocole dev/test — victoire = moins de
majeurs sans coût en hausse, tout est rejouable au cache, aucun commit sans aval
opérateur.
