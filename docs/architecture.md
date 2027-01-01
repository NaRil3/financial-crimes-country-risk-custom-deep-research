# Platform Architecture: Validation-First FinCrime Deep Research

## 1. Architectural Thesis

Conventional "Deep Research" agents allocate roughly half their token budget to a prose-writing phase that paraphrases primary sources, blends direct facts with unverified leaps of logic, and masks circular citations.

This platform **omits the prose-writing phase entirely** and replaces it with a **4-Gate Validation Phase**:
* **Input Contract**: `(jurisdiction_code, report_section_id, oldest_acceptable_pub_date)`
  * Supports both **ISO 3166-1** sovereign codes (`PA`, `MT`, `SG`) and **ISO 3166-2** / offshore territorial codes (`US-DE`, `AE-DU`, `VG`, `KY`, `GI`) where supervisory regimes diverge from a parent state.
* **Stopping Criterion**: Each report section is modeled as a **Subject Map** (a DAG of required information slots, including conditional child slots such as VASP supervision rules when a VASP regime exists). Research terminates deterministically once every active slot reaches `RESOLVED`, `CONTESTED`, `PROVEN_ABSENCE`, or `UNPUBLISHED_GAP`.
* **Deliverable**: Two interlocked Markdown tables—a **Section Resolution Matrix** and an **Evidence Audit Ledger**—linked by deterministic Evidence IDs (`EV-FATF-*`, `EV-VIN-*`, `EV-WEB-*`).

---

## 2. The Audit Spine (Core Data Primitives)

Agents never pass freeform summaries between stages. Every stage reads and writes four immutable primitives in SQLite:

1. **Source Snapshot**: Content-addressed (`SHA-256`) archive of the retrieved artifact (pre-ingested `fatf_rag.db` chunk, vintage corpus chapter, or frozen Crawlberg/Kreuzberg Markdown + HTTP/JSON-LD metadata), capture timestamp, and Ledger `source_id`.
2. **Anchored Span**: Exact verbatim substring plus structural anchor (`page_start–page_end` for PDFs; Heading breadcrumb + `md_line_start–md_line_end` for Markdown slices). *Zero paraphrasing at the leaf level.*
3. **Atomic Claim**: A single falsifiable statement resolving a Subject Map slot, tagged by claim class (`statutory`, `compliance_rating`, `metric`, `typology`, `proven_absence`, `derived_inference`).
4. **Provenance Edge**: Typed directed edges (`supports`, `contradicts`, `supersedes`, `vouches_authority`, `cites_upstream`). Any multi-source synthesis must be logged explicitly as an `InferenceNode([Claim A, Claim B] -> Derived Claim C)`.

---

## 3. Two-Tier Retrieval Engine ("Local Vault + Live Delta")

```mermaid
flowchart TD
    IN["Work Order:<br/>(jurisdiction_iso, section_id, min_pub_date)"] --> STEP0["Step 0: Deterministic Work-Order Compiler"]
    STEP0 -->|"Loads Subject Map DAG"| VAULT["Tier-0 Local Vaults (SQLite)"]
    VAULT --> FATF["fatf_rag.db<br/>(119.7k MER/FUR chunks,<br/>is_superseded=0 + conclusion_chunk_id)"]
    VAULT --> VINT["Vintage Corpora<br/>(INCSR Vol I/II, OC Index, TJN FSI, WGI)"]
    FATF -->|"Computes country_high_water_mark"| DELTA["Tier-1 Delta & Non-FATF Resolver"]
    STEP0 -->|"Queries Authority Ledger + URL Catalog"| DELTA
    DELTA --> SM["Sitemap-Delta & URL Templates<br/>(FinCEN, GFI, TJN, Oxpeckers, WB, IMF)"]
    DELTA --> DIR["Seeded Country Authorities<br/>(Egmont FIU, BIS Central Bank, IOSCO)"]
    SM --> CRAWL["Crawlberg (HTML->MD) & Kreuzberg (PDF->MD)"]
    DIR --> CRAWL
    CRAWL --> FSM["Deterministic Heading-Stack & Pipe-Table FSM"]
    FSM --> LIVE["live_evidence.db (400-1000 tok slices)"]
    FATF --> VAL["4-Gate Validator (Python + Local 14B-32B LLM)"]
    VINT --> VAL
    LIVE --> VAL
    VAL --> OUT["Markdown Tables:<br/>Section Resolution Matrix + Evidence Ledger"]
```

### Tier-0: Deterministic SQLite Vault (`fatf_rag.db` & Vintage Stores)
* **Direct Taxonomic Routing**: Slots aligned with FATF Technical Compliance (`R.1`–`R.40`) or Effectiveness (`IO.1`–`IO.11`) query `fatf_rag.db` directly via `jurisdiction_iso`, `primary_metric`, `sub_criterion`, and `is_superseded = 0` (backed by FTS5 BM25 `chunks_fts` for 100% offline execution, with `chunks_vec` optional for fuzzy typology queries).
* **Surgical Context Stitching**: Python assembles `[matching chunk] + [next_chunk_id] + [conclusion_chunk_id]` (~1,000 tokens total) so a local model never misses a trailing table row or compliance rating box, and walks `supersedes_chunk_id` to build historical re-rating audit notes automatically.
* **High-Water-Mark Delta**: Step 0 computes the latest report date in `fatf_rag.db` for `jurisdiction_iso`. Live web checks on FATF/FSRB/Gazette domains only look for updates *newer* than that baseline.

### Tier-1: Sitemap-Delta, Crawlberg & Deterministic Markdown FSM Slicing
* **Pre-Indexed URL Phonebook (`ledger_url_catalog`)**: Offline harvesting of XML sitemaps (`<lastmod>`) and deterministic URL templates eliminates search-engine calls for structured portals. Open web search is used strictly as a pointer-discovery fallback—unranked domains can never resolve a slot directly.
* **Rust Ingestion (`xberg-io/crawlberg` & `kreuzberg`)**: Converts HTML (with headless SPA fallback and `robots.txt` enforcement) and linked PDFs into clean Markdown + extracted headings, links, and JSON-LD metadata.
* **Deterministic Markdown Finite State Machines (~0 LLM tokens)**:
  1. **Heading-Stack FSM**: Triggers on `#{1,6}` lines matching target country or slot synonym regexes; captures full hierarchical subsections until the next heading of equal or shallower depth.
  2. **Pipe-Table Stitcher FSM**: Preserves Markdown table headers (`row 0..1`) and filters matching `| ... |` body rows so wide regulatory tables never lose column headers.

---

## 4. Date Rules: Dynamic Metrics vs. Foundational Statutes

Applying a naive `doc_pub_date >= min_pub_date` filter breaks financial-crimes research when a country's foundational *AML Act of 2019* or *2022 Mutual Evaluation Report* remains the unamended law in force. Subject Map slots therefore enforce two distinct temporal modes:
* **`STRICT_RECENCY`** *(STR volumes, risk indices, Grey-List monitoring status)*: Requires `doc_pub_date >= min_pub_date`.
* **`IN_FORCE_VERIFIED`** *(Core statutes, base MER ratings, institutional mandates)*: Accepts primary documents older than `min_pub_date` **if and only if** paired with a post-`min_pub_date` supersession check confirming no subsequent Follow-Up Report or statutory amendment overwrote the claim.

---

## 5. Four-Gate Validation Engine (Local Small-Model Optimized)

Designed for **14B–32B quantized local models** (`llama.cpp` / `vLLM` grammar-constrained JSON decoding, `<= 4k` context per call) paired with deterministic Python checks:

| Gate | Executor | Check Performed | Failure Code Emitted |
| :--- | :--- | :--- | :--- |
| **Gate A: Authority & Lens** | **Python** | Verifies snapshot domain/corpus belongs to the required Tier in the Master Ledger for the slot's `allowed_slot_classes`, and tags perspective lenses (e.g., `US_CENTRIC`). | `TIER_VIOLATION` / `CLASS_MISMATCH` |
| **Gate B: Verbatim Anchor** | **Python** | Whitespace-normalized exact substring verification confirming `verbatim_span` exists inside `raw_body` at the cited page/line anchor. | `VERBATIM_MISMATCH` |
| **Gate C: Temporal & Supersession** | **Python + SQL** | Enforces `STRICT_RECENCY` or `IN_FORCE_VERIFIED` rules; checks `is_superseded` and post-high-water-mark delta slices for newer overriding documents. | `STALE_OR_SUPERSEDED` |
| **Gate D: Binary Legal Entailment** | **Local LLM** | Narrow binary rubric questions: *(1) Enacted/in-force vs. draft/proposed? (2) Exact entity scope match (banks vs. DNFBPs/VASPs)? (3) Proven statutory absence vs. silence in text?* | `SCOPE_INFLATION` / `DRAFT_NOT_ENACTED` / `UNPROVEN_ABSENCE` |

Failed extractions loop back to the Python state machine with their typed failure code for up to `K = 3` targeted retries before resolving deterministically to `UNPUBLISHED_GAP` (with a full audit trail of Tier 1/2 sources checked).

---

## 6. Deliverable Format

### Table A: Section Resolution Matrix
| Slot ID | Required Subject | Validated Fact Claim | Effective / As-Of | Tier & Lens | Verdict | Evidence IDs |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `S2.01` | FATF Monitoring Status | Not on FATF Increased Monitoring ("Grey List"); exited Oct 2024. | `2026-10` | `T1 · GLOBAL` | `RESOLVED` | `EV-WEB-001` |
| `S2.02` | CDD Compliance (R.10) | Rated **Largely Compliant (LC)** (re-rated from PC in 3rd FUR). | `2025-06` | `T1 · GLOBAL` | `RESOLVED` | `EV-FATF-88412` *(supersedes `EV-FATF-41009`)* |

### Table B: Evidence Audit Ledger
| Evidence ID | Source & Tier | Doc Date | Location Anchor | Verbatim Span | Gate Verdicts |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `EV-FATF-88412` | MONEYVAL 3rd FUR (`fatf_rag.db`) · `T1` | `2025-06-14` | `p. 18–19` | *"Recommendation 10 (originally rated PC) is re-rated to Largely Compliant."* | `A:PASS` · `B:VERBATIM` · `C:ACTIVE` · `D:ENTAILS` |
