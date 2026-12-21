"""Tests always start in rule-based mode, whatever .env says, so they are fast and
never call a real LLM. Tests that need an LLM patch the provider themselves."""
from app import config

config.LLM_PROVIDER = "extractive"
# Do not load BAAI/bge-small-en-v1.5 during unit tests. Retrieval tests inject a
# stand-in embedder and patch SEMANTIC_RETRIEVAL on themselves.
config.SEMANTIC_RETRIEVAL = False
