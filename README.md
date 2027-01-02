# Financial Crimes Country Risk — Validation-First Deep Research

[![CI & Security Verification](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/actions/workflows/ci-security.yml/badge.svg)](https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research/actions/workflows/ci-security.yml)

An auditable, **prose-free** deep research platform for **Financial Crimes Country Risk Reports** (AML/CFT, sanctions, organized crime predicates, beneficial ownership transparency, and supervisory effectiveness).

Instead of spending compute drafting long-form essays that smooth over contradictions and obscure weak citations, this platform **replaces the prose-writing phase with a multi-gate adversarial validation phase**. Its final output is a set of **interlocked Markdown tables** backed by deterministic Evidence IDs, verbatim source spans, and provenance chains.

---

## Core Design Principles

1. **Zero Prose Synthesis, 100% Traceable Claims**: Every row in a report section resolves a node in a **Subject Map** (DAG of required financial-crime subjects) with an atomic fact claim bound to exact character/line/page anchors in an immutable source snapshot.
2. **Human-Ranked Universal Authority Ledger**: Agents cannot cite arbitrary SEO blogs or secondary commentary. Sources are gated by a curated ledger of supranational standard-setters, multilateral assessors, sovereign advisories, vetted investigative indices, and deterministic country-level directory seeders (Egmont Group FIUs, BIS Central Banks, IOSCO regulators).
3. **Two-Tier "Local Vault + Live Delta" Retrieval**:
   * **Tier-0 Static Vault (`fatf_rag.db`)**: Queries 119,728 pre-indexed FATF/FSRB Mutual Evaluation (MER) and Follow-Up Report (FUR) chunks with precomputed supersession pointers (`is_superseded`, `supersedes_chunk_id`, `conclusion_chunk_id`) in `<50 ms`.
   * **Tier-1 Sitemap-Delta & Scoped Web Slicing**: Combines pre-indexed XML sitemaps (`<lastmod>` filtering), deterministic country URL templates, and **Crawlberg / Kreuzberg** (`xberg-io`) Markdown conversion sliced by deterministic Heading-Stack and Pipe-Table Finite State Machines (FSMs).
4. **Local Small-Model Friendly (14B–32B Quantized)**: Python state machines own query routing, HTML/Markdown boundary slicing, verbatim substring verification, domain tier gating, and date math—leaving the local LLM only short-context (`<= 4k` tokens), grammar-constrained JSON extraction and binary legal entailment checks.

---

## Repository Structure

```text
.
├── .github/workflows/
│   └── ci-security.yml                 # Pytest (3.11/3.12), Bandit SAST, pip-audit & Gitleaks CI
├── AGENTS.md                           # AI agent clean-room & decision-segregation rules
├── LICENSE                             # Apache License 2.0
├── NOTICE                              # Attribution notice
├── pyproject.toml                      # Package metadata & pytest configuration
├── .env.example                        # Portable configuration template (no hardcoded paths)
├── docs/
│   ├── STATE.md                        # Current build state, verified facts & review queue
│   ├── DECISIONS.md                    # Segregated User Mandates (UD-xxx) vs. LLM Proposals (LD-xxx)
│   ├── PLAN.md                         # Ordered milestone roadmap tagged [USER] vs. [LLM-DERIVED]
│   ├── architecture.md                 # End-to-end pipeline, data primitives & 4-gate validator spec
│   ├── universal_authority_ledger.md   # Living Master Authority Ledger (v0.3) + 24-domain recon
│   └── inventory_escalation_queue.md   # Non-machine-readable sites queued for Chromium/human inventory
├── config/
│   └── specs/                          # 10 clean-room Subject Map YAMLs (2 Control Baselines + 8 FinCEN National Priorities)
├── data/
│   └── seeders/                        # OC Index, Egmont FIU, BIS, CC0 IOSCO (157), FATF Plenary (215), OECD (266) & IMF (814) JSONs
├── examples/                           # Published clean-room 10-section Dossiers, SHA-256 JSON Bundles, Delta & 4-Country Benchmark
├── src/fincrime_research/
│   ├── cli.py                          # Installable console entrypoints (fincrime-research/diff/benchmark/verify/preflight)
│   ├── config.py                       # Environment-driven portable Settings
│   ├── models.py                       # Typed Audit Spine & Authority Ledger enums/dataclasses
│   ├── security.py                     # HTTP/HTTPS SSRF, XML DTD, gzip-bomb & XLSX archive guards
│   ├── orchestrator.py                 # End-to-end section state machine with K=3 validation retries
│   ├── ingestion/                      # Crawlberg/Kreuzberg, OnDemandLeadFetcher, US-Nexus, UN/EU/UK/WB feeds & FSMs
│   ├── ledger/                         # SQLite Ledger v0.3, Gate A, ISO matcher, Harvester, OCIndex, OECD WGB, IMF & Seeders
│   ├── specs/                          # Subject Map YAML DAG loader & 10-section FinCEN National Priorities taxonomy
│   ├── validation/                     # 4-Gate Validator, Rollup, AuditSpineStore, JSON Bundles, Verifier, Diffs & Benchmarks
│   └── vault/                          # Read-only fatf_rag.db bridge, IndicesVault (OCIndex/CPI/WGI/Basel/TJN) & INCSR
├── tests/                              # Deterministic pytest unit & security suite (76 tests)
├── scripts/
│   ├── run_section_research.py         # End-to-end section & unified 10-section dossier runner (--audit-db / --out-json)
│   ├── diff_country_dossiers.py        # Run-to-run Country Dossier Risk Delta Matrix & JSON Audit Bundle exporter CLI
│   ├── benchmark_country_portfolio.py  # Multi-country Portfolio Risk Benchmark Matrix (Table Π0–ΠC) & JSON CLI
│   ├── verify_audit_bundle.py          # Zero-database offline cryptographic & Gate-B C-03 MRM bundle verifier CLI
│   ├── generate_reference_examples.py  # Reproducible Apache-2.0 clean-room generator for examples/ showcase
│   ├── inspect_country_preflight.py    # Zero-LLM Step-0 Country Ground-Truth Markdown Dossier CLI
│   ├── ingest_indices_vault.py         # Multi-vintage GI-TOC, TI CPI, World Bank WGI, Basel AML & TJN SQLite ingester
│   ├── resolve_m15_inventories.py      # FATF Plenary Grey/Black list, CC0 IOSCO regulator, RSS feed & queue resolver
│   ├── catalog_imf_reports.py          # Crossref 10.5089 CC0 IMF Article IV (IMF-A4) & FSAP/BCP (IMF-FSAP-BCP) cataloger
│   ├── catalog_oecd_bribery.py         # Crossref 10.1787 CC0 OECD WGB Phase 1-4 cataloger & report ingester
│   ├── ingest_us_nexus_feeds.py        # Single-pass FinCEN Advisories/311 & OFAC Sanctions Program ingester
│   ├── ingest_official_feeds.py        # Deterministic UN, EU & UK Sanctions feeds + World Bank WDS v3 ingester
│   ├── ingest_incsr_vintage.py         # Multi-vintage US State Dept INCSR chapter ingester (UD-003)
│   ├── harvest_ledger_sitemaps.py      # Single-pass Sitemap-to-ISO harvester & escalation logger (UD-012)
│   ├── recon_domestic_authorities.py   # Single-pass robots.txt & sitemap recon across domestic regulators
│   ├── seed_country_authorities.py     # Seeds Ledger v0.3, OC Index (193), Egmont FIUs & BIS Central Banks
│   └── recon_sitemaps.py               # Pre-flight robots.txt & recursive XML sitemap reconnaissance
└── README.md
```

---

## Governance & Model Risk Traceability

This project strictly separates **Human Architect Decisions (`UD-xxx`)** from **LLM Provisional Proposals (`LD-xxx`)** in [`docs/DECISIONS.md`](docs/DECISIONS.md) (governed by [`AGENTS.md`](AGENTS.md)) so every source tier, validation gate, and heuristic carries explicit provenance. Current build status and milestone tracking live in [`docs/STATE.md`](docs/STATE.md) and [`docs/PLAN.md`](docs/PLAN.md).

---

## Quick Start: Tests & End-to-End Section Research

Install the package (exposing `fincrime-research`, `fincrime-diff`, `fincrime-benchmark`, `fincrime-verify`, and `fincrime-preflight`) and run the portable unit and security hardening test suite (`76 tests`):

```bash
pip install -e .
python3 -m pytest
```

List or run the clean-room **10-Section FinCEN AML/CFT National Priorities** taxonomy (`31 U.S.C. § 5318(h)(4)(A)` / AMLA § 6101 — 2 Foundational Control Baselines + 8 FinCEN National Priorities):

```bash
python3 scripts/run_section_research.py --list-sections
python3 scripts/run_section_research.py PA fincen_corruption 2023-01-01
python3 scripts/run_section_research.py MX FINCEN_PRIORITIES 2023-01-01 --fetch-live-leads
python3 scripts/run_section_research.py MT ALL 2024-01-01 --llm-mode extract-and-judge --audit-db audit_spine.db --out-json mt_dossier.json
python3 scripts/diff_country_dossiers.py --audit-db audit_spine.db --jurisdiction MT
python3 scripts/benchmark_country_portfolio.py --bundle-jsons examples/dossiers/*_bundle.json
python3 scripts/verify_audit_bundle.py examples/dossiers/*_bundle.json examples/benchmarks/*.json
```

Inspect real pre-compiled 10-section Country Risk Dossiers (`IR`, `MX`, `PA`, `MT`), `SHA-256`-attested JSON Audit Bundles, a Run-to-Run Country Risk Delta Report, and the 4-Jurisdiction Portfolio Risk Benchmark directly in [`examples/`](examples/README.md) (including [`examples/benchmarks/portfolio_benchmark_ir_mx_pa_mt.md`](examples/benchmarks/portfolio_benchmark_ir_mx_pa_mt.md)).

Run the pre-flight reconnaissance tool to verify `robots.txt` compliance, unroll nested `<sitemapindex>` trees, and measure `<lastmod>` coverage across all 24 Universal Authority Ledger v0.3 domains:

```bash
python3 scripts/recon_sitemaps.py --out data/recon/recon_results.json
```

See [docs/architecture.md](docs/architecture.md) and [docs/universal_authority_ledger.md](docs/universal_authority_ledger.md) for the full specification.

---

## License

Licensed under the **Apache License, Version 2.0** — see [LICENSE](LICENSE) and [NOTICE](NOTICE).
