# Universal Authority Ledger (v0.2)

Living registry of human-vetted authoritative sources, ingestion modes, supersession rules, and country-level lead seeders for the Financial Crimes Country Risk Platform.

> [!IMPORTANT]
> **Domain Note:** The Global Organized Crime Index (GI-TOC) lives at **`ocindex.net`** (not `ocindex.com`). Both `ocindex.net` and `globalinitiative.net` are registered below.

---

## 1. Ledger Entry Schema

Every source registered in the Master Ledger carries six deterministic routing attributes:

| Field | Purpose | Values |
| :--- | :--- | :--- |
| `tier` | Evidentiary weight in Validator Gate A | `T1_STATUTORY_SUPRANATIONAL`, `T2_INSTITUTIONAL_INDEX`, `T3_INVESTIGATIVE_TYPOLOGY`, `SEEDER_DIRECTORY` |
| `ingestion_mode` | How the orchestrator queries it | `LOCAL_SQLITE` (pre-ingested), `VINTAGE_CORPUS` (annual snapshots w/ `supersedes_chunk_id`), `SITEMAP_DELTA`, `SPA_TEMPLATE_OR_BULK`, `LIVE_CRAWLBERG` |
| `supersession_rule` | How newer facts overwrite older ones | `PRECOMPUTED_GRAPH` (`is_superseded`), `ANNUAL_VINTAGE`, `APPEND_ONLY_TIMELINE` (advisories/incidents) |
| `jurisdiction_lens` | Flags perspective or extraterritorial bias | `GLOBAL_MULTILATERAL`, `DOMESTIC_PRIMARY`, `US_CENTRIC`, `EU_CENTRIC`, `NGO_CIVIL_SOCIETY` |
| `allowed_slot_classes` | Prevents T3/NGO sources from overriding T1 law | `statutory`, `compliance_rating`, `supervisory_effectiveness`, `risk_index`, `typology`, `incident_enforcement`, `macro_context` |
| `country_keyed` | Whether content is directly indexed by ISO code | `ISO_DIRECT`, `THEMATIC_CROSS_COUNTRY`, `DIRECTORY_LOOKUP` |

---

## 2. Global, Multilateral & Thematic Sources

### A. Supranational & Multilateral Assessments (Tier 1 & Tier 2)

| Source ID | Organization / Report Series | Canonical Domains / Local Path | Tier | Ingestion & Supersession | Lens | Allowed Slot Classes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `FATF-MER-FUR` | **FATF & 9 FSRBs** — Mutual Evaluations & Follow-Up Reports | `FATF_RAG_DB_PATH` (`fatf_rag.db`) + `fatf-gafi.org` (delta check) | `T1` | `LOCAL_SQLITE` (`PRECOMPUTED_GRAPH` via `is_superseded` / `supersedes_chunk_id`) | `GLOBAL_MULTILATERAL` | `statutory`, `compliance_rating`, `supervisory_effectiveness`, `typology` |
| `FATF-TYP` | **FATF Typology Reports** + **Distilled MER Case-Study Project** | Local Case-Study Store + `fatf-gafi.org` | `T1` | `LOCAL_SQLITE` (`APPEND_ONLY_TIMELINE`) | `GLOBAL_MULTILATERAL` | `typology`, `incident_enforcement` |
| `IMF-A4` | **IMF Article IV Staff Reports** | `www.imf.org`, `elibrary.imf.org` | `T1/T2` | `VINTAGE_CORPUS` / `LIVE_CRAWLBERG` (`ANNUAL_VINTAGE` via `/en/Countries/<ISO3>`) | `GLOBAL_MULTILATERAL` | `macro_context`, `supervisory_effectiveness`, `statutory` |
| `IMF-FSAP-BCP` | **IMF FSAP** (*Financial Sector Assessment Program*): **FSSA** + **DAR / ROSC on Basel Core Principles (BCP)** + AML/CFT Technical Notes | `www.imf.org`, `elibrary.imf.org` | `T1/T2` | `LIVE_CRAWLBERG` / PDF (`ANNUAL_VINTAGE` per assessment cycle) | `GLOBAL_MULTILATERAL` | `supervisory_effectiveness`, `compliance_rating`, `macro_context` |
| `WB-CORE` | **World Bank** — Documents & Reports API, Country Diagnostics & Joint FSAPs | `documents.worldbank.org` *(REST API)*, `www.worldbank.org`, `openknowledge.worldbank.org` | `T2` | `SITEMAP_DELTA` + Official REST API | `GLOBAL_MULTILATERAL` | `macro_context`, `supervisory_effectiveness` |
| `WB-STAR` | **World Bank / UNODC StAR** (*Stolen Asset Recovery Initiative* & Asset Recovery Watch) | `star.worldbank.org` | `T2` | `SITEMAP_DELTA` (`APPEND_ONLY_TIMELINE`) | `GLOBAL_MULTILATERAL` | `incident_enforcement`, `typology`, `statutory` (asset recovery / BO) |
| `WB-WGI` | **World Bank Worldwide Governance Indicators (WGI)** *(Control of Corruption, Rule of Law, Regulatory Quality)* | `www.worldbank.org/en/publication/worldwide-governance-indicators` | `T2` | `VINTAGE_CORPUS` (`ANNUAL_VINTAGE` bulk dataset) | `GLOBAL_MULTILATERAL` | `risk_index` |

### B. Sovereign Extraterritorial & Bilateral Assessments

| Source ID | Organization / Report Series | Canonical Domains | Tier | Ingestion & Supersession | Lens | Allowed Slot Classes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `US-INCSR` | **US Dept. of State INCSR** (Vol. I Narcotics/Precursors, Vol. II Money Laundering & Financial Crimes) | `www.state.gov` | `T2` | **`VINTAGE_CORPUS`** — pre-ingest annual PDF vintages by country chapter with `is_superseded` + `supersedes_chunk_id` | `US_CENTRIC` | `typology`, `supervisory_effectiveness`, `macro_context` *(cannot override T1 FATF ratings)* |
| `US-FINCEN-ADV` | **FinCEN Advisories, Alerts, Trends & Section 311 / 9714 Actions** | `www.fincen.gov` | `T1` *(US nexus)* / `T2` *(global typology)* | `SITEMAP_DELTA` (`APPEND_ONLY_TIMELINE`; track active vs. withdrawn advisories) | **`US_CENTRIC`** | `typology`, `incident_enforcement`, `us_correspondent_risk` |

### C. Specialized Research Institutes, Risk Indices & Environmental Crime

| Source ID | Organization / Platform | Canonical Domains | Tier | Ingestion & Supersession | Lens | Allowed Slot Classes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `GITOC-OCI` | **GI-TOC — Global Organized Crime Index** (Criminality Markets/Actors + Resilience scores) | **`ocindex.net`** | `T2` | `SPA_TEMPLATE_OR_BULK` (`ANNUAL_VINTAGE`: bulk score table + `/country/<slug>` profile) | `NGO_CIVIL_SOCIETY` | `risk_index`, `typology` |
| `GITOC-REP` | **GI-TOC — Regional Observatories & Illicit Economy Reports** | `globalinitiative.net` | `T2/T3` | `LIVE_CRAWLBERG` (`APPEND_ONLY_TIMELINE`) | `NGO_CIVIL_SOCIETY` | `typology`, `incident_enforcement` |
| `GFI` | **Global Financial Integrity** (TBML, Trade Misinvoicing / IFF Value Gaps, Wildlife/Resource Flows) | `gfintegrity.org` | `T2` | `SITEMAP_DELTA` (`wp-sitemap-posts-report-1.xml`, `APPEND_ONLY_TIMELINE`) | `NGO_CIVIL_SOCIETY` | `typology`, `risk_index` (IFF estimates) |
| `TJN-FSI` | **Tax Justice Network** — *Financial Secrecy Index (FSI)*, *Corporate Tax Haven Index (CTHI)* & Research | `taxjustice.net`, `fsi.taxjustice.net`, `cthi.taxjustice.net` | `T2` | `SPA_TEMPLATE_OR_BULK` (FSI/CTHI bulk tables) + `SITEMAP_DELTA` (`taxjustice.net`) | `NGO_CIVIL_SOCIETY` | `risk_index`, `statutory` *(pointer/corroboration for BO & tax secrecy)* |
| `OXPECKERS` | **Oxpeckers Investigative Environmental Journalism** & **#WildEye** (Wildlife/Environmental Crime Court & Seizure Tracker) | `oxpeckers.org`, `global.wildeye.oxpeckers.org` | `T3` | `SITEMAP_DELTA` (`oxpeckers.org/sitemap.xml`, `APPEND_ONLY_TIMELINE`) | `NGO_CIVIL_SOCIETY` | `typology`, `incident_enforcement` (environmental predicate offenses) |
| `ENV-COMPANIONS` | *[Proposed]* **EIA** (Environmental Investigation Agency), **TRAFFIC**, **UNODC Wildlife/Forest Crime**, **Global Witness** | `eia-international.org`, `traffic.org`, `unodc.org`, `globalwitness.org` | `T2/T3` | `LIVE_CRAWLBERG` | `GLOBAL_MULTILATERAL` / `NGO_CIVIL_SOCIETY` | `typology`, `incident_enforcement` |

---

## 3. Country-Level Authority Seeders ("Directory Multipliers")

Rather than hand-curating 200+ countries' domestic agencies from scratch, four deterministic seeders populate `country_authorities` keyed by `jurisdiction_iso`:

```mermaid
flowchart LR
    A["Egmont Group Roster<br/>(egmontgroup.org)"] -->|"~177 National FIUs"| T["country_authorities<br/>(SQLite Master Table)"]
    B["BIS Central Bank Hub<br/>(bis.org/cbanks.htm)"] -->|"~180+ Central Banks"| T
    C["IOSCO Ordinary Members<br/>(iosco.org)"] -->|"~130+ Securities / VASP Regs"| T
    D["fatf_rag.db Bootstrap<br/>(R.1, R.24, R.26, R.29 chunks)"] -->|"Named Ministries, UBO Registries,<br/>DNFBP Supervisors & Core Acts"| T
    T -->|"Scoped Crawlberg Leads"| E["NRAs · FIU Annual Reports ·<br/>Enforcement Actions · Circulars"]
```

| Country Role | Deterministic Seeder Source | Target Artifacts to Hunt on Seeded Domain |
| :--- | :--- | :--- |
| **National FIU** | **Egmont Group Roster** (`egmontgroup.org/members-by-region/eg-member-fiu-information/`) + non-Egmont fallback from `fatf_rag.db` (`R.29`) | **National Risk Assessments (NRAs)**, Sectoral Risk Assessments, **FIU Annual Reports** (STR/SAR volume, disseminations, freezes), Typology Bulletins |
| **Central Bank / Prudential Supervisor** | **BIS Central Bank Directory** (`bis.org/cbanks.htm`) + `fatf_rag.db` (`R.26`) | Banking AML/CFT examination stats, administrative fines/penalties, correspondent banking circulars, FX/capital control rules |
| **Securities, Capital Markets & VASP Regulator** | **IOSCO Member Directory** (`iosco.org`) + `fatf_rag.db` (`R.15` / `R.26`) | VASP/crypto licensing register, unlicensed entity warning lists, capital-market enforcement |
| **Company / UBO Registry & Official Gazette** | Extracted from `fatf_rag.db` (`R.24` / `R.25` chunks) + **WorldLII / NATLEX** | Primary AML/CFT statute text, beneficial ownership filing portal rules, corporate registry access tier |
| **Customs / Trade / Anti-Corruption Agencies** *(TBD per country)* | Extracted from `fatf_rag.db` (`R.30` / `R.32` law-enforcement & cross-border cash chunks) | Cross-border currency seizure stats, TBML enforcement, Anti-Corruption Commission annual reports |

---

## 4. Empirical `robots.txt` & Sitemap Recon Classification (2027-01-01)

Live probing via [`scripts/recon_sitemaps.py`](../scripts/recon_sitemaps.py) split the v0.2 domains into four deterministic ingestion pipelines:

1. **`SITEMAP_DELTA` (100% `<lastmod>` Coverage, Open `robots.txt`)**:
   * `www.fincen.gov/sitemap.xml` (3,387 URLs in single flat `urlset`: advisories, alerts, 311/9714 orders)
   * `gfintegrity.org/wp-sitemap.xml` (dedicated `wp-sitemap-posts-report-1.xml` report feed)
   * `taxjustice.net/sitemap_index.xml` (23 child sitemaps, 2,346+ dated entries)
   * `oxpeckers.org/sitemap.xml` (487 investigative posts + 842 tag feeds)
   * `www.worldbank.org/sitemap.xml` (`en-publication-sitemap-1.xml` + country API sitemaps) & `star.worldbank.org/sitemap.xml` (335 URLs)
   * `egmontgroup.org/sitemap_index.xml` (exposes master FIU roster + 111 resource docs)
   * `www.bis.org/sitemap.xml` (uses 2-level nested `<sitemapindex>`)
2. **`SPA_TEMPLATE_OR_BULK` (Client-Side Apps Without Per-Country XML Sitemap Rows)**:
   * `ocindex.net`, `fsi.taxjustice.net`, `cthi.taxjustice.net`, `global.wildeye.oxpeckers.org` $\rightarrow$ combine official downloadable CSV/XLSX datasets with deterministic country URL templates rendered via Crawlberg headless mode.
3. **`CDN_WAF_GATED` (Blocks Non-Browser HTTP Clients with `HTTP 403`)**:
   * `www.state.gov` (INCSR) & `www.fatf-gafi.org` $\rightarrow$ use pre-ingested local SQLite corpora (`fatf_rag.db` and annual INCSR Vol. I/II PDF vintage ingestion).
4. **Canonicalization Rules**:
   * Always prefix `www.` on `imf.org` (`https://imf.org/robots.txt` returns `404` without redirect) and probe fallback `/wp-sitemap.xml` when declared `robots.txt` sitemap paths are stale (e.g., `globalinitiative.net`).
