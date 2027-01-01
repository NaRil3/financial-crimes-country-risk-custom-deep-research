# Project State (`STATE.md`)

* **Last Updated**: `2027-01-01`
* **Active Integration Branch**: `develop`
* **License**: `Apache-2.0` (`LICENSE` + `NOTICE`)
* **Project Mandate (`UD-009`)**: Public Engineering Portfolio Piece + Clean-Room Enterprise/Workplace-Viable FinCrime Deep Research Platform

---

## 1. Component Readiness Matrix

| Component | Status | Location / Tracking | Notes |
| :--- | :--- | :--- | :--- |
| **Architecture Specification** | `COMPLETE (v0.1)` | [`docs/architecture.md`](architecture.md) | 2-tier Vault + Delta pipeline, 4-gate validator, Audit Spine primitives. |
| **Governance & Decision Segregation** | `COMPLETE (v0.6)` | [`docs/DECISIONS.md`](DECISIONS.md), [`AGENTS.md`](../AGENTS.md) | `UD-001..014` active; `LD-001..011` tracked as `PROVISIONAL`. |
| **Universal Authority Ledger Spec** | `COMPLETE (v0.3)` | [`docs/universal_authority_ledger.md`](universal_authority_ledger.md) | 23 ratified global/sovereign/index/directory sources across 25+ profiled domains. |
| **`robots.txt` & Sitemap Recon CLI** | `WORKING` | [`scripts/recon_sitemaps.py`](../scripts/recon_sitemaps.py) | Stdlib Python CLI covering all 24 v0.3 target domains. |
| **Python Package & SQLite Gate A Store** | `COMPLETE` | [`pyproject.toml`](../pyproject.toml), [`src/fincrime_research/`](../src/fincrime_research), [`tests/`](../tests) | Portable `Settings`, SQLite v0.3 Authority Ledger store, and unit tests passing (`25 passed`). |
| **Single-Pass Sitemap-ISO Harvester & Escalation Queue** | `COMPLETE (M1)` | [`harvester.py`](../src/fincrime_research/ledger/harvester.py), [`ocindex.py`](../src/fincrime_research/ledger/ocindex.py), [`docs/inventory_escalation_queue.md`](inventory_escalation_queue.md) | Indexed 19,347 XML-sitemap URLs + 390 `ocindex.net` URLs across all 193 countries (`ocindex.net` resolved via Chromium); [Issue #1](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/1) closed. |
| **External Tier-0 FATF Corpus** | `VERIFIED (200 ISO3)` | Configured via `FATF_RAG_DB_PATH` (`.env.example`) | 10,863 `ratings_truth` rows, 30,039 `ratings_history` rows, 10,863 `corpus_sync_audit` rows, and 119,728 `chunks` verified read-only (`200/200` ISO-3 codes mapped). |
| **Country Authority Seeders & Pre-Flight Truth** | `IN_PROGRESS (M2)` | [`seeders.py`](../src/fincrime_research/ledger/seeders.py), [`fatf_bridge.py`](../src/fincrime_research/vault/fatf_bridge.py), [Issue #2 (`M2`)](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/2) | 175 Egmont FIU + 63 BIS Central Bank domains joined with `fatf_rag.db` + `indices_vault.db` via `PreflightTruthResolver` (`UD-013`, `UD-014`). |
| **Tier-0 Vault Bridge & Indices Vault** | `IN_PROGRESS (M3)` | [`indices_store.py`](../src/fincrime_research/vault/indices_store.py), [`ingest_indices_vault.py`](../scripts/ingest_indices_vault.py), [Issue #3 (`M3`)](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/3) | `FatfVaultClient` + `IndicesVaultStore` (`19,686` cell-anchored OC Index observations across `2021/2023/2025` + generic CSV ingester for CPI/Basel/FSI/WGI) live; INCSR vintage corpus remaining. |
| **Crawlberg/Kreuzberg + Markdown FSMs** | `PLANNED` | [Issue #4 (`M4`)](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/4) | Heading-Stack & Pipe-Table Stitcher deterministic slicers. |
| **Subject Map DAG & 4-Gate Validator** | `PLANNED` | [Issue #5 (`M5`)](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/5) | Python Gates A–C + grammar-locked local LLM Gate D + Markdown table renderer. |

---

## 2. Verified Reconnaissance Facts (2027-01-01)

* **100% `<lastmod>` XML Sitemaps Confirmed**: `www.fincen.gov` (3,387 URLs), `gfintegrity.org` (dedicated report sitemap), `taxjustice.net` (2,346+ posts), `oxpeckers.org` (487 posts + 842 tags), `www.worldbank.org`, `star.worldbank.org` (335 URLs), and `egmontgroup.org` (exposes FIU roster path).
* **Client-Rendered SPA Dashboards Confirmed**: `ocindex.net` and `fsi.taxjustice.net` do not expose per-country rows in XML sitemaps; routed to bulk CSV/XLSX ingestion + deterministic URL templates.
* **CDN Bot-Header Filtering Confirmed**: `www.state.gov` and `www.fatf-gafi.org` return `HTTP 403` to bare non-browser HTTP clients; routed cleanly to offline public PDF corpus ingestion (`fatf_rag.db` and annual INCSR Vol. I/II PDFs).

---

## 3. Open User Review Queue (No Blockers, Optional Ratification)

* Review `LD-001` through `LD-006` in [`docs/DECISIONS.md`](DECISIONS.md) at any time to ratify or override provisional LLM choices (including whether to add Sanctions, OECD Bribery, Transparency International CPI, and Basel AML Index into Ledger v0.3).
