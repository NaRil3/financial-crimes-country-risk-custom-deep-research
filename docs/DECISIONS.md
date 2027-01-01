# Architectural & Product Decision Ledger

To maintain **Model Risk Management (MRM)** auditability and clear architectural provenance, this ledger strictly segregates **Human Architect / Domain Owner Decisions (`UD-xxx`)** from **LLM Assistant Provisional Proposals (`LD-xxx`)**.

> [!IMPORTANT]
> AI agents may **never** write to Section A (`UD-xxx`) without an explicit user directive, ratification, or override. All agent-initiated design choices must be logged in Section B (`LD-xxx`) as `PROVISIONAL`.

---

## Section A: User / Human Architect Mandates (`UD-xxx`)

| ID | Date | Status | Decision & Rationale |
| :--- | :--- | :--- | :--- |
| `UD-000` | `2026-12-31` | `SUPERSEDED` *(by `UD-009`)* | Initial exploratory framing targeting a general-purpose prosumer audience and exploring "corner-cutting" HTML scraping shortcuts. |
| `UD-001` | `2027-01-01` | `ACTIVE` | **Omit Prose Writing; Replace with Validation Phase**: Eliminate long-form essay synthesis completely. Spend the terminal compute phase on deterministic and adversarial validation maximizing traceability and auditability. |
| `UD-002` | `2027-01-01` | `ACTIVE` | **Deliverable Format**: Output research results as structured Markdown tables carrying explicit Evidence IDs per row. |
| `UD-003` | `2027-01-01` | `ACTIVE` | **Human-Ranked Universal Authority Ledger**: Anchor source credibility in a human-ranked master ledger seeded with GI-TOC (`ocindex.net`), Global Financial Integrity, World Bank (& subsites), IMF (Article IV & FSAP Basel Core Principles reports), FATF MER/FURs, FATF Typologies + distilled MER case-study characteristics, Tax Justice Network, Oxpeckers environmental crime reporting, multi-vintage INCSR, FinCEN advisories (flagged `US_CENTRIC`), Egmont Group FIU roster leads (NRAs, annual reports), and Central Bank sites. |
| `UD-004` | `2027-01-01` | `ACTIVE` | **Map of Required Info Subjects (Stopping Criterion)**: Model each section of a Financial Crimes Country Risk Report as a Map of Required Info Subjects; each subject requires a validated fact claim to resolve the section's research. |
| `UD-005` | `2027-01-01` | `ACTIVE` | **Input Signature & Pre-Flight `robots.txt` / Sitemap Recon**: Accept `<country / ISO code> <report_section> <oldest_acceptable_pub_date>`, deterministically parse country-keyed leads from the Master Ledger, and pre-harvest `robots.txt` and XML sitemaps across universal leads. |
| `UD-006` | `2027-01-01` | `ACTIVE` | **Local Small-Model Execution + Pre-Chunked `fatf_rag.db` + Crawlberg**: Target local small tool-calling models; reuse existing 119,728-chunk / 576-report `fatf_rag.db` SQLite corpus (`is_superseded`, `supersedes_chunk_id`, `conclusion_chunk_id`, FTS5, `sqlite-vec`), deterministic regex/state-machine page boundary parsing, and `xberg-io/crawlberg`. |
| `UD-007` | `2027-01-01` | `ACTIVE` | **GitHub Workflow & Decision Segregation**: Track active development via GitHub (`develop` branch + Issues) and record project State, Decisions, and Plan while explicitly segregating User Decisions from LLM Decisions. |
| `UD-008` | `2027-01-01` | `ACTIVE` | **Apache-2.0 Licensing**: License the repository under **Apache License 2.0** (`LICENSE` + `NOTICE`) for explicit patent clarity, attribution preservation, and enterprise legal compatibility. |
| `UD-009` | `2027-01-01` | `ACTIVE` *(Overrides `UD-000`)* | **Portfolio Showcase & Enterprise/Workplace Readiness**: Engineer the repository as both a public portfolio piece demonstrating human FinCrime/systems architecture and a clean-room, ToS-compliant tool viable for potential workplace adoption (strict portability via env vars, zero machine-local paths, strict `robots.txt` compliance, testable package structure). |
| `UD-010` | `2027-01-01` | `ACTIVE` *(Ratified from `PLAN.md`)* | **Universal Authority Ledger v0.3 Expansion**: Ratified adding core Sanctions authorities (UN Security Council, US OFAC, EU Financial Sanctions/Sanctions Map, UK OFSI), OECD Working Group on Bribery (Phase 1–4 country evaluations), Transparency International CPI, and Basel AML Index to the Master Authority Ledger. |
| `UD-011` | `2027-01-01` | `ACTIVE` *(Ratified from `PLAN.md`)* | **Production Python Package Layout**: Ratified initializing `pyproject.toml`, `src/fincrime_research/`, and `tests/` package structure per `UD-009` portfolio and enterprise engineering standards. |
| `UD-012` | `2027-01-01` | `ACTIVE` | **Single-Pass Harvester Without Persistent Retries; Escalate Non-Machine-Readable Sites**: Do not implement retry/backoff loops in the sitemap harvester. When a domain or sitemap is not cleanly machine-readable in a single pass (WAF/403, SPA HTML shell, missing sitemap, `robots.txt` block, or parse/TLS error), log it deterministically to an inventory escalation queue for Chromium rendering or human cataloging. |

---

## Section B: LLM Provisional Proposals & Implementation Defaults (`LD-xxx`)

Every entry below was proposed or defaulted by the LLM assistant and remains **`PROVISIONAL`** until explicitly ratified or overridden by the User.

| ID | Date | Status | Related `UD` | LLM Proposal / Default Choice | Impact if Overridden |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `LD-001` | `2027-01-01` | `PROVISIONAL` | `UD-005` | **Dual Date-Cutoff Modes (`STRICT_RECENCY` vs. `IN_FORCE_VERIFIED`)**: Allow foundational statutes and base MER ratings older than `oldest_acceptable_pub_date` *only* when paired with a post-cutoff supersession check confirming they remain active in force. | Hard date filtering would reject unamended foundational AML acts and active base MER cycles. |
| `LD-002` | `2027-01-01` | `PROVISIONAL` | `UD-005` | **Dual ISO 3166-1 & 3166-2 Jurisdiction Support**: Support sovereign codes (`PA`, `MT`) alongside sub-national/offshore codes (`VG`, `KY`, `GI`, `AE-DU`, `US-DE`) where supervisory regimes diverge. | Restricting strictly to ISO 3166-1 or strictly to 3166-2 omits either sovereign states or sub-national free zones. |
| `LD-003` | `2027-01-01` | `PROVISIONAL` | `UD-001`, `UD-006` | **4-Gate Validator Split & `K = 3` Retry Cap**: Assign Gates A (Tier/Lens), B (Verbatim Substring), and C (Date/Supersession) to deterministic Python; assign only Gate D (Binary Legal Entailment) to a 14B–32B grammar-locked local LLM with at most `K = 3` typed retries before marking `UNPUBLISHED_GAP`. | Retry cap `K`, minimum local parameter floor, and exact Gate D rubric questions can be tuned empirically. |
| `LD-004` | `2027-01-01` | `PROVISIONAL` | `UD-006` | **Frozen Crawlberg Markdown as Canonical Web Snapshot**: Hash (`SHA-256`) Crawlberg/Kreuzberg Markdown + metadata as the web `Source Snapshot` of record (anchoring by Markdown line numbers) and slice via **Heading-Stack FSM** + **Pipe-Table Stitcher FSM** into `live_evidence.db`. | Raw wire HTML could additionally be archived alongside Markdown if byte-level raw DOM retention is required. |
| `LD-005` | `2027-01-01` | `PROVISIONAL` | `UD-003` | **Additional Seeders & Environmental Companions**: Added **BIS Central Bank Hub** (`bis.org/cbanks.htm`), **IOSCO Ordinary Members**, and `fatf_rag.db` (`R.1/R.24/R.26/R.29`) bootstrap alongside Egmont Group, plus `[Proposed]` environmental crime companions (`EIA`, `TRAFFIC`, `UNODC`, `Global Witness`). | User may prune or expand any `[Proposed]` ledger entries prior to Milestone M1/M2 implementation. |
| `LD-006` | `2027-01-01` | `PROVISIONAL` | `UD-005`, `UD-009` | **Four-Bucket Domain Routing from Recon Probe**: Route `ocindex.net` / `fsi.taxjustice.net` via official bulk CSV/XLSX + SPA URL templates; route `state.gov` (INCSR) via offline annual PDF vintage ingestion rather than live scraping due to CDN `HTTP 403` on bot clients. | Keeps ingestion 100% clean-room and `robots.txt`/WAF-compliant under `UD-009`. |
| `LD-007` | `2027-01-01` | `PROVISIONAL` | `UD-009`, `UD-011` | **Zero-External-Runtime-Dependency Core for `fincrime_research.ledger`**: Implement core domain models, `.env` settings loader, SQLite Authority Ledger store (`WAL` + foreign keys), and Gate A domain/tier/class validator using Python 3.11+ standard library (`dataclasses`, `enum`, `sqlite3`), keeping third-party runtime dependencies optional/modular (`crawlberg`, `kreuzberg`) for locked-down enterprise environments. | Could migrate models to `pydantic` v2 if runtime JSON-schema generation or FastAPI endpoints are desired later. |
| `LD-008` | `2027-01-01` | `PROVISIONAL` | `UD-009`, `UD-012` | **Compliance-Aware Escalation Routing & Embedded ISO Lexicon**: Route `SPA_NON_XML_RESPONSE` to `CHROMIUM_HEADLESS`, `HTTP_403_OR_WAF` / `NO_MACHINE_SITEMAP` / `SPA_SHELL_ONLY_SITEMAP` to `CHROMIUM_OR_HUMAN`, and `ROBOTS_DISALLOWED` strictly to `HUMAN_INVENTORY` (so automated Chromium never touches `robots.txt`-disallowed paths). Embed a deterministic ~250-jurisdiction ISO 3166-1/3166-2 + FinCrime offshore slug matcher stripping leading locale segments (`/en/`, `/fr/`) to avoid 2-letter false positives. | Thresholds for `SPA_SHELL_ONLY_SITEMAP` (`< 50` URLs with `0` ISO hits on country-keyed indices) and alias entries can be tuned per domain. |

---

## Section C: Override & Ratification Audit Log

| Date | Action | Target ID | Resulting ID / State | Summary |
| :--- | :--- | :--- | :--- | :--- |
| `2027-01-01` | `USER_OVERRIDE` | `UD-000` | `UD-009` (`ACTIVE`) | User overrode initial general-purpose prosumer / shortcut-oriented framing: project is an engineering portfolio piece and potential workplace tool requiring enterprise clean-room, MRM decision traceability, and Apache-2.0 licensing. |
| `2027-01-01` | `USER_RATIFICATION` | `PLAN.md` (`M1` Ledger v0.3) | `UD-010` (`ACTIVE`) | User ratified expanding Universal Authority Ledger to v0.3 with Sanctions lists (UN, OFAC, EU, UK OFSI), OECD Bribery, Transparency International CPI, and Basel AML Index. |
| `2027-01-01` | `USER_RATIFICATION` | `PLAN.md` (`M1` Python Package) | `UD-011` (`ACTIVE`) | User ratified initializing production Python package layout (`pyproject.toml`, `src/fincrime_research/`, `tests/`). |
