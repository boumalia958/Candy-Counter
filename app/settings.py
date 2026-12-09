"""Configuration centrale : chemins, modèle, bornes. Lue une seule fois à l'import."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]

load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.getenv("CANDY_DATA_DIR", ROOT / "data"))
TRACES_DIR = Path(os.getenv("CANDY_TRACES_DIR", ROOT / "traces"))
WEB_DIR = ROOT / "web"
PROMPTS_DIR = ROOT / "app" / "prompts"
# Sources de vérité fournies par le module 3.1 (copiées vers data/ au premier lancement).
# Copie embarquée dans assets/ pour que le dépôt soit autonome (hors du dépôt de formation).
ASSETS_DIR = Path(os.getenv("CANDY_ASSETS_DIR", ROOT / "assets"))

def _v1_endpoint(endpoint: str) -> str:
    """URL de base de l'API v1 d'Azure OpenAI, quelle que soit la forme copiée depuis le portail."""
    endpoint = endpoint.strip().rstrip("/")
    if not endpoint:
        return ""
    return endpoint if endpoint.endswith("/v1") else f"{endpoint}/openai/v1"


# Fournisseur LLM : "azure" | "anthropic" ; vide = azure si une clé Azure est présente.
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "").strip().lower()
AZURE_ENDPOINT = _v1_endpoint(os.getenv("AZURE_OPENAI_ENDPOINT", ""))
AZURE_API_KEY = os.getenv("AZURE_OPENAI_API_KEY", "").strip()
AZURE_MODEL = os.getenv("CANDY_AZURE_MODEL", "gpt-6-luna")  # nom du déploiement (cf. module 2.1)

MODEL = os.getenv("CANDY_MODEL", "claude-sonnet-5-5")  # modèle Anthropic (fournisseur anthropic)

MAX_ITERATIONS = 8  # boucle agentic : nombre maximal d'appels LLM par tour
MAX_MESSAGE_CHARS = 2000  # garde-fou d'entrée
MAX_DAYS_AHEAD = 14  # un retrait ne peut pas être programmé au-delà
MAX_CARDS = 6  # cartes produit affichées par tour
