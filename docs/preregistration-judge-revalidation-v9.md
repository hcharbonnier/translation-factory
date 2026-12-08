# Pre-enregistrement - revalidation du juge v9 (architecture un modele, correctifs recents)

- Unite : `judge-revalidation`
- Branche : `eval/judge-revalidation-v9`
- Date de gel : 2026-12-08, avant le premier appel LLM de cette unite. L'heure
  exacte de gel est celle du commit de ce document ; ce commit est enregistre
  dans le rapport et dans les artefacts d'analyse.
- Statut : revalidation descriptive seulement. Aucun changement de code juge,
  de prompt, de configuration, de seuil, de modele, de routage ou de production.
  Aucune promotion. J9/R1 restent ouverts.
- Autorisation operateur : 2026-12-08, revalidation explicite du juge dans la
  nouvelle architecture (un modele pour tous les roles) et apres les correctifs
  recents, avec depense LLM dans le credit OpenRouter existant. Plafonds durs :
  **300 appels de juge** et **10 USD au total**.
- Interdiction : ne pas rejouer v8 ni v8.1 (experiences closes, D-J31/D-J32), ni
  leurs variantes cosmetiques. Ne pas modifier le juge, son prompt, sa
  configuration ou la production.

## 0. Portee et regle de lecture

Cette unite ne teste pas une nouvelle methode, ne cherche pas a promouvoir un
juge et ne ferme pas J9/R1. Elle mesure, sur un echantillon borne et gele, si le
juge courant reste utilisable en **avis consultatif** (D-J27/D-J30/D-J33) dans
l'architecture "un modele pour tous les roles" et apres les correctifs recents
(D-J34 a D-J37, et les correctifs de qualite de QA/audit qui ne changent pas le
juge). Elle ne rejoue aucune experience close : les resultats v7/v8/v8.1 sont
des entrees de contexte, pas des hypotheses a rejouer.

## 1. Contexte d'execution et limite majeure

La machine distante `ai` (<ai-host>) est **injoignable** depuis cette
session le 2026-12-08 a partir de 12:40 UTC : `ssh` expire et `ping` renvoie
"hote de destination introuvable". La base de production et l'environnement
d'execution habituel sont sur `ai`. Pour ne pas bloquer l'unite et sans toucher
a la production, l'execution se fait sur une **copie locale en lecture seule**
du dernier instantane pilote disponible :

- source : `<local-repo>\pilot.db` (2026-12-02) ;
- copie de travail : fichier temporaire hors depot, jamais la base source ;
- code : le code du depot (juge, QA deterministe, pipeline), prompt v5, pas de
  modification ;
- modele juge : `deepseek/deepseek-v4.1-flash-1017`, backend OpenRouter,
  `thinking:off`, `max_token=32768`, `output:json_schema`, temperature 0,
  3 passes, concurrence de phase du depot ;
- cle : celle du `.env` local, jamais affichee ni commitee.

Consequences figees et assumees :

- cette execution n'est pas sur `ai` et ne lit pas la base de production ; c'est
  une deviation d'environnement documentee, imposee par la panne ;
- l'instantane local date du 2026-12-02 ; il ne prouve pas que la configuration
  de production du 2026-12-08 est identique. La configuration du juge lue dans
  la copie (modele, prompt v5, 3 passes) est la seule disponible et n'est pas
  modifiee ;
- les traductions de l'echantillon ont ete produites par des traducteurs
  anterieurs (glm/gemini/mimo selon les lignes) et non par le modele unique
  revendique par l'operateur. La revalidation mesure donc le juge sur un texte
  **non auto-traduit** ; le biais d'auto-preference de l'architecture "un seul
  modele" n'est pas entierement exerce. C'est une limite, pas un changement de
  protocole.

Si `ai` redevient joignable avant le premier appel, l'execution peut etre
deplacee sur `ai` sans changer le protocole ; le rapport doit alors nommer la
base et l'horodatage exacts.

## 2. Hypotheses

- **H1 - accord avec les controles deterministes.** Sur l'echantillon gele, le
  verdict de fenetre du juge (repair / flagged / accepted) n'est pas en
  contradiction systematique avec les controles deterministes bloquants : le
  kappa fenetre "repair vs non-repair" est >= 0,30 et l'accord brut est >= 0,60.
  Les controles deterministes ne sont pas une verite humaine ; c'est une
  reference operationnelle.
- **H2 - stabilite inter-passes.** Les trois passes sont stables : au moins
  60 % des fenetres ont les trois passes unanimes sur la presence d'un defaut
  `major+`, et l'etendue du nombre d'issues par fenetre reste bornee (au plus
  2 entre le minimum et le maximum dans au moins 80 % des fenetres).
- **H3 - pas de biais de longueur materiel.** Le score de fenetre du juge n'est
  pas fortement associe au ratio de longueur cible/source : |rho de Spearman|
  <= 0,30 sur les fenetres, et pas plus fort que le juge historique sur les
  memes fenetres (delta |rho| <= 0,15). Un |rho| > 0,50 est un signal negatif.
- **H4 - succes par passe et correctifs recents.** Le taux de succes par passe
  est >= 95 % : aucune passe vide, aucune indisponibilite, aucun echec de
  schema/troncature non recupere, aucun score fabrique. La couverture 3/3 des
  fenetres est >= 95 %.
- **H5 - pas de faux positifs massifs.** Le juge ne signale pas `repair` sur
  toutes les fenetres deterministes non-repair, et ne rate pas toutes les
  fenetres deterministes repair. Les faux positifs et faux negatifs sont
  rapportes avec la matrice de confusion, sans les traiter comme une verite.

## 3. Corpus et echantillon gele

- Source : copie en lecture seule de `pilot.db` (2026-12-02), qui contient
  4 œuvres, 23 fenetres publiees (groupes de `context_hash`), 1 133 segments
  publies (`accepted`/`flagged`) et 96 lignes `qa_results` (48 paires
  deterministe + juge).
- Regle de selection, figee avant tout appel : ranger les 20 chapitres de
  `wpilot` par `sha256("judge-revalidation-v9|wpilot|<index>")` croissant,
  prendre les 9 premiers, puis ajouter **tous** les chapitres de `wwitness`
  (1, 2, 3). Aucune selection sur le verdict, le score, la longueur ou la
  langue.
- Fenetres retenues (12) et segments publies :

| Œuvre | Chapitre | Segments |
|---|---:|---:|
| wpilot | 3 | 47 |
| wpilot | 4 | 46 |
| wpilot | 6 | 31 |
| wpilot | 11 | 61 |
| wpilot | 12 | 50 |
| wpilot | 13 | 52 |
| wpilot | 16 | 40 |
| wpilot | 18 | 51 |
| wpilot | 20 | 43 |
| wwitness | 1 | 92 |
| wwitness | 2 | 15 |
| wwitness | 3 | 36 |

- Total : 12 fenetres, 564 segments. Estimation d'appels : 28 lots de 25
  segments (au plus) x 3 passes = **84 appels de juge** ; le plan dynamique du
  depot peut varier, la borne dure reste 300 appels.
- Aucun texte brut d'histoire n'est commite. Les sorties et payloads restent
  dans un repertoire d'artefacts ignore par git ; seuls des identifiants, des
  compteurs, des metriques et des hashes figurent dans les documents.

## 4. Metriques

Toutes les metriques sont descriptives et calculees separement sur
l'echantillon gele. Aucune n'est utilisee pour regler un seuil, un prompt ou un
modele.

1. **Succes par passe** (deterministe, sans LLM, sur la provenance existante) :
   `llm_calls` du role `judge` par modele et par statut (`ok`, `error`,
   `canceled`), et dans `qa_results.checks.passes` le nombre de passes
   presentes, le nombre d'issues, la confiance et les cles d'issues.
2. **Couverture** : fenetres avec 3/3 passes, 2/3, 1/3, 0/3 ; taux d'exclusion.
3. **Accord avec les controles deterministes bloquants** :
   - **metrique primaire : niveau segment**. L'univers est l'ensemble des
     segments des 12 fenetres (564 segments). Reference = union des
     `segment_ids` des checks deterministes **bloquants en echec** ; prediction
     = union des `segment_id` des issues juge `major+` (et, en secondaire,
     toutes severites). Matrice 2x2, precision, rappel, F1, faux positifs,
     faux negatifs. Ce niveau est primaire parce que le niveau fenetre est
     degenere sur cet echantillon (les 12 chapitres ont au moins un check
     deterministe `repair` historique, donc aucune fenetre negative) ; le
     niveau fenetre est rapporte a titre descriptif, avec kappa seulement si
     au moins deux fenetres negatives existent.
   - niveau fenetre (descriptif) : verdict deterministe agrege du chapitre
     (`repair` = bloquant, sinon non) contre verdict juge agrege ; matrice 2x2,
     sensibilite, specificite, PPV, NPV, kappa de Cohen, accord brut.
4. **Faux positifs / faux negatifs** : par rapport au controle deterministe
   bloquant, au niveau segment, avec la liste bornee des identifiants (pas de
   texte).
5. **Stabilite inter-passes** : unanimite des trois passes sur la presence d'un
   defaut `major+` ; etendue du nombre d'issues par fenetre ; accord pairwise
   des passes ; variance de la confiance.
6. **Biais de longueur** : correlation de Spearman entre le score de fenetre du
   juge et le ratio `longueur cible / longueur source` (caracteres), et
   comparaison au juge historique de la meme fenetre. Analyse segmentaire
   point-biseriale (presence d'issue juge contre ratio de longueur) si les
   donnees le permettent.
7. **Stabilite juge-historique** : comparaison des nouveaux verdicts aux
   verdicts juge deja persistes sur les memes fenetres (accord, changements de
   verdict, score).
8. **Cout et appels** : nombre d'appels de juge, tokens, cout USD cumule,
   nombre de 402/erreurs, duree.

## 5. Regle de decision (descriptive, figee avant appel)

Le verdict de l'unite est l'un de : **valide**, **non valide**, **inconclusif**.

- **Valide (avis consultatif maintenu)** si toutes les conditions suivantes
  sont vraies :
  - succes par passe >= 0,95 et couverture 3/3 >= 0,95 ;
  - accord segmentaire `major+` contre deterministe bloquant : precision >=
    0,30, rappel >= 0,30 et F1 >= 0,30 ; si le niveau fenetre a au moins deux
    negatifs, kappa fenetre >= 0,30 et accord brut >= 0,60 ;
  - unanimite `major+` >= 0,60 ;
  - |rho longueur| <= 0,30 et delta |rho| contre l'historique <= 0,15 ;
  - aucun 402, aucun arret de plafond, aucun echec de schema/troncature non
    recupere.
- **Non valide** si l'une des conditions suivantes est vraie :
  - succes par passe < 0,90 ou couverture 3/3 < 0,90 ;
  - accord segmentaire `major+` : F1 < 0,10 ou rappel < 0,10 ou precision <
    0,10 ; si le niveau fenetre a au moins deux negatifs, kappa fenetre < 0,10
    ou accord brut < 0,40 ;
  - unanimite `major+` < 0,40 ;
  - |rho longueur| > 0,50 ;
  - 402 ou credit insuffisant, ou arret de plafond avant la fin ;
  - contradiction systematique : le juge repare toutes les fenetres non-repair
    et aucune fenetre repair.
- **Inconclusif** dans tous les autres cas, et en particulier si l'echantillon
  exploitable est < 8 fenetres, si `ai` reste injoignable et que la
  configuration de production n'a pas pu etre verifiee, ou si les metriques
  sont dans la zone grise.

Le passage de cette regle ne vaut pas promotion : le juge reste en avis
consultatif, J9/R1 restent ouverts, et aucune modification de production n'est
faite par cette unite.

## 6. Plafonds, comptage et regles d'arret

- Plafond dur : **300 appels de juge** et **10 USD au total**. Le cout est lu
  dans `llm_calls.cost_usd` apres chaque appel et dans le total de la copie.
- Point de controle a **80 %** (240 appels ou 8 USD) : arret avant l'appel
  suivant, rapport avec le cout et les appels restants.
- Arret immediat et rapport **BLOCKED** sur un 402, un credit insuffisant, ou
  une erreur d'authentification non recuperable. Aucun nouvel appel apres un
  402.
- Arret si 10 echecs consecutifs de schema/troncature/transport : probleme de
  harnais, pas resultat scientifique.
- Arret si la couverture 3/3 tombe sous 0,90 sur l'echantillon : resultat
  inconclusif de couverture, pas de relance selective.
- Aucune reprise selective, aucun reglage, aucun changement de prompt, de
  modele, de passe ou de seuil en cours de run. Un run interrompu est rapporte
  tel quel.
- Aucune ecriture dans la base de production ; la base source locale n'est
  jamais modifiee ; seule la copie temporaire recoit les nouvelles lignes
  `qa_results` et `llm_calls`.

## 7. Plan d'execution

1. Copier `pilot.db` vers un fichier temporaire hors depot (copie en lecture
   seule pour la source).
2. Exporter, sans LLM, les `qa_results` historiques des 12 fenetres et les
   statistiques de provenance (`llm_calls`, passes, statuts).
3. Lancer le re-jugement avec l'outil existant (`translate-factory rejudge`)
   sur la copie, pour les chapitres geles de `wpilot` et de `wwitness`, avec la
   configuration du juge lue dans la copie. Compter chaque appel et chaque
   cout ; arreter aux plafonds.
4. Exporter les nouveaux `qa_results` et les nouveaux `llm_calls` de la copie.
5. Calculer les metriques de la section 4 avec un script d'analyse en lecture
   seule (`scripts/eval/`), teste par pytest.
6. Rapporter : verdict, metriques, matrice de confusion, stabilite, biais de
   longueur, appels/cout, limites, prochaines etapes recommandees. Ne rien
   corriger, ne rien regler.

## 8. Integrite et non-actions

- Ce document est commite **avant** le premier appel LLM. Son hash et son
  commit sont enregistres dans le rapport.
- Ne sont pas modifies : `src/factory/qa/judge.py`, les prompts, la
  configuration LLM, les seuils, le routage, les migrations, la production.
- Ne sont pas rejouees : v8, v8.1, la rubrique v7, le panel, l'ablation des
  passes, la calibration v1/v2.
- Aucun modele n'est enregistre en base de production ; aucun secret, aucune
  cle, aucun `Bearer`, aucun texte brut d'histoire n'est commite.
- Aucun merge, aucun changement de branche, aucun contact en ecriture avec
  `litellm`, `main` ou `master`.

## 9. Limites declarees avant resultat

- Panne de `ai` : execution locale sur un instantane du 2026-12-02, pas sur la
  production du 2026-12-08.
- Echantillon petit (12 fenetres) et non auto-traduit par le modele unique ;
  les IC seront larges et le resultat descriptif.
- Les controles deterministes ne sont pas une verite humaine ; l'accord mesure
  une coherence operationnelle, pas la qualite editoriale absolue.
- Le juge reste consultatif ; aucun resultat de cette unite ne justifie une
  porte autonome, une reparation automatique ou une promotion.
