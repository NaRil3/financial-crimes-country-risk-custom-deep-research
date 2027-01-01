# Universal Authority Ledger (v0.3)

Living registry of human-vetted authoritative sources, ingestion modes, supersession rules, and country-level lead seeders for the Financial Crimes Country Risk Platform.

> [!IMPORTANT]
> **Domain Note:** The Global Organized Crime Index (GI-TOC) lives at **`ocindex.net`** (not `ocindex.com`). Both `ocindex.net` and `globalinitiative.net` are registered below.

---

## 1. Ledger Entry Schema

Every source registered in the Master Ledger carries six deterministic routing attributes:

| Field | Purpose | Values |
| :--- | :--- | :--- |
| `tier` | Evidentiary weight in Validator Gate A | `T1_STATUTORY_SUPRANATIONAL`, `T2_INSTITUTIONAL_INDEX`, `T3_INVESTIGATIVE_TYPOLOGY`, `SEEDER_DIRECTORY` |
| `ingestion_mode` | How the orchestrator queries it | `LOCAL_SQLITE`, `OFFICIAL_FEED_API` (structured XML/CSV/REST), `VINTAGE_CORPUS`, `SITEMAP_DELTA`, `SPA_TEMPLATE_OR_BULK`, `LIVE_CRAWLBERG` |
| `supersession_rule` | How newer facts overwrite older ones | `PRECOMPUTED_GRAPH` (`is_superseded`), `SNAPSHOT_REPLACE` (live consolidated lists), `ANNUAL_VINTAGE`, `APPEND_ONLY_TIMELINE` |
| `jurisdiction_lens` | Flags perspective or extraterritorial bias | `GLOBAL_MULTILATERAL`, `DOMESTIC_PRIMARY`, `US_CENTRIC`, `EU_CENTRIC`, `UK_CENTRIC`, `NGO_CIVIL_SOCIETY` |
| `allowed_slot_classes` | Prevents T3/NGO sources from overriding T1 law | `statutory`, `compliance_rating`, `sanctions_designation`, `supervisory_effectiveness`, `risk_index`, `typology`, `incident_enforcement`, `macro_context` |
| `country_keyed` | Whether content is directly indexed by ISO code | `ISO_DIRECT`, `THEMATIC_CROSS_COUNTRY`, `DIRECTORY_LOOKUP` |

---

## 2. Global, Multilateral & Thematic Sources

### A. Supranational Standard-Setters, Peer Evaluations & Multilateral Assessors (Tier 1 & Tier 2)

| Source ID | Organization / Report Series | Canonical Domains / Local Path | Tier | Ingestion & Supersession | Lens | Allowed Slot Classes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `FATF-MER-FUR` | **FATF & 9 FSRBs** — Mutual Evaluations & Follow-Up Reports | `FATF_RAG_DB_PATH` (`fatf_rag.db`) + `www.fatf-gafi.org` | `T1` | `LOCAL_SQLITE` (`PRECOMPUTED_GRAPH` via `is_superseded` / `supersedes_chunk_id`) | `GLOBAL_MULTILATERAL` | `statutory`, `compliance_rating`, `supervisory_effectiveness`, `typology` |
| `FATF-TYP` | **FATF Typology Reports** + **Distilled MER Case-Study Project** | Local Case-Study Store + `www.fatf-gafi.org` | `T1` | `LOCAL_SQLITE` (`APPEND_ONLY_TIMELINE`) | `GLOBAL_MULTILATERAL` | `typology`, `incident_enforcement` |
| `OECD-WGB` | **OECD Working Group on Bribery** — Anti-Bribery Convention Phase 1–4 Country Monitoring Reports | `www.oecd.org` | `T1` | `VINTAGE_CORPUS` (`PRECOMPUTED_GRAPH` across Phase 1–4 & follow-up PDFs) | `GLOBAL_MULTILATERAL` | `statutory`, `compliance_rating` *(foreign bribery)*, `supervisory_effectiveness`, `incident_enforcement` |
| `IMF-A4` | **IMF Article IV Staff Reports** | `www.imf.org`, `elibrary.imf.org` | `T1/T2` | `VINTAGE_CORPUS` / `LIVE_CRAWLBERG` (`ANNUAL_VINTAGE` via `/en/Countries/<ISO3>`) | `GLOBAL_MULTILATERAL` | `macro_context`, `supervisory_effectiveness`, `statutory` |
| `IMF-FSAP-BCP` | **IMF FSAP** (*Financial Sector Assessment Program*): **FSSA** + **DAR / ROSC on Basel Core Principles (BCP)** + AML/CFT Technical Notes | `www.imf.org`, `elibrary.imf.org` | `T1/T2` | `LIVE_CRAWLBERG` / PDF (`ANNUAL_VINTAGE` per assessment cycle) | `GLOBAL_MULTILATERAL` | `supervisory_effectiveness`, `compliance_rating`, `macro_context` |
| `WB-CORE` | **World Bank** — Documents & Reports API, Country Diagnostics & Joint FSAPs | `documents.worldbank.org` *(REST API)*, `www.worldbank.org`, `openknowledge.worldbank.org` | `T2` | `OFFICIAL_FEED_API` + `SITEMAP_DELTA` | `GLOBAL_MULTILATERAL` | `macro_context`, `supervisory_effectiveness` |
| `WB-STAR` | **World Bank / UNODC StAR** (*Stolen Asset Recovery Initiative* & Asset Recovery Watch) | `star.worldbank.org` | `T2` | `SITEMAP_DELTA` (`APPEND_ONLY_TIMELINE`) | `GLOBAL_MULTILATERAL` | `incident_enforcement`, `typology`, `statutory` (asset recovery / BO) |
| `WB-WGI` | **World Bank Worldwide Governance Indicators (WGI)** *(Control of Corruption, Rule of Law, Regulatory Quality)* | `www.worldbank.org` | `T2` | `VINTAGE_CORPUS` (`ANNUAL_VINTAGE` bulk dataset) | `GLOBAL_MULTILATERAL` | `risk_index` |

### B. Sanctions Authorities & Sovereign Extraterritorial Assessments (Tier 1 & Tier 2)

| Source ID | Organization / Program | Canonical Domains | Tier | Ingestion & Supersession | Lens | Allowed Slot Classes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `UN-SANCTIONS` | **UN Security Council Consolidated Sanctions List & Committee Regimes** | `main.un.org`, `scsanctions.un.org` | `T1` | `OFFICIAL_FEED_API` (official `consolidated.xml` feed; `SNAPSHOT_REPLACE`) | `GLOBAL_MULTILATERAL` | `sanctions_designation`, `statutory` |
| `US-OFAC` | **US Treasury OFAC** — Country Sanctions Programs, SDN/Consolidated Feeds, EOs & General Licenses | `ofac.treasury.gov` | `T1` | `OFFICIAL_FEED_API` (SLS/SDN XML/CSV) + `SITEMAP_DELTA` (`4,451` URLs, 99.5% `<lastmod>`) | `US_CENTRIC` | `sanctions_designation`, `incident_enforcement`, `typology` |
| `EU-SANCTIONS` | **European Union Financial Sanctions Database (FSF) & EU Sanctions Map** | `finance.ec.europa.eu`, `data.europa.eu`, `www.sanctionsmap.eu` | `T1` | `OFFICIAL_FEED_API` (official EU FSF XML/CSV feed) + `SPA_TEMPLATE_OR_BULK` | `EU_CENTRIC` | `sanctions_designation`, `statutory` |
| `UK-OFSI` | **UK HM Treasury OFSI** — Regime-Specific & Consolidated Financial Sanctions Lists | `www.gov.uk` | `T1` | `OFFICIAL_FEED_API` (`gov.uk/api/content/...` + official OFSI XML/CSV/XLSX feeds) | `UK_CENTRIC` | `sanctions_designation`, `incident_enforcement` |
| `US-INCSR` | **US Dept. of State INCSR** (Vol. I Narcotics/Precursors, Vol. II Money Laundering & Financial Crimes) | `www.state.gov` | `T2` | **`VINTAGE_CORPUS`** — pre-ingest annual PDF vintages by country chapter (`is_superseded` + `supersedes_chunk_id`) | `US_CENTRIC` | `typology`, `supervisory_effectiveness`, `macro_context` *(cannot override T1 FATF ratings)* |
| `US-FINCEN-ADV` | **FinCEN Advisories, Alerts, Trends & Section 311 / 9714 Actions** | `www.fincen.gov` | `T1` *(US nexus)* / `T2` *(global typology)* | `SITEMAP_DELTA` (`3,387` URLs, 100% `<lastmod>`; `APPEND_ONLY_TIMELINE`) | `US_CENTRIC` | `typology`, `incident_enforcement`, `sanctions_designation` *(311/9714 special measures)* |

### C. Specialized Research Institutes, Risk Indices & Environmental Crime (Tier 2 & Tier 3)

| Source ID | Organization / Platform | Canonical Domains | Tier | Ingestion & Supersession | Lens | Allowed Slot Classes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `BASEL-AML` | **Basel Institute on Governance — Basel AML Index** (Public Edition Reports & Country Profiles) | `baselgovernance.org`, `index.baselgovernance.org` | `T2` | `SITEMAP_DELTA` (`baselgovernance.org/countries/<slug>`) + `VINTAGE_CORPUS` (annual Public Edition) | `NGO_CIVIL_SOCIETY` | `risk_index`, `supervisory_effectiveness` |
| `TI-CPI` | **Transparency International — Corruption Perceptions Index (CPI)** & Country Chapters | `www.transparency.org` | `T2` | `VINTAGE_CORPUS` (annual CPI XLSX dataset) + `SITEMAP_DELTA` (`sitemaps-1-section-country-1-sitemap.xml`, 230 entries, 100% `<lastmod>`) | `NGO_CIVIL_SOCIETY` | `risk_index`, `typology` |
| `GITOC-OCI` | **GI-TOC — Global Organized Crime Index** (Criminality Markets/Actors + Resilience scores) | `ocindex.net` | `T2` | `SPA_TEMPLATE_OR_BULK` (`ANNUAL_VINTAGE`: bulk score table + `/country/<slug>` profile) | `NGO_CIVIL_SOCIETY` | `risk_index`, `typology` |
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
| **National FIU** | **Egmont Group Roster** (`https://egmontgroup.org/members-by-region/`, 186 members; 175 valid agency URLs + 11 `fatf_rag.db` `R.29` fallbacks) | **National Risk Assessments (NRAs)**, Sectoral Risk Assessments, **FIU Annual Reports** (STR/SAR volume, disseminations, freezes), Typology Bulletins |
| **Central Bank / Prudential Supervisor** | **BIS Member Central Banks Directory** (`https://www.bis.org/about/organisation/members`, 63 central banks; replaces retired `/cbanks.htm`) + `fatf_rag.db` (`R.26`) for non-BIS jurisdictions | Banking AML/CFT examination stats, administrative fines/penalties, correspondent banking circulars, FX/capital control rules |
| **Securities, Capital Markets & VASP Regulator** | **IOSCO Member Directory** (`iosco.org`) + `fatf_rag.db` (`R.15` / `R.26`) | VASP/crypto licensing register, unlicensed entity warning lists, capital-market enforcement |
| **Company / UBO Registry & Official Gazette** | Extracted from `fatf_rag.db` (`R.24` / `R.25` chunks) + **WorldLII / NATLEX** | Primary AML/CFT statute text, beneficial ownership filing portal rules, corporate registry access tier |
| **Customs / Trade / Anti-Corruption Agencies** *(TBD per country)* | Extracted from `fatf_rag.db` (`R.30` / `R.32` law-enforcement & cross-border cash chunks) | Cross-border currency seizure stats, TBML enforcement, Anti-Corruption Commission annual reports |

---

## 4. Empirical `robots.txt` & Sitemap Recon Classification (24 Domains Probed, 2027-01-01)

Live probing via [`scripts/recon_sitemaps.py`](../scripts/recon_sitemaps.py) classified all 24 v0.3 domains into five deterministic ingestion pipelines:

1. **`OFFICIAL_FEED_API` (Structured Machine-Readable Consolidated Lists & Content APIs)**:
   * `UN-SANCTIONS` (`scsanctions.un.org` consolidated XML), `US-OFAC` (SLS/SDN XML/CSV), `EU-SANCTIONS` (EU FSF XML/CSV), `UK-OFSI` (`gov.uk/api/content/...` + OFSI XML/CSV rather than scanning `gov.uk`'s 900k-page general sitemap), and `WB-CORE` (`documents.worldbank.org` REST API).
2. **`SITEMAP_DELTA` (High `<lastmod>` Coverage, Open `robots.txt`)**:
   * `ofac.treasury.gov/sitemap.xml` (**4,451 URLs**, 99.5% `<lastmod>`, exposing `/sanctions-programs-and-country-information/<regime>/`)
   * `www.fincen.gov/sitemap.xml` (**3,387 URLs**, 100% `<lastmod>`: advisories, alerts, 311/9714 orders)
   * `www.transparency.org/en/sitemaps-1-sitemap.xml` (59 child sitemaps, 100% `<lastmod>`, including **`sitemaps-1-section-country-1-sitemap.xml`** with 230 country entries)
   * `baselgovernance.org/sitemap.xml` (**2,438 URLs**, 66.4% `<lastmod>`, exposing `/countries/<country-slug>`)
   * `gfintegrity.org/wp-sitemap.xml` (dedicated `wp-sitemap-posts-report-1.xml` report feed, 100% `<lastmod>`)
   * `taxjustice.net/sitemap_index.xml` (23 child sitemaps, 2,346+ dated entries, 100% `<lastmod>`)
   * `oxpeckers.org/sitemap.xml` (487 investigative posts + 842 tag feeds, 100% `<lastmod>`)
   * `www.worldbank.org/sitemap.xml` & `star.worldbank.org/sitemap.xml` (335 URLs, 100% `<lastmod>`)
   * `egmontgroup.org/sitemap_index.xml` (FIU roster + 111 resource docs) & `www.bis.org/sitemap.xml` (2-level nested `<sitemapindex>`)
3. **`SPA_TEMPLATE_OR_BULK` (Client-Side Apps Paired with Official Downloadable Datasets)**:
   * `ocindex.net`, `fsi.taxjustice.net`, `cthi.taxjustice.net`, `index.baselgovernance.org` (`/downloads`), `www.sanctionsmap.eu`, `global.wildeye.oxpeckers.org`.
4. **`VINTAGE_CORPUS` / `CDN_WAF_GATED` (Pre-Ingested Public PDFs & Datasets)**:
   * `www.fatf-gafi.org` (`fatf_rag.db`), `www.state.gov` (annual INCSR Vol. I/II PDFs), and `www.oecd.org` (OECD Anti-Bribery Phase 1–4 report PDFs; note `oecd.org/robots.txt` explicitly disallows `/content/dam/oecd/` for wildcard bots and filters `/sitemap.xml` with `HTTP 403`).
5. **Canonicalization Rules**:
   * Always prefix `www.` on `imf.org`, `oecd.org`, `transparency.org`, `gov.uk`, and `bis.org`.
