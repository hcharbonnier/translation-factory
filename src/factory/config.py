"""Configuration de l'application (pydantic-settings, préfixe FACTORY_)."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from factory.ingestion.cleaner import PARATEXT_REPEAT_RATIO_DEFAULT
from factory.qa.judge import (
    JUDGE_DISAGREEMENT_REJUDGE_DEFAULT,
    JUDGE_PASSES_DEFAULT,
    JUDGE_PASSES_MAX,
    JUDGE_PASSES_REINFORCED,
)


class Settings(BaseSettings):
    # `populate_by_name` : les champs à `validation_alias` restent constructibles
    # par nom de champ en plus de leur variable d'environ documentée.
    # `env_ignore_empty` : une variable vide (`VAR=`) vaut variable absente —
    # les blocs de transition qui propagent des variables optionnelles ne
    # doivent pas casser le parsing (ex. `FACTORY_BUDGET_USD=`).
    model_config = SettingsConfigDict(
        env_prefix="FACTORY_",
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
        env_ignore_empty=True,
    )

    db_url: str = "postgresql+psycopg://factory:factory@localhost:5432/factory"
    # Clé maîtresse de chiffrement des clés API (`llm/secrets.py`, D-M3) :
    # exception assumée au déplacement `.env` → admin (D-M23) — la clé de
    # chiffrement ne peut pas vivre dans la base qu'elle protège. Hors dépôt.
    secret_key: str = ""
    temporal_address: str = "localhost:7233"

    llm_base_url: str = "http://localhost:4000/v1"
    llm_api_key: str = ""
    # Plafond de requêtes concurrentes vers le backend LLM : 0 = illimité.
    # Les appels en excès patientent dans une file (sémaphore FIFO) avant émission.
    llm_max_concurrency: Annotated[int, Field(ge=0)] = 0
    # Débit maximal d'émissions LLM par seconde et par backend : 0 = illimité.
    # Intervalle minimal **strict** entre deux émissions d'un même seau (pas de
    # rafale), partagé par toutes les passerelles d'un processus (worker
    # Temporal, gestionnaire de jobs). Un backend peut surcharger ce défaut
    # (`llm_backends.rate_limit_per_second`). Chaque tentative de retry
    # applicatif franchit cette porte (D-M25 revise).
    llm_rate_limit_per_second: Annotated[
        float, Field(ge=0, allow_inf_nan=False)
    ] = 1.0
    # Parallélisme des unités LLM indépendantes d'une phase (fan-out interne :
    # lots de relecture, passes du juge, validations de variantes, pliages
    # d'arcs). Plafond PAR phase : chaque unité ouvre sa session DB — pointe ≈
    # `arc_concurrency × (1 + valeur)` côté traduction pour une valeur positive
    # (pool : `db.engine`) ; le plafond global de requêtes en vol vers le
    # backend reste `llm_max_concurrency`. 0 = illimité : toutes les unités
    # indépendantes démarrent, bornées par le nombre d'items,
    # `llm_max_concurrency` et le débit. Distinct de `llm_max_concurrency` :
    # l'un plafonne, l'autre lance (voir `factory.llm.parallel`).
    llm_phase_concurrency: Annotated[int, Field(ge=0)] = 4
    # Timeout maximal d'un appel LLM en secondes : borne read/write/pool du client
    # HTTP (la connexion reste bornée à 10 s, voir `httpx.Timeout` dans la passerelle).
    # Levier de transport, hors identité des appels (invariant 6) : sa modification
    # n'invalide aucune traduction. 600 s par défaut : aligné sur le `request_timeout`
    # des proxys OpenAI-compatibles courants ; en non-streaming la réponse n'arrive
    # qu'à la fin de la
    # génération, la borne doit donc couvrir les fenêtres les plus lentes.
    llm_timeout: Annotated[float, Field(gt=0)] = 600.0
    # Retries applicatifs (revision D-M25, 05/12/2026) : le SDK est emis avec
    # `num_retries=0` et la passerelle porte l'unique couche de retry. Chaque
    # tentative acquiert la porte de debit juste avant son emission.
    # `llm_max_attempts` borne les essais d'un appel logique (1 = aucun retry).
    llm_max_attempts: Annotated[int, Field(ge=1, le=15)] = 3
    # Delai de base du backoff exponentiel entre deux tentatives (secondes).
    llm_retry_base_delay_s: Annotated[
        float, Field(ge=0.0, allow_inf_nan=False)
    ] = 1.0
    # Plafond du backoff (secondes), jitter et `Retry-After` compris.
    llm_retry_max_delay_s: Annotated[
        float, Field(ge=0.0, allow_inf_nan=False)
    ] = 30.0

    # Politique de collecte des donnees OpenRouter, par requete : `deny`
    # (defaut, decision operateur du 02/12/2026) ou `allow` ; `None` n'envoie
    # rien. Ajoute `provider.data_collection` au corps, uniquement pour un
    # backend dont l'hote est OpenRouter. Le reglage est en base (D-M26).
    llm_data_collection: Literal["deny", "allow"] | None = "deny"
    # Zero data retention OpenRouter, par requete : `True` (defaut, decision
    # operateur du 02/12/2026) ajoute `provider.zdr: true` au corps, uniquement
    # pour un backend dont l'hote est OpenRouter. `False` n'envoie rien.
    llm_zdr: bool = True
    # Journal de debug des appels LLM : off par defaut. Active, chaque appel
    # persiste dans `llm_calls` la requete envoyee, la reponse (ou le texte
    # d'erreur), leurs tailles UTF-8 et les leviers de raisonnement utilises.
    # Debug uniquement : croissance de stockage et conservation de contenu
    # potentiellement sensible (prompts, texte genere). La valeur est lue a la
    # construction de la passerelle (prochain job/activite), sans redemarrage.
    llm_debug_payloads: bool = False

    budget_usd: float = 100.0
    # Plafond optionnel en tokens (entree + sortie) par run : `None` = desactive
    # (comportement historique). Utile quand un modele hors carte de cout du SDK
    # est compte a 0 $ et que `budget_usd` ne peut donc jamais se declencher.
    budget_token_cap: int | None = Field(default=None, ge=1)
    arc_concurrency: int = 2

    # Seconde chance sur les segments flaggés (décision de conception,
    # `docs/rapport.md` §6) : gate A/B, **off par défaut**. Le mécanisme ne
    # s'active que si ce réglage est posé (`FACTORY_SECOND_CHANCE=1`) **et** que
    # le rôle `second_chance_translator` est assigné dans la webui —
    # objectif : ablation mesurable (taux de flaggés résolus sans humain, coût
    # par segment accepté) avant toute activation par défaut.
    second_chance: bool = False
    # Gain minimal exigé pour remplacer un texte déjà publié à verdict identique.
    # Seuil fixé avant mesure le 26/10/2026 (plan qualité A-6) ; toute modification
    # change le protocole de comparaison et doit être tracée comme telle.
    second_chance_min_gain: Annotated[float, Field(ge=0.0, le=1.0)] = 0.05

    # Boucle d'audit fermée (G-1, invariant 8) : nombre maximal de rondes
    # audit → invalidation ciblée → re-traduction → ré-audit. **Pré-enregistré
    # à 2** (plan §6.3) ; 0 désactive la boucle de correction (l'audit
    # stylistique G-2 reste actif). La boucle s'arrête aussi dès que les écarts
    # `blocking` ne baissent plus.
    audit_max_rounds: Annotated[int, Field(ge=0, le=10)] = 2

    # --- G-2 : audit de dérive stylistique (seuils pré-enregistrés §6.3) -----
    # z-score borné (|z| <= 3) au-delà duquel un arc dérive ; nombre minimal
    # d'arcs mesurés pour que la dispersion soit interprétable.
    style_drift_z: Annotated[float, Field(ge=1.0, le=6.0)] = 2.5
    style_drift_min_arcs: Annotated[int, Field(ge=2, le=20)] = 3
    # Étage LLM échantillonné (rôle `analyst`) : frontières d'arcs auditées,
    # segments de chaque côté, longueur minimale d'un extrait. `max_pairs=0`
    # ou `enabled=False` coupe l'étage LLM (l'étage déterministe reste actif).
    style_audit_enabled: bool = True
    style_audit_max_pairs: Annotated[int, Field(ge=0, le=50)] = 8
    style_audit_segments: Annotated[int, Field(ge=1, le=10)] = 3
    style_audit_min_chars: Annotated[int, Field(ge=0, le=5000)] = 200

    # Revue de nomenclature à couverture complète (plan nommage N3) : borne de
    # coût optionnelle — les décisions sont relues par fréquence décroissante
    # jusqu'à cette borne ; défaut illimité (plus de plafond implicite de 200).
    review_max_decisions: int | None = Field(default=None, ge=1)
    # Seuil de routage par confiance (plan nommage N3, D-N6) : une décision
    # éditoriale (`namer`) dont la confiance déclarée est strictement inférieure
    # passe au conseil même si le relecteur est d'accord. Seuil **fixé avant
    # mesure** (27/10/2026) ; toute révision après mesure doit être tracée
    # comme un changement de protocole (plan nommage §6).
    naming_confidence_threshold: Annotated[float, Field(ge=0.0, le=1.0)] = 0.6

    # Juge multi-pass (C2.1) : passes indépendantes agrégées (majorité des
    # issues, score médian). Source unique des décomptes : les constantes de
    # `qa.judge` (`JUDGE_PASSES_DEFAULT` / `JUDGE_PASSES_REINFORCED`), importées
    # ici comme défauts. Le mode renforcé s'applique aux fenêtres à enjeu
    # (signal de difficulté C2.2 ou risques de scène) ; le plafond
    # `JUDGE_PASSES_MAX` (amorces distinctes, une par passe) est partagé avec
    # le registre `SETTING_SCHEMAS` — jamais deux bornes divergentes.
    judge_passes: Annotated[int, Field(ge=1, le=JUDGE_PASSES_MAX)] = JUDGE_PASSES_DEFAULT
    judge_passes_reinforced: Annotated[int, Field(ge=1, le=JUDGE_PASSES_MAX)] = JUDGE_PASSES_REINFORCED
    # Re-juge renforcé sur désaccord inter-passes (B-6) : fraction de passes en
    # désaccord sur la présence d'un défaut `major+` à partir de laquelle un
    # verdict `flagged` n'est publié qu'après re-juge en mode renforcé
    # (`judge_passes_reinforced`). **Fixé avant mesure** le 29/10/2026
    # (`qa.judge.JUDGE_DISAGREEMENT_REJUDGE_DEFAULT`, plan §6.3) ; jamais la
    # confiance auto-déclarée du juge (H9 non tranchée). Plafond 0,5 : une
    # dissidence ne peut pas dépasser la moitié des passes.
    judge_disagreement_rejudge: Annotated[float, Field(ge=0.0, le=0.5)] = (
        JUDGE_DISAGREEMENT_REJUDGE_DEFAULT
    )
    # Garde de capacité du juge (B-8, plan §5) : kappa minimal **par paire**
    # mesuré sur jeu annoté ; en dessous, le rôle `judge` n'est pas éligible à
    # porter le routage seul (ses verdicts ne font qu'accepter/flagguer sous
    # contrôle humain). Fixé à 0,6 le 30/10 (κ visé J1), abaissé à 0,35 le
    # 30/10 (D-J5), puis **0,30 (D-J10, 30/10 soir)** : la barre majeure (D-J8)
    # mesure κ test à 0,323 — le seuil qualifie le juge sur la mesure honnête.
    # **Configurable et modifiable** par l'admin (`SETTING_SCHEMAS`, D-M26) ;
    # la mesure reste celle de `evaluation/calibration.capacity_verdict`,
    # jamais réputée.
    judge_kappa_min: Annotated[float, Field(ge=0.0, le=1.0)] = 0.30
    # Seuils de routage et de score QA (plan §2.1) : valeurs **pre-enregistrees**
    # le 27/10/2026, deplacees dans les reglages typés (admin, base) sans
    # changer leur valeur. `qa.routing` les lit par ces champs ; sans reglage
    # disponible, il retombe sur ses constantes historiques (memes valeurs).
    # Poids MQM : critical 25 / major 5 / minor 1 / cosmetic 0.
    mqm_weight_critical: Annotated[float, Field(ge=0.0)] = 25.0
    mqm_weight_major: Annotated[float, Field(ge=0.0)] = 5.0
    mqm_weight_minor: Annotated[float, Field(ge=0.0)] = 1.0
    mqm_weight_cosmetic: Annotated[float, Field(ge=0.0)] = 0.0
    # Densite de points MQM pour 100 unites source a partir de laquelle le
    # score tombe a 0 (recalibrable par `evaluation/calibration.py`).
    mqm_fail_threshold: Annotated[float, Field(gt=0.0)] = 10.0
    # Confiance du juge en dessous de laquelle une fenetre est `flagged`.
    confidence_threshold: Annotated[float, Field(ge=0.0, le=1.0)] = 0.6
    # Nombre de defauts `minor` au-dela duquel une fenetre ou un segment est
    # `flagged`.
    minor_issue_threshold: Annotated[int, Field(ge=0)] = 3

    # Date de fixation des seuils (`ThresholdSet`, plan §2.1) : ISO `AAAA-MM-JJ`.
    # Toute modification d'un seuil doit la **remonter** (la même date avec des
    # valeurs différentes reste détectée par l'empreinte, mais l'historique des
    # jeux de seuils se lit par date). Pré-enregistrée le 27/10/2026 (§6.3).
    thresholds_fixed_at: str = "2026-10-27"

    # Contrôles génériques sans LLM (B-5, `qa/generic.py`) : seuils **fixés
    # avant mesure** (calibration B-8), exposés dans l'écran « Réglages ».
    generic_copy_of_source_ratio: Annotated[float, Field(ge=50.0, le=100.0)] = 90.0
    generic_ngram_min_repeats: Annotated[int, Field(ge=2, le=10)] = 3
    # Identification de langue (`lingua`, extra optionnelle) : inerte tant que
    # le drapeau est fermé — jamais un faux verdict sur une dépendance absente.
    generic_lingua_enabled: bool = False
    # Seuil de confiance de l'identification (0–1) : en dessous, le segment est
    # indéterminé — jamais signalé.
    generic_lingua_min_confidence: Annotated[float, Field(ge=0.0, le=1.0)] = 0.5

    # Paratexte de traducteur/éditeur (E-5b, plan §6.3) : part des chapitres en
    # tête desquels une même ligne courte répétée est du paratexte (repli
    # structurel, cause `repeated-header`). Valeur de départ pré-enregistrée
    # (80 %, 27/10/2026), confirmée par la sonde V-14 (20/20 détecté, 2/20 non).
    paratext_repeat_ratio: Annotated[float, Field(ge=0.0, le=1.0)] = (
        PARATEXT_REPEAT_RATIO_DEFAULT
    )

    # Webui (W1/W5) : cookies de session et durée de vie. `web_cookie_secure=True`
    # par défaut (HTTPS délégué au reverse proxy) ; les navigateurs acceptent
    # `Secure` sur `localhost` en dev.
    web_cookie_secure: bool = True
    web_session_ttl_hours: Annotated[int, Field(ge=1)] = 168

    artifacts_dir: Path = Path("artifacts")
    prompts_dir: Path = Path("prompts")
    # Archivage d'œuvre (W6.4) : copie du fichier source d'une œuvre archivée.
    archive_dir: Path = Path("archive")
    # Bundle d'interface : un fichier JSON par langue (`locales/en.json` est la
    # langue source, l'anglais). Les langues supplémentaires y sont écrites
    # après traduction par le modèle.
    locales_dir: Path = Path("locales")

    log_level: str = "INFO"
    default_target_language: str = "fr"

    @property
    def prompts_version(self) -> str:
        # Version figée des prompts (`prompts/{version}/`). Changer de version
        # change les clés d'idempotence : les résultats des anciennes versions ne
        # sont pas réutilisés (invariant 6) — c'est la voie normale pour éditer
        # un prompt (jamais une édition silencieuse de la version courante).
        # Bascule unique v4 → v5 : `prompts/v5/` recopie `v4/` à l'identique +
        # `namer.md` (rôle namer, plan nommage N2/N9) ; les lots du plan
        # qualité (§6.1) complèteront `v5/` sans nouvelle bascule.
        return "v5"


@lru_cache
def get_settings() -> Settings:
    return Settings()
