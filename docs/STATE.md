# Project State (`STATE.md`)

* **Last Updated**: `2027-01-02`
* **Active Integration Branch**: `develop`
* **License**: `Apache-2.0` (`LICENSE` + `NOTICE`)
* **Project Mandate (`UD-009`)**: Public Engineering Portfolio Piece + Clean-Room Enterprise/Workplace-Viable FinCrime Deep Research Platform

---

## 1. Component Readiness Matrix

| Component | Status | Location / Tracking | Notes |
| :--- | :--- | :--- | :--- |
| **Architecture Specification** | `COMPLETE (v0.1)` | [`docs/architecture.md`](architecture.md) | 2-tier Vault + Delta pipeline, 4-gate validator, Audit Spine primitives. |
| **Governance & Decision Segregation** | `COMPLETE (v2.7)` | [`docs/DECISIONS.md`](DECISIONS.md), [`AGENTS.md`](../AGENTS.md) | `UD-001..032` active; `LD-001..025` `RATIFIED`; `LD-026..027` `PROVISIONAL` (`M18`–`M19` review queue). |
| **Universal Authority Ledger Spec** | `COMPLETE (v0.3)` | [`docs/universal_authority_ledger.md`](universal_authority_ledger.md) | 23 ratified global/sovereign/index/directory sources across 27+ profiled domains (including `sanctionslist.fcdo.gov.uk` & `oecd-ilibrary.org`). |
| **`robots.txt` & Sitemap Recon CLIs** | `COMPLETE` | [`scripts/recon_sitemaps.py`](../scripts/recon_sitemaps.py), [`scripts/recon_domestic_authorities.py`](../scripts/recon_domestic_authorities.py) | Single-pass stdlib recon across universal & seeded domestic domains (`UD-012`). |
| **Python Package & Pytest Suite** | `COMPLETE` | [`pyproject.toml`](../pyproject.toml), [`src/fincrime_research/`](../src/fincrime_research), [`tests/`](../tests) | All **73 portable unit tests passing**, covering SSRF/XML/archive guards, FinCEN 10-section lens isolation, `Table 0` unified dossier rollup, `chunks_fts` BM25 routing, FATF Grey/Black List status (`Slot S2.01`), SQLite `AuditSpineStore`, `SHA-256` JSON Audit Bundles, Run-to-Run Risk Delta Matrices (`Table Δ0`/`ΔA`/`ΔB`), Multi-Country Portfolio Benchmarks (`Table Π0`–`ΠC`), and `examples/` clean-room cryptographic verification. |
| **Single-Pass Sitemap-ISO Harvester & Escalation Queue** | `COMPLETE (M1)` | [`harvester.py`](../src/fincrime_research/ledger/harvester.py), [`ocindex.py`](../src/fincrime_research/ledger/ocindex.py), [`docs/inventory_escalation_queue.md`](inventory_escalation_queue.md) | Indexed 19,347 XML-sitemap URLs + 390 `ocindex.net` URLs across all 193 countries; [Issue #1](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/1) closed. |
| **External Tier-0 FATF Corpus** | `VERIFIED (200 ISO3)` | Configured via `FATF_RAG_DB_PATH` (`.env.example`) | 10,863 `ratings_truth`, 30,039 `ratings_history`, 10,863 `corpus_sync_audit`, and 119,728 `chunks` verified read-only (`200/200` ISO-3 codes mapped). |
| **Country Authority Seeders & Pre-Flight Truth** | `COMPLETE (M2 & M15)` | [`seeders.py`](../src/fincrime_research/ledger/seeders.py), [`iosco_and_feeds.py`](../src/fincrime_research/ledger/iosco_and_feeds.py), [`fatf_bootstrap.py`](../src/fincrime_research/ledger/fatf_bootstrap.py), [Issue #21 (`M15`)](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/21) | 175 Egmont FIUs + 63 BIS Central Banks + 157 CC0 `IOSCO-DIRECTORY` Securities/Financial Regulators + 69 `fatf_rag.db`-bootstrapped agencies = **464 domestic Tier-1 authorities**. |
| **Tier-0 Vault Bridge, Indices Vault & INCSR Store** | `COMPLETE (M3, M7 & M9)` | [`fatf_bridge.py`](../src/fincrime_research/vault/fatf_bridge.py), [`indices_store.py`](../src/fincrime_research/vault/indices_store.py), [`incsr_store.py`](../src/fincrime_research/vault/incsr_store.py), [Issue #12 (`M9`)](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/12) | Read-only `FatfVaultClient` (`C-06` safe) + `IndicesVaultStore` (**`29,548` verified observations**: `19,686` GI-TOC OC Index + `2,491` TI CPI `2012–2025` + `7,194` World Bank WGI `2020–2025` + `177` Basel AML Index Public PDF/CSV/XLSX + TJN FSI/CTHI CSV loader) + `IncsrVintageStore` (`EV-INCSR-*`). |
| **Crawlberg/Kreuzberg, On-Demand Lead Fetcher & Feeds** | `COMPLETE (M4, M7–M10, M13)` | [`src/fincrime_research/ingestion/`](../src/fincrime_research/ingestion), [`lead_fetcher.py`](../src/fincrime_research/ingestion/lead_fetcher.py), [`oecd_wgb.py`](../src/fincrime_research/ledger/oecd_wgb.py), [`imf_catalog.py`](../src/fincrime_research/ledger/imf_catalog.py), [Issue #18 (`M13`)](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/18) | Bounded cache-first `OnDemandLeadFetcher` connecting `authority_ledger.db` (`19,347` harvested URLs + `390` `ocindex.net` PDFs + `307` domestic FIUs/Central Banks + `266` `OECD-WGB` evaluations + `814` `IMF-A4`/`IMF-FSAP-BCP` reports across `192` jurisdictions) directly into `SectionResearchOrchestrator` (`--fetch-live-leads`). |
| **Subject Map DAG, 4-Gate Validator, Audit Spine, Diff & Portfolio Benchmark** | `COMPLETE (M5–M6, M11–M12, M14, M16–M19)` | [`config/specs/`](../config/specs), [`validation/portfolio_benchmark.py`](../src/fincrime_research/validation/portfolio_benchmark.py), [`examples/`](../examples), [Issue #26 (`M18`)](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/26), [Issue #27 (`M19`)](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/27) | Clean-room **10-section suite**, `Table 0` rollup, immutable SQLite `AuditSpineStore`, `SHA-256` JSON Audit Bundles, Run-to-Run Risk Delta Matrices (`Table Δ0`/`ΔA`/`ΔB`), Multi-Country Portfolio Risk Benchmarks (`Table Π0`–`ΠC`), and published `examples/` showcase (`IR`, `MX`, `PA`, `MT`). |
| **Remote CI, SAST, SCA & Secret Scanning** | `ACTIVE` | [`.github/workflows/ci-security.yml`](../.github/workflows/ci-security.yml), [`security.py`](../src/fincrime_research/security.py) | Runs Python 3.11/3.12 `pytest`, `bandit` SAST, `pip-audit` dependency CVE scan, `gitleaks` full-history secret scan, and clean-room path hygiene on every push/PR (`UD-015`). |

---

## 2. Verified Reconnaissance Facts (2027-01-01)

* **100% `<lastmod>` XML Sitemaps Confirmed**: `www.fincen.gov` (3,387 URLs), `gfintegrity.org` (dedicated report sitemap), `taxjustice.net` (2,346+ posts), `oxpeckers.org` (487 posts + 842 tags), `www.worldbank.org`, `star.worldbank.org` (335 URLs), and `egmontgroup.org` (exposes FIU roster path).
* **Client-Rendered SPA Dashboards Confirmed**: `ocindex.net` and `fsi.taxjustice.net` do not expose per-country rows in XML sitemaps; routed to bulk CSV/XLSX ingestion + deterministic URL templates.
* **CDN Bot-Header Filtering Confirmed**: `www.state.gov` and `www.fatf-gafi.org` return `HTTP 403` to bare non-browser HTTP clients; routed cleanly to offline public PDF corpus ingestion (`fatf_rag.db` and annual INCSR Vol. I/II PDFs).

---

## 3. Open User Review Queue & Hold Items (No Blockers)

* **Provisional Review Items (`LD-026`–`LD-027`)**: Multi-country lexicographic risk ranking / `[0, 100]` polarity-normalized index scaling (`LD-026`) and `Apache-2.0` commercial clean-room `examples/` staging filter (`LD-027`) ready for user review (`LD-001`..`LD-025` all `RATIFIED`).
* **External Project Hold (`UD-019`)**: `FATF-TYP` distilled MER case-study bridge is intentionally held off while that separate project is actively being built externally.
* **Local Machine Follow-Up (Optional)**: Run `sonar auth login -o <org-key>` (via `~/.local/share/sonarqube-cli/bin/sonar`) when back at a local terminal to complete SonarQube Cloud onboarding (`sonarqube-cli` `v1.15.0` compatible).
