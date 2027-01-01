"""
Shared configuration for OntoSage 2.0
Supports both local (Ollama) and cloud (OpenAI) model providers
"""

import logging
import os
from pathlib import Path
from typing import Any, List, Literal, Optional

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings

from shared import saved_settings

try:
    import yaml

    _YAML_AVAILABLE = True
except ImportError:
    _YAML_AVAILABLE = False


# Cosine floor a retrieved chunk must clear, keyed on the MODEL — the floor is a
# property of a model's score distribution, not of the provider. The previous code
# branched on provider and applied 0.50 to anything "local": a value calibrated for
# MiniLM at 384 dimensions, while bge-large at 1024 was the model actually loaded. A
# floor tuned for a model that is not running is worse than no floor, because it
# looks deliberate.
# MEASURED, not assumed. Swept against 377 hand-labelled document-citing answers from the
# golden baseline (148 off-topic / 42 arguable / 187 on-topic) by re-running retrieval only --
# embedder plus Qdrant, no LLM -- and recording each hit's real cosine score:
#
#   floor   off-topic kept   on-topic kept
#   0.45        148/148         187/187     <- filters NOTHING; every hit clears it
#   0.50        139/148         185/187     <- -9 misleading, -2 correct
#   0.55         68/148         153/187     <- SHIPPED: -80 misleading, -34 correct (2.35:1)
#   0.60         13/148          79/187     <- collapses; loses 58% of correct answers
#
# 0.45 was doing no work: it admitted every retrieved passage, which is why all 377 answers
# came from just eleven chunks of five documents and why the grounding guard was being asked
# to do retrieval's job (BUG-218).
#
# 0.55 was held back deliberately while the regression gate could not tell "this answer got
# thinner because a threshold moved" from "this answer broke". CAVEAT-226 fixed that: the
# floor now declares itself as `retrieval_floor` on the evidence record when it suppresses
# every candidate, so the change is attributable rather than a wall of unexplained regressions.
#
# RE-DERIVED before shipping, because the original sweep described a system that no longer
# exists. It was measured pre-routing, when 87% of the corpus reached the capability lane;
# routing moved that to 57.3%, so the floor now acts on a different population. The hand
# labels are per question and transfer unchanged; the population does not. On the 55 labelled
# questions that STILL reach the document lane:
#
#   floor   off-topic kept   on-topic kept   removed off:on
#   0.50         26/27           23/24            1.00:1
#   0.55         14/27           19/24            2.60:1   <- better than it was (2.35:1)
#   0.60          0/27            9/24            1.80:1
#   0.65          0/27            1/24            1.17:1
#
# The routing fix took 11 on-topic and 6 off-topic questions off this lane -- proportionally
# more CORRECT document answers than incorrect ones, because they became data answers. What
# is left is 27 off-topic against 24 on-topic: the document lane, unfiltered, is close to a
# coin flip, and that is the argument for the floor rather than against it.
#
# THE COST IS REAL AND IS NOT HIDDEN: about a quarter of answers that currently cite a
# document become an honest "no relevant passage". Roughly 72% of what disappears was wrong,
# so headline combined coverage falls while the answers behind it get more trustworthy. Any
# report of the coverage number across this change must say so.
MODEL_SCORE_FLOORS = {
    "bge-large": 0.55,
    "bge-base": 0.45,
    "all-minilm": 0.50,
    "minilm": 0.50,
    "text-embedding-3-small": 0.35,
    "text-embedding-3-large": 0.35,
    "text-embedding-ada-002": 0.35,
}
# An unrecognised model under-filters rather than over-filters: showing a weak chunk
# is recoverable, silently hiding the right one is not.
_DEFAULT_SCORE_FLOOR = 0.30

# The width each embedding model actually produces. A model's dimension is a fact
# ABOUT THE MODEL, not a separate thing to configure — but EMBEDDING_MODEL_* and
# EMBEDDING_DIMENSION_* are independent settings, so changing one and forgetting the
# other silently builds every collection at the wrong width. Vectors of different
# widths cannot be compared, so the failure surfaces later as empty search results
# rather than an error. This map lets the model settle the question.
MODEL_DIMENSIONS = {
    "bge-large": 1024,
    "bge-base": 768,
    "bge-small": 384,
    "all-minilm-l6": 384,
    "all-minilm-l12": 384,
    "minilm": 384,
    "all-mpnet-base": 768,
    "text-embedding-3-small": 1536,
    "text-embedding-3-large": 3072,
    "text-embedding-ada-002": 1536,
}


def dimension_for_model(model_name: str) -> Optional[int]:
    """The width ``model_name`` produces, or None when it is not a known model."""
    name = (model_name or "").lower()
    for token, dim in MODEL_DIMENSIONS.items():
        if token in name:
            return dim
    return None


class Settings(BaseSettings):
    """
    Central configuration for all OntoSage services
    """

    # ==================== Model Provider ====================
    MODEL_PROVIDER: Literal["local", "hosted", "cloud", "openai"] = Field(
        default="hosted",
        description=(
            "Where the language model runs: 'hosted' = any service that speaks the OpenAI "
            "protocol (HOSTED_LLM_*), 'local' = Ollama by its own protocol (OLLAMA_*); "
            "'openai' and 'cloud' are older values that still work. docs/MODELS.md"
        ),
    )

    # ==================== LLM Configuration ====================
    # Local (Ollama)
    OLLAMA_BASE_URL: str = Field(
        default="http://localhost:11434",
        description=(
            "Ollama API endpoint. Inside Docker Compose this is overridden to "
            "http://host.docker.internal:11434 to reach a native (host-installed) "
            "Ollama; this default covers running the orchestrator outside Docker."
        ),
    )
    OLLAMA_MODEL: str = Field(
        default="gpt-oss:20b",
        description=(
            "Ollama model name. Default gpt-oss:20b — fully fits a 16GB GPU (100% "
            "on-GPU, fast); larger models (gemma4:26b/31b) spill to CPU on 16GB and "
            "run much slower. Admin-overridable via OLLAMA_MODEL / the AI & Models tab."
        ),
    )

    # Any service that speaks the OpenAI protocol (docs/MODELS.md)
    HOSTED_LLM_BASE_URL: str = Field(
        default="",
        description="Address of the hosted model, OpenAI protocol",
    )
    HOSTED_LLM_API_KEY: str = Field(
        default="",
        description="Key of the hosted model's service",
        repr=False,
    )
    HOSTED_LLM_MODEL: str = Field(
        default="gpt-oss:20b",
        description="Name of the hosted model at its service",
    )
    # A hosted request waits in the gateway's own queue before generation starts, so the
    # client deadline must outlast that wait, not just one generation (BUG-1191 shape).
    HOSTED_LLM_TIMEOUT_S: float = Field(
        default=660.0,
        gt=0,
        description="Client deadline per hosted request, queue time included (seconds)",
    )
    # The gateway generates this many requests at once and queues the rest. Matching it
    # keeps the queue on the server's side of the wire, where it is visible, instead of
    # stacking abandonable requests in this process.
    HOSTED_PIPELINE_CONCURRENCY: int = Field(
        default=4,
        description=(
            "Chat turns the orchestrator runs at once on the hosted gateway. The gateway "
            "serves 4 requests at a time and queues the rest, so 4 uses its capacity "
            "without queueing inside it. The local model runs one turn at a time (1)."
        ),
    )
    HOSTED_LLM_MAX_CONCURRENCY: int = Field(
        default=4,
        ge=1,
        description="Hosted requests this process keeps in flight at once (the gateway's own)",
    )
    # Reasoning tokens come out of this budget before any visible text does. A floor, not a
    # default: no hosted call is sent with less, whatever a caller asks for.
    HOSTED_LLM_MAX_TOKENS: int = Field(
        default=4096,
        ge=1,
        description="max_tokens floor for every hosted call (reasoning + visible content)",
    )

    # Cloud (Ollama Cloud)
    OLLAMA_CLOUD_API_KEY: str = Field(default="", description="Ollama Cloud API key", repr=False)
    # BUG-175: the old default (api.ollama.ai) has no DNS record — a clone that
    # set MODEL_PROVIDER=cloud without overriding this failed every LLM call.
    OLLAMA_CLOUD_BASE_URL: str = Field(
        default="https://ollama.com/v1", description="Ollama Cloud API endpoint"
    )
    # Both 'gpt-oss:120b' (as listed by /v1/models) and 'gpt-oss:120b-cloud'
    # (the `ollama run` alias) are accepted — verified live 2026-08-18.
    OLLAMA_CLOUD_MODEL: str = Field(
        default="gpt-oss:120b-cloud", description="Ollama Cloud model name"
    )
    # Thinking depth for reasoning-capable hosted models (gpt-oss, nemotron,
    # minimax). Empty = send nothing, i.e. keep the provider default; set
    # low|medium|high to trade latency for deliberation. Sent only to providers
    # that speak the OpenAI 'reasoning_effort' parameter — a model that does not
    # support it would 400, so this stays opt-in rather than always-on.
    LLM_REASONING_EFFORT: str = Field(
        default="",
        description="reasoning_effort for MODEL_PROVIDER=cloud: ''|low|medium|high",
    )
    # Reading a question (its lane, and a follow-up's full wording) took a median of 31 s of a
    # 49 s answer on the hosted gateway (25 Dec 2026, 65 turns), nearly all of it the model's
    # hidden reasoning before a 300-character reply. Empty = the provider default, as studied.
    INTENT_REASONING_EFFORT: str = Field(
        default="",
        description=(
            "Reasoning effort of the classification, rewrite and title calls only, on "
            "MODEL_PROVIDER=hosted, cloud or local: ''|low|medium|high. '' leaves the provider "
            "default. A local model that does not reason refuses the parameter: leave it empty."
        ),
    )
    AGENT_REASONING_EFFORT: str = Field(
        default="",
        description=(
            "Reasoning effort of the tool-calling loop's model calls only, on "
            "MODEL_PROVIDER=hosted, cloud or local: ''|low|medium|high. '' leaves the provider "
            "default."
        ),
    )
    AGENT_FIRST_CALL_EFFORT: str = Field(
        default="",
        description=(
            "The same, for the loop's calls made before anything has been looked up: what to "
            "look up needs less thought than what the results say. '' uses "
            "AGENT_REASONING_EFFORT."
        ),
    )
    AGENT_CALL_TOKEN_LIMIT: int = Field(
        default=0,
        ge=0,
        description=(
            "Tokens one of the loop's calls may write before it is stopped and asked again at low "
            "effort with the provider's full budget. Nearly every call writes 50 to 400; one in "
            "twenty thinks for 1,500 to 3,000, which is a minute or two. 0 leaves only the "
            "provider's own limit."
        ),
    )

    # Cloud (OpenAI)
    OPENAI_API_KEY: str = Field(
        default="",
        description="OpenAI API key (required if MODEL_PROVIDER=openai)",
        repr=False,
    )
    OPENAI_MODEL: str = Field(
        default="o3-mini",
        description="OpenAI model for complex tasks (analytics, reports, compliance)",
    )
    OPENAI_MODEL_FAST: str = Field(
        default="gpt-4o-mini",
        description="OpenAI model for fast tasks (intent classification, SPARQL gen, rewrites)",
    )
    OPENAI_TEMPERATURE: float = Field(default=0.1, description="LLM temperature for generation")

    # ==================== Embedding Configuration ====================
    EMBEDDING_PROVIDER: Literal["local", "openai"] = Field(
        default="local",
        description="Choose 'local' for sentence-transformers or 'openai' for OpenAI embeddings",
    )

    # Local embeddings — bge-large-en-v1.5: near-OpenAI retrieval quality (MTEB retrieval
    # ~54), fully offline/free/private. 1024-d, ~1.3GB, 512-token window. Baked into the
    # orchestrator image (see orchestrator/Dockerfile). Swap MODEL + DIMENSION together and
    # rebuild all vector collections when changing this (384/1024/1536 cannot mix).
    EMBEDDING_MODEL_LOCAL: str = Field(
        default="BAAI/bge-large-en-v1.5",
        description="HuggingFace model for local embeddings (1024 dims)",
    )
    EMBEDDING_DIMENSION_LOCAL: int = Field(
        default=1024, description="Embedding dimensions for the local model"
    )

    # OpenAI embeddings
    EMBEDDING_MODEL_OPENAI: str = Field(
        default="text-embedding-3-small", description="OpenAI embedding model (1536 dims)"
    )
    EMBEDDING_DIMENSION_OPENAI: int = Field(
        default=1536, description="Embedding dimensions for OpenAI"
    )

    # Cosine floor a retrieved document chunk must clear to be shown. Set it to
    # override the per-model default below.
    DOCUMENT_SCORE_FLOOR: Optional[float] = Field(
        default=None,
        description="Cosine floor for document retrieval; unset = derive from the embedding model",
    )

    @property
    def document_score_floor(self) -> float:
        """The cosine floor for document retrieval, derived from the loaded model."""
        if self.DOCUMENT_SCORE_FLOOR is not None:
            return float(self.DOCUMENT_SCORE_FLOOR)
        model = (self.embedding_model or "").lower()
        for token, floor in MODEL_SCORE_FLOORS.items():
            if token in model:
                return floor
        return _DEFAULT_SCORE_FLOOR

    @property
    def embedding_dimension(self) -> int:
        """The width the CURRENT MODEL produces.

        The model decides, not the separate EMBEDDING_DIMENSION_* setting. Those two
        can be edited independently, and changing the model while leaving the
        dimension behind builds every collection at a width the model never emits —
        a failure that shows up later as empty search results rather than an error.
        The configured value is kept only as the fallback for a model this build has
        not seen, and a disagreement is logged so it can be corrected.
        """
        configured = (
            self.EMBEDDING_DIMENSION_OPENAI
            if self.EMBEDDING_PROVIDER == "openai"
            else self.EMBEDDING_DIMENSION_LOCAL
        )
        known = dimension_for_model(self.embedding_model)
        if known is None:
            return configured
        if known != configured:
            import logging

            logging.getLogger(__name__).warning(
                "EMBEDDING_DIMENSION is %s but %s produces %s — using %s. "
                "Update the setting to match the model, or the two will keep drifting.",
                configured,
                self.embedding_model,
                known,
                known,
            )
        return known

    @property
    def embedding_model(self) -> str:
        """Get current embedding model based on provider"""
        return (
            self.EMBEDDING_MODEL_OPENAI
            if self.EMBEDDING_PROVIDER == "openai"
            else self.EMBEDDING_MODEL_LOCAL
        )

    # ==================== STT Configuration ====================
    STT_PROVIDER: Literal["local", "openai"] = Field(
        default="openai",  # default switched due to PyAV/FFmpeg build incompatibility
        description="Choose 'local' for faster-whisper or 'openai' for Whisper API",
    )

    WHISPER_MODEL_LOCAL: str = Field(
        default="base", description="Local Whisper model size: tiny, base, small, medium, large"
    )

    # ==================== Service URLs ====================
    QDRANT_URL: str = Field(default="http://qdrant:6333", description="Qdrant vector DB URL")
    REDIS_URL: str = Field(
        default="redis://redis:6379/0", description="Redis URL for state management"
    )

    # Service hosts/ports (for constructing URLs in services)
    REDIS_HOST: str = Field(default="redis", description="Redis hostname")
    REDIS_PORT: int = Field(default=6379, description="Redis port")

    FUSEKI_HOST: str = Field(default="jena-fuseki", description="Fuseki hostname")
    FUSEKI_PORT: int = Field(default=3030, description="Fuseki port")
    FUSEKI_URL: str = Field(
        default="http://fuseki:3030/ds",
        description=(
            "Jena Fuseki SPARQL endpoint (legacy — the live triple store is GraphDB). "
            "Dataset name is generic; it named one building's dataset before CAVEAT-094."
        ),
    )

    # GraphDB Configuration (new architecture)
    GRAPHDB_URL: str = Field(default="http://graphdb:7200", description="GraphDB REST API URL")
    GRAPHDB_HOST: str = Field(default="graphdb", description="GraphDB hostname")
    GRAPHDB_PORT: int = Field(default=7200, description="GraphDB port")
    GRAPHDB_REPOSITORY: str = Field(default="bldg", description="GraphDB repository name")
    GRAPHDB_USER: str = Field(default="admin", description="GraphDB username")
    GRAPHDB_PASSWORD: str = Field(
        default="Admin@GraphDB2024", description="GraphDB password", repr=False
    )
    GRAPHDB_SIMILARITY_INDEX: str = Field(
        default="bldg_index", description="GraphDB similarity index name"
    )
    GRAPHDB_USE_SIMILARITY: bool = Field(
        default=True, description="Use GraphDB similarity indexing for entity retrieval"
    )

    # ==================== Postgres User Data Configuration ====================
    POSTGRES_USER_USER: str = Field(
        default="ontobot", description="Postgres username for user data"
    )
    POSTGRES_USER_PASSWORD: str = Field(
        default="ontobot_secret",
        description="Postgres password for user data",
        repr=False,
    )
    POSTGRES_USER_DB: str = Field(
        default="ontobot", description="Postgres database name for user data"
    )
    POSTGRES_USER_HOST: str = Field(
        default="postgres-user-data", description="Postgres hostname for user data"
    )
    POSTGRES_USER_PORT: int = Field(default=5432, description="Postgres port for user data")

    MYSQL_HOST: str = Field(default="mysql", description="MySQL host (Building 1)")
    MYSQL_PORT: int = Field(default=3306, description="MySQL port")
    MYSQL_USER: str = Field(default="root", description="MySQL username")
    MYSQL_PASSWORD: str = Field(default="mysql", description="MySQL password", repr=False)
    MYSQL_DATABASE: str = Field(default="sensordb", description="MySQL database name")
    MYSQL_POOL_MAX: int = Field(
        default=24,
        description="Most connections one process opens to one MySQL schema, shared by its stores",
    )

    RAG_SERVICE_URL: str = Field(default="http://rag-service:8001", description="RAG service URL")
    CODE_EXECUTOR_URL: str = Field(
        default="http://code-executor:8002", description="Code executor URL"
    )
    WHISPER_STT_URL: str = Field(
        default="http://whisper-stt:8003", description="Whisper STT service URL"
    )

    # ==================== BMS (Building Management System) ====================
    BMS_ENDPOINT: str = Field(
        default="",
        description="BMS API endpoint for device control. Empty = simulation mode.",
    )

    # ==================== Alert Monitor ====================
    ALERT_POLL_INTERVAL_SECS: int = Field(
        default=60,
        description="How often AlertMonitor polls sensor data for threshold breaches.",
    )
    READINESS_LEAD_MINUTES: int = Field(
        default=30,
        description=(
            "How far ahead of a timetabled session a readiness check is compiled and "
            "dispatched. Lecturers asked for 30 minutes; a building whose rooms take "
            "longer to put right sets its own."
        ),
    )
    READINESS_CHECK_INTERVAL_SECS: int = Field(
        default=0,
        description=(
            "How often the scheduler looks for sessions entering the lead window and "
            "dispatches a readiness check to the configured notification channels. 0 "
            "disables the schedule entirely — the check remains available on demand, "
            "so a building that does not want unsolicited messages loses nothing but "
            "the timing."
        ),
    )
    ANOMALY_SCAN_INTERVAL_SECS: int = Field(
        default=3600,
        description=(
            "How often the V5 anomaly scanner sweeps all backed points and persists "
            "episodes to the events store. 0 disables the background scan."
        ),
    )
    PROTECT_ENFORCE: str = Field(
        default="shadow",
        description=(
            "V5 PROTECT rollout stage: 'off' (never consult the PDP), 'shadow' "
            "(consult + log verdicts, enforce nothing — the default), 'on' "
            "(denials block fetches, restrictions are applied/declared)."
        ),
    )
    ARBITER_V2_ROUTING: Literal["off", "shadow", "live"] = Field(
        default="shadow",
        description=(
            "v2 P6 rollout stage of the routing rule that escalates a question choosing spaces "
            "on several facets of the building at once to the deliberation lane "
            "(routing_contract.compound_facets_to_deliberate): 'off' (inert, and the facet "
            "catalogue is not warmed at boot), 'shadow' (log what it would route, change "
            "nothing — the default), 'live' (route). Read at call time."
        ),
    )

    @field_validator("ARBITER_V2_ROUTING", mode="before")
    @classmethod
    def _routing_stage_is_case_blind(cls, value: object) -> object:
        """'Shadow' and ' live ' mean what they say; an unknown stage still refuses to boot."""
        return value.strip().lower() if isinstance(value, str) else value

    ALERT_THRESHOLDS_PATH: str = Field(
        default="/app/config/alert_thresholds.yaml",
        description="Path to YAML file defining sensor alert thresholds.",
    )

    RAG_SERVICE_HOST: str = Field(default="rag-service", description="RAG service hostname")
    RAG_SERVICE_PORT: int = Field(default=8001, description="RAG service port")

    CODE_EXECUTOR_HOST: str = Field(default="code-executor", description="Code executor hostname")
    CODE_EXECUTOR_PORT: int = Field(default=8002, description="Code executor port")

    # ==================== Public URLs ====================
    STATIC_BASE_URL: str = Field(
        default="http://localhost:8000",
        description="Base URL (including protocol) for serving static artifacts such as plots",
    )

    # Floor-plan file watcher: re-ingests a PDF/DWG dropped into input/ while running.
    # floor_plan_watcher read this with getattr() and Settings never declared it, so the
    # documented opt-out FLOOR_PLAN_WATCHER=false was silently ignored (CAVEAT-1697).
    FLOOR_PLAN_WATCHER: bool = Field(
        default=True,
        description="Watch input/ for new floor-plan PDF/DWG files and re-ingest them (false = off)",
    )

    # ==================== Building Configuration ====================
    BUILDING_CONFIG_FILE: str = Field(
        default="config/building_config.yaml",
        description="Path to building-specific YAML config (relative to /app or absolute)",
    )
    BUILDING_ID: str = Field(
        default="bldg1", description="Building identifier (bldg1, bldg2, bldg3)"
    )
    BUILDING_NAME: str = Field(
        default="Building",
        description=(
            "Human-readable building name, set per building in .env. The default is "
            "deliberately generic: it named a real building before CAVEAT-094, so any "
            "deployment that forgot to set it announced someone else's building."
        ),
    )
    BUILDING_NAMESPACE: str = Field(
        default="http://example.org/building#",
        description=(
            "Base URI for building ontology instances (ABox namespace). Must end with "
            "'#'. Neutral placeholder — set the real per-building value in "
            "input/building.yaml (ontology_namespace) so nothing is building-specific in code."
        ),
    )
    BUILDING_PREFIX: str = Field(
        default="bldg", description="Short SPARQL prefix for BUILDING_NAMESPACE (e.g. 'bldg')"
    )
    BUILDING_TIMEZONE: str = Field(
        default="Europe/London",
        description="IANA timezone for the building (e.g. 'Europe/London', 'America/New_York')",
    )

    # Phase 12B — TTL validation at startup.
    # When True, run SHACL conformance check against Brick reference shapes.
    # Requires the optional `brickschema` package; if it's not installed the
    # validator silently skips SHACL even when this is True.
    TTL_VALIDATION_SHACL: bool = Field(
        default=False,
        description=(
            "Run SHACL Brick conformance check on each TTL at startup. "
            "Off by default — adds 5-30s per file and requires brickschema."
        ),
    )

    # Ontology Files
    BRICK_TBOX_FILE: str = Field(
        default="trial/dataset/Brick.ttl",
        description="Brick Schema TBox file (vocabulary definitions)",
    )
    # BUILDING_ABOX_FILE — the per-building ontology ABox.
    # Legacy alias: BLDG1_ABOX_FILE (still honoured via env-var compat shim).
    BUILDING_ABOX_FILE: str = Field(
        default="trial/dataset/bldg1_protege.ttl",
        description=(
            "Per-building ABox file (sensor instances). Renamed from "
            "BLDG1_ABOX_FILE; the old env var is still honoured."
        ),
        validation_alias="BLDG1_ABOX_FILE",
    )

    # RAG Collections
    TBOX_COLLECTION: str = Field(default="brick_schema", description="Qdrant collection for TBox")
    ABOX_COLLECTION: str = Field(
        default="building_instances", description="Qdrant collection for ABox"
    )
    ONTOLOGY_COLLECTION: str = Field(default="ontology", description="Legacy collection name")

    # ==================== Security & Limits ====================
    SECRET_KEY: str = Field(
        default="change-me-in-production-use-32-random-bytes",
        description=(
            "Signing secret, checked by STRICT_SECRETS. Nothing signs with it today: sessions "
            "are random server-side tokens in Redis (the JWT stack it was for was removed). "
            "Compose passes .env's SECRET_KEY unless ONTOSAGE_SECRET_KEY is set."
        ),
        repr=False,
    )
    RBAC_ENABLED: bool = Field(
        default=True,
        description="Enable RBAC middleware. Enabled by default for production safety. Set False only for local dev.",
    )
    ADMIN_USERNAME: str = Field(
        default="",
        description=(
            "Bootstrap admin username. When both ADMIN_USERNAME and ADMIN_PASSWORD "
            "are set, the orchestrator creates this admin-role user at startup if it "
            "does not already exist (never overwrites an existing account). Empty = "
            "no bootstrap. Used to sign in to the admin console at :3001."
        ),
    )
    ADMIN_PASSWORD: str = Field(
        default="",
        description="Bootstrap admin password (>=12 chars, as every account). See ADMIN_USERNAME.",
        repr=False,
    )
    OPENWEBUI_URL: str = Field(
        default="http://open-webui:8080",
        description=(
            "Base URL the orchestrator uses to reach Open WebUI's API (account sync). "
            "The default is the compose service name on the internal network."
        ),
    )
    OPENWEBUI_ADMIN_EMAIL: str = Field(
        default="",
        description=(
            "Email of the Open WebUI ADMIN account. With OPENWEBUI_ADMIN_PASSWORD, Open WebUI "
            "makes this account at its first start, and an account created, given a password or "
            "deleted in the console is treated the same in Open WebUI. Empty = no sync, and the "
            "first person to sign up in the chat becomes its admin."
        ),
    )
    OPENWEBUI_ADMIN_PASSWORD: str = Field(
        default="",
        description="Password of the Open WebUI admin named by OPENWEBUI_ADMIN_EMAIL.",
        repr=False,
    )
    PIPELINE_API_KEY: str = Field(
        default="sk-ontobot-pipeline",
        description=(
            "Bearer key required on the OpenAI-compatible /v1/chat/completions "
            "endpoint (sent by Open WebUI as OPENAI_API_KEY). Override via "
            "PIPELINE_API_KEY env var; must be changed from the default in production."
        ),
        repr=False,
    )
    ENABLE_SIGNUP: bool = Field(
        default=False,
        description=(
            "Allow POST /auth/register to create accounts. Off by default: an open register "
            "endpoint on a building's network lets anyone mint a login. Set true in .env for "
            "the trial (bldg1). Accounts created this way get the occupant role; admins are "
            "created with the admin endpoints or scripts/import_user_credentials.py."
        ),
    )
    TRUST_FORWARDED_USER: bool = Field(
        default=False,
        description=(
            "Trust X-OpenWebUI-User-* headers on /v1/* to identify the end user, so their "
            "OntoSage role drives RBAC instead of the shared pipeline key's least-privilege "
            "default. ONLY enable when the caller (Open WebUI) is the sole holder of "
            "PIPELINE_API_KEY on a trusted network: anyone with that key could otherwise "
            "impersonate any user by setting the header. Off by default."
        ),
    )
    FORWARDED_USER_HEADER: str = Field(
        default="X-OpenWebUI-User-Email",
        description="Header carrying the end user's identity when TRUST_FORWARDED_USER is on.",
    )
    BACKUP_PASSPHRASE: Optional[str] = Field(
        default=None,
        repr=False,
        description=(
            "Passphrase that encrypts every backup archive (AES-256-GCM). At least 12 characters. "
            "Unset disables automatic backups and makes the host scripts refuse to run. Losing it "
            "makes every existing archive unreadable: record it outside this file."
        ),
    )
    AUTO_BACKUP_ENABLED: bool = Field(
        default=True,
        description="Write an encrypted backup after answers (needs BACKUP_PASSPHRASE).",
    )
    AUTO_BACKUP_DIR: str = Field(
        default="/app/volumes/backups",
        description="Container path the automatic archives are written to (bind-mounted).",
    )
    AUTO_BACKUP_MIN_INTERVAL_S: int = Field(
        default=600,
        ge=1,
        description="At most one automatic backup run per this many seconds.",
    )
    AUTO_BACKUP_KEEP: int = Field(
        default=96,
        ge=1,
        description="Keep the newest N ontosage-auto-*.enc archives; older ones are deleted.",
    )
    STRICT_SECRETS: bool = Field(
        default=True,
        description=(
            "When True, refuses to start if any service password equals its "
            "insecure default value. Set to True in all production deployments. "
            "Override with STRICT_SECRETS=false in .env for local development."
        ),
    )
    COOKIE_SECURE: bool = Field(
        default=True,
        description=(
            "Set the Secure flag on the session cookie. Must be False when the "
            "stack runs over plain HTTP (local dev). Set COOKIE_SECURE=false in "
            ".env for local development; leave True (default) for production HTTPS."
        ),
    )
    RESPONSE_CACHE_ENABLED: bool = Field(
        default=True,
        description="Enable Redis-backed response cache for identical/similar queries.",
    )
    RESPONSE_SYNTHESIS_ENABLED: bool = Field(
        default=False,
        description=(
            "When True, the response node rewrites the deterministic draft into a "
            "single unified, persona-aware answer via one grounded LLM pass "
            "(replacing the separate persona-format + persona-adapter passes). "
            "Strictly grounded in the draft's facts; falls back to the draft on "
            "any error. Off by default — enable to A/B the synthesized voice."
        ),
    )
    EMBEDDING_CACHE_TTL_SECONDS: int = Field(
        default=86400,
        description="TTL for Redis-cached embeddings (cache:embed:*). Default 24h.",
    )
    WORKFLOW_TIMEOUT_S: int = Field(
        default=0,
        description=(
            "Max seconds for entire workflow execution. 0 = derive from LLM_TIMEOUT_S "
            "(see _workflow_deadline_must_outlast_one_llm_call)."
        ),
    )
    CODE_EXECUTOR_TIMEOUT: int = Field(default=30, description="Code execution timeout in seconds")
    CODE_EXECUTOR_MEMORY_LIMIT: str = Field(
        default="1g", description="Memory limit for code execution"
    )
    CODE_EXECUTOR_CPU_LIMIT: float = Field(default=1.0, description="CPU limit for code execution")

    MAX_RETRY_ATTEMPTS: int = Field(default=3, description="Max retry attempts for error recovery")
    PLANNER_MAX_STEPS: int = Field(
        default=6, description="Maximum steps for multi-step planner agent"
    )
    MULTI_INTENT_ENABLED: bool = Field(
        default=True,
        description="Enable multi-intent decomposition for compound queries",
    )
    GOAL_PLANNER_ENABLED: bool = Field(
        default=False,
        description=(
            "T26 — goal-mandate decomposition ('make the building eco-friendly' -> KPI "
            "sub-queries). NOT WIRED: no lane calls services/goal_planner.py, so this switch has "
            "no effect; the orchestrator logs a warning at boot when it is set (CAVEAT-1697)."
        ),
    )
    DATASOURCE_TOGGLES_ENABLED: bool = Field(
        default=False,
        description=(
            "Toggleable synthetic data sources + answer provenance. When true, "
            "the orchestrator loads input/datasources.yaml, exposes the "
            "/api/v1/datasources admin API, gates disabled-source questions with "
            "a locked-capability decline, and appends per-source provenance CHIPS "
            "to answers. Default false until the feature ships (see "
            "tasks/IMPLEMENTATION_PLAN_DATASOURCE_TOGGLES_AND_PROVENANCE.md). "
            "EVIDENCE IS NOT GATED BY THIS FLAG (owner decision 2026-10-06: evidence is "
            "always on whenever present): the evidence record, its turn_memory projection, "
            "GET /api/v1/evidence/{conversation_id} and the 'how do you know that?' read-back "
            "run with the flag false. The provenance CHIPS above are still gated by this flag "
            "(they are built from the provenance stores); whether they should be is an owner "
            "call, not made here."
        ),
    )
    MULTI_INTENT_MIN_LENGTH: int = Field(
        default=50,
        description=(
            "Phase 16A — minimum query length (chars) before multi-intent "
            "decomposition triggers.  Lowered from 80→50 (2026-05-29) after "
            "audit found common compound patterns ('show temp in 5.28 and "
            "tell me where lift is' = 57 chars; 'show floor 3 and how many "
            "rooms' = 55 chars) were missed at the old threshold.  The "
            "explicit-connective gate AND the 2-domain-keyword gate still "
            "guard against false positives; length just skips obviously "
            "short queries from paying the LLM decomposition cost."
        ),
    )

    # ── Phase 19 — Unified user-report / complaint intake ─────────────────────
    REPORT_INTAKE_ENABLED: bool = Field(
        default=True,
        description=(
            "Enable the unified user-report intake (maintenance / complaint / "
            "feedback / safety / suggestion).  Reports are stored in the "
            "`user_reports` Postgres table and viewable in pgAdmin."
        ),
    )
    ADMIN_USERNAMES: str = Field(
        default="admin",
        description=(
            "Comma-separated usernames allowed to call /admin/reports endpoints. "
            "Interim gate until per-user RBAC role assignment is wired into "
            "auth_manager; pgAdmin remains the primary admin surface regardless."
        ),
    )

    SENSOR_MAP_PATH: str = Field(
        default="input/.sensor_map.cache.json",
        description="Per-building sensor-map cache. Lives in the ACTIVE building's input/ "
        "(writable + inherently per-building) and is auto-rebuilt from the live graph on "
        "boot when missing or when it doesn't match the active building's namespace.",
    )
    OUTPUT_DATA_DIR: str = Field(
        default="outputs/data", description="Directory for analytics data output files"
    )
    QUERY_RESULTS_DIR: str = Field(
        default="/app/outputs/query_results", description="Directory for SPARQL query result files"
    )
    EXPORTS_DIR: str = Field(
        default="/app/outputs/exports",
        description="Directory where DataExportAgent saves downloadable files",
    )
    CORS_ORIGINS: str = Field(
        default="*",
        description="Comma-separated allowed CORS origins. Use '*' for development, explicit URLs for production.",
    )
    TRUSTED_PROXY_CIDRS: str = Field(
        default="",
        description=(
            "Comma-separated CIDR blocks (e.g. '10.0.0.0/8,172.16.0.0/12') of reverse "
            "proxies/load balancers allowed to set X-Forwarded-For for per-IP rate "
            "limiting. Empty (default) = trust only the direct TCP peer address; set "
            "this when the orchestrator sits behind a proxy, otherwise every client is rate-"
            "limited together under the proxy's IP."
        ),
    )
    LOGIN_MAX_ATTEMPTS: int = Field(
        default=5,
        description="Failed login attempts allowed for one username before a temporary lockout.",
    )
    LOGIN_LOCKOUT_SECONDS: int = Field(
        default=900,
        description="Lockout duration (seconds) after LOGIN_MAX_ATTEMPTS failed logins for one username.",
    )

    REQUEST_TIMEOUT_SECS: int = Field(
        default=150,
        description="Max seconds for a single pipeline execution before timeout response",
    )

    # ==================== Conversation Settings ====================
    CONVERSATION_TTL: int = Field(
        default=0,
        description=(
            "Conversation state TTL in Redis seconds. "
            "0 = no expiry (count-based eviction via CONVERSATION_MAX_MESSAGES). "
            "Set to e.g. 86400 to re-enable time-based expiry."
        ),
    )
    # Redis is a WORKING copy, and this cap bounds the copy, not the conversation. The full
    # transcript is kept in Postgres `messages` (no pruning, deleted only by the user), and
    # any entry point whose Redis copy is shorter than that store is refilled from it
    # (main._fill_history_gap). 400 messages = 200 turns, which is a long chat, not a window.
    # The LLM prompt is NOT sized by this number: every prompt consumer takes its own short
    # window (5-6 messages) and older turns reach the model through the rolling session
    # summary. Owner decision 2026-10-06: no artificial short window on STORED history.
    CONVERSATION_MAX_MESSAGES: int = Field(
        default=400,
        description=(
            "Max verbatim messages kept per conversation in the Redis working copy. "
            "Postgres `messages` holds the full history; Redis trimming is not data loss."
        ),
    )
    # A finished turn's readings were kept in the stored chat for good: 988 MB in 2,065 chats, 73%
    # of it rows and the largest chat 22 MB, against a Redis limit of 4 GB (CAVEAT-1769). A part
    # over this size is left out whole and never cut, so a later turn fetches it again and cannot
    # take a piece of it for all of it.
    CONVERSATION_PART_MAX_KB: int = Field(
        default=256,
        description=(
            "Largest single part of a finished turn (its readings, an export) kept in the Redis "
            "copy of a chat, in KB. A larger part is fetched again when needed. 0 keeps everything."
        ),
    )
    # The /v1 request-side cap and the Redis `messages:` list cap. Same reasoning as above:
    # it bounds what is carried per turn, and was 20 (10 turns) before 2026-10-06.
    MAX_CONVERSATION_HISTORY: int = Field(
        default=400,
        description="Max prior messages carried per turn from client history or the store.",
    )
    COREFERENCE_REWRITE_ENABLED: bool = Field(
        default=True,
        description=(
            "Resolve context-dependent follow-ups (e.g. 'and humidity there?') into "
            "self-contained queries via a gated fast-LLM rewrite before intent/SPARQL. "
            "Set False to disable and fall back to per-turn-only understanding."
        ),
    )

    SEMANTIC_CONCEPT_MATCH: bool = Field(
        default=True,
        description=(
            "When no HBCO lay term matches a question, let the model choose which of the ACTIVE "
            "building's concepts it means (services/semantic_concept_match). It may only select a "
            "concept the building already has, or NONE; it can never name a sensor class the "
            "building does not hold. Fails open: any error or timeout leaves the question "
            "unresolved, exactly as it was before this ran."
        ),
    )
    SEMANTIC_CONCEPT_TIMEOUT_S: float = Field(
        default=8.0,
        description="Seconds to wait for the semantic concept match before giving up on it.",
    )

    ANSWER_RELEVANCE_GATE: bool = Field(
        default=True,
        description=(
            "Final check that an answer responds to the question (services/answer_relevance_gate). "
            "A non-responsive answer from a listed lane is replaced by the honest decline. "
            "Fails open: any error, timeout or unparsed verdict leaves the answer as it was."
        ),
    )
    ANSWER_RELEVANCE_GATE_LANES: str = Field(
        default=(
            "sensor_data,events,automation_capability,diagnosis,compare,analytics,trend,planner,"
            "report,deliberate,observability,discovery,floor_plan,register,asset_state,anomaly"
        ),
        description=(
            "Comma list of lanes (intents) the relevance gate judges. Lanes that write state or "
            "files are never judged, whatever this says."
        ),
    )
    ANSWER_RELEVANCE_TIMEOUT_S: float = Field(
        default=8.0,
        description="Per-call ceiling for the relevance judge; on expiry the answer stands.",
    )

    STRUCTURED_PLAN_ENABLED: bool = Field(
        default=False,
        description=(
            "Ask the model to FILL A JSON SCHEMA instead of writing free-text JSON "
            "that code then slices and repairs (ARCH-A1). Covers the CQ-IR compile and "
            "the dialogue intent/entity extraction: the schema is passed to the provider, "
            "the response is validated against it, one retry carries the validation error "
            "back, and a second failure is a typed error rather than a silent repair. "
            "OFF restores the current text parse byte-for-byte."
        ),
    )

    RECORD_LABEL_SELECTS_REGISTER: bool = Field(
        default=False,
        description=(
            "A record named in full in a question selects the register that holds it, "
            "before any word of the question is scored (plan of 24 December 2026, W1). "
            "'When was the atrium amplifier last completed?' selected the service "
            "schedule on 'last completed' and was refused, while another register held "
            "a record of exactly that name. The names are read from the records "
            "themselves; one shared by two registers, or by a room, a piece of "
            "equipment or a point, decides nothing. OFF leaves register selection as "
            "the study measured it."
        ),
    )

    COMPARISON_CLOCK_WINDOWS_ENABLED: bool = Field(
        default=False,
        description=(
            "Two clock windows written out on one day are compared as two periods "
            "(plan of 24 December 2026, W1). 'On 4 August, was it warmer in the morning "
            "(09:00 to 12:00) or the afternoon (13:00 to 17:00)?' was read as one window, "
            "and the answer said it held a single average and could not compare. With "
            "this on, the two-period comparison lane fetches each window from the store "
            "and states both figures and which is higher. OFF leaves such a question to "
            "the single-window path, as the study measured it."
        ),
    )

    SECOND_ATTEMPT_ENABLED: bool = Field(
        default=False,
        description=(
            "When a turn did not answer and nothing on record establishes why, make a "
            "second attempt by direct lookups with tool calls (plan of 24 December 2026, "
            "W2; services/agent/). Its answer replaces the first only if every figure it "
            "states is in a lookup's result; otherwise the first answer stands, with one "
            "sentence saying what else was looked at. Never made on an established "
            "refusal, a cache hit, or with too little of REQUEST_TIMEOUT_SECS left. OFF "
            "leaves every turn with its first answer, as the study measured it."
        ),
    )

    AGENT_FIRST_ENABLED: bool = Field(
        default=False,
        description=(
            "The tool-calling loop (services/agent/) answers first in the lanes named by "
            "AGENT_FIRST_LANES, and the lane answers when the loop does not (plan of "
            "24 December 2026, S5). Its answer is sent only if at least one lookup ran and "
            "every figure is in a lookup's result. The referent gate, the privacy and control "
            "lanes and the access policy still decide before it. OFF leaves every question to "
            "its lane, as the study measured it."
        ),
    )

    AGENT_FIRST_TIME_LIMIT_S: float = Field(
        default=90.0,
        description=(
            "Seconds the loop may take before its lane is asked instead. A model that writes 25 "
            "tokens a second needs about 140; keep it under half of REQUEST_TIMEOUT_SECS, or the "
            "lane has no time left."
        ),
    )

    AGENT_FIRST_EARLY: bool = Field(
        default=False,
        description=(
            "With AGENT_FIRST_ENABLED: start the tool loop beside the dialogue step instead of "
            "after it, and use its answer only if the lane turns out to be one it answers first "
            "for. Shortens an answer by about the shorter of the two; costs the model calls of "
            "an unused attempt on turns that go elsewhere."
        ),
    )
    USUAL_PLACE_ENABLED: bool = Field(
        default=False,
        description=(
            "Keep the place a person asks to be remembered as theirs ('remember that my office is "
            "...') and read 'my office', 'in here' and 'the nearest' as that place in their later "
            "conversations. Kept per identified person; they can list it and remove it."
        ),
    )
    AGENT_EXAMPLES_ENABLED: bool = Field(
        default=False,
        description=(
            "Show the tool loop the few solved examples of config/agent_lookups.yaml that are "
            "most like the question, before it chooses its first lookup. The examples are about "
            "no building. Costs one embedding a turn."
        ),
    )
    AGENT_SEARCH_BY_MEANING: bool = Field(
        default=False,
        description=(
            "Search every topic, facility, register row and live log of the building by meaning, "
            "and put the nearest few before the tool loop as a lookup already made. The index is "
            "made in the background at the first start and kept in volumes/artifacts."
        ),
    )
    AGENT_FOLLOW_UPS_IN_FULL: bool = Field(
        default=False,
        description=(
            "Before the tool loop looks anything up for a short follow-up, have it said in full "
            "('is there another one close by?' as 'is there another toilet close to floor 2?'). "
            "The lookups are chosen from the words in full and the model sees both. One short "
            "model call, about three seconds, for follow-ups that lean on the turns before."
        ),
    )
    AGENT_DRAWS: bool = Field(
        default=False,
        description=(
            "Let the tool loop answer a question that asks for a chart or for a file to download: "
            "the program draws what its lookups returned, or writes the readings they read to a "
            "file. No model writes the drawing or copies a figure. Forecasts, floor plans and "
            "reports keep their own lanes."
        ),
    )
    AGENT_REREADS_ITS_ANSWER: bool = Field(
        default=False,
        description=(
            "Before the tool loop sends an answer, have it read once beside the question and what "
            "the lookups returned: does it leave out the answer they hold, say more than they do, "
            "or answer something else? The loop is told what is wrong and may correct it or look "
            "again; the draft is kept when the correction does not pass. One short model call "
            "more, about five seconds."
        ),
    )
    AGENT_TRANSCRIPTS_TO: str = Field(
        default="",
        description=(
            "A file the tool loop adds one JSON line a turn to: the question, its lookups with what "
            "the model was shown of them, and the answer. For measuring; it holds people's "
            "questions, so leave it empty in use."
        ),
    )
    SHOW_LOOKUPS_LIVE: bool = Field(
        default=False,
        description=(
            "In a streamed chat, show each lookup of the tool loop in the progress panel as it "
            "starts ('Reading the latest CO2 in Room 3.08'), not only that the question is read."
        ),
    )
    AGENT_FIRST_NO_WAIT: bool = Field(
        default=False,
        description=(
            "Answer as soon as the loop has an accepted answer, without waiting for the question "
            "to be classified, when no routing rule claims it for another lane. Needs "
            "AGENT_FIRST_EARLY."
        ),
    )

    ONE_ENGINE_ENABLED: bool = Field(
        default=False,
        description=(
            "With AGENT_FIRST_ENABLED: every question is the tool loop's, whatever lane it was read "
            "as, and AGENT_FIRST_LANES no longer limits it. Code still decides what is no question: "
            "an order to a system, a report to file, an alert, a refusal by a privacy or access "
            "rule, a floor plan, a file, 'this room' with no room named (services/agent/"
            "one_engine.py). The lane answers when the loop does not. The question is not "
            "classified beside the loop, and a correction is written without long thought."
        ),
    )
    AGENT_FIRST_LANES: str = Field(
        default=(
            "sensor_data,analytics,compare,anomaly,metadata,discovery,register,events,"
            "capability,spatial_query,observability,asset_state"
        ),
        description=(
            "The lanes AGENT_FIRST_ENABLED applies to, comma separated. Only lanes that answer "
            "by lookup are honoured. A lane belongs here when the keyed benchmark shows the "
            "loop at least as often right on its questions and no more often wrong."
        ),
    )

    ARBITER_FACETS_ENABLED: bool = Field(
        default=True,
        description=(
            "v2 compound questions: the deliberation lane (ARBITER) compiles against the "
            "building's FACET CATALOGUE -- record fields, TTL properties of spaces, the "
            "authoritative capacity, booking availability -- as well as its sensed "
            "modalities, so 'a quiet room with 12 seats and a ready projector' is answered "
            "from the registers and the sensors together. OFF reproduces the v1 sensor-only "
            "compiler, admission and executor exactly (the thesis ablation arm)."
        ),
    )

    REFERENT_VALIDATION_ENABLED: bool = Field(
        default=True,
        description=(
            "Before answering a data query that names a specific zone/room/sensor, "
            "verify the referent exists in the building ontology. When it does not, "
            "return an honest clarification (with real nearby zones) instead of letting "
            "the SPARQL/SQL fallback cascade attribute another sensor's data to the "
            "nonexistent referent. Fails open (proceeds) if GraphDB is unreachable. "
            "Building-agnostic — validates against the active building's namespace."
        ),
    )

    CAPABILITIES_TTL_FIRST: bool = Field(
        default=True,
        description=(
            "TTL-first capability answering + routing (ROADMAP-009 WS-4 / TODO-012). "
            "Capabilities are ontosage:Amenity + ontosage:KnowledgeTopic TRIPLES (authored via the "
            "admin Capabilities GUI or the OCBV TBox), answered by the CapabilityGraphResolver; "
            "genuinely-uploaded manuals live in the document KB. The capability node answers "
            "metrics -> graph triples -> uploaded documents -> honest 'no info'. capability.yaml is "
            "removed (TODO-012) — this flag is now vestigial and always-on; kept only until the last "
            "legacy references are deleted. Do NOT set false: there is no longer a Qdrant capability-KB "
            "path behind it."
        ),
    )

    ENTITY_ENRICHMENT_ENABLED: bool = Field(
        default=True,
        description=(
            "On startup, derive a Brick class + rdfs:label + relationships for any "
            "time-series point that lacks them (from its URI tokens via "
            "config/entity_enrichment.yaml), written to the idempotent GraphDB graph "
            "urn:ontosage:enrichment. Makes arbitrary BMS/Haystack naming queryable by "
            "class/label. Idempotent + non-fatal; a no-op when every point is already "
            "typed + labelled (e.g. bldg1)."
        ),
    )

    # ==================== Live-data augmentation (general_knowledge) ==========
    # When a general-knowledge question needs CURRENT information the LLM cannot
    # know from its training cutoff (weather, latest news/prices/versions), the
    # general_knowledge node fetches live data and asks the LLM to summarise it.
    LIVE_DATA_ENABLED: bool = Field(
        default=True,
        description="Master switch for live-data augmentation in the general_knowledge node.",
    )
    WEATHER_ENABLED: bool = Field(
        default=True,
        description="Answer live weather questions via Open-Meteo (free, no API key).",
    )
    WEB_SEARCH_ENABLED: bool = Field(
        default=True,
        description="Answer live/current questions via web search + LLM summary.",
    )
    WEB_SEARCH_PROVIDER: Literal["duckduckgo", "tavily", "none"] = Field(
        default="duckduckgo",
        description=(
            "Web-search backend: 'duckduckgo' (free, keyless, needs the `ddgs` "
            "package), 'tavily' (needs TAVILY_API_KEY; better for LLM summaries), "
            "or 'none' to disable."
        ),
    )
    WEB_SEARCH_MAX_RESULTS: int = Field(
        default=5, description="Max search results fed to the summariser."
    )
    WEB_SEARCH_TIMEOUT_S: float = Field(
        default=8.0, description="Timeout for a single live-data fetch (weather or search)."
    )
    TAVILY_API_KEY: Optional[str] = Field(
        default=None,
        description="API key for the Tavily search provider (optional).",
        repr=False,
    )

    # ==================== RAG System Selection ====================
    RAG_SYSTEM: Literal["graphdbRAG", "GraphRAG", "RAG_system", "RAG_system_advance"] = Field(
        default="graphdbRAG",
        description="Select RAG system: 'graphdbRAG' (GraphDB similarity), 'GraphRAG' (Microsoft), 'RAG_system', 'RAG_system_advance'",
    )

    # ==================== Ontology Query Mode ====================
    ONTOLOGY_QUERY_MODE: Literal["semantic", "sparql", "hybrid"] = Field(
        default="semantic",
        description="Ontology query strategy: 'semantic' (RAG+LLM only), 'sparql' (traditional), 'hybrid' (semantic with SPARQL fallback)",
    )
    USE_SEMANTIC_ONTOLOGY: bool = Field(
        default=True,
        description="Enable semantic RAG-based ontology querying (bypasses SPARQL generation)",
    )

    # ==================== Logging ====================
    LOG_LEVEL: str = Field(default="INFO", description="Logging level: DEBUG, INFO, WARNING, ERROR")

    class Config:
        env_file = ".env"
        case_sensitive = True
        extra = "ignore"
        populate_by_name = True

    @model_validator(mode="after")
    def _check_strict_secrets(self) -> "Settings":
        """Refuse startup when STRICT_SECRETS=True and any password is the default."""
        if not self.STRICT_SECRETS:
            return self
        _DEFAULT_PASSWORDS = {
            "GRAPHDB_PASSWORD": "Admin@GraphDB2024",
            "POSTGRES_USER_PASSWORD": "ontobot_secret",
            "MYSQL_PASSWORD": "mysql",
            "PIPELINE_API_KEY": "sk-ontobot-pipeline",
            # The JWT signing key must not be the default under STRICT_SECRETS —
            # otherwise a default signing key is accepted whenever RBAC_ENABLED=false
            # (the RBAC_ENABLED gate only hard-fails on the default when RBAC is on).
            "SECRET_KEY": "change-me-in-production-use-32-random-bytes",
        }
        # EVERY credential field, not the five somebody remembered.
        #
        # The list above is hand-kept, and on 2026-09-06 it covered 5 of the roughly 14
        # credential settings this system reads. Six of the uncovered ones held values
        # IDENTICAL to `.env.example` on the live deployment -- POSTGRES_PASSWORD,
        # PGADMIN_DEFAULT_PASSWORD, API_KEY, API_PGPASSWORD, API_MYSQL_PASSWORD and
        # PG_THINGSBOARD_PASSWORD -- and STRICT_SECRETS had nothing to say about any of
        # them (CAVEAT-458).
        #
        # So the check is DERIVED: any field whose name looks like a credential is compared
        # against its OWN declared default. A credential added next month is covered
        # without anyone remembering to add it here, which is the property the hand list
        # could not have.
        #
        # An EMPTY value is allowed. Empty means "this integration is not configured", and
        # refusing it would make the guard fail on every deployment that does not use
        # Influx, Cassandra or the demo datasource.
        _CREDENTIAL_MARKERS = ("PASSWORD", "SECRET", "API_KEY", "TOKEN", "PRIVATE_KEY")
        #: Names that MATCH a marker and are not credentials. `STRICT_SECRETS` contains
        #: "SECRET" and is a boolean switch -- the first version of this check duly
        #: reported the guard itself as an unset secret, which is the kind of noise that
        #: gets a guard disabled.
        _NOT_CREDENTIALS = {"STRICT_SECRETS", "SECRETS_BACKEND", "MASK_SECRETS"}
        derived: dict = {}
        for _name, _field in type(self).model_fields.items():
            if not any(m in _name.upper() for m in _CREDENTIAL_MARKERS):
                continue
            if _name in _NOT_CREDENTIALS:
                continue
            _default = getattr(_field, "default", None)
            if isinstance(_default, str) and _default.strip():
                derived[_name] = _default
        _DEFAULT_PASSWORDS = {**derived, **_DEFAULT_PASSWORDS}

        offenders = [
            name
            for name, default in _DEFAULT_PASSWORDS.items()
            if getattr(self, name, None) == default
        ]
        # An UNFILLED TEMPLATE is exactly as insecure as a shipped default. The
        # `.envN.example` files carry every credential as a CHANGE-ME placeholder;
        # without this check a deployment could run with the literal password
        # "CHANGE-ME-mysql-password" while STRICT_SECRETS reported all-clear.
        # `CHANGE-ME`, `CHANGE_ME` and `YOUR_...` are all unfilled templates, and
        # `.env.example` uses each spelling somewhere. Matching one of the three left the
        # other two looking like real values.
        _PLACEHOLDER_PREFIXES = ("CHANGE-ME", "CHANGE_ME", "CHANGEME", "YOUR_", "YOUR-")
        placeholders = [
            name
            for name in _DEFAULT_PASSWORDS
            if str(getattr(self, name, "") or "").upper().startswith(_PLACEHOLDER_PREFIXES)
        ]
        # ── credentials this class never sees ───────────────────────────────────
        #
        # The derivation above covers every CREDENTIAL FIELD, and that is not every
        # credential. `POSTGRES_PASSWORD`, `PGADMIN_DEFAULT_PASSWORD`, `API_KEY`,
        # `API_PGPASSWORD`, `API_MYSQL_PASSWORD` and `PG_THINGSBOARD_PASSWORD` are read
        # by docker-compose directly and never reach `Settings`, so no amount of work on
        # the field list can reach them. On 2026-09-06 all six held values IDENTICAL to
        # `.env.example` on the live deployment and nothing anywhere said so.
        #
        # `.env.example` IS the template, and this file already treats an unfilled
        # template as exactly as insecure as a shipped default. So the comparison is
        # against the template: a credential-looking variable whose value still equals
        # the committed example value has not been set.
        #
        # Best-effort by design. A missing or unreadable `.env.example` -- a container
        # that ships without it, most obviously -- is not a reason to refuse to boot.
        template_matches: List[str] = []
        try:
            for _root in (Path("/app/.env.example"), Path(".env.example")):
                if not _root.is_file():
                    continue
                for _line in _root.read_text(encoding="utf-8", errors="replace").splitlines():
                    _s = _line.strip()
                    if not _s or _s.startswith("#") or "=" not in _s:
                        continue
                    _k, _v = (x.strip() for x in _s.split("=", 1))
                    if _k in _NOT_CREDENTIALS:
                        continue
                    if not _v or not any(m in _k.upper() for m in _CREDENTIAL_MARKERS):
                        continue
                    if _k in _DEFAULT_PASSWORDS:
                        continue  # already reported above, with a better message
                    if os.environ.get(_k, "").strip() == _v:
                        template_matches.append(_k)
                break
        except Exception:  # never let the guard's own IO stop a boot
            template_matches = []

        if offenders or placeholders or template_matches:
            parts = []
            if template_matches:
                parts.append(
                    "still hold their .env.example value: "
                    + ", ".join(sorted(set(template_matches)))
                )
            if offenders:
                parts.append(f"equal their insecure defaults: {', '.join(offenders)}")
            if placeholders:
                parts.append(
                    f"are still unfilled CHANGE-ME placeholders: {', '.join(placeholders)}"
                )
            raise ValueError(
                "STRICT_SECRETS=true but the following secrets " + "; ".join(parts) + ". "
                "Set real values in .env before starting."
            )
        return self

    @model_validator(mode="after")
    def _fallback_to_local_without_openai_key(self) -> "Settings":
        """Auto-switch openai-selected providers to local Ollama when no key is set.

        Without this, MODEL_PROVIDER=openai (or EMBEDDING_PROVIDER=openai) with a
        blank OPENAI_API_KEY reaches ChatOpenAI/the embedding client construction
        and fails there — a confusing crash far from the actual misconfiguration.
        Falling back here means removing the key (e.g. to stop spending credits)
        just works: the system keeps running on the local Ollama model instead.
        """
        if self.OPENAI_API_KEY:
            return self
        import logging as _logging

        _logger = _logging.getLogger("shared.config")
        if self.MODEL_PROVIDER == "openai":
            _logger.warning(
                "MODEL_PROVIDER=openai but OPENAI_API_KEY is empty — falling back "
                f"to MODEL_PROVIDER=local (OLLAMA_MODEL={self.OLLAMA_MODEL})."
            )
            self.MODEL_PROVIDER = "local"
        if self.EMBEDDING_PROVIDER == "openai":
            _logger.warning(
                "EMBEDDING_PROVIDER=openai but OPENAI_API_KEY is empty — falling "
                f"back to EMBEDDING_PROVIDER=local ({self.EMBEDDING_MODEL_LOCAL})."
            )
            self.EMBEDDING_PROVIDER = "local"
        return self

    @model_validator(mode="after")
    def _workflow_deadline_must_outlast_one_llm_call(self) -> "Settings":
        """A workflow may not be given less time than a single call inside it.

        MEASURED 2026-09-07. Every `.env` in this repo carried `LLM_TIMEOUT_S=180` and no
        `WORKFLOW_TIMEOUT_S` at all, so the workflow deadline sat at its 120s default: one
        legal LLM call was allowed SIXTY SECONDS LONGER than the entire workflow containing
        it. (This sentence used to continue "and `llm_manager` retries each call up to
        MAX_RETRY_ATTEMPTS times on top of that". THAT WAS FALSE and is corrected here,
        2026-09-17: `MAX_RETRY_ATTEMPTS` is declared in this file and read by NOTHING --
        `llm_manager` does not mention it. The deadline arithmetic above stands on its own
        and never depended on the retry claim, but a setting documented as governing
        behaviour it does not govern is how a reader tunes the wrong knob.) The
        planner-driven report lane makes roughly four sequential calls and so
        could never finish — "Give me a report on energy use last week" was killed at 120s
        on every attempt, narrowing it to one sensor and one day changed nothing, and what
        came back was a degraded turn rather than an error naming the deadline.

        The two numbers were invisible to each other: `WORKFLOW_TIMEOUT_S` is a Settings
        field, while `LLM_TIMEOUT_S` is read straight from `os.environ` in
        `orchestrator/llm_manager.py` and is not a Settings field at all. Nothing ever
        printed them side by side, and no test could fail — the incoherence lived entirely
        in the gap between two configuration mechanisms.

        So: DERIVE the default rather than restate it, and complain about an explicit value
        that cannot work. An operator who sets the number deliberately keeps it — this
        warns, it does not overrule — because a deployment may genuinely want to shed slow
        requests, and silently extending a deadline someone chose is its own surprise.
        """
        import logging as _logging
        import os as _os

        _logger = _logging.getLogger("shared.config")
        if self.MODEL_PROVIDER == "hosted":
            # A hosted call is bounded by HOSTED_LLM_TIMEOUT_S (queue time included), plus
            # the 30 s outer margin llm_manager adds. Deriving from LLM_TIMEOUT_S here would
            # give a 180 s-based workflow deadline that kills a call still queued at the gateway.
            llm_s = float(self.HOSTED_LLM_TIMEOUT_S) + 30.0
        else:
            try:
                llm_s = float(_os.environ.get("LLM_TIMEOUT_S", "60"))
            except ValueError:
                llm_s = 60.0

        if self.WORKFLOW_TIMEOUT_S <= 0:
            # Room for two full-length calls plus overhead — NOT for the worst case.
            #
            # The planner-driven report lane makes about four sequential calls, so four
            # full-length calls looks like the honest derivation. It is not: at
            # LLM_TIMEOUT_S=180 that is a twelve-minute ceiling before a genuinely stuck
            # request is reported, which is a worse deadline than the broken one. Those
            # calls do not each run to the cap; measured live, the report lane needs
            # somewhat over 120s cold and 15s warm. This is a CEILING on a hang, not a
            # budget for the slow path, and 420s was the value verified to let every
            # measured lane complete.
            self.WORKFLOW_TIMEOUT_S = max(120, int(llm_s * 2) + 60)
        elif self.WORKFLOW_TIMEOUT_S <= llm_s:
            _logger.warning(
                "WORKFLOW_TIMEOUT_S=%ss is not longer than LLM_TIMEOUT_S=%ss — any lane "
                "that makes even one full-length LLM call will be killed mid-flight and "
                "report a degraded answer rather than an error naming this deadline.",
                self.WORKFLOW_TIMEOUT_S,
                int(llm_s),
            )
        return self

    # ── Backward-compat property for BLDG1_ABOX_FILE → BUILDING_ABOX_FILE ─────
    @property
    def BLDG1_ABOX_FILE(self) -> str:
        """Deprecated alias for BUILDING_ABOX_FILE. Kept for backward compatibility."""
        return self.BUILDING_ABOX_FILE

    @BLDG1_ABOX_FILE.setter
    def BLDG1_ABOX_FILE(self, value: str) -> None:
        self.BUILDING_ABOX_FILE = value

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Load OpenAI credentials from orchestrator/agents/.env if available
        agents_env_path = Path("/app/agents/.env")
        if agents_env_path.exists():
            from dotenv import load_dotenv

            load_dotenv(agents_env_path, override=True)  # Override existing env vars
            # Override with values from agents/.env if present
            if os.getenv("OPENAI_API_KEY"):
                self.OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
            if os.getenv("OPENAI_MODEL"):
                self.OPENAI_MODEL = os.getenv("OPENAI_MODEL")


# Settings changed in the console since this container was made: read from .env again, so that a
# restart is enough to apply them (shared/saved_settings.py).
_changed_in_console = saved_settings.apply()

# Global settings instance
settings = Settings()


def _load_building_yaml(s: "Settings") -> None:
    """
    Load building-specific values from YAML config file.
    Values from the YAML file are applied ONLY if the corresponding env var
    has not been explicitly set (i.e., still has its default value).
    """
    if not _YAML_AVAILABLE:
        return
    # Resolve config file path
    config_path = Path(s.BUILDING_CONFIG_FILE)
    if not config_path.is_absolute():
        # Try relative to /app (Docker) first, then cwd
        app_path = Path("/app") / config_path
        cwd_path = Path.cwd() / config_path
        if app_path.exists():
            config_path = app_path
        elif cwd_path.exists():
            config_path = cwd_path
        else:
            return  # No YAML file found, use defaults/env vars
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        building = data.get("building", {})
        # Only apply YAML value if env var not explicitly set
        env = os.environ
        if "BUILDING_ID" not in env and building.get("id"):
            s.BUILDING_ID = building["id"]
        if "BUILDING_NAME" not in env and building.get("name"):
            s.BUILDING_NAME = building["name"]
        if "BUILDING_NAMESPACE" not in env and building.get("namespace"):
            s.BUILDING_NAMESPACE = building["namespace"]
        if "BUILDING_PREFIX" not in env and building.get("prefix"):
            s.BUILDING_PREFIX = building["prefix"]
        if "BUILDING_TIMEZONE" not in env and building.get("timezone"):
            s.BUILDING_TIMEZONE = building["timezone"]
        # Ontology files
        if "BRICK_TBOX_FILE" not in env and data.get("building", {}).get("tbox_file"):
            s.BRICK_TBOX_FILE = data["building"]["tbox_file"]
        # BUILDING_ABOX_FILE (formerly BLDG1_ABOX_FILE — alias retained)
        if (
            "BUILDING_ABOX_FILE" not in env
            and "BLDG1_ABOX_FILE" not in env
            and data.get("building", {}).get("abox_file")
        ):
            s.BUILDING_ABOX_FILE = data["building"]["abox_file"]
    except Exception:
        pass  # YAML errors are non-fatal — defaults/env vars remain


_INPUT_SEARCH_ROOTS = (Path("/app/input"), Path("input"))


def resolve_building_dir(building_id: str, input_root: Optional[Path] = None) -> Optional[Path]:
    """Return the directory holding the active building's config files.

    Single source of truth for per-building file resolution (2026-06-13).
    Two layouts are supported, checked in this order:

      1. NESTED — ``input/<building_id>/``
         Used by staging (`onboard_building.py --scaffold`), the archive
         replacement sets, and test fixtures.
      2. FLAT — ``input/`` itself, when ``input/building.yaml`` declares this
         ``building_id``. This is the production layout: OntoSage serves ONE
         building at a time, so the active building's files live directly in
         the input root next to the shared schema files.

    Returns None when neither layout matches (callers treat that as
    "feature absent" or fail loudly, as appropriate).
    """
    roots = [input_root] if input_root is not None else list(_INPUT_SEARCH_ROOTS)

    for root in roots:
        if root is None or not root.is_dir():
            continue
        nested = root / building_id
        if nested.is_dir():
            return nested

    for root in roots:
        if root is None or not root.is_dir():
            continue
        root_yaml = root / "building.yaml"
        if not root_yaml.is_file():
            continue
        try:
            import yaml as _yaml

            with open(root_yaml, "r", encoding="utf-8") as fh:
                declared = (_yaml.safe_load(fh) or {}).get("building_id")
            if declared == building_id:
                return root
        except Exception:
            continue
    return None


def resolve_building_file(
    building_id: str, *relative: str, input_root: Optional[Path] = None
) -> Optional[Path]:
    """Return the path of a per-building file/dir if it exists, else None.

    Example: ``resolve_building_file("bldg1", "feeds.yaml")`` finds
    ``input/bldg1/feeds.yaml`` (nested) or ``input/feeds.yaml`` (flat).
    """
    d = resolve_building_dir(building_id, input_root=input_root)
    if d is None:
        return None
    p = d.joinpath(*relative)
    return p if p.exists() else None


def _load_per_building_yaml(s: "Settings") -> None:
    """Phase 9 — also read the active building's `building.yaml` so that the
    same file driving per-building floor plans / storage / aliases can also
    set BUILDING_NAME and BUILDING_NAMESPACE.

    Resolved via `resolve_building_dir()` — supports both the flat layout
    (`input/building.yaml`, production) and the nested layout
    (`input/<BUILDING_ID>/building.yaml`, staging/tests).

    Env vars always win over YAML; YAML always wins over hardcoded defaults.
    Non-fatal on any error.
    """
    try:
        import yaml as _yaml

        bldg_dir = resolve_building_dir(s.BUILDING_ID)
        if bldg_dir is None:
            return
        yaml_path = bldg_dir / "building.yaml"
        if not yaml_path.exists():
            return
        with open(yaml_path, "r", encoding="utf-8") as fh:
            data = _yaml.safe_load(fh) or {}
        env = os.environ
        if "BUILDING_NAME" not in env and data.get("building_name"):
            s.BUILDING_NAME = data["building_name"]
        if "BUILDING_NAMESPACE" not in env and data.get("ontology_namespace"):
            # building.yaml uses `ontology_namespace`; keep the settings
            # field name unchanged for compat.
            s.BUILDING_NAMESPACE = data["ontology_namespace"]
        if "BUILDING_PREFIX" not in env and data.get("ontology_prefix"):
            # The short SPARQL prefix label (e.g. 'bldg') the namespace binds to.
            s.BUILDING_PREFIX = data["ontology_prefix"]
        _take_the_timezone(s, data.get("timezone") or data.get("building_timezone"))
    except Exception:
        pass


def _take_the_timezone(s: "Settings", stated: Any) -> None:
    """The building's own timezone, which wins over the environment's.

    The one exception to "env vars always win": every ``.env`` is a copy of ``.env.example`` and
    says Europe/London, so a building that wrote ``timezone: America/New_York`` in its own file
    had "today" and "at nine" read in London's (BUG-2178). `building_context` already took the
    file's first, and the two disagreed.
    """
    if not stated or str(stated) == s.BUILDING_TIMEZONE:
        return
    from zoneinfo import ZoneInfo

    try:
        ZoneInfo(str(stated))
    except Exception:
        logging.getLogger(__name__).warning(
            f"building.yaml: '{stated}' is no IANA timezone; {s.BUILDING_TIMEZONE} is used"
        )
        return
    if "BUILDING_TIMEZONE" in os.environ:
        logging.getLogger(__name__).warning(
            f"BUILDING_TIMEZONE={s.BUILDING_TIMEZONE} in the environment and timezone: {stated} "
            "in building.yaml differ; the building's own file is used"
        )
    s.BUILDING_TIMEZONE = str(stated)


# Apply YAML overrides after env-based init
_load_building_yaml(settings)
_load_per_building_yaml(settings)


def _warn_if_building_id_default(s: Settings) -> None:
    """Soft validation: warn (don't fail) when BUILDING_ID is a generic default.

    Production deployments for new buildings should set BUILDING_ID explicitly
    via env var or building.yaml.  Generic defaults like 'bldg1' are reserved
    for the legacy Abacws development environment.
    """
    env_set = "BUILDING_ID" in os.environ
    is_legacy_default = s.BUILDING_ID in ("bldg1", "bldg2", "bldg3")
    if is_legacy_default and not env_set:
        import logging

        _log = logging.getLogger("shared.config")
        _log.warning(
            "BUILDING_ID is at legacy default '%s'. For production deployments "
            "of new buildings, set BUILDING_ID explicitly via env var or "
            "config/building_config.yaml.",
            s.BUILDING_ID,
        )


_warn_if_building_id_default(settings)


def get_llm_config() -> dict:
    """
    Get LLM configuration based on provider.
    Returns dict with model params; 'model_fast' is the lightweight model for
    intent classification, SPARQL generation, and rewrites.
    """
    reasoning = (settings.LLM_REASONING_EFFORT or "").strip().lower()
    if reasoning not in ("low", "medium", "high"):
        reasoning = ""  # anything else means "leave the provider default alone"

    if settings.MODEL_PROVIDER == "openai":
        return {
            "provider": "openai",
            "model": settings.OPENAI_MODEL,
            "model_fast": settings.OPENAI_MODEL_FAST,
            "api_key": settings.OPENAI_API_KEY,
            "temperature": settings.OPENAI_TEMPERATURE,
            # not forwarded to the OpenAI clients: the fast model (gpt-4o-mini)
            # rejects the parameter, and mixing per-client support is a trap.
        }
    elif settings.MODEL_PROVIDER == "hosted":
        return {
            "provider": "hosted",
            "base_url": settings.HOSTED_LLM_BASE_URL,
            "model": settings.HOSTED_LLM_MODEL,
            "model_fast": settings.HOSTED_LLM_MODEL,
            "api_key": settings.HOSTED_LLM_API_KEY,
            "temperature": settings.OPENAI_TEMPERATURE,
        }
    elif settings.MODEL_PROVIDER == "cloud":
        return {
            "provider": "ollama_cloud",
            "base_url": settings.OLLAMA_CLOUD_BASE_URL,
            "model": settings.OLLAMA_CLOUD_MODEL,
            "model_fast": settings.OLLAMA_CLOUD_MODEL,  # same model for cloud Ollama
            "api_key": settings.OLLAMA_CLOUD_API_KEY,
            "temperature": settings.OPENAI_TEMPERATURE,
            "reasoning_effort": reasoning,
        }
    else:  # local (Ollama)
        return {
            "provider": "ollama",
            "base_url": settings.OLLAMA_BASE_URL,
            "model": settings.OLLAMA_MODEL,
            "model_fast": settings.OLLAMA_MODEL,  # same model for local Ollama
            "temperature": settings.OPENAI_TEMPERATURE,
        }


def get_embedding_config() -> dict:
    """
    Get embedding configuration based on provider
    """
    if settings.EMBEDDING_PROVIDER == "openai":
        return {
            "provider": "openai",
            "model": settings.EMBEDDING_MODEL_OPENAI,
            "api_key": settings.OPENAI_API_KEY,
            "dimensions": settings.EMBEDDING_DIMENSION_OPENAI,
        }
    else:  # local
        return {
            "provider": "local",
            "model": settings.EMBEDDING_MODEL_LOCAL,
            "dimensions": settings.EMBEDDING_DIMENSION_LOCAL,
        }


def validate_config():
    """
    Validate configuration based on chosen providers.
    Raises ValueError if required settings are missing or semantically invalid.
    Returns True on success.
    """
    # ── API key checks ────────────────────────────────────────────────────────
    if settings.MODEL_PROVIDER == "openai" and not settings.OPENAI_API_KEY:
        raise ValueError("OPENAI_API_KEY is required when MODEL_PROVIDER=openai")

    if settings.MODEL_PROVIDER == "hosted" and not settings.HOSTED_LLM_API_KEY:
        raise ValueError("HOSTED_LLM_API_KEY is required when MODEL_PROVIDER=hosted")

    if settings.MODEL_PROVIDER == "cloud" and not settings.OLLAMA_CLOUD_API_KEY:
        raise ValueError("OLLAMA_CLOUD_API_KEY is required when MODEL_PROVIDER=cloud")

    if settings.EMBEDDING_PROVIDER == "openai" and not settings.OPENAI_API_KEY:
        raise ValueError("OPENAI_API_KEY is required when EMBEDDING_PROVIDER=openai")

    if settings.STT_PROVIDER == "openai" and not settings.OPENAI_API_KEY:
        raise ValueError("OPENAI_API_KEY is required when STT_PROVIDER=openai")

    # ── C.4: Semantic correctness checks ─────────────────────────────────────

    # BUILDING_NAMESPACE must end with '#' or '/'
    ns = settings.BUILDING_NAMESPACE
    if ns and not (ns.endswith("#") or ns.endswith("/")):
        raise ValueError(
            f"BUILDING_NAMESPACE must end with '#' or '/' (got: {ns!r}). "
            # Shows the SHAPE without naming a host that resolves. `example.com` is a
            # real registered domain and this string has been copied into a .env before.
            "It must be the building's own namespace, ending in '#' or '/'."
        )

    # SECRET_KEY must not be the default placeholder in production-like envs
    _is_default_key = settings.SECRET_KEY == "change-me-in-production-use-32-random-bytes"
    if settings.RBAC_ENABLED and _is_default_key:
        raise ValueError(
            "SECRET_KEY must be changed from the default value when RBAC_ENABLED=true. "
            "Generate a strong random key (e.g. `openssl rand -hex 32`)."
        )
    elif _is_default_key:
        import logging as _logging

        _logging.getLogger("shared.config").warning(
            "SECRET_KEY is still the default placeholder. "
            "Set a strong random key before deploying to production."
        )

    return True


async def validate_config_async():
    """
    Async version — performs lightweight connectivity probes in addition to
    the synchronous checks.  Non-fatal: logs warnings rather than raising for
    network checks so that offline/CI environments still start up.

    Returns a dict {"ok": bool, "errors": [...], "warnings": [...]}.
    """
    errors: list = []
    warnings: list = []

    # Run synchronous checks first
    try:
        validate_config()
    except ValueError as e:
        errors.append(str(e))

    # ── GraphDB reachability ──────────────────────────────────────────────────
    try:
        import httpx

        url = f"http://{settings.GRAPHDB_HOST}:{settings.GRAPHDB_PORT}/rest/info"
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(url)
            if resp.status_code >= 500:
                warnings.append(f"GraphDB returned {resp.status_code} at {url}")
    except Exception as e:
        warnings.append(
            f"GraphDB unreachable at {settings.GRAPHDB_HOST}:{settings.GRAPHDB_PORT} — {e}"
        )

    # ── Code executor health ──────────────────────────────────────────────────
    try:
        import httpx

        url = f"http://{settings.CODE_EXECUTOR_HOST}:{settings.CODE_EXECUTOR_PORT}/health"
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(url)
            if not resp.is_success:
                warnings.append(f"Code executor unhealthy: {resp.status_code}")
    except Exception as e:
        warnings.append(
            f"Code executor unreachable at {settings.CODE_EXECUTOR_HOST}:{settings.CODE_EXECUTOR_PORT} — {e}"
        )

    return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}
