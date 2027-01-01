# Execution Plan (`PLAN.md`)

Ordered engineering roadmap synchronized with GitHub Issues on `NaRil3/financial-crimes-country-risk-custom-deep-research`. Every work item carries an explicit provenance tag (`[USER]` = directly requested by User; `[LLM-DERIVED]` = decomposed engineering task proposed by LLM to satisfy user architecture).

---

## Milestone M0: Foundation, Recon & Clean-Room Governance — `DONE`
- [x] `[USER]` Establish Validation-First (prose-free) architecture and Markdown Evidence ID table format (`UD-001`, `UD-002`).
- [x] `[USER]` Draft initial Universal Authority Ledger and run `robots.txt` + XML sitemap reconnaissance (`UD-003`, `UD-005`).
- [x] `[USER]` Initialize GitHub repository (`main` + `develop`), Apache-2.0 license (`UD-008`), and segregated State / Decisions / Plan tracking (`UD-007`, `UD-009`).

---

## Milestone M1: Authority Ledger Package & Sitemap-to-ISO URL Catalog — `DONE` ([Issue #1](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/1))
- [x] `[USER-RATIFIED]` (`UD-011`) Initialize production Python package structure (`pyproject.toml`, `src/fincrime_research/`, `tests/`) per `UD-009` portfolio/enterprise standards.
- [x] `[USER]` Materialize Universal Authority Ledger into SQLite (`sources`, `source_domains`, `domain_recon`, `ledger_url_catalog`, `ledger_url_jurisdictions`, `manual_inventory_queue`, `country_authorities`) + deterministic Gate A validator.
- [x] `[USER-RATIFIED]` (`UD-010`) Expand Ledger v0.3 (Sanctions lists: UN, OFAC, EU, UK OFSI; OECD Bribery; TI CPI; Basel AML Index) and probe all 24+ domains.
- [x] `[USER]` (`UD-012`) Build single-pass Sitemap-Delta harvester + ISO country-slug & year indexer without persistent retries, logging non-machine-readable sites to [`docs/inventory_escalation_queue.md`](inventory_escalation_queue.md) for Chromium or human inventory.

---

## Milestone M2: Country-Level Authority Seeders & Pre-Flight Source of Truth — `IN_PROGRESS` ([Issue #2](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/2))
- [x] `[USER]` Implement Egmont Group FIU directory seeder (186 members parsed via Chromium -> 175 valid FIU domains seeded into `country_authorities`, 11 upstream missing/broken links escalated).
- [x] `[USER]` Map Central Bank sites (63/63 BIS Member Central Banks seeded from `bis.org/about/organisation/members` into `country_authorities`; non-BIS fallback via `fatf_rag.db` `R.26`).
- [x] `[USER]` (`UD-013`) Build clean-room **Pre-Flight Ground-Truth Resolver** (`PreflightTruthResolver`) joining Egmont FIUs + BIS Central Banks + `fatf_rag.db` (`ratings_truth`, `ratings_history`, `corpus_sync_audit`) across all 200 ISO-2/ISO-3 jurisdictions in `<10 ms` with zero LLM calls.
- [ ] `[LLM-DERIVED]` Seed IOSCO securities/VASP regulators and extract vouched domestic registries/statutes from `fatf_rag.db` (`R.1`, `R.24`, `R.26`, `R.29`) with `vouches_authority` provenance edges.
- [ ] `[USER]` Run `robots.txt` & sitemap recon across seeded domestic regulator domains.

---

## Milestone M3: Tier-0 Local SQLite Vault Bridge (`fatf_rag.db` + Indices Vault + Vintage Corpora) — `IN_PROGRESS` ([Issue #3](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/3))
- [x] `[USER]` Connect external `fatf_rag.db` (via `FATF_RAG_DB_PATH`, read-only `?mode=ro`) using `jurisdiction_iso` (`ISO-2 <-> ISO-3`), `primary_metric`, `sub_criterion`, `is_superseded = 0`, `MAX(methodology_year)` (`C-06`), FTS5 BM25, and graph pointers (`next_chunk_id`, `conclusion_chunk_id`, `supersedes_chunk_id`).
- [x] `[LLM-DERIVED]` Compute per-country `fatf_high_water_mark_date` and `corpus_sync_audit` delta flags (`metrics_requiring_web_delta`) to bound live web delta supersession checks.
- [x] `[USER-RATIFIED]` (`UD-014`) Build dedicated SQLite **Indices Vault** (`indices_vault.db` / `IndicesVaultStore`) with multi-vintage `is_superseded` / `supersedes_observation_id` graph pointers, indicator-level risk polarity, cell anchors (`EV-IDX-*`), stdlib GI-TOC OC Index (`2021/2023/2025`) `.xlsx` ingester, and generic CSV ingester for TI CPI, Basel AML Index, TJN FSI/CTHI, and World Bank WGI.
- [ ] `[USER]` Build multi-vintage ingestion pipeline (reusing `is_superseded` / `supersedes_chunk_id` architecture) for US State Dept INCSR Vol. I & II.

---

## Milestone M4: Crawlberg/Kreuzberg Fetcher & Deterministic Markdown FSM Slicers — [Issue #4](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/4)
- [ ] `[USER]` Integrate `xberg-io/crawlberg` (HTML/SPA) and `kreuzberg` (PDF) with `robots.txt`-compliant fetching and `SHA-256` snapshot archiving.
- [ ] `[USER]` Implement deterministic regex hint + Finite State Machine boundary slicers (Heading-Stack FSM & Pipe-Table Header Stitcher FSM) writing `<1,000`-token slices into `live_evidence.db`.
- [ ] `[LLM-DERIVED]` Add deterministic unit tests covering merged-cell regulatory tables, synthetic bold headings, and `ROBOTS_DISALLOWED` audit flags.

---

## Milestone M5: Subject Map DAG, 4-Gate Local Validator & Deliverable Compiler — [Issue #5](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/5)
- [ ] `[USER]` Define Subject Map schema for a Financial Crimes Country Risk Report section where each subject requires a validated fact claim to resolve.
- [ ] `[LLM-DERIVED]` Implement deterministic Python Validator Gates A (Authority/Lens), B (Verbatim Substring), and C (Temporal/Supersession) + grammar-constrained local 14B–32B LLM Gate D (Binary Legal Entailment) with unit tests.
- [ ] `[USER]` Compile interlocked Markdown output tables (Section Resolution Matrix + Evidence Audit Ledger with Evidence IDs).
