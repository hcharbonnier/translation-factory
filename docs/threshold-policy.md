# Politique des seuils pre-enregistres

Ce document fixe la regle de discipline des seuils du pipeline et la procedure
pour enregistrer un changement. Il complete la doctrine `docs/plan.md` section
2.1 (pre-enregistrement, calibration dev/test, versionnement) sans la remplacer.

## 1. Regle

Un seuil qui decide du routage QA, du score, des controles deterministes, du
juge, de l'audit ou de l'ingestion ne peut pas changer silencieusement.

Toute modification d'une constante enregistree exige **deux** elements :

1. une mise a jour du registre versionne `config/thresholds.json` ;
2. un artefact de pre-enregistrement existant, reference par le registre.

Le controle `scripts/check_thresholds.py` est deterministe, sans reseau, et
n'importe pas le paquet `factory` : il lit les constantes par analyse AST. Il
echoue si une valeur du code ne correspond plus au registre, si la valeur du
registre change sans changement enregistre, ou si l'artefact de
pre-enregistrement est absent.

Le controle ne modifie aucune valeur et ne change aucun comportement de
production. Il constate et bloque en integration continue.

## 2. Fichier de registre

`config/thresholds.json` contient :

- `schema_version` : version du format, actuellement `1` ;
- `baseline_digest` : empreinte SHA-256 canonique de toutes les
  `baseline_value`, pour detecter une edition d'une valeur de reference ;
- `thresholds` : liste des seuils surveilles ;
- `changes` : liste des changements acceptes.

Tous les chemins du registre (`source`, `provenance.artifact`,
`changes[].preregistration`) sont relatifs a la racine du depot. Un chemin
absolu ou qui sort du depot est refuse par le controle.

Chaque entree de `thresholds` porte :

| Champ | Role |
|---|---|
| `id` | identifiant stable et unique du seuil |
| `group` | groupe logique ; plusieurs emplacements peuvent partager un groupe (par exemple une constante et le defaut `Settings` correspondant) |
| `kind` | nature : `blocking`, `warning`, `score`, `routing`, `judge`, `calibration`, `selection`, `structural` |
| `source` | fichier source, relatif a la racine du depot |
| `symbol` | nom de la constante ou du champ `Settings` |
| `value` | valeur courante enregistree |
| `baseline_value` | valeur de reference pre-enregistree ; **ne jamais la modifier** |
| `provenance.decision` | identifiant de decision ou de lot (par exemple `B-8`, `G-2`, `D-J10`) |
| `provenance.artifact` | document qui porte la provenance (par exemple `docs/plan.md`) |

Chaque entree de `changes` porte :

| Champ | Role |
|---|---|
| `group` | groupe logique du seuil modifie |
| `previous_value` | valeur avant le changement |
| `value` | nouvelle valeur |
| `decision` | decision ou lot qui autorise le changement |
| `preregistration` | chemin de l'artefact de pre-enregistrement, relatif a la racine |

Les entrees d'un meme groupe doivent avoir la meme `value` et la meme
`baseline_value`. La suite des changements d'un groupe doit partir de
`baseline_value`, enchainer chaque `previous_value` sur la `value` precedente, et
se terminer sur la `value` courante du registre.

## 3. Enregistrer un changement

La procedure s'applique avant toute mesure qui justifierait le nouveau seuil.

1. **Pre-enregistrer le protocole.** Ecrire un document dans `docs/` (par
   exemple `docs/preregistration-<sujet>.md`) avant tout appel ou toute mesure.
   Le document fixe l'hypothese, le jeu de developpement, le jeu de test
   disjoint, la metrique, la regle d'arret et le budget. Il ne doit pas etre
   choisi apres avoir regarde le jeu de test.
2. **Modifier la constante** dans le code source, sans changer les autres
   seuils.
3. **Mettre a jour le registre** : conserver `baseline_value`, ecrire la nouvelle
   `value` sur toutes les entrees du groupe, puis ajouter une entree dans
   `changes` avec `previous_value`, `value`, `decision` et `preregistration`.
   Ne pas modifier `baseline_digest` pour un seuil existant : cette empreinte
   couvre les valeurs de reference et ne doit changer que lors de l'ajout d'un
   nouveau seuil (voir section 5).
4. **Verifier** :

   ```sh
   python scripts/check_thresholds.py
   ```

   Le controle doit afficher `OK` et sortir avec le code `0`.

5. **Executer les tests et controles habituels** sur la machine distante `ai`
   conformement a `.kilo/rules/remote-build-and-test.md`.

Exemple de changement pour le groupe `confidence_threshold` :

```json
{
  "group": "confidence_threshold",
  "previous_value": 0.6,
  "value": 0.75,
  "decision": "B-8 / D-J10",
  "preregistration": "docs/preregistration-confidence.md"
}
```

La valeur `baseline_value` reste `0.6` dans les entrees du groupe : elle
identifie la valeur de depart pre-enregistree, pas la valeur courante.

## 4. Revenir a une valeur anterieure

Un retour en arriere est un changement comme un autre : il exige un nouvel
artefact de pre-enregistrement et une nouvelle entree dans `changes` dont
`previous_value` est la valeur courante et `value` la valeur retablie. Ne jamais
supprimer un changement anterieur du registre.

## 5. Ajouter un nouveau seuil

Un nouveau seuil qui influence une decision de production doit etre ajoute au
registre avec :

- son `id` et son `group` ;
- sa `kind` ;
- son `source` et son `symbol` ;
- sa `value` et sa `baseline_value` initiales (identiques) ;
- sa provenance (decision ou document).

Le controle ne devine pas les constantes non enregistrees : l'exhaustivite du
registre est une responsabilite de revue. Un seuil non enregistre n'est pas
protege par la presente politique.

L'ajout d'un nouveau seuil modifie la liste des identifiants : il faut alors
recalculer `baseline_digest` avec la formule canonique (objet JSON
`{id: baseline_value}`, cles triees, SHA-256). En revanche, `baseline_digest` ne
doit jamais etre recalcule pour un seuil existant dont la `baseline_value` aurait
ete modifiee : ce serait une tentative de contournement de l'immutabilite.

## 6. Perimetre et limites

Sont couverts par le registre les seuils du code versionne : constantes de
`src/factory/` et defauts types de `Settings` dans `src/factory/config.py`.

Ne sont pas couverts par ce controle :

- les valeurs modifiees a l'execution par l'admin de la webui (base de donnees) ;
- les seuils propres a un prompt ou a un artefact non versionne ;
- les bornes structurelles qui ne decident pas d'un verdict QA.

Une modification de seuil en base reste soumise a la doctrine `docs/plan.md`
section 2.1 et a la tracabilite `ThresholdSet` ; elle n'est pas visible par ce
controle de code.

## 7. Integration continue

Le controle est concu pour un lancement deterministe, hors reseau :

```sh
python scripts/check_thresholds.py
```

Code de sortie :

- `0` : registre conforme ;
- `1` : registre absent, invalide, valeur non enregistree, changement sans
  artefact ou chaine de changements incoherente.

Les tests associes couvrent le registre inchange, le changement non enregistre,
le changement enregistre avec artefact et l'artefact manquant.
