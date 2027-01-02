"""Portable environment-driven configuration (enforces UD-009 zero hardcoded local paths)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


def _parse_dotenv(dotenv_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not dotenv_path.is_file():
        return values
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip().strip("\"'")
    return values


@dataclass(frozen=True)
class Settings:
    """Runtime configuration resolved from environment variables or an optional .env file."""

    fatf_rag_db_path: Path | None
    authority_ledger_db_path: Path
    indices_vault_db_path: Path
    incsr_vault_db_path: Path
    live_evidence_db_path: Path
    audit_spine_db_path: Path
    local_llm_base_url: str
    local_llm_model: str

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        dotenv_path: Path | None = None,
    ) -> Settings:
        merged: dict[str, str] = {}
        if dotenv_path is not None:
            merged.update(_parse_dotenv(dotenv_path))
        source_env = os.environ if env is None else env
        merged.update(source_env)

        raw_fatf = merged.get("FATF_RAG_DB_PATH", "").strip()
        fatf_path = Path(raw_fatf) if raw_fatf else None

        return cls(
            fatf_rag_db_path=fatf_path,
            authority_ledger_db_path=Path(
                merged.get("AUTHORITY_LEDGER_DB_PATH", "./data/authority_ledger.db")
            ),
            indices_vault_db_path=Path(
                merged.get("INDICES_VAULT_DB_PATH", "./data/indices_vault.db")
            ),
            incsr_vault_db_path=Path(
                merged.get("INCSR_VAULT_DB_PATH", "./data/incsr_vault.db")
            ),
            live_evidence_db_path=Path(
                merged.get("LIVE_EVIDENCE_DB_PATH", "./data/live_evidence.db")
            ),
            audit_spine_db_path=Path(
                merged.get("AUDIT_SPINE_DB_PATH", "./data/audit_spine.db")
            ),
            local_llm_base_url=merged.get("LOCAL_LLM_BASE_URL", "http://127.0.0.1:8080/v1"),
            local_llm_model=merged.get("LOCAL_LLM_MODEL", "qwen2.5-14b-instruct"),
        )
