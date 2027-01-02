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

## Milestone M2: Country-Level Authority Seeders & Pre-Flight Source of Truth — `DONE` ([Issue #2](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/2))
- [x] `[USER]` Implement Egmont Group FIU directory seeder (186 members parsed via Chromium -> 175 valid FIU domains seeded into `country_authorities`, 11 upstream missing/broken links escalated).
- [x] `[USER]` Map Central Bank sites (63/63 BIS Member Central Banks seeded from `bis.org/about/organisation/members` into `country_authorities`; non-BIS fallback via `fatf_rag.db` `R.26`).
- [x] `[USER]` (`UD-013`) Build clean-room **Pre-Flight Ground-Truth Resolver** (`PreflightTruthResolver`) joining Egmont FIUs + BIS Central Banks + `fatf_rag.db` (`ratings_truth`, `ratings_history`, `corpus_sync_audit`) across all 200 ISO-2/ISO-3 jurisdictions in `<10 ms` with zero LLM calls.
- [x] `[LLM-DERIVED]` Extract vouched domestic FIU, Central Bank, UBO Registry, and VASP supervisor domains from active `fatf_rag.db` (`R.15`, `R.24`, `R.26`, `R.29`) chunks with `EV-FATF-*` chain-of-trust provenance (`+69` additional authorities -> `307` total across `185` jurisdictions).
- [x] `[USER]` Build single-pass `robots.txt` & sitemap recon CLI (`scripts/recon_domestic_authorities.py`) across seeded domestic regulator domains.

---

## Milestone M3: Tier-0 Local SQLite Vault Bridge (`fatf_rag.db` + Indices Vault + Vintage Corpora) — `DONE` ([Issue #3](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/3))
- [x] `[USER]` Connect external `fatf_rag.db` (via `FATF_RAG_DB_PATH`, read-only `?mode=ro`) using `jurisdiction_iso` (`ISO-2 <-> ISO-3`), `primary_metric`, `sub_criterion`, `is_superseded = 0`, `MAX(methodology_year)` (`C-06`), FTS5 BM25, and graph pointers (`next_chunk_id`, `conclusion_chunk_id`, `supersedes_chunk_id`).
- [x] `[LLM-DERIVED]` Compute per-country `fatf_high_water_mark_date` and `corpus_sync_audit` delta flags (`metrics_requiring_web_delta`) to bound live web delta supersession checks.
- [x] `[USER]` (`UD-014`) Build dedicated SQLite **Indices Vault** (`indices_vault.db` / `IndicesVaultStore`) with multi-vintage `is_superseded` / `supersedes_observation_id` graph pointers, indicator-level risk polarity, cell anchors (`EV-IDX-*`), stdlib GI-TOC OC Index (`2021/2023/2025`) `.xlsx` ingester, and generic CSV ingester for TI CPI, Basel AML Index, TJN FSI/CTHI, and World Bank WGI.
- [x] `[USER]` Build multi-vintage ingestion pipeline (`IncsrVintageStore`, `scripts/ingest_incsr_vintage.py`) reusing `is_superseded` / `supersedes_chapter_id` architecture for US State Dept INCSR Vol. I & II (`EV-INCSR-*`).

---

## Milestone M4: Crawlberg/Kreuzberg Fetcher & Deterministic Markdown FSM Slicers — `DONE` ([Issue #4](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/4))
- [x] `[USER]` Integrate `xberg-io/crawlberg` (HTML/SPA) and `kreuzberg` (Rust HTML/PDF-to-Markdown) with single-pass `robots.txt`-compliant fetching and `SHA-256` snapshot archiving (`CrawlbergKreuzbergExtractor`).
- [x] `[USER]` Implement deterministic regex hint + Finite State Machine boundary slicers (`slice_markdown_by_heading_stack` & `slice_markdown_pipe_tables`) writing `<1,000`-token slices into `live_evidence.db` (`LiveEvidenceStore`, `EV-WEB-*`).
- [x] `[LLM-DERIVED]` Add deterministic unit tests covering pipe-table header stitching, synthetic bold headings, and `ROBOTS_DISALLOWED` audit flags (`tests/test_ingestion_and_fsm.py`).

---

## Milestone M5: Subject Map DAG, 4-Gate Local Validator & Deliverable Compiler — `DONE` ([Issue #5](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/5))
- [x] `[USER]` Define Subject Map YAML DAG loader (`load_subject_map_yaml`) and multi-source section specs (`config/specs/*.yaml`) extending `must_cover` / `may_cover` / `must_not_cover` where each subject requires a validated fact claim to resolve.
- [x] `[LLM-DERIVED]` Implement deterministic Python Validator Gates A (Authority/Lens + `must_not_cover`), B (Verbatim Substring + `C-03` Numeric Grounding), and C (Temporal/Supersession) + Gate D (`RuleBasedEntailmentGuard` + grammar-locked local 14B–32B `LocalOpenAIGrammarJudge`) and bounded `K = 3` retry state machine (`SectionResearchOrchestrator`).
- [x] `[USER]` Compile interlocked Markdown output tables (`Table A: Section Resolution Matrix` + `Table B: Evidence Audit Ledger` + `Table C: Rejection Audit Log`) via `scripts/run_section_research.py`.

---

## Milestone M6: FinCEN AML/CFT National Priorities Taxonomy (`10` Subject Maps & Multi-Section Runner) — `DONE` ([Issue #7](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/7))
- [x] `[USER]` (`UD-017`) Adopt the 8 statutory **FinCEN AML/CFT National Priorities** (`31 U.S.C. § 5318(h)(4)(A)` / AMLA § 6101) alongside the 2 Foundational AML/CFT Control Baseline sections (`fiu_and_aml_supervision` & `beneficial_ownership_and_transparency`) as the clean-room open-source report section taxonomy (`10` specs total).
- [x] `[USER]` (`UD-017`) Pair multilateral/domestic baseline slots (`FATF`, `OECD`, `GI-TOC`, `UN`, domestic FIU/supervisors) with explicit U.S.-nexus slots (`US-FINCEN-ADV` advisories/311/9714, `US-OFAC`, `US-INCSR`) in each FinCEN Priority section.
- [x] `[LLM-DERIVED]` (`LD-014`) Enforce optional `allowed_lenses` and `allowed_source_ids` in `SubjectSlotSpec`, Gate A, and `SectionResearchOrchestrator` window gathering, and add `fincrime_research.specs.taxonomy` + `--fincen-priorities` / `--all-sections` batch execution to `scripts/run_section_research.py`.

---

## Milestone M7: US-Nexus Feeds (`FinCEN`, `OFAC`, `INCSR`) & Public Governance/Corruption Indices (`WB-WGI`, `TI-CPI`, `TJN-FSI`) — `DONE` ([Issue #8](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/8))
- [x] `[LLM-DERIVED]` (`LD-015`) Extend `LiveEvidenceStore` (`live_slice_jurisdictions`), `iso_matcher.extract_iso_codes_from_text`, and `SectionResearchOrchestrator` trigger-pattern + per-row country isolation so thematic multi-country FinCEN Advisories and OFAC Sanctions Programs index cleanly per mentioned jurisdiction without cross-row country bleed.
- [x] `[USER]` (`UD-018`) Build single-pass `robots.txt`-compliant `US-FINCEN-ADV` (Advisories, Alerts, FTAs, Section 311/9714/2313a Special Measures) and `US-OFAC` (Sanctions Program hubs) ingester (`src/fincrime_research/ingestion/us_nexus.py`, `scripts/ingest_us_nexus_feeds.py`) — verified live across 67 snapshots / 498 slices / 67 tagged ISO jurisdictions.
- [x] `[USER]` (`UD-018`) Add **World Bank WGI (`WB-WGI`)** REST v2 API ingester (`GOV_WGI_{CC,RL,RQ,GE,PV,VA}.EST`, 7,194 observations), namespace-agnostic **Transparency International CPI (`TI-CPI`, `2012–2025`)** `.xlsx` ingester (2,491 observations), and user-supplied **TJN FSI/CTHI** file loader to `IndicesVaultStore` + `scripts/ingest_indices_vault.py`, and wire `TI-CPI` & `WB-WGI` slots into the FinCEN Priority Subject Maps.

---

## Milestone M8: Multilateral Sanctions & Official Feed Ingesters (`UN-SANCTIONS`, `EU-SANCTIONS`, `UK-OFSI`, `WB-CORE`) — `DONE` ([Issue #10](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/10))
- [x] `[USER]` (`UD-020`) Implement deterministic **UN Security Council Consolidated Sanctions List** XML ingester (`scsanctions.un.org/resources/xml/en/consolidated.xml`, including `UN_LIST_TYPE='GB' -> GW` Guinea-Bissau UNSCR 2048 mapping and nationality/address aggregation — verified live across 75 countries / 79 slices).
- [x] `[USER]` (`UD-020`) Implement deterministic **European Union Sanctions Regimes** (`sanctionsmap.eu/api/v1/regime` — verified live across 36 countries / 48 slices) and **UK Single Sanctions List (`UKSL`)** (`sanctionslist.fcdo.gov.uk/docs/UK-Sanctions-List.csv`, `Unique ID` deduplicated — verified live across 127 countries / 210 slices) ingesters (`EU_CENTRIC` & `UK_CENTRIC`).
- [x] `[USER]` (`UD-020`) Implement **World Bank Documents & Reports WDS v3 REST API** ingester (`search.worldbank.org/api/v3/wds`) for country FSAP & Financial Integrity / AML-CFT Technical Notes (`WB-CORE`), wire multilateral/allied sanctions & WB FSAP slots into the Subject Map specs, and verify via `scripts/ingest_official_feeds.py`.

---

## Milestone M9: Remaining Structured Index Loaders (`BASEL-AML` & `OECD-WGB` Phase 1–4 Cataloger) — `DONE` ([Issue #12](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/12))
- [x] `[USER]` (`UD-022`) Implement deterministic **Basel AML Index (`BASEL-AML`)** Public Edition PDF *Scores and rankings* parser (`177/177` jurisdictions verified live) and `.csv` / `.xlsx` multi-domain loader (`overall_risk` + 5 institutional risk domains on `0–10` `HIGHER_IS_HIGHER_RISK` scale) in `IndicesVaultStore` + `scripts/ingest_indices_vault.py`, preserving strict `UD-009` commercial clean-room boundaries (`CC BY-NC-ND 4.0`).
- [x] `[USER]` (`UD-022`) Implement **OECD Working Group on Bribery (`OECD-WGB`) Phase 1–4 Country Evaluation Cataloger** harvesting Crossref `10.1787` (`CC0-1.0` Public Domain) metadata across all `46/46` Anti-Bribery Convention Parties (`266` evaluations), computing Phase `1 -> 1bis -> 2 -> 3 -> 3bis -> 4` + Follow-Up/Addendum supersession chains, seeding `data/seeders/oecd_wgb_evaluations.json`, registering `ledger_url_catalog` + `LiveEvidenceStore` snapshots, and supporting offline Phase 1–4 report PDF/Markdown ingestion.
- [x] `[LLM-DERIVED]` (`LD-017`) Wire `BASEL-AML` (`may_cover` / user-ingested) and `OECD-WGB` Phase monitoring slots into the clean-room Subject Map specs and verify end-to-end with unit tests (`53/53` passing) and live ingestion.

---

## Milestone M10: Course-Correction Part 1 — On-Demand Country Lead Loop (`AuthorityLedgerStore` -> Crawlberg/FSM -> `SectionResearchOrchestrator`) — `DONE` ([Issue #14](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/14))
- [x] `[USER]` (`UD-024`) Point `scripts/run_section_research.py` at persistent `authority_ledger.db` (`--ledger-db`) and wire bounded, `robots.txt`-compliant `OnDemandLeadFetcher` (`src/fincrime_research/ingestion/lead_fetcher.py`) into `SectionResearchOrchestrator` so `ledger_url_catalog` (`GFI`, `WB-STAR`, `GITOC-OCI` country PDFs, `TJN-FSI`, `OXPECKERS`, `TI-CPI`, `BASEL-AML`) + `country_authorities` (Egmont FIUs, BIS Central Banks, `fatf_rag.db`-vouched regulators) + `metrics_requiring_web_delta` fetch and FSM-slice country leads on demand into `live_evidence.db`.
- [x] `[LLM-DERIVED]` (`LD-018`) Pre-filter cached `live_evidence.db` slices by Gate A tier/class/lens (preventing `US_CENTRIC` slices from starving multilateral/FATF slots of `K = 3` retries), add idempotent M1-to-M2 `country_authorities` SQLite schema migration, wire `UD-003` multilateral & civil-society Subject Map slots, and verify live (`10/10` slots resolved on `MX` TCO including live `GFI` wildlife-trafficking IFF extraction; `56/56` unit tests passing).

---

## Milestone M11: Course-Correction Part 2 — Local 14B–32B Small-LLM Harness + Multi-Source `CONTESTED` / `PROVEN_ABSENCE` / `ProvenanceEdge` Resolution — `DONE` ([Issue #15](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/15))
- [x] `[USER]` (`UD-006`, `UD-024`) Wire `--llm-mode {offline,judge-only,extract-and-judge}`, `--llm-base-url`, and `--llm-model` (`Settings`) into `scripts/run_section_research.py` (`build_llm_components`) with strict JSON-schema grammar constraints, `FourGateValidator` memoization (eliminating duplicate Gate D LLM calls between retry loop and compiler), and call/latency telemetry.
- [x] `[USER]` (`UD-001`, `UD-024`) Upgrade `SectionResearchOrchestrator` & `SectionDeliverableCompiler` from first-match-wins to multi-source evaluation (`--max-corroborating-sources`) emitting `PROVEN_ABSENCE`, `CONTESTED` (when independent authorities conflict in polarity or regulatory status), `ProvenanceEdge` (`supports` / `contradicts` / `supersedes` rendered in `Table D: Provenance & Contradiction Graph`), and `[WEB_DELTA_REQUIRED]` notices (`59/59` unit tests passing).

---

## Milestone M12: Unified 10-Section Country Dossier Rollup & Master Evidence Ledger — `DONE` ([Issue #17](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/17))
- [x] `[USER]` (`UD-026`) Build `ResolvedCountryDossierDeliverable` + `compile_country_dossier()` rendering an executive **Country Risk Rollup Matrix** (`Table 0`: per-section verdict counts, Control Baseline vs. FinCEN Priority badge, and `WEB_DELTA_REQUIRED` flags) plus per-section `Table A.1..A.N` matrices.
- [x] `[USER]` (`UD-026`) Deduplicate dossier-wide **Master Table B: Evidence Audit Ledger**, **Master Table C: Consolidated Rejected / Superseded Candidate Audit Log**, and **Master Table D: Consolidated Provenance & Contradiction Graph** across multi-section (`FINCEN_PRIORITIES` / `ALL`) runs while keeping single-section output format unchanged.
- [x] `[USER-RATIFIED]` (`LD-020`, `UD-027`) Add `SectionResearchOrchestrator.run_country_dossier()`, CLI `--no-rollup` opt-out (`scripts/run_section_research.py`), unhinted zero-trigger live-slice filtering, and portable unit tests (`62/62` passing).

---

## Milestone M13: IMF Article IV & FSAP/BCP Country Evaluation Cataloger (`IMF-A4` / `IMF-FSAP-BCP`) — `DONE` ([Issue #18](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/18))
- [x] `[USER]` (`UD-026`) Build deterministic IMF Article IV (`IMF-A4`) and Financial Sector Assessment Program — FSSA, Basel Core Principles DAR/ROSC, and Financial Integrity/AML-CFT Technical Notes (`IMF-FSAP-BCP`) cataloger (`src/fincrime_research/ledger/imf_catalog.py`, `scripts/catalog_imf_reports.py`) using CC0 public-domain Crossref `ISSN 1934-7685` / `DOI 10.5089` bibliographic metadata (`814` reports: `566` `IMF-A4` + `248` `IMF-FSAP-BCP` across `192` jurisdictions).
- [x] `[USER]` (`UD-026`) Seed CC0 catalog JSON (`data/seeders/imf_country_reports.json`), register `995` canonical `elibrary.imf.org` + `www.imf.org/en/Countries/<ISO3>` URLs into `AuthorityLedgerStore` (`ledger_url_catalog`), and persist `270` per-jurisdiction structured snapshots (`540` slices) + optional offline PDF/Markdown report ingestion into `LiveEvidenceStore` (`T1 · GLOBAL_MULTILATERAL`).
- [x] `[USER-RATIFIED]` (`LD-021`, `UD-027`) Wire `IMF-A4` and `IMF-FSAP-BCP` slots into clean-room Subject Map specs, resolve `elibrary.imf.org` / `imf.org` in `docs/inventory_escalation_queue.md`, and verify with unit tests (`62/62` passing) and live 10-section dossier execution.

---

## Milestone M14: Course-Correction — Substantive IMF/OECD Retrieval & FATF `chunks_fts` BM25 Routing — `DONE` ([Issue #20](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/20))
- [x] `[USER]` (`UD-028`) Decouple synthetic `#catalog-profile` posture summaries from canonical report URLs in `OECD-WGB`, `IMF-A4`, and `IMF-FSAP-BCP`, harvest `352` `CC0-1.0` Crossref `abstract` executive summaries (`#crossref-abstract`), keep `--fetch-live-leads` unblocked for full-report retrieval, and enforce `full-report > #crossref-abstract > #catalog-profile` precedence.
- [x] `[USER]` (`UD-028`) Wire sanitized FTS5 `fts_query` (`bm25(chunks_fts)`) from `slot.trigger_patterns` into `FatfVaultClient.fetch_stitched_evidence_packet()` inside `SectionResearchOrchestrator` (with non-FTS fallback), add `\b...\b` acronym word-boundary guards (`STR` != `infrastructure`), and filter flattened PDF rating/digit-grid noise in `DeterministicVerbatimClaimExtractor`.
- [x] `[USER-RATIFIED]` (`LD-022`, `UD-029`) Add portable unit tests verifying FTS5 routing, flattened table-cell filtering, and substantive slice precedence (`66/66` passing).

---

## Milestone M15: Course-Correction — FATF Monitoring Status (`S2.01`), IOSCO Seeder & Escalation Queue Resolution — `DONE` ([Issue #21](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/21))
- [x] `[USER]` (`UD-028`) Build deterministic FATF High-Risk ("Black List" — Call for Action: `IR`, `KP`, `MM`) & Jurisdictions under Increased Monitoring ("Grey List": 18 jurisdictions + `RU` suspension + Plenary exit dates) tracker/ingester (`fatf_monitoring.py`, `data/seeders/fatf_monitoring_status.json`), fix `"Democratic People's Republic of Korea" -> KP` in `iso_matcher.py`, and wire `fatf_monitoring_status` (`architecture.md` §6 `Slot S2.01`) into `fiu_and_aml_supervision.yaml`.
- [x] `[USER]` (`UD-028`) Harvest and seed `157` CC0 `IOSCO-DIRECTORY` securities/financial regulators (`iosco_and_feeds.py`, `data/seeders/iosco_securities_regulators.json`) into `country_authorities` (`464` total domestic Tier-1 authorities), harvest `GITOC-REP` RSS 2.0 leads (`data/seeders/investigative_feeds_catalog.json`), and synchronize `manual_inventory_queue.resolved = 1` in SQLite across 8 resolved sources (`scripts/resolve_m15_inventories.py`).
- [x] `[USER-RATIFIED]` (`LD-023`, `UD-029`) Add portable unit tests verifying FATF Grey/Black List verdicts, IOSCO seeding, RSS harvesting, and `manual_inventory_queue` resolution sync (`66/66` passing).

---

## Milestone M16: Course-Correction — Immutable SQLite Audit Spine Persistence & Voucher Provenance Edges — `DONE` ([Issue #22](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/22))
- [x] `[USER]` (`UD-028`) Implement `AuditSpineStore` (`src/fincrime_research/validation/audit_spine.py`) persisting `architecture.md` §2 immutable run artifacts (`audit_runs`, `audit_evidence_anchors`, `audit_atomic_claims`, `audit_rejection_log`, `audit_provenance_edges`, `audit_inference_nodes`) with `SHA-256` deliverable digests and `--audit-db` / `AUDIT_SPINE_DB_PATH` CLI integration.
- [x] `[USER]` (`UD-028`) Emit `vouches_authority` provenance edges on domestic regulator claims vouched via `country_authorities` (`EGMONT-ROSTER`, `BIS-DIRECTORY`, `IOSCO-DIRECTORY`, `FATF-MER-FUR`) and `cites_upstream` / `InferenceNode` records on multi-source corroborated or `CONTESTED` slot resolutions.
- [x] `[USER-RATIFIED]` (`LD-024`, `UD-029`) Add portable unit tests verifying SQLite Audit Spine round-trip persistence, run digests, and `vouches_authority` / `InferenceNode` provenance edges (`66/66` passing).

---

## Milestone M17: Run-to-Run Country Dossier Risk Delta Matrix & JSON Audit Bundle Exporter — `DONE` ([Issue #24](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/24))
- [x] `[USER]` (`UD-030`) Build portable, schema-versioned **JSON Audit Bundle** serializer, integrity verifier (`deliverable_sha256` + `payload_sha256`), and loader (`src/fincrime_research/validation/audit_bundle.py`, `AuditSpineStore.export_run_bundle()`) and wire `--out-json` into `scripts/run_section_research.py`.
- [x] `[USER]` (`UD-030`) Build deterministic **Run-to-Run Country Dossier Risk Delta Engine** & CLI (`src/fincrime_research/validation/dossier_diff.py`, `scripts/diff_country_dossiers.py`) comparing two `AuditSpineStore` runs or JSON Audit Bundles to emit prose-free Markdown delta tables (`Table Δ0`, `Table ΔA`, `Table ΔB`) covering verdict transitions, FATF rating upgrades/downgrades, FATF Grey/Black-List shifts, polarity-aware index score movements, sanctions/advisory updates, and added/superseded `EV-*` anchors.
- [x] `[USER-RATIFIED]` (`LD-025`, `UD-031`) Add portable unit tests (`tests/test_dossier_diff_and_audit_bundle.py`) covering JSON Audit Bundle round-trip + tamper detection, SQLite & JSON run-to-run diffing, and domain risk-direction classification (`69/69` passing).

---

## Milestone M18: Multi-Country Portfolio Risk Benchmarking & Comparative Matrix CLI — `DONE` ([Issue #26](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/26))
- [x] `[USER]` (`UD-032`) Build deterministic **Multi-Country Portfolio Risk Benchmarking Engine** (`src/fincrime_research/validation/portfolio_benchmark.py`) comparing 2+ `AuditBundleSnapshot`s (from live runs, `AuditSpineStore`, or JSON Audit Bundles) into prose-free interlocked comparative Markdown tables (`Table Π0: Executive Cross-Jurisdiction Posture Matrix`, `Table ΠA: Multilateral & Allied Sanctions / Special Measures Matrix`, `Table ΠB: Polarity-Normalized Cross-Index Risk Matrix`, `Table ΠC: 10-Section Coverage & Contradiction Matrix`) and `SHA-256`-attested `fincrime_portfolio_benchmark.v1` JSON.
- [x] `[USER]` (`UD-032`) Build `scripts/benchmark_country_portfolio.py` supporting live basket execution (`PA,MT,MX,IR`), `--from-audit-db`, and `--bundle-jsons`, with `--out` and `--out-json`.
- [x] `[USER-RATIFIED]` (`LD-026`, `UD-033`) Add portable unit tests (`tests/test_portfolio_benchmark_and_examples.py`) verifying polarity-normalized `[0, 100]` risk scaling across positive/negative index bounds, FATF bottleneck aggregation, deterministic severity sorting, and tamper-evident JSON benchmark digests (`73/73` passing).

---

## Milestone M19: Published Clean-Room Reference Dossier Showcase (`examples/`) — `DONE` ([Issue #27](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/27))
- [x] `[USER]` (`UD-009`, `UD-032`) Build reproducible clean-room generator (`scripts/generate_reference_examples.py`) strictly filtering out `CC BY-NC` / `ND` restricted datasets (`BASEL-AML`, `GITOC-OCI`, `TI-CPI`, `TJN-FSI`, and copyrighted FATF book prose) while retaining 100% Apache-2.0-compatible `Public Domain` / `CC0-1.0` / `CC BY 4.0` / `OGL-UK-3.0` data (`US-FINCEN-ADV`, `US-OFAC`, `UN-SANCTIONS`, `EU-SANCTIONS`, `UK-OFSI`, `WB-WGI`, `WB-CORE`, `IMF-A4`/`IMF-FSAP-BCP` CC0 abstracts, `OECD-WGB` CC0 catalog, `Slot S2.01` FATF Plenary status, and factual `EV-FATF-TRUTH-*` consolidated ratings).
- [x] `[USER]` (`UD-032`) Commit verified reference 10-section Country Risk Dossiers, `SHA-256`-attested JSON Audit Bundles, a Run-to-Run Country Risk Delta Report, a 4-Jurisdiction (`PA, MT, MX, IR`) Portfolio Benchmark Matrix, and `examples/README.md` + `NOTICE` attribution documentation under `examples/`.
- [x] `[USER-RATIFIED]` (`LD-027`, `UD-033`) Add automated CI test assertions verifying `examples/` JSON Audit Bundle `payload_sha256` + `deliverable_sha256` integrity and zero restricted non-commercial (`CC BY-NC`) source leakage (`73/73` passing).

---

## Milestone M20: Installable `pyproject.toml` Console Entrypoints & Deterministic Offline Audit Verifier CLI (`fincrime-verify`) — `DONE` ([Issue #29](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/issues/29))
- [x] `[USER]` (`UD-034`) Build standalone zero-database **Audit Bundle & Portfolio Benchmark Verifier** (`src/fincrime_research/validation/bundle_verifier.py`, `scripts/verify_audit_bundle.py`) independently verifying `payload_sha256`, optional `--markdown` `deliverable_sha256`, `EV-*` referential closure, Gate-B `C-03` numeric grounding & verbatim anchors, `Table 0` rollup arithmetic closure, and `InferenceNode` graph closure (`Table V0`–`V2` + `fincrime_verification_report.v1` JSON).
- [x] `[USER]` (`UD-034`) Add package-internal CLI dispatcher (`src/fincrime_research/cli.py`) and register `[project.scripts]` (`fincrime-research`, `fincrime-diff`, `fincrime-benchmark`, `fincrime-verify`, `fincrime-preflight`) in `pyproject.toml` while preserving `python3 scripts/*.py` backward compatibility.
- [x] `[LLM-DERIVED]` (`LD-028`) Add portable unit tests (`tests/test_bundle_verifier_and_cli_entrypoints.py`) covering all 5 offline verification control checks, tampered numeric/evidence/digest failure detection, batch `examples/` verification, and console entrypoint dispatch (`76/76` passing).
