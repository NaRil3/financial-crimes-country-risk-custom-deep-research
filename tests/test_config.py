"""Unit tests for portable environment configuration (UD-009)."""

from pathlib import Path

from fincrime_research.config import Settings


def test_settings_defaults_without_hardcoded_user_paths():
    cfg = Settings.from_env(env={})
    assert cfg.fatf_rag_db_path is None
    assert cfg.authority_ledger_db_path == Path("./data/authority_ledger.db")
    assert cfg.live_evidence_db_path == Path("./data/live_evidence.db")
    assert "/home/" not in str(cfg.authority_ledger_db_path)


def test_settings_loads_dotenv_and_env_override(tmp_path: Path):
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "FATF_RAG_DB_PATH=/mnt/vault/fatf_rag.db\nLOCAL_LLM_MODEL=qwen2.5-32b-instruct\n",
        encoding="utf-8",
    )
    cfg = Settings.from_env(
        env={"LOCAL_LLM_MODEL": "gemma-3-27b-it"},
        dotenv_path=dotenv,
    )
    assert cfg.fatf_rag_db_path == Path("/mnt/vault/fatf_rag.db")
    assert cfg.local_llm_model == "gemma-3-27b-it"
