"""
Deterministic Official Feed & REST API Ingesters (`UD-020`, `LD-016`, Milestone M8).

Covers the four `OFFICIAL_FEED_API` multilateral & sovereign authorities in Universal Authority Ledger v0.3:
  1. `UN-SANCTIONS` (`T1 · GLOBAL_MULTILATERAL`): UN Security Council Consolidated List XML
     (`https://scsanctions.un.org/resources/xml/en/consolidated.xml`)
  2. `EU-SANCTIONS` (`T1 · EU_CENTRIC`): EU Restrictive Measures Regimes JSON API
     (`https://www.sanctionsmap.eu/api/v1/regime`)
  3. `UK-OFSI` (`T1 · UK_CENTRIC`): UK Single Sanctions List (`UKSL`, effective Jan 28, 2026) CSV
     (`https://sanctionslist.fcdo.gov.uk/docs/UK-Sanctions-List.csv`, deduplicated by `Unique ID`)
  4. `WB-CORE` (`T2 · GLOBAL_MULTILATERAL`): World Bank Documents & Reports WDS v3 REST API
     (`https://search.worldbank.org/api/v3/wds`) for FSAP & Financial Integrity / AML-CFT reports.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import urllib.parse
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Sequence

from fincrime_research.ingestion.extractor import CrawlbergKreuzbergExtractor
from fincrime_research.ingestion.live_store import LiveEvidenceStore
from fincrime_research.ingestion.us_nexus import slice_us_nexus_snapshot
from fincrime_research.ledger.harvester import SinglePassFetcher, urllib_single_pass_fetch
from fincrime_research.ledger.iso_matcher import (
    ISO3_TO_ISO2,
    extract_iso_codes_from_text,
    resolve_country_label_to_iso,
    resolve_jurisdiction_codes,
)
from fincrime_research.models import AuthorityTier
from fincrime_research.security import safe_xml_fromstring

UN_CONSOLIDATED_XML_URL = "https://scsanctions.un.org/resources/xml/en/consolidated.xml"
EU_SANCTIONSMAP_REGIME_API_URL = "https://www.sanctionsmap.eu/api/v1/regime"
UK_SANCTIONS_LIST_CSV_URL = "https://sanctionslist.fcdo.gov.uk/docs/UK-Sanctions-List.csv"
WB_WDS_V3_API_URL = "https://search.worldbank.org/api/v3/wds"

# Explicit mapping for UN Security Council `<UN_LIST_TYPE>` tags.
# CRITICAL (`LD-016`): UN_LIST_TYPE 'GB' denotes Guinea-Bissau (UNSCR 2048), NOT Great Britain!
UN_LIST_TYPE_TO_ISO2: dict[str, str] = {
    "CAR": "CF",
    "DPRK": "KP",
    "DRC": "CD",
    "GB": "GW",  # Guinea-Bissau (UNSCR 2048 (2012))
    "Haiti": "HT",
    "Iran": "IR",
    "Iraq": "IQ",
    "Libya": "LY",
    "Mali": "ML",
    "Somalia": "SO",
    "SouthSudan": "SS",
    "Sudan": "SD",
    "Taliban": "AF",
    "Yemen": "YE",
}

_UN_THEMATIC_HEADINGS: dict[str, str] = {
    "DPRK": "UN Security Council Proliferation Financing Sanctions (DPRK / UNSCR 1718)",
    "Iran": "UN Security Council Proliferation Financing Sanctions (Iran / UNSCR 2231)",
    "Al-Qaida": "UN Security Council Counter-Terrorism Designations (ISIL / Da'esh & Al-Qaida)",
    "Taliban": "UN Security Council Counter-Terrorism & Afghanistan Sanctions (Taliban / UNSCR 1988)",
}


def _clean_inline(text: str, max_len: int = 240) -> str:
    collapsed = re.sub(r"\s+", " ", (text or "")).strip()
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 3].rstrip() + "..."


def ingest_un_consolidated_xml_bytes(
    live_store: LiveEvidenceStore,
    xml_bytes: bytes,
    *,
    source_url: str = UN_CONSOLIDATED_XML_URL,
) -> tuple[int, int]:
    """
    Parse UN Security Council `consolidated.xml` and persist per-country structured Markdown
    snapshots into `live_store`. Returns `(countries_ingested, slices_saved)`.
    """
    feed_sha = hashlib.sha256(xml_bytes).hexdigest()[:16]
    root = safe_xml_fromstring(xml_bytes, max_bytes=30_000_000)
    gen_raw = root.attrib.get("dateGenerated", "")
    pub_date = gen_raw[:10] if len(gen_raw) >= 10 else datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # Map iso2 -> list_type -> {"individuals": int, "entities": int, "refs": list[str], "samples": list[str]}
    by_iso: dict[str, dict[str, dict[str, object]]] = defaultdict(
        lambda: defaultdict(lambda: {"individuals": 0, "entities": 0, "refs": [], "samples": []})
    )

    for kind, xpath in (("individuals", "./INDIVIDUALS/INDIVIDUAL"), ("entities", "./ENTITIES/ENTITY")):
        for el in root.findall(xpath):
            list_type = (el.findtext("UN_LIST_TYPE") or "UNSC").strip()
            ref_num = (el.findtext("REFERENCE_NUMBER") or "").strip()
            first = (el.findtext("FIRST_NAME") or "").strip()
            second = (el.findtext("SECOND_NAME") or "").strip()
            third = (el.findtext("THIRD_NAME") or "").strip()
            full_name = " ".join(p for p in (first, second, third) if p)
            comments = _clean_inline(el.findtext("COMMENTS1") or "", max_len=210)

            linked_isos: list[str] = []
            if list_type in UN_LIST_TYPE_TO_ISO2:
                linked_isos.append(UN_LIST_TYPE_TO_ISO2[list_type])

            # Check nationality & address country elements
            country_texts: list[str] = []
            for nat in el.findall("./NATIONALITY/VALUE"):
                if nat.text:
                    country_texts.append(nat.text.strip())
            for addr_c in el.findall("./INDIVIDUAL_ADDRESS/COUNTRY") + el.findall("./ENTITY_ADDRESS/COUNTRY"):
                if addr_c.text:
                    country_texts.append(addr_c.text.strip())

            for c_txt in country_texts:
                iso = resolve_country_label_to_iso(c_txt)
                if iso and iso not in linked_isos:
                    linked_isos.append(iso)

            for iso2 in linked_isos:
                bucket = by_iso[iso2][list_type]
                bucket[kind] = int(bucket[kind]) + 1  # type: ignore[arg-type]
                refs_list: list[str] = bucket["refs"]  # type: ignore[assignment]
                samples_list: list[str] = bucket["samples"]  # type: ignore[assignment]
                if ref_num and len(refs_list) < 5:
                    refs_list.append(ref_num)
                if full_name and len(samples_list) < 2:
                    sample_line = f"{full_name} ({ref_num or list_type})"
                    if comments:
                        sample_line += f": {comments}"
                    samples_list.append(sample_line)

    extractor = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)
    countries_count = 0
    slices_count = 0

    for iso2, regimes in sorted(by_iso.items()):
        total_ind = sum(int(b["individuals"]) for b in regimes.values())  # type: ignore[arg-type]
        total_ent = sum(int(b["entities"]) for b in regimes.values())  # type: ignore[arg-type]
        total_all = total_ind + total_ent

        lines = [
            f"# UN Security Council Consolidated Sanctions Profile — {iso2}",
            "",
            (
                f"As of {pub_date} (feed SHA-256 prefix {feed_sha}), the UN Security Council "
                f"Consolidated Sanctions List records {total_all} active UNSCR designations "
                f"({total_ind} individuals and {total_ent} entities) linked to {iso2} across "
                f"{len(regimes)} UN sanctions committee list(s)."
            ),
            "",
        ]
        for list_type, b in sorted(regimes.items()):
            heading = _UN_THEMATIC_HEADINGS.get(
                list_type,
                f"UN Security Council Sanctions Regime ({list_type})",
            )
            ind_c = int(b["individuals"])  # type: ignore[arg-type]
            ent_c = int(b["entities"])  # type: ignore[arg-type]
            refs_str = ", ".join(b["refs"]) or "N/A"  # type: ignore[arg-type]
            lines.append(f"## {heading}")
            lines.append("")
            lines.append(
                f"UN Security Council {list_type} sanctions regime maintains {ind_c + ent_c} active "
                f"asset-freeze / targeted financial sanctions designations ({ind_c} individuals and "
                f"{ent_c} entities) linked to {iso2} as of {pub_date} (sample references: {refs_str})."
            )
            for samp in b["samples"]:  # type: ignore[union-attr]
                lines.append(f"- Designated target sample: {samp}")
            lines.append("")

        snap = extractor.snapshot_from_markdown(
            markdown_body="\n".join(lines),
            source_url=source_url,
            source_id="UN-SANCTIONS",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso=iso2,
            pub_date=pub_date,
        )
        cands = slice_us_nexus_snapshot(snap)
        saved = live_store.save_snapshot_and_slices(
            snap,
            cands,
            auto_tag_text_jurisdictions=False,
        )
        countries_count += 1
        slices_count += len(saved)

    return countries_count, slices_count


def ingest_eu_sanctions_regimes_bytes(
    live_store: LiveEvidenceStore,
    json_bytes: bytes,
    *,
    source_url: str = EU_SANCTIONSMAP_REGIME_API_URL,
) -> tuple[int, int]:
    """
    Parse EU Sanctions Map `/api/v1/regime` JSON payload and persist per-country EU
    restrictive-measures Markdown snapshots into `live_store`.
    """
    payload = json.loads(json_bytes.decode("utf-8"))
    regimes = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(regimes, list):
        raise ValueError("Unexpected EU Sanctions Map regime JSON structure.")

    by_iso: dict[str, list[dict[str, object]]] = defaultdict(list)

    for reg in regimes:
        if not isinstance(reg, dict) or reg.get("under_construction"):
            continue
        spec = _clean_inline(str(reg.get("specification") or ""), max_len=200)
        notes = _clean_inline(str(reg.get("notes") or ""), max_len=360)
        amend_ts = reg.get("amendment")
        if isinstance(amend_ts, (int, float)) or (isinstance(amend_ts, str) and amend_ts.isdigit()):
            amend_date = datetime.fromtimestamp(int(amend_ts), tz=timezone.utc).strftime("%Y-%m-%d")
        else:
            amend_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        measures_raw = ((reg.get("measures") or {}).get("data")) or []
        measure_descs: list[str] = []
        for m in measures_raw[:4]:
            if isinstance(m, dict) and m.get("description"):
                measure_descs.append(_clean_inline(str(m["description"]), max_len=160))

        legal_raw = ((reg.get("legal_acts") or {}).get("data")) or []
        legal_titles: list[str] = []
        for la in legal_raw[:2]:
            if isinstance(la, dict) and la.get("title"):
                legal_titles.append(_clean_inline(str(la["title"]), max_len=160))

        linked_isos: list[str] = []
        country_node = ((reg.get("country") or {}).get("data")) or {}
        if isinstance(country_node, dict) and country_node.get("code"):
            code = str(country_node["code"]).strip().upper()
            if len(code) == 2:
                linked_isos.append(code)

        for prog in reg.get("programme") or []:
            p_up = str(prog).strip().upper()
            if p_up in ISO3_TO_ISO2 and ISO3_TO_ISO2[p_up] not in linked_isos:
                linked_isos.append(ISO3_TO_ISO2[p_up])

        # Only extract prose country mentions when the regime has no explicit country.data.code
        if not linked_isos:
            for t_iso in extract_iso_codes_from_text(f"{spec} {notes}"):
                if t_iso not in linked_isos:
                    linked_isos.append(t_iso)

        for iso2 in linked_isos:
            by_iso[iso2].append(
                {
                    "id": reg.get("id"),
                    "specification": spec,
                    "notes": notes,
                    "amend_date": amend_date,
                    "measures": measure_descs,
                    "legal_acts": legal_titles,
                }
            )

    extractor = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)
    countries_count = 0
    slices_count = 0

    for iso2, reg_list in sorted(by_iso.items()):
        latest_date = max(str(r["amend_date"]) for r in reg_list)
        lines = [
            f"# European Union Restrictive Measures (Sanctions) — {iso2}",
            "",
            (
                f"The European Union maintains {len(reg_list)} active restrictive-measures "
                f"(financial sanctions, asset-freeze, or sectoral prohibition) regime(s) applicable "
                f"to {iso2}, most recently amended on {latest_date}."
            ),
            "",
        ]
        for r in reg_list:
            lines.append(f"## EU Regime: {r['specification']}")
            lines.append("")
            lines.append(
                f"Active EU financial sanctions regime ({r['specification']}, last amended "
                f"{r['amend_date']}): {r['notes']}"
            )
            for md in r["measures"]:  # type: ignore[union-attr]
                lines.append(f"- EU restrictive measure: {md}")
            for lt in r["legal_acts"]:  # type: ignore[union-attr]
                lines.append(f"- EU legal instrument: {lt}")
            lines.append("")

        snap = extractor.snapshot_from_markdown(
            markdown_body="\n".join(lines),
            source_url=source_url,
            source_id="EU-SANCTIONS",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso=iso2,
            pub_date=latest_date,
        )
        cands = slice_us_nexus_snapshot(snap)
        saved = live_store.save_snapshot_and_slices(
            snap,
            cands,
            auto_tag_text_jurisdictions=False,
        )
        countries_count += 1
        slices_count += len(saved)

    return countries_count, slices_count


def _parse_uk_report_date(first_line: str) -> str:
    m = re.search(r"Report Date:\s*(\d{1,2}-[A-Za-z]{3}-\d{4})", first_line)
    if m:
        try:
            return datetime.strptime(m.group(1), "%d-%b-%Y").strftime("%Y-%m-%d")
        except ValueError:
            pass
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def ingest_uk_sanctions_list_csv_bytes(
    live_store: LiveEvidenceStore,
    csv_bytes: bytes,
    *,
    source_url: str = UK_SANCTIONS_LIST_CSV_URL,
) -> tuple[int, int]:
    """
    Parse the official FCDO / OFSI Single UK Sanctions List (`UK-Sanctions-List.csv`, effective
    Jan 28, 2026), deduplicating alias rows strictly by `Unique ID`, and persist per-country
    structured Markdown snapshots into `live_store`.
    """
    feed_sha = hashlib.sha256(csv_bytes).hexdigest()[:16]
    text = csv_bytes.decode("utf-8-sig", errors="replace")
    raw_lines = text.splitlines()
    if len(raw_lines) < 3:
        raise ValueError("UK Sanctions List CSV contains fewer than 3 lines.")

    if raw_lines[0].startswith("Report Date:"):
        pub_date = _parse_uk_report_date(raw_lines[0])
        csv_body = "\n".join(raw_lines[1:])
    else:
        pub_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        csv_body = text

    reader = csv.DictReader(io.StringIO(csv_body))

    # Deduplicate by Unique ID (`Primary Name` preferred)
    targets_by_uid: dict[str, dict[str, object]] = {}
    regime_iso_cache: dict[str, tuple[str, ...]] = {}

    for row in reader:
        uid = (row.get("Unique ID") or "").strip()
        regime = (row.get("Regime Name") or "").strip()
        if not uid or not regime:
            continue

        name_type = (row.get("Name type") or "").strip()
        existing = targets_by_uid.get(uid)
        if existing is not None and name_type.lower() != "primary name":
            # Still merge any extra Address Country if present on secondary rows
            addr_c = (row.get("Address Country") or "").strip()
            if addr_c:
                existing["countries"].add(addr_c)  # type: ignore[union-attr]
            continue

        name_parts = [
            (row.get(k) or "").strip()
            for k in ("Name 1", "Name 2", "Name 3", "Name 4", "Name 5", "Name 6")
        ]
        display_name = " ".join(p for p in name_parts if p) or uid
        desig_type = (row.get("Designation Type") or "Target").strip()
        sanctions_imposed = _clean_inline(row.get("Sanctions Imposed") or "Asset freeze", max_len=120)
        reasons = _clean_inline(row.get("UK Statement of Reasons") or "", max_len=200)

        countries_set: set[str] = existing["countries"] if existing else set()  # type: ignore[assignment]
        addr_c = (row.get("Address Country") or "").strip()
        if addr_c:
            countries_set.add(addr_c)
        for nat_tok in re.split(r"[;,/]", row.get("Nationality(/ies)") or ""):
            if nat_tok.strip():
                countries_set.add(nat_tok.strip())

        targets_by_uid[uid] = {
            "uid": uid,
            "name": display_name,
            "regime": regime,
            "type": desig_type,
            "sanctions": sanctions_imposed,
            "reasons": reasons,
            "countries": countries_set,
        }

    # Aggregate unique targets per (iso2, regime)
    by_iso: dict[str, dict[str, dict[str, object]]] = defaultdict(
        lambda: defaultdict(
            lambda: {"individuals": 0, "entities": 0, "ships": 0, "uids": [], "samples": []}
        )
    )

    for uid, rec in targets_by_uid.items():
        regime = str(rec["regime"])
        if regime not in regime_iso_cache:
            # Extract explicit country name from regime title, e.g. 'The Iran (Sanctions)...'
            cleaned_reg = re.sub(r"\(EU Exit\)", " ", regime, flags=re.IGNORECASE)
            regime_iso_cache[regime] = extract_iso_codes_from_text(cleaned_reg)

        linked_isos: list[str] = list(regime_iso_cache[regime])
        for c_label in rec["countries"]:  # type: ignore[union-attr]
            iso = resolve_country_label_to_iso(c_label)
            if iso and iso not in linked_isos:
                linked_isos.append(iso)

        dtype = str(rec["type"]).lower()
        for iso2 in linked_isos:
            bucket = by_iso[iso2][regime]
            if "ship" in dtype:
                bucket["ships"] = int(bucket["ships"]) + 1  # type: ignore[arg-type]
            elif "individual" in dtype:
                bucket["individuals"] = int(bucket["individuals"]) + 1  # type: ignore[arg-type]
            else:
                bucket["entities"] = int(bucket["entities"]) + 1  # type: ignore[arg-type]

            uids_list: list[str] = bucket["uids"]  # type: ignore[assignment]
            samples_list: list[str] = bucket["samples"]  # type: ignore[assignment]
            if len(uids_list) < 5:
                uids_list.append(uid)
            if len(samples_list) < 2 and rec["reasons"]:
                samples_list.append(
                    f"{rec['name']} ({uid}, {rec['sanctions']}): {rec['reasons']}"
                )

    extractor = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)
    countries_count = 0
    slices_count = 0

    for iso2, regimes in sorted(by_iso.items()):
        tot_ind = sum(int(b["individuals"]) for b in regimes.values())  # type: ignore[arg-type]
        tot_ent = sum(int(b["entities"]) for b in regimes.values())  # type: ignore[arg-type]
        tot_shp = sum(int(b["ships"]) for b in regimes.values())  # type: ignore[arg-type]
        tot_all = tot_ind + tot_ent + tot_shp

        lines = [
            f"# UK Single Sanctions List (OFSI / FCDO) Designations — {iso2}",
            "",
            (
                f"As of {pub_date} (UKSL SHA-256 prefix {feed_sha}), the UK Single Sanctions List "
                f"records {tot_all} unique designated targets ({tot_ind} individuals, {tot_ent} "
                f"entities, and {tot_shp} ships) linked to {iso2} across {len(regimes)} UK "
                f"sanctions regulation regime(s)."
            ),
            "",
        ]
        for reg_name, b in sorted(
            regimes.items(),
            key=lambda kv: -(int(kv[1]["individuals"]) + int(kv[1]["entities"]) + int(kv[1]["ships"])),  # type: ignore[arg-type]
        ):
            rc = int(b["individuals"]) + int(b["entities"]) + int(b["ships"])  # type: ignore[arg-type]
            uids_str = ", ".join(b["uids"])  # type: ignore[arg-type]
            lines.append(f"## UK Regime: {reg_name}")
            lines.append("")
            lines.append(
                f"Under {reg_name}, the UK maintains {rc} unique financial/trade sanctions "
                f"designations ({b['individuals']} individuals, {b['entities']} entities, "
                f"{b['ships']} ships) linked to {iso2} as of {pub_date} (sample Unique IDs: {uids_str})."
            )
            for s_line in b["samples"]:  # type: ignore[union-attr]
                lines.append(f"- UK designation statement of reasons: {s_line}")
            lines.append("")

        snap = extractor.snapshot_from_markdown(
            markdown_body="\n".join(lines),
            source_url=source_url,
            source_id="UK-OFSI",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso=iso2,
            pub_date=pub_date,
        )
        cands = slice_us_nexus_snapshot(snap)
        saved = live_store.save_snapshot_and_slices(
            snap,
            cands,
            auto_tag_text_jurisdictions=False,
        )
        countries_count += 1
        slices_count += len(saved)

    return countries_count, slices_count


def ingest_worldbank_wds_json_bytes(
    live_store: LiveEvidenceStore,
    json_bytes: bytes,
    *,
    jurisdiction_code_or_name: str,
) -> int:
    """
    Parse a World Bank Documents & Reports WDS v3 JSON payload for a jurisdiction and persist
    each FSAP / Financial Integrity / Governance diagnostic abstract into `live_store`.
    """
    iso2, _, _ = resolve_jurisdiction_codes(jurisdiction_code_or_name)
    payload = json.loads(json_bytes.decode("utf-8"))
    docs = payload.get("documents") if isinstance(payload, dict) else None
    if not isinstance(docs, dict):
        return 0

    extractor = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)
    slices_saved = 0

    for key, doc in docs.items():
        if key == "facets" or not isinstance(doc, dict):
            continue
        doc_id = str(doc.get("id") or key).strip()
        title = _clean_inline(str(doc.get("display_title") or ""), max_len=200)
        raw_dt = str(doc.get("docdt") or "").strip()
        pub_date = raw_dt[:10] if len(raw_dt) >= 10 else None
        abstract_obj = doc.get("abstracts")
        if isinstance(abstract_obj, dict):
            abstract_txt = _clean_inline(str(abstract_obj.get("cdata!") or ""), max_len=1600)
        elif isinstance(abstract_obj, str):
            abstract_txt = _clean_inline(abstract_obj, max_len=1600)
        else:
            abstract_txt = ""

        if not title and not abstract_txt:
            continue

        doc_url = str(
            doc.get("url")
            or doc.get("pdfurl")
            or f"https://documents.worldbank.org/en/publication/documents-reports/documentdetail/{doc_id}"
        ).strip()
        if doc_url.startswith("http://"):
            doc_url = "https://" + doc_url[len("http://") :]

        body_lines = [
            f"# World Bank Diagnostic Report ({doc_id}): {title}",
            "",
            f"## Financial Sector & AML/CFT Diagnostic Summary ({pub_date or 'N/A'})",
            "",
            abstract_txt or f"Official World Bank report for {iso2}: {title}.",
        ]
        snap = extractor.snapshot_from_markdown(
            markdown_body="\n".join(body_lines),
            source_url=doc_url,
            source_id="WB-CORE",
            authority_tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
            jurisdiction_iso=iso2,
            pub_date=pub_date,
        )
        cands = slice_us_nexus_snapshot(snap)
        saved = live_store.save_snapshot_and_slices(
            snap,
            cands,
            auto_tag_text_jurisdictions=False,
        )
        slices_saved += len(saved)

    return slices_saved


def fetch_and_ingest_worldbank_wds_for_countries(
    live_store: LiveEvidenceStore,
    country_names: Sequence[str],
    *,
    rows_per_country: int = 5,
    fetcher: SinglePassFetcher | None = None,
) -> int:
    """
    Query World Bank Documents & Reports WDS v3 single-pass for each country in `country_names`,
    targeting FSAP, Financial Integrity, AML/CFT, and Governance assessments.
    """
    active_fetcher: SinglePassFetcher = fetcher or (
        lambda u: urllib_single_pass_fetch(u, timeout_sec=25)
    )
    qterm = urllib.parse.quote(
        'FSAP OR "financial integrity" OR "anti-money laundering" OR "financial sector assessment" OR corruption'
    )
    total_slices = 0
    for c_name in country_names:
        c_enc = urllib.parse.quote(c_name)
        url = (
            f"{WB_WDS_V3_API_URL}?format=json&count_exact={c_enc}&qterm={qterm}"
            f"&srt=docdt&order=desc&rows={rows_per_country}"
            f"&fl=id,docdt,display_title,count,url,pdfurl,abstracts"
        )
        res = active_fetcher(url)
        if res.status != 200 or not res.body:
            continue
        total_slices += ingest_worldbank_wds_json_bytes(
            live_store,
            res.body,
            jurisdiction_code_or_name=c_name,
        )
    return total_slices


@dataclass(frozen=True)
class OfficialFeedsIngestSummary:
    un_countries: int
    un_slices: int
    eu_countries: int
    eu_slices: int
    uk_countries: int
    uk_slices: int
    wb_slices: int
