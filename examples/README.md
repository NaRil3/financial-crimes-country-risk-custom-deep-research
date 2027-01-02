# Published Clean-Room Reference Showcase (`examples/`)

This directory contains real, cryptographically attested deliverables compiled end-to-end by the **Validation-First Financial Crimes Country Risk Deep Research Platform** (`--llm-mode offline`, zero prose synthesis) across four contrasting compliance profiles:

| Jurisdiction | Compliance Archetype | Unified 10-Section Dossier (`Table 0`–`D`) | `SHA-256` JSON Audit Bundle |
| :--- | :--- | :--- | :--- |
| **Iran (`IR`)** | FATF Call for Action ("Black List" Countermeasures) & Comprehensive UN/US/EU/UK Sanctions | [`dossiers/iran_ir_dossier.md`](dossiers/iran_ir_dossier.md) | [`dossiers/iran_ir_bundle.json`](dossiers/iran_ir_bundle.json) |
| **Mexico (`MX`)** | G20 / FATF & OECD Anti-Bribery Member with High U.S.-Nexus DTO/TCO Advisory & OFAC Cartel Exposure | [`dossiers/mexico_mx_dossier.md`](dossiers/mexico_mx_dossier.md) | [`dossiers/mexico_mx_bundle.json`](dossiers/mexico_mx_bundle.json) |
| **Panama (`PA`)** | Offshore Corporate/Maritime Center & Post-Grey-List Exit (`2023-10-27`) Benchmark | [`dossiers/panama_pa_dossier.md`](dossiers/panama_pa_dossier.md) | [`dossiers/panama_pa_bundle.json`](dossiers/panama_pa_bundle.json) |
| **Malta (`MT`)** | EU Member State / Financial & VASP Supervisory Hub (`2022-06-17` Grey-List Exit) | [`dossiers/malta_mt_dossier.md`](dossiers/malta_mt_dossier.md) | [`dossiers/malta_mt_bundle.json`](dossiers/malta_mt_bundle.json) |

---

## Comparative & Run-to-Run Delta Deliverables

1. **4-Jurisdiction Portfolio Risk Benchmark (`Table Π0`, `Table ΠA`, `Table ΠB`, `Table ΠC`)**:
   - Markdown Deliverable: [`benchmarks/portfolio_benchmark_ir_mx_pa_mt.md`](benchmarks/portfolio_benchmark_ir_mx_pa_mt.md)
   - `SHA-256`-Attested JSON (`fincrime_portfolio_benchmark.v1`): [`benchmarks/portfolio_benchmark_ir_mx_pa_mt.json`](benchmarks/portfolio_benchmark_ir_mx_pa_mt.json)
2. **Run-to-Run Country Risk Delta Report (`Table Δ0`, `Table ΔA`, `Table ΔB`)**:
   - Compares Panama (`PA`) across `2023-01-01` vs. `2025-01-01` recency cutoffs to demonstrate deterministic recency aging and slot coverage regression tracking:
   - Markdown Deliverable: [`deltas/panama_pa_cutoff_2023_vs_2025_delta.md`](deltas/panama_pa_cutoff_2023_vs_2025_delta.md)
   - Structured Delta JSON (`fincrime_dossier_diff.v1`): [`deltas/panama_pa_cutoff_2023_vs_2025_delta.json`](deltas/panama_pa_cutoff_2023_vs_2025_delta.json)

---

## Clean-Room Open-Source Data Boundary (`Apache-2.0`)

Every file in `examples/` is generated via [`scripts/generate_reference_examples.py`](../scripts/generate_reference_examples.py), which enforces a strict commercial/open-source licensing filter (`UD-008`, `UD-009`, [`NOTICE`](../NOTICE)):

- **Included (`Public Domain`, `CC0-1.0`, `CC BY 4.0`, `OGL-UK-3.0`, & Official Public Records)**:
  - `US-FINCEN-ADV` & `US-OFAC` (`17 U.S.C. § 105` U.S. Government Public Domain)
  - `IMF-A4` & `IMF-FSAP-BCP` Crossref `10.5089` executive summaries/metadata, `OECD-WGB` Crossref `10.1787` metadata, and Wikidata `IOSCO-DIRECTORY` (`CC0-1.0`)
  - `WB-WGI` (World Bank Worldwide Governance Indicators) & `WB-CORE` (World Bank WDS v3 FSAP Diagnostics) (`CC BY 4.0`, © The World Bank)
  - `EU-SANCTIONS` (`CC BY 4.0`, © European Union), `UK-OFSI` Single Sanctions List & HM Treasury FATF Plenary Lists (`OGL-UK-3.0`), and `UN-SANCTIONS` Consolidated List
  - Factual FATF/FSRB Consolidated Assessment Ratings (`R.1–R.40`, `IO.1–IO.11` via `EV-FATF-TRUTH-*`, zero copyrighted report prose)
- **Excluded from Committed Examples (Supported Locally via User-Ingested Vaults)**:
  - `BASEL-AML` (`CC BY-NC-ND 4.0`), `GITOC-OCI` (`CC BY-NC-SA 4.0`), `TI-CPI` (`CC BY-ND 4.0`), `TJN-FSI`/`CTHI` (non-commercial restriction), and full-text `fatf_rag.db` prose chunks (`EV-FATF-<chunk_id>`).

---

## Verifying & Reproducing Locally

Verify cryptographic `payload_sha256` + companion Markdown `deliverable_sha256` digests, `EV-*` referential closure, and Gate-B `C-03` numeric grounding across all committed artifacts (requires zero SQLite databases):

```bash
python3 scripts/verify_audit_bundle.py \
  examples/dossiers/*_bundle.json \
  examples/benchmarks/portfolio_benchmark_ir_mx_pa_mt.json
```

Re-compile the 4-country benchmark directly from the committed JSON Audit Bundles:

```bash
python3 scripts/benchmark_country_portfolio.py \
  --bundle-jsons \
    examples/dossiers/panama_pa_bundle.json \
    examples/dossiers/malta_mt_bundle.json \
    examples/dossiers/mexico_mx_bundle.json \
    examples/dossiers/iran_ir_bundle.json
```

Diff any two committed JSON Audit Bundles:

```bash
python3 scripts/diff_country_dossiers.py \
  --base-json examples/dossiers/malta_mt_bundle.json \
  --target-json examples/dossiers/iran_ir_bundle.json
```
