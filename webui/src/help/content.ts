/** Contenu de l'aide contextuelle (source unique de vérité).
 *
 * Chaque sujet est identifié par une clé stable ; l'identifiant n'est jamais
 * calculé sur du texte libre côté serveur (invariant 1) — il s'agit ici d'une
 * constante de compilation du front, sans lien avec les clés de cache LLM.
 *
 * `plain` : explication en langage courant, affichée par défaut.
 * `technical` : détail pour qui connaît la mécanique (affiché en plus du
 *   contenu `plain` dans l'infobulle ; toujours consultable).
 * `steps` :Gesture à faire, dans l'ordre.
 * `warning` : conséquence à connaître avant d'agir.
 */

export interface HelpTopic {
  /** Titre court affiché dans l'infobulle et en tête de section du guide. */
  title: string;
  /** Explication en langage courant. */
  plain: string;
  /** Complément technique (replis, Behavior exact). */
  technical?: string;
  /** Étapes à suivre, dans l'ordre. */
  steps?: string[];
  /** Conséquence à connaître avant d'agir. */
  warning?: string;
  /** Autres sujets liés (clés de `HELP_TOPICS`). */
  related?: string[];
  /** Catégorie d'affichage dans le guide. */
  group?:
    | "general"
    | "pipeline"
    | "bible"
    | "review"
    | "evaluation"
    | "system"
    | "faq"
    | "glossary";
}

export const HELP_TOPICS: Record<string, HelpTopic> = {
  // ------------------------------------------------------------ général
  app: {
    title: "À quoi sert cette application",
    group: "general",
    plain:
      "Translation Factory transforme un livre écrit dans une langue en une traduction dans " +
      "une autre langue, avec un travail de relecture et de contrôle à chaque étape. " +
      "Vous importez un fichier, puis vous suivez le projet étape par étape jusqu'au fichier EPUB final.",
    steps: [
      "Importez votre fichier texte (TXT) ou EPUB.",
      "Lancez la préparation du vocabulaire (pré-passe) pour fixer les noms et les termes.",
      "Lancez la traduction.",
      "Relisez les passages signalés.",
      "Exportez le résultat.",
    ],
  },
  simpleMode: {
    title: "Vocabulaire simplifié",
    group: "general",
    plain:
      "Ce bouton change uniquement les mots affichés : les écrans parlent alors en langage courant " +
      "au lieu des termes techniques. Rien n'est masqué, aucune fonction n'est retirée : " +
      "les options avancées et les détails techniques restent accessibles dans tous les cas.",
    technical:
      "Bascule purely côté client (état React + `localStorage`), sans effet sur les appels API.",
  },
  nav: {
    title: "Se déplacer dans l'application",
    group: "general",
    plain:
      "« Tableau de bord » liste vos œuvres. « Importer » ajoute une nouvelle œuvre. " +
      "« Guide » explique chaque mot et chaque bouton. « Système » regroupe la santé du service, " +
      "le budget et vos sessions. « Comptes » (administrateur) gère les utilisateurs.",
  },
  roles: {
    title: "Les trois rôles",
    group: "general",
    plain:
      "Chaque compte a un rôle qui limite ce qu'il peut faire. « Lecteur » regarde seulement. " +
      "« Éditeur » travaille sur les traductions. « Administrateur » gère en plus les comptes.",
    related: ["role.reader", "role.editor", "role.admin"],
  },
  "role.reader": {
    title: "Rôle Lecteur",
    group: "general",
    plain:
      "Vous pouvez consulter les œuvres, la bible, les traductions, les signalements et les " +
      "exportes, mais vous ne pouvez rien modifier ni lancer d'étape.",
  },
  "role.editor": {
    title: "Rôle Éditeur",
    group: "general",
    plain:
      "Vous pouvez tout faire sauf gérer les comptes : importer, lancer les étapes, corriger la " +
      "bible, retoucher les traductions, invalider, exporter.",
  },
  "role.admin": {
    title: "Rôle Administrateur",
    group: "general",
    plain:
      "Vous avez tous les droits de l'éditeur, plus la création et la suppression des comptes, " +
      "le changement des rôles et la révocation des sessions.",
  },
  glossary: {
    title: "Glossaire",
    group: "general",
    plain:
      "Le glossaire reprend tous les mots techniques de l'application avec une explication " +
      "courte. Chaque mot technique est aussi cliquable n'importe où dans l'interface.",
  },

  // ------------------------------------------------------------ pipeline
  pipeline: {
    title: "Le parcours d'une œuvre",
    group: "pipeline",
    plain:
      "Une œuvre traverse six étapes, toujours dans le même ordre. Chaque étape peut être " +
      "lancée, mise en pause, arrêtée et relancée depuis la fiche de l'œuvre.",
    steps: [
      "1. Import : le fichier est lu et découpé en chapitres et en segments.",
      "2. Pré-passe : le vocabulaire de l'œuvre est analysé et fixé dans la « bible ».",
      "3. Traduction : chaque segment est traduit dans la langue cible.",
      "4. Audit : la cohérence de l'ensemble est contrôlée.",
      "5. Évaluation : un échantillon est mesuré et le coût total est estimé.",
      "6. Export : le livre final (EPUB) et le fichier bilingue (JSONL) sont produits.",
    ],
    related: ["stage.ingest", "stage.prepass", "stage.translate", "stage.audit", "stage.bench", "stage.export"],
  },
  "stage.ingest": {
    title: "Étape 1 — Importer le texte",
    group: "pipeline",
    plain:
      "L'application lit votre fichier, détecte l'encodage, repère les chapitres et découpe le " +
      "texte en segments (les petits morceaux qui seront traduits). Rien n'est envoyé à un modèle " +
      "à cette étape : elle est gratuite et instantanée.",
    warning:
      "Relancer cette étape sur une œuvre déjà travaillée remplace le découpage : les traductions " +
      "et les contrôles associés sont supprimés. Faites-le seulement si le fichier source a changé.",
    related: ["import.file", "import.regex", "import.report"],
  },
  "stage.prepass": {
    title: "Étape 2 — Pré-passe (préparer le vocabulaire)",
    group: "pipeline",
    plain:
      "Un premier passage automatic sur toute l'œuvre sert à repérer les personnages, les lieux, " +
      "les objets et les termes importants, puis à décider comment les traduire. Le résultat, " +
      "c'est la « bible » : c'est elle qui garantit qu'un même nom est traduit de la même façon " +
      "du début à la fin du livre.",
    warning:
      "Cette étape consomme des appels au modèle de langue (donc des euros, mais quelques " +
      "centimes pour un roman). Relancer la pré-passe crée une nouvelle version de la bible, " +
      "ce qui invalide les traductions qui dépendent des termes modifiés.",
    related: ["bible", "bible.invalidate", "term.llm"],
  },
  "stage.translate": {
    title: "Étape 3 — Traduire",
    group: "pipeline",
    plain:
      "Le texte est traduit chapitre par chapitre. Pour chaque paragraphe, l'application " +
      "réutilise la bible (vocabulaire fixé), les résumés des chapitres précédents et le " +
      "dernier paragraphe déjà traduit, afin que la traduction reste cohérente d'un chapitre à l'autre.",
    warning:
      "C'est l'étape la plus coûteuse. Vous pouvez la mettre en pause à tout moment : le travail " +
      "déjà fait et déjà payé est conservé.",
    related: ["job.pause", "term.llm", "bible"],
  },
  "stage.audit": {
    title: "Étape 4 — Audit de cohérence",
    group: "pipeline",
    plain:
      "L'audit relit l'œuvre entière et signale les incohérences : un personnage dont le nom " +
      "change en cours de route, un passage où l'on se tutoie et où l'on vouvoie, un terme " +
      "traduit de deux façons différentes. L'audit ne modifie rien : il propose.",
    related: ["audit.findings", "audit.invalidate"],
  },
  "stage.bench": {
    title: "Étape 5 — Banc d'essai (mesurer avant de tout lancer)",
    group: "pipeline",
    plain:
      "Le banc d'essai traduit un petit échantillon de chapitres et en déduit une estimation du " +
      "coût et du temps de la traduction complète. C'est l'outil recommandé pour vérifier " +
      "qu'un projet tient dans le budget avant de le lancer.",
    warning: "Un banc d'essai consomme lui aussi des appels au modèle de langue, sur un échantillon seulement.",
    related: ["eval.bench", "eval.sample", "term.budget"],
  },
  "stage.export": {
    title: "Étape 6 — Exporter le livre",
    group: "pipeline",
    plain:
      "L'export reconstruit le livre final au format EPUB (lisible sur une liseuse) à partir des " +
      "traductions validées, avec une mise en page soignée, plus un fichier JSONL contenant " +
      "chaque paragraphe dans les deux langues. L'opération est sans risque : elle ne modifie " +
      "rien au projet.",
    related: ["export.epub", "export.jsonl", "export.glossary"],
  },
  job: {
    title: "Les tâches (jobs)",
    group: "pipeline",
    plain:
      "Chaque lancement d'étape crée une tâche, appelée « job ». Une tâche a un état " +
      "(en cours, en pause, terminée, en échec…), une progression et un historique : la " +
      "colonne « Historique des tâches » de la fiche œuvre garde la trace de tous les lancements.",
  },
  "job.status": {
    title: "Les états d'une tâche",
    group: "pipeline",
    plain:
      "« Non lancée » · « En attente » (prête à démarrer) · « En cours » · « En pause » · " +
      "« Terminée » · « Échec » (à relancer) · « Arrêtée ».",
  },
  "job.progress": {
    title: "La barre de progression",
    group: "pipeline",
    plain:
      "Elle indique l'avancement de l'étape en cours. Certaines étapes avancent par chapitre, " +
      "d'autres par phase (analyse, traduction, vérification) : le libellé sous la barre indique " +
      "où l'on en est.",
  },
  "job.pause": {
    title: "Mettre en pause",
    group: "pipeline",
    plain:
      "La tâche s'arrête à la fin du chapitre en cours, sans jamais couper une traduction au " +
      "milieu. Tout ce qui a déjà été fait et payé est conservé : la reprise repart exactement " +
      "où la tâche s'était arrêtée, sans jamais traduire deux fois le même passage.",
    related: ["job.resume"],
  },
  "job.resume": {
    title: "Reprendre",
    group: "pipeline",
    plain:
      "La tâche repart là où elle s'était arrêtée. Aucun paragraphe n'est retraduit et aucun " +
      "double ne peut apparaître.",
    related: ["job.pause"],
  },
  "job.stop": {
    title: "Arrêter",
    group: "pipeline",
    plain:
      "L'arrêt est définitif : les requêtes en cours vers le modèle de langue sont abandonnées " +
      "et rien n'est relancé. La tâche est marquée « arrêtée » et peut être relancée plus tard ; " +
      "le travail déjà terminé et payé est conservé.",
    warning:
      "Un arrêt abandonne l'appel en cours : son coût peut être perdu sans que le résultat soit " +
      "utilisable.",
    related: ["job.rerun"],
  },
  "job.rerun": {
    title: "Relancer une étape déjà faite",
    group: "pipeline",
    plain:
      "On relance une étape pour la refaire depuis le début, en ne refaisant que ce qui est " +
      "nécessaire. L'application vous avertit des conséquences avant de lancer : " +
      "relancer la pré-passe change le vocabulaire et donc invalide les traductions concernées, " +
      "relancer la traduction ne refait que les passages signalés comme à refaire.",
    related: ["stage.prepass", "bible.invalidate"],
  },
  "work.archive": {
    title: "Archiver une œuvre",
    group: "pipeline",
    plain:
      "L'archivage met l'œuvre de côté : on ne peut plus lancer d'étape, mais tout reste " +
      "visible et le fichier source est conservé. À utiliser quand un projet est terminé ou " +
      "qu'on veut le.archive sortir du tableau de bord.",
    warning: "Une tâche en cours empêche l'archivage : attendez son terme ou arrêtez-la.",
  },
  "work.purge": {
    title: "Supprimer définitivement",
    group: "pipeline",
    plain:
      "Suppression définitive d'une œuvre déjà archivée : chapitres, traductions, contrôles, " +
      "vocabulaire et historique des tâches sont effacés de la base.",
    warning:
      "Opération irréversible. Le journal des actions et le journal des coûts sont conservés, " +
      "ainsi que les fichiers présents sur le disque.",
  },

  // ------------------------------------------------------------ import
  "import.file": {
    title: "Fichier source",
    group: "general",
    plain:
      "Le texte à traduire, au format TXT (fichier texte) ou EPUB (livre électronique). " +
      "Taille maximale : 64 Mo. Le fichier reste sur le serveur de l'application ; " +
      "c'est le texte lui-même qui est envoyé au modèle de langue, jamais votre compte.",
    related: ["import.report"],
  },
  "import.langs": {
    title: "Langues source et cible",
    group: "general",
    plain:
      "La langue source est celle de votre texte (détectée automatiquement si vous laissez " +
      "« auto »), la langue cible celle du livre que vous voulez obtenir.",
  },
  "import.workId": {
    title: "Identifiant d'œuvre",
    group: "general",
    plain:
      "Le nom interne de votre projet dans l'application (par exemple « w001 »). Laissez vide " +
      "et un identifiant sera attribué automatiquement. Utile surtout pour recognize reprendre " +
      "un projet existant.",
  },
  "import.regex": {
    title: "Règle de titres de chapitre",
    group: "general",
    plain:
      "Option pour les fichiers dont les titres de chapitre ne sont pas reconnus " +
      "automatiquement. C'est une expression régulière, un motif qui décrit la ligne de titre : " +
      "par exemple « ^Chapitre ([0-9]+) ?(.*)$ » pour une ligne « Chapitre 12 — La chute ». " +
      "Laisser vide si la détection automatique fonctionne.",
    technical:
      "Deux groupes capturés attendus : le numéro de chapitre, puis le titre (facultatif). " +
      "La règle est validée côté serveur avant import (couverture, numérotation contiguë).",
    related: ["import.suggest", "term.regex"],
  },
  "import.suggest": {
    title: "Proposer un découpage (assistant)",
    group: "general",
    plain:
      "L'application analyse votre fichier et propose une règle de titres de chapitre toute " +
      "seule. Le bouton affiche un aperçu (titres reconnus, chapitres manquants, chapitres " +
      "anormalement longs) : vérifiez cet aperçu avant de lancer l'import.",
    warning: "Chaque proposition consomme un appel au modèle de langue (coût très faible).",
  },
  "import.report": {
    title: "Rapport d'import",
    group: "general",
    plain:
      "Ce que l'application a compris de votre fichier : nombre de chapitres, nombre de " +
      "paragraphes, encodage utilisé, chapitres vides, doublons ou trous dans la numérotation. " +
      "Lisez-le : c'est le meilleur moyen de vérifier d'un coup d'œil que le fichier a bien été découpé.",
    warning:
      "Un trou de numérotation (un chapitre manquant) interdit l'import : c'est le signe que " +
      "le fichier est incomplet ou mal découpé.",
  },

  // ------------------------------------------------------------ bible
  bible: {
    title: "La bible (vocabulaire de l'œuvre)",
    group: "bible",
    plain:
      "La bible est la table de correspondance entre le texte d'origine et la traduction : " +
      "chaque personnage, lieu ou terme important y reçoit une forme de traduction décidée une " +
      "seule fois pour toute l'œuvre. Elle est versionnée : chaque correction est conservée " +
      "dans l'historique, jamais écrasée.",
    related: ["bible.decision", "bible.invalidate", "bible.history"],
  },
  "bible.entity": {
    title: "Entité",
    group: "bible",
    plain:
      "Un élément repéré par l'analyse : un personnage, un lieu, un groupe, un objet, une " +
      "technique ou un titre. Chaque entité possède des alias (les autres graphies trouvées " +
      "dans le texte) et une décision de traduction.",
  },
  "bible.decision": {
    title: "Décision de traduction",
    group: "bible",
    plain:
      "Ce que vous avez décidé pour une entité : la forme exacte à utiliser dans la " +
      "traduction, la stratégie (garder le nom d'origine, le traduire, transcrire…), la " +
      "justification, et les chapitres où la décision s'applique.",
  },
  "bible.targetForm": {
    title: "Forme cible",
    group: "bible",
    plain:
      "La forme exacte que doit prendre le terme dans la traduction, par exemple « Zhang Wei » " +
      "ou « le Zhang ». C'est le champ le plus important : c'est lui que la traduction " +
      "reprendra partout dans le livre.",
  },
  "bible.strategy": {
    title: "Stratégie",
    group: "bible",
    plain:
      "La règle appliquée au terme, librement choisie : « garder tel quel », « translittérer », " +
      "« traduire », « understandable par le lecteur »… Elle sert de consigne au traducteur " +
      "automatique et d'explication pour les relecteurs.",
  },
  "bible.justification": {
    title: "Justification",
    group: "bible",
    plain:
      "Une note expliquant pourquoi cette forme a été retenue (usage établi, cohérence avec le " +
      "reste de l'œuvre, évolution du personnage…). Elle est conservée et sert aux relectures ultérieures.",
  },
  "bible.bounds": {
    title: "Bornes de chapitres",
    group: "bible",
    plain:
      "La plage de chapitres où la décision s'applique. Utile quand un personnage change de " +
      "nom ou de titre au cours du récit : on crée alors une décision par période.",
    technical: "Deux champs : « De (chapitre) » et « À (chapitre) », vides = début/fin de l'œuvre.",
  },
  "bible.reason": {
    title: "Raison (journal d'audit)",
    group: "bible",
    plain:
      "Pourquoi vous faites cette modification. Elle est enregistrée avec votre nom et la date " +
      "dans le journal des actions : utile pour retrouver l'origine d'un changement plus tard.",
  },
  "bible.invalidate": {
    title: "Invalider les traductions dépendantes",
    group: "bible",
    plain:
      "À cocher quand la correction change le sens ou la forme d'un terme : les traductions " +
      "qui utilisent ce terme sont alors marquées « à refaire » et la file de re-traduction " +
      "est mise à jour. Si la correction est purement cosmétique, vous pouvez laisser la case " +
      "décochée : les traductions existantes restent valides.",
    related: ["term.stale", "job.rerun"],
  },
  "bible.impact": {
    title: "Aperçu d'impact",
    group: "bible",
    plain:
      "Avant d'enregistrer, ce bouton montre combien de chapitres et de paragraphes seraient " +
      "remis à refaire. Il n'écrit rien : c'est un simple calcul, parfait pour vérifier avant de valider.",
  },
  "bible.synonyms": {
    title: "Assistant de variantes",
    group: "bible",
    plain:
      "L'assistant propose d'autres façons de traduire le terme, avec une justification pour " +
      "chacune. Vous cliquez sur « Utiliser » pour reprendre une proposition dans le champ " +
      "« Forme cible » : rien n'est enregistré sans votre validation.",
    warning:
      "Chaque proposition est un appel au modèle de langue (coût très faible), et l'appel est " +
      "journalisé comme toute autre opération.",
  },
  "bible.alias": {
    title: "Alias",
    group: "bible",
    plain:
      "Les autres graphies d'un même nom trouvées dans le texte (« le Vieux Zhang », " +
      "« Zhang Wei », « l Patriarche »). L'application s'en sert pour reconnaître le personnage " +
      "partout, même si le texte écrit son nom autrement.",
  },
  "bible.facts": {
    title: "Faits (repères de personnage)",
    group: "bible",
    plain:
      "Les informations sur un personnage qui ne sont connues du lecteur qu'à partir d'un " +
      "certain chapitre (il change de nom, il perd un bras, il révèle son identité…). " +
      "L'application n'en montre que ce qui est déjà révélé dans le texte au moment de traduire.",
  },
  "bible.address": {
    title: "Matrice d'appel (tutoiement / vouvoiement)",
    group: "bible",
    plain:
      "Pour chaque couple de personnages, la façon dont ils s'adressent la parole : " +
      "« tu » ou « vous ». On peut fixer des règles différentes selon les chapitres " +
      "(par exemple avant et après une dispute).",
  },
  "bible.relations": {
    title: "Relations",
    group: "bible",
    plain:
      "Les liens entre personnages ou entre entités (« père de », « antagoniste de », " +
      "« membre de »), avec les passages du texte qui les prouvent. Ces relations sont datées : " +
      "une relation qui évolue dans le temps est ajoutée, pas réécrite.",
  },
  "bible.style": {
    group: "bible",
    title: "Guide de style",
    plain:
      "Les consignes de rédaction de la traduction : ton, registre, temps verbaux, traitement " +
      "des dialogues, de la poésie, des mots difficiles. Elles sont transmises au traducteur " +
      "et utilisées par le correcteur pour noter le style.",
  },
  "bible.history": {
    title: "Historique et différences",
    group: "bible",
    plain:
      "Toutes les versions successives d'une décision, avec l'auteur et la date. Les différences " +
      "entre deux versions sont affichées ligne par ligne (« v3 : Qing → v4 : Qing-Feng »). " +
      "Rien n'est jamais écrasé.",
  },

  // ------------------------------------------------------------ relecture
  review: {
    title: "La relecture",
    group: "review",
    plain:
      "La relecture affiche chaque paragraphe du texte source à côté de sa traduction, avec " +
      "les résultats des contrôles automatiques. C'est l'endroit où vous corrigez à la main " +
      "ce qui cloche.",
    related: ["review.qa", "review.edit", "review.accept", "review.flag"],
  },
  "review.source": {
    title: "Colonne « Source »",
    group: "review",
    plain: "Le paragraphe original, dans la langue du livre. Cette colonne n'est jamais modifiée.",
  },
  "review.translation": {
    title: "Colonne « Traduction »",
    group: "review",
    plain:
      "La traduction proposée, avec sa provenance : numéro de tentative, modèle qui l'a " +
      "produite, et état (retenue ou signalée).",
  },
  "review.attempt": {
    title: "Tentative (attempt)",
    group: "review",
    plain:
      "Numéro de version de la traduction du paragraphe. La tentative 1 est celle produite " +
      "automatiquement ; une tentative 2 est une re-traduction ; une tentative 3 peut être votre " +
      "correction manuelle. Les anciennes versions restent consultables.",
  },
  "review.qa": {
    title: "Contrôles (QA)",
    group: "review",
    plain:
      "Les vérifications automatiques passées sur le paragraphe : nombres conservés, noms " +
      "conformes à la bible, aucun caractère étranger oublié, longueur cohérente, pas de " +
      "répétition. S'y ajoute éventuellement le verdict du correcteur automatique et sa note.",
    technical: "Grille MQM : exactitude, terminologie, fluidité, style.",
    related: ["term.qa", "term.judge", "term.mqm"],
  },
  "review.edit": {
    title: "Éditer (correction manuelle)",
    group: "review",
    plain:
      "Corrigez le texte de la traduction et enregistrez. Votre version est conservée comme " +
      "une nouvelle tentative, à côté des versions précédentes, avec votre nom et la date. " +
      "Rien n'est perdu.",
  },
  "review.retranslate": {
    title: "Re-traduire",
    group: "review",
    plain:
      "Demander une nouvelle traduction automatique de ce paragraphe, en tenant compte du " +
      "vocabulaire actuel et du contexte. La version précédente reste consultable.",
    warning: "Cet appel consomme du budget (un nouveau passage par le modèle de langue).",
  },
  "review.accept": {
    title: "Accepter",
    group: "review",
    plain:
      "Marquer ce paragraphe comme bon : il n'est plus signalé et sert de référence " +
      "lors des contrôles de cohérence.",
  },
  "review.flag": {
    title: "Signaler",
    group: "review",
    plain:
      "Marquer ce paragraphe comme douteux : il reste visible dans la liste des signalements " +
      "pour une relecture ultérieure. C'est un repère de travail, pas une erreur.",
  },

  // ------------------------------------------------------------ audit
  audit: {
    title: "L'audit de cohérence",
    group: "review",
    plain:
      "L'audit compare l'œuvre entière pour repérer les incohérences de traduction : " +
      "un nom qui change de forme, un tutoiement qui devient un vouvoiement, un terme " +
      "traduit de deux façons, un personnage mentionné sans décision de vocabulaire.",
  },
  "audit.findings": {
    title: "Signalements",
    group: "review",
    plain:
      "La liste des anomalies repérées, avec le passage concerné. Corrigez-les à la source, " +
      "c'est-à-dire dans la bible : la correction se répercutera sur tout le livre.",
    related: ["bible.invalidate"],
  },
  "audit.invalidate": {
    title: "Invalider les traductions dépendantes",
    group: "review",
    plain:
      "Marquer comme « à refaire » toutes les traductions qui ne sont plus conformes à la " +
      "bible. À utiliser après avoir corrigé le vocabulaire : les passages concernés seront " +
      "retraduits au prochain lancement de la traduction.",
    related: ["term.stale"],
  },
  "audit.costs": {
    title: "Coûts des appels au modèle",
    group: "system",
    plain:
      "Le montant dépensé, détaillé par rôle (analyse, traduction, correction…). Utile pour " +
      "savoir quelle étape est la plus coûteuse et ajuster en conséquence.",
    related: ["term.budget", "term.llm"],
  },
  "audit.config": {
    title: "Configuration du modèle de langue",
    group: "system",
    plain:
      "Le service de traduction automatique utilisé, ses rôles et son état. Le bouton " +
      "« Tester » envoie un message minimal pour vérifier que tout fonctionne. " +
      "La configuration elle-même se règle dans les fichiers du serveur, pas ici.",
  },

  // ------------------------------------------------------------ évaluation
  "eval.bench": {
    title: "Banc d'essai",
    group: "evaluation",
    plain:
      "Il traduit un échantillon de chapitres et en tire le coût, la durée et le nombre " +
      "d'appels estimés pour l'œuvre entière. C'est le moyen de vérifier un projet avant de " +
      "le lancer en entier.",
    related: ["eval.sample", "eval.probe", "eval.witness"],
  },
  "eval.sample": {
    title: "Chapitres testés (taille de l'échantillon)",
    group: "evaluation",
    plain:
      "Combien de chapitres sont traduits pendant l'essai. Plus c'est élevé, plus l'estimation " +
      "est fiable — et plus l'essai coûte cher. Une dizaine de chapitres donne déjà un ordre de grandeur.",
  },
  "eval.probe": {
    title: "Sondes de contamination",
    group: "evaluation",
    plain:
      "Un test de « triche » : on vérifie si le modèle se souvient déjà de l'œuvre (certains " +
      "livres célèbres figurent dans ses données d'entraînement). Si c'est le cas, le modèle " +
      "pourrait « traduire » de mémoire plutôt que vraiment traduire — le résultat serait flatteur " +
      "mais sans valeur.",
    related: ["eval.witness"],
  },
  "eval.witness": {
    title: "Œuvre témoin (peu diffusée)",
    group: "evaluation",
    plain:
      "À cocher si l'œuvre est peu connue. Dans ce cas, les mesures sont plus fiables, car le " +
      "modèle ne peut pas connaître le texte d'avance. Recommandé pour au moins une pièce du projet.",
  },
  "eval.contamination": {
    title: "Contamination",
    group: "evaluation",
    plain:
      "Le résultat du test de triche : le nombre de sondes, la « chute » de qualité quand on " +
      "remplace un passage, et le score de reconstitution. Un score de reconstitution élevé " +
      "signale que le modèle connaissait déjà l'œuvre.",
  },
  "eval.calibration": {
    title: "Calibration du correcteur",
    group: "evaluation",
    plain:
      "On compare les verdicts du correcteur automatique à des jugements humains sur un même " +
      "échantillon, pour vérifier qu'ils sont d'accord. L'outil calcule le seuil de note à " +
      "partir duquel un paragraphe doit être signalé.",
    technical:
      "L'accord se mesure par le taux de concordance et le kappa de Cohen ; le seuil opérationnel " +
      "est ajusté à la main (le recalibrage reste une décision humaine).",
    related: ["eval.kappa"],
  },
  "eval.kappa": {
    title: "Kappa (accord entre jugements)",
    group: "evaluation",
    plain:
      "Une mesure comprise entre −1 et 1 qui dit si deux jugements (ici l'humain et la " +
      "machine) tombent d'accord au-delà du hasard. Au-dessus de 0,6, l'accord est considéré comme bon.",
  },

  // ------------------------------------------------------------ export
  "export.epub": {
    title: "Fichier EPUB",
    group: "general",
    plain:
      "Le livre final, au format EPUB : il s'ouvre sur une liseuse (Kindle, Kobo, application de lecture) " +
      "et sur tous les lecteurs. La mise en page respecte les usages de la langue cible " +
      "(espaces insécables, guillemets français, etc.).",
    related: ["term.epub"],
  },
  "export.jsonl": {
    title: "Fichier JSONL (bilingue)",
    group: "general",
    plain:
      "Un fichier texte avec une ligne par paragraphe, contenant le texte original et sa " +
      "traduction. Utile pour vérifier la traduction, la réutiliser dans un autre outil ou " +
      "la comparer ligne à ligne.",
    technical: "Format « JSON Lines » : un objet JSON par ligne, lisible par tout tableur.",
    related: ["term.jsonl"],
  },
  "export.glossary": {
    title: "Glossaire en annexe",
    group: "general",
    plain:
      "Ajouter à la fin du livre la liste des termes retenus (nom d'origine → traduction). " +
      "Pratique pour un lecteur, inutile si le livre doit rester épuré : la case reste donc décochée par défaut.",
  },
  "export.outputDir": {
    title: "Répertoire de sortie",
    group: "general",
    plain:
      "Le sous-dossier où déposer les fichiers exportés, dans l'espace de stockage de " +
      "l'application. Laissez vide pour utiliser le dossier par défaut (« export »).",
  },

  // ------------------------------------------------------------ provenance
  "prov.runs": {
    title: "Manifestes de run",
    group: "system",
    plain:
      "Pour chaque exécution complète, la liste de ce qui a été utilisé : les modèles, la " +
      "version des consignes, la version du vocabulaire, la configuration et le commit du code. " +
      "Cela permet de reproduire exactement un résultat.",
  },
  "prov.calls": {
    title: "Journal des appels",
    group: "system",
    plain:
      "La liste de tous les appels au modèle de langue : rôle, modèle, nombre de mots traités, " +
      "coût, durée, état. C'est la source des chiffres de coût affichés ailleurs.",
    related: ["audit.costs"],
  },
  "prov.payload": {
    title: "Brouillon brut",
    group: "system",
    plain:
      "Ce que le modèle a renvoyé exactement, avant traitement. Utile pour comprendre un " +
      "échec ou vérifier qu'une traduction a bien été produite par le modèle et non recopiée.",
  },

  // ------------------------------------------------------------ système
  "sys.health": {
    title: "Santé des services",
    group: "system",
    plain:
      "Un contrôle rapide que la base de données, l'orchestrateur et le service de traduction " +
      "répondent correctement. « Hors service » signale un problème d'infrastructure, pas de contenu.",
  },
  "sys.budget": {
    title: "Budget de traduction",
    group: "system",
    plain:
      "Le plafond de dépense et le montant déjà consommé. L'application se met d'elle-même en " +
      "pause à 90 % du plafond et s'arrête à 100 % : aucune étape ne peut plus consommer au-delà. " +
      "Les boutons Pause / Reprendre / Arrêter pilotent ce comportement manuellement.",
    related: ["term.budget"],
  },
  "sys.sessions": {
    title: "Sessions ouvertes",
    group: "system",
    plain:
      "La liste des connexions ouvertes à votre compte, avec la date et l'adresse. Révoquer " +
      "une session déconnecte immédiatement l'appareil concerné.",
  },
  "users.intro": {
    title: "Gestion des comptes",
    group: "system",
    plain:
      "Création des accès de l'équipe, attribution des rôles, désactivation d'un compte, " +
      "réinitialisation d'un mot de passe et révocation des sessions. Réservé aux administrateurs.",
  },
  "users.reset": {
    title: "Réinitialiser un mot de passe",
    group: "system",
    plain:
      "Définir un nouveau mot de passe pour un compte. L'utilisateur sera invité à le changer " +
      "à sa prochaine connexion, et toutes ses sessions seront fermées.",
  },
  "users.revoke": {
    title: "Révoquer les sessions",
    group: "system",
    plain:
      "Fermer toutes les connexions ouvertes d'un compte : la personne devra se reconnecter.",
  },

  // ------------------------------------------------------------ glossaire
  "options.advanced": {
    title: "Options avancées",
    group: "general",
    plain:
      "Ces réglages modifient le comportement d'une étape (vitesse, chapters ciblés, mode " +
      "d'exécution). Ils sont facultatifs : sans rien changer, l'application utilise les " +
      "réglages par défaut, qui conviennent à la plupart des projets.",
  },
  "faq.cost": {
    title: "Combien ça coûte ?",
    group: "faq",
    plain:
      "Le coût dépend du volume de texte et du modèle utilisé. La façon la plus sûre de le " +
      "savoir : lancer un banc d'essai sur dix chapitres, lire l'estimation affichée, puis " +
      "ajuster le budget. Le compteur de dépense de l'en-tête indique en permanence ce qui a " +
      "été dépensé.",
    related: ["stage.bench", "sys.budget"],
  },
  "faq.interrupt": {
    title: "Puis-je arrêter et reprendre plus tard ?",
    group: "faq",
    plain:
      "Oui. Une étape peut être mise en pause ou arrêtée à tout moment : le travail déjà fait " +
      "et déjà payé est conservé, et la reprise ne traduit jamais deux fois le même passage. " +
      "Vous pouvez aussi fermer le navigateur et revenir plus tard.",
    related: ["job.pause", "job.resume", "term.idempotence"],
  },
  "faq.mistake": {
    title: "Que se passe-t-il si je me trompe ?",
    group: "faq",
    plain:
      "Rien n'est jamais perdu ni écrasé. Une correction dans le vocabulaire crée une nouvelle " +
      "version et l'ancienne reste dans l'historique ; une traduction corrigée à la main garde " +
      "les versions précédentes. Le journal des actions indique qui a fait quoi et quand.",
    related: ["bible.history", "review.edit"],
  },
  "faq.privacy": {
    title: "Que voit le modèle de langue ?",
    group: "faq",
    plain:
      "Le modèle reçoit le texte à traduire et le contexte nécessaire (vocabulaire, résumés " +
      "des chapitres voisins). Il ne reçoit ni votre compte, ni vos identifiants, ni le reste de " +
      "votre vie. Chaque appel est journalisé : modèle utilisé, volume de texte, coût, durée.",
    related: ["prov.calls", "term.llm"],
  },
  "faq.order": {
    title: "Dans quel ordre lancer les étapes ?",
    group: "faq",
    plain:
      "Toujours le même : importer, préparer le vocabulaire, traduire, contrôler, exporter. " +
      "L'application indique sur la fiche de l'œuvre ce qu'il reste à faire, et refuse les " +
      "étapes dans le désordre quand cela n'aurait pas de sens.",
    related: ["pipeline"],
  },

  // ------------------------------------------------------------ glossaire
  "term.bible": {
    title: "Bible",
    group: "glossary",
    plain:
      "Le tableau de correspondance entre l'original et la traduction (personnages, lieux, " +
      "termes). On l'appelle « bible » parce qu'elle fait référence dans tout le projet.",
  },
  "term.segment": {
    title: "Segment",
    group: "glossary",
    plain: "Un morceau de texte, généralement un paragraphe : c'est l'unité traduite et vérifiée.",
  },
  "term.chapter": {
    title: "Chapitre",
    group: "glossary",
    plain: "Une division du livre repérée dans le fichier source. L'ordre et la numérotation sont vérifiés à l'import.",
  },
  "term.arc": {
    title: "Arc",
    group: "glossary",
    plain:
      "Un groupe de chapitres (une grande partie de l'histoire). L'arc sert d'unité de " +
      "travail pour la traduction : les chapitres d'un même arc sont traduits en parallèle.",
  },
  "term.stale": {
    title: "« À refaire » (stale)",
    group: "glossary",
    plain:
      "Une traduction qui ne correspond plus au vocabulaire actuel et doit être refaite. " +
      "Ces passages sont repris en priorité au prochain lancement de la traduction.",
  },
  "term.flag": {
    title: "Signalé (flagged)",
    group: "glossary",
    plain: "Un paragraphe que le contrôle automatique (ou vous) a marqué comme douteux.",
  },
  "term.attempt": {
    title: "Tentative",
    group: "glossary",
    plain: "Une version de la traduction d'un segment. Chaque nouvelle version porte un numéro croissant.",
  },
  "term.qa": {
    title: "Contrôles automatiques (QA)",
    group: "glossary",
    plain:
      "La liste de vérifications passées sur chaque paragraphe : nombres, noms, caractères " +
      "étrangers, longueur, répétitions, ponctuation des dialogues.",
  },
  "term.judge": {
    title: "Correcteur (juge)",
    group: "glossary",
    plain:
      "Un second modèle de langue, d'une famille différente du traducteur, qui relit la " +
      "traduction et la note sur quatre axes : exactitude, terminologie, fluidité, style.",
  },
  "term.mqm": {
    title: "Grille MQM",
    group: "glossary",
    plain:
      "Une grille de notation standardisée utilisée par les correcteurs : chaque problème est " +
      "classé par type et par gravité, ce qui rend les notes comparables d'un projet à l'autre.",
  },
  "term.llm": {
    title: "Modèle de langue (LLM)",
    group: "glossary",
    plain:
      "Le moteur de traduction automatique. Il est hébergé à l'extérieur de l'application ; " +
      "seuls vos textes et le contexte nécessaire lui sont transmis, à chaque appel.",
  },
  "term.idempotence": {
    title: "Idempotence",
    group: "glossary",
    plain:
      "Le fait qu'une opération relancée ne fasse pas de doublon. Relancer une étape ne " +
      "traduit jamais deux fois le même paragraphe et ne paie jamais deux fois le même appel.",
  },
  "term.hash": {
    title: "Empreinte (hash)",
    group: "glossary",
    plain:
      "Une signature calculée à partir du texte, du vocabulaire et de la version des consignes. " +
      "Si l'empreinte change, la traduction est considérée comme obsolète.",
  },
  "term.temporal": {
    title: "Mode durable (Temporal)",
    group: "glossary",
    plain:
      "Un mode d'exécution qui survit à un redémarrage du serveur : la traduction reprend " +
      "automatiquement là où elle s'était arrêtée, sans perte ni doublon.",
  },
  "term.artifact": {
    title: "Fichier produit (artefact)",
    group: "glossary",
    plain: "Un fichier généré par l'application (EPUB, JSONL, export du coût) stocké dans l'espace de l'application.",
  },
  "term.prompt": {
    title: "Consigne (prompt)",
    group: "glossary",
    plain:
      "Le texte qui explique au modèle comment traduire. Il est versionné : chaque version " +
      "change les résultats, donc elle est notée dans l'historique.",
  },
  "term.jsonl": {
    title: "JSONL",
    group: "glossary",
    plain: "Un format de fichier texte contenant un objet JSON par ligne (utilisé pour le fichier bilingue).",
  },
  "term.epub": {
    title: "EPUB",
    group: "glossary",
    plain: "Le format standard des livres électroniques, lisible sur la plupart des liseuses et des logiciels.",
  },
  "term.regex": {
    title: "Expression régulière",
    group: "glossary",
    plain:
      "Un motif qui décrit la forme d'un texte, utilisé ici pour repérer les lignes de titre " +
      "de chapitre. C'est un outil technique : l'assistant de découpage peut le proposer pour vous.",
  },
  "term.kappa": {
    title: "Kappa",
    group: "glossary",
    plain:
      "Mesure d'accord entre deux jugements (humain et automatique), indépendante du hasard. " +
      "Va de −1 (désaccord total) à 1 (accord parfait).",
  },
  "term.concurrency": {
    title: "Traitements en parallèle",
    group: "glossary",
    plain:
      "Combien de chapitres sont traduits en même temps. Plus c'est élevé, plus c'est rapide, " +
      "mais plus c'est coûteux en appels simultanés (certains fournisseurs limitent cela).",
  },
  "term.budget": {
    title: "Budget",
    group: "glossary",
    plain:
      "Le plafond de dépense en euros, avec arrêt automatique. Fixé par le responsable du déploiement.",
  },
  "term.commit": {
    title: "Version du code",
    group: "glossary",
    plain: "L'identifiant de la version du programme utilisée pour une exécution (pour pouvoir la reproduire).",
  },
};

/** Libellés d'interface : formulation simple ou formulation technique. */
export interface LabelPair {
  /** Formulation en langage courant (mode guidé). */
  simple: string;
  /** Formulation technique (mode complet). */
  tech: string;
}

export const LABELS = {
  "nav.dashboard": { simple: "Mes œuvres", tech: "Tableau de bord" },
  "nav.import": { simple: "Ajouter un livre", tech: "Importer" },
  "nav.guide": { simple: "Guide & aide", tech: "Guide" },
  "nav.system": { simple: "Système", tech: "Système" },
  "nav.users": { simple: "Comptes", tech: "Comptes" },

  "stage.ingest": { simple: "1. Importer le texte", tech: "Ingestion" },
  "stage.prepass": { simple: "2. Préparer le vocabulaire", tech: "Pré-passe" },
  "stage.translate": { simple: "3. Traduire", tech: "Traduction" },
  "stage.audit": { simple: "4. Contrôler la cohérence", tech: "Audit" },
  "stage.bench": { simple: "5. Mesurer le projet", tech: "Banc d'essai" },
  "stage.export": { simple: "6. Exporter le livre", tech: "Export" },

  "status.none": { simple: "pas encore lancée", tech: "non lancée" },
  "status.pending": { simple: "en attente", tech: "en attente" },
  "status.running": { simple: "en cours", tech: "en cours" },
  "status.paused": { simple: "en pause", tech: "en pause" },
  "status.done": { simple: "terminée", tech: "terminée" },
  "status.failed": { simple: "échec", tech: "échec" },
  "status.canceled": { simple: "arrêtée", tech: "arrêtée" },

  "chapter.ingested": { simple: "importés", tech: "ingérés" },
  "chapter.translated": { simple: "traduits", tech: "traduits" },
  "chapter.flagged": { simple: "signalés", tech: "signalés" },
  "chapter.stale": { simple: "à refaire", tech: "à re-traduire" },

  "role.reader": { simple: "Lecteur", tech: "reader" },
  "role.editor": { simple: "Éditeur", tech: "editor" },
  "role.admin": { simple: "Administrateur", tech: "admin" },

  "btn.launch": { simple: "Lancer", tech: "Lancer" },
  "btn.rerun": { simple: "Refaire", tech: "Relancer" },
  "btn.pause": { simple: "Mettre en pause", tech: "Pause" },
  "btn.resume": { simple: "Reprendre", tech: "Reprise" },
  "btn.stop": { simple: "Arrêter", tech: "Arrêter" },
  "btn.edit": { simple: "Corriger", tech: "Éditer" },
  "btn.retranslate": { simple: "Retraduire", tech: "Re-traduire" },
  "btn.accept": { simple: "Valider", tech: "Accepter" },
  "btn.flag": { simple: "À revoir", tech: "Flaguer" },
  "btn.export": { simple: "Télécharger", tech: "Télécharger" },

  "col.work": { simple: "Livre", tech: "Œuvre" },
  "col.languages": { simple: "Langues", tech: "Langues" },
  "col.chapters": { simple: "Chapitres", tech: "Chapitres" },
  "col.bible": { simple: "Vocabulaire", tech: "Bible" },
  "col.cost": { simple: "Dépense", tech: "Coût LLM" },
  "col.jobs": { simple: "Tâches en cours", tech: "Jobs actifs" },
  "col.status": { simple: "État", tech: "Statut" },
  "col.action": { simple: "Actions", tech: "Actions" },
  "col.source": { simple: "Texte original", tech: "Source" },
  "col.translation": { simple: "Traduction", tech: "Traduction" },
  "col.qa": { simple: "Contrôles", tech: "QA" },

  "hud.budget": { simple: "Dépense", tech: "budget" },
  "hud.steps": { simple: "Étapes", tech: "Étapes" },
  "hud.history": { simple: "Historique des tâches", tech: "Historique des jobs" },
  "hud.options": { simple: "Options avancées", tech: "Options avancées" },

  "type.character": { simple: "Personnage", tech: "character" },
  "type.place": { simple: "Lieu", tech: "place" },
  "type.faction": { simple: "Groupe", tech: "faction" },
  "type.item": { simple: "Objet", tech: "item" },
  "type.technique": { simple: "Technique", tech: "technique" },
  "type.title": { simple: "Titre", tech: "title" },
} as const satisfies Record<string, LabelPair>;

export type LabelKey = keyof typeof LABELS;

export const HELP_GROUPS: { key: NonNullable<HelpTopic["group"]>; label: string; intro: string }[] = [
  {
    key: "general",
    label: "Premiers pas",
    intro:
      "Les bases : à quoi sert l'application, comment se déplacer, qui peut faire quoi.",
  },
  {
    key: "pipeline",
    label: "Le parcours d'une œuvre",
    intro: "Les six étapes, dans l'ordre, et ce que chacune permet de faire.",
  },
  {
    key: "bible",
    label: "Le vocabulaire de l'œuvre",
    intro: "Comment fixer les noms et les termes, et ce qui se passe quand on les change.",
  },
  {
    key: "review",
    label: "Relecture et audit",
    intro: "Corriger les traductions et repérer les incohérences.",
  },
  {
    key: "evaluation",
    label: "Mesurer avant de lancer",
    intro: "Estimer le coût, la durée et la fiabilité d'un projet.",
  },
  {
    key: "system",
    label: "Suivi, coût et comptes",
    intro: "Budget, historique, provenance et gestion des accès.",
  },
  {
    key: "faq",
    label: "Questions fréquentes",
    intro: "Les questions que l'on se pose avant de lancer un premier projet.",
  },
  {
    key: "glossary",
    label: "Glossaire",
    intro: "Le sens de chaque mot technique employé dans l'application.",
  },
];
