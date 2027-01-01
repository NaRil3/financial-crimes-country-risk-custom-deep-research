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
| **Governance & Decision Segregation** | `COMPLETE (v0.1)` | [`docs/DECISIONS.md`](DECISIONS.md), [`AGENTS.md`](../AGENTS.md) | `UD-001..009` locked; `LD-001..006` queued as `PROVISIONAL`. |
| **Universal Authority Ledger Spec** | `DRAFT (v0.2)` | [`docs/universal_authority_ledger.md`](universal_authority_ledger.md) | 16 initial global/thematic/seeder domains profiled via live recon. |
| **`robots.txt` & Sitemap Recon CLI** | `WORKING` | [`scripts/recon_sitemaps.py`](../scripts/recon_sitemaps.py) | Stdlib Python CLI; supports `www.` fallback & recursive `<sitemapindex>` unrolling. |
| **External Tier-0 FATF Corpus** | `READY (External)` | Configured via `FATF_RAG_DB_PATH` (`.env.example`) | 119,728 chunks across 576 MER/FUR reports with `is_superseded`, `conclusion_chunk_id`, FTS5, and `sqlite-vec`. |
| **SQLite Ledger & Sitemap-ISO Catalog** | `PLANNED` | [Issue #1 (`M1`)](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/1) | Next candidate milestone. |
| **Country Authority Directory Seeders** | `PLANNED` | [Issue #2 (`M2`)](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/2) | Egmont FIUs, BIS Central Banks, IOSCO, `fatf_rag.db` R-chunk bootstrap. |
| **Tier-0 Vault Bridge & Vintage Stores** | `PLANNED` | [Issue #3 (`M3`)](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/3) | `fatf_rag.db` read-only connector + INCSR/OCI/FSI/WGI vintage ingestors. |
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
