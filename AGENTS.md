# AI Agent Governance & Clean-Room Protocol

This repository serves both as an engineering **portfolio showcase** and as a **clean-room, enterprise-ready Financial Crimes compliance platform** (`UD-009`). Any AI assistant or coding agent operating in this repository MUST obey the rules below.

---

## 1. Strict Segregation of User vs. LLM Decisions (`docs/DECISIONS.md`)

`docs/DECISIONS.md` is partitioned into two strictly separated ledgers:

1. **Section A — User / Architect Decisions (`UD-xxx`)**:
   * **Read-only to AI agents** unless the human user explicitly states a new requirement, ratifies an `LD-xxx` proposal, or issues an explicit override in conversation.
   * Never silently edit, reinterpret, or delete an active `UD-xxx` entry. When the user issues an override, mark the prior entry `SUPERSEDED_BY: UD-yyy` and log the transition in Section C (*Override & Ratification Log*).
2. **Section B — LLM Provisional Proposals (`LD-xxx`)**:
   * Whenever an AI agent introduces a non-trivial low-level implementation choice, schema detail, library selection, validation threshold, retry limit, or heuristic not explicitly dictated by the user, the agent **MUST** record an `LD-xxx` entry with status `PROVISIONAL`.
   * An `LD-xxx` entry remains `PROVISIONAL` until the user explicitly marks it `RATIFIED` or `OVERRIDDEN`.
3. **Do Not Pre-Empt User Architecture (Ask First)**:
   * Because this repository showcases the User's own FinCrime and systems architecture (`UD-009`), agents **MUST NOT** pitch unsolicited subsystem designs or pad [`docs/PLAN.md`](docs/PLAN.md) with `[LLM-DERIVED]` product/architecture features before asking how the User intends that subsystem to work.
   * Always ask the User to state their architectural intent for the next subsystem first; reserve `LD-xxx` / `[LLM-DERIVED]` strictly for low-level implementation mechanics inside a User-directed design.

---

## 2. State & Plan Synchronization

* Update [`docs/STATE.md`](docs/STATE.md) whenever a milestone, reconnaissance run, schema migration, or core module changes status.
* Update [`docs/PLAN.md`](docs/PLAN.md) when tasks are added, re-ordered, or completed, tagging every task's origin as `[USER]` or `[LLM-DERIVED]`.

---

## 3. Enterprise Clean-Room & Compliance Hygiene (`UD-009`)

* **Portability**: Never hardcode machine-local filesystem paths (e.g., `/home/<user>/...`) in committed code, tests, or docs. Use environment variables documented in `.env.example`.
* **IP & Data Boundaries**: Commit only clean-room code and public-domain/open-source configurations. Never commit proprietary, employer-confidential, or restricted datasets, API keys, or `.db` binaries.
* **Web & ToS Compliance**: Respect `robots.txt` directives, rate limits, and Terms of Service across all data-ingestion code. Never implement WAF-evasion, bot-spoofing, or access-control bypasses; route restricted portals to official APIs, official bulk datasets, or offline public PDF ingestion.
