"""
Deterministic IOSCO / National Securities & VASP Regulator Directory Harvester (`IOSCO-DIRECTORY`)
and `robots.txt`-Compliant Investigative RSS/Sitemap Inventory Resolvers (`OXPECKERS`, `GITOC-REP`)
(`UD-003`, `UD-012`, `UD-028`, Milestone M15).

Capabilities:
  1. Harvests national securities commissions and financial supervisory authorities (`CC0-1.0`
     Public Domain) via Wikidata's MediaWiki API (`www.wikidata.org/w/api.php`: `P463=Q1502826`
     IOSCO members, `P31=Q105062392` securities commissions, `P31=Q1752939` financial regulatory
     agencies), resolving sovereign/territory `P17 -> P297` ISO-2 codes and `P856` official URLs
     into `data/seeders/iosco_securities_regulators.json` and `country_authorities`.
  2. Harvests `robots.txt`-allowed RSS 2.0 / Atom XML feeds (e.g. `globalinitiative.net/feed/?paged=1..N`
     for `GITOC-REP`) into `CatalogUrlEntry` records with deterministic URL + headline ISO matching.
  3. Persists and seeds a portable `data/seeders/investigative_feeds_catalog.json` snapshot for
     `OXPECKERS` and `GITOC-REP` so `:memory:` and fresh ledger runs have immediate country leads.
"""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
from pathlib import Path
import re
from typing import Iterable, Sequence
import urllib.parse
import urllib.robotparser

from fincrime_research.ledger.harvester import (
    USER_AGENT,
    SinglePassFetcher,
    urllib_single_pass_fetch,
)
from fincrime_research.ledger.iso_matcher import (
    extract_iso_codes_from_text,
    extract_jurisdictions_from_url,
    extract_vintage_year,
    infer_content_type,
)
from fincrime_research.ledger.seeders import RosterSeedSummary, seed_directory_entries
from fincrime_research.ledger.store import AuthorityLedgerStore
from fincrime_research.models import CatalogUrlEntry, CountryAuthorityRole
from fincrime_research.security import SecurityViolationError, safe_xml_fromstring, validate_http_url

WIKIDATA_API_URL = "https://www.wikidata.org/w/api.php"
IOSCO_CANONICAL_DIRECTORY_URL = "https://www.iosco.org/v2/about/?subSection=directory&subSection1=ordinary"

_WIKIDATA_SECURITIES_QUERIES: tuple[str, ...] = (
    "haswbstatement:P463=Q1502826",   # Member of IOSCO
    "haswbstatement:P31=Q105062392",  # Instance of securities commission
    "haswbstatement:P31=Q1752939",    # Instance of financial regulatory agency
)


def _extract_first_claim_str(claims: dict, prop: str) -> str | None:
    for stmt in claims.get(prop) or ():
        if stmt.get("rank") == "deprecated":
            continue
        snak = stmt.get("mainsnak") or {}
        dv = snak.get("datavalue") or {}
        val = dv.get("value")
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_claim_entity_ids(claims: dict, prop: str) -> list[str]:
    out: list[str] = []
    for stmt in claims.get(prop) or ():
        if stmt.get("rank") == "deprecated":
            continue
        snak = stmt.get("mainsnak") or {}
        dv = snak.get("datavalue") or {}
        val = dv.get("value")
        if isinstance(val, dict) and isinstance(val.get("id"), str):
            out.append(val["id"])
    return out


def fetch_wikidata_iosco_securities_regulators(
    *,
    fetcher: SinglePassFetcher | None = None,
) -> list[dict[str, str]]:
    """
    Harvest CC0-1.0 national securities commissions and financial supervisory authorities
    from `www.wikidata.org/w/api.php` (`Q1502826`, `Q105062392`, `Q1752939`).
    """
    active_fetcher: SinglePassFetcher = fetcher or (
        lambda u: urllib_single_pass_fetch(u, timeout_sec=20, max_bytes=6_000_000)
    )
    agency_qids: list[str] = []
    seen_qids: set[str] = set()

    for q in _WIKIDATA_SECURITIES_QUERIES:
        url = (
            f"{WIKIDATA_API_URL}?action=query&list=search&srlimit=500&format=json"
            f"&srsearch={urllib.parse.quote(q)}"
        )
        res = active_fetcher(url)
        if res.status != 200 or not res.body:
            raise RuntimeError(f"Wikidata search failed ({q}): {res.error or res.status}")
        payload = json.loads(res.body.decode("utf-8"))
        for hit in (payload.get("query") or {}).get("search") or ():
            qid = str(hit.get("title") or "").strip()
            if qid.startswith("Q") and qid not in seen_qids:
                seen_qids.add(qid)
                agency_qids.append(qid)

    # Batch-fetch agency entities (15 QIDs per request so JSON stays well below max_bytes)
    raw_agencies: list[tuple[str, str, str, str]] = []  # (qid, label, country_qid, website)
    country_qids: set[str] = set()

    for i in range(0, len(agency_qids), 15):
        batch = agency_qids[i : i + 15]
        ids_enc = urllib.parse.quote("|".join(batch), safe="")
        ent_url = (
            f"{WIKIDATA_API_URL}?action=wbgetentities&props=labels%7Cclaims&languages=en&format=json"
            f"&ids={ids_enc}"
        )
        res = active_fetcher(ent_url)
        if res.status != 200 or not res.body:
            continue
        entities = json.loads(res.body.decode("utf-8")).get("entities") or {}
        for qid, ent in entities.items():
            claims = ent.get("claims") or {}
            if claims.get("P576"):  # Dissolved / abolished agency
                continue
            website = _extract_first_claim_str(claims, "P856")
            c_ids = _extract_claim_entity_ids(claims, "P17")
            if not website or not c_ids:
                continue
            try:
                clean_url = validate_http_url(website, allow_private_hosts=False, resolve_dns=False)
            except (SecurityViolationError, ValueError):
                continue
            lbl = str(((ent.get("labels") or {}).get("en") or {}).get("value") or "").strip()
            if not lbl:
                continue
            raw_agencies.append((qid, lbl, c_ids[0], clean_url))
            country_qids.add(c_ids[0])

    # Batch-resolve country QIDs via lightweight English labels (~4 KB per 50 countries!)
    from fincrime_research.ledger.iso_matcher import resolve_country_label_to_iso

    iso_by_country_qid: dict[str, tuple[str, str]] = {}
    c_list = sorted(country_qids)
    for i in range(0, len(c_list), 50):
        batch = c_list[i : i + 50]
        c_ids_enc = urllib.parse.quote("|".join(batch), safe="")
        c_url = (
            f"{WIKIDATA_API_URL}?action=wbgetentities&props=labels&languages=en&format=json"
            f"&ids={c_ids_enc}"
        )
        res = active_fetcher(c_url)
        if res.status != 200 or not res.body:
            continue
        entities = json.loads(res.body.decode("utf-8")).get("entities") or {}
        for c_qid, ent in entities.items():
            c_lbl = str(((ent.get("labels") or {}).get("en") or {}).get("value") or "").strip()
            if not c_lbl:
                continue
            iso2 = resolve_country_label_to_iso(c_lbl)
            if iso2 and len(iso2) == 2:
                iso_by_country_qid[c_qid] = (iso2.upper(), c_lbl)

    seen_host_iso: set[tuple[str, str]] = set()
    regulators: list[dict[str, str]] = []

    for qid, agency_name, c_qid, url in raw_agencies:
        resolved = iso_by_country_qid.get(c_qid)
        if not resolved:
            continue
        iso2, country_name = resolved
        host = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
        if not host or (iso2, host) in seen_host_iso:
            continue
        seen_host_iso.add((iso2, host))
        regulators.append(
            {
                "country": country_name,
                "iso2": iso2,
                "regulator_name": agency_name,
                "url": url,
                "wikidata_qid": qid,
            }
        )

    regulators.sort(key=lambda r: (r["iso2"], r["regulator_name"]))
    return regulators


def save_iosco_securities_snapshot_json(
    regulators: Sequence[dict[str, str]],
    output_path: Path | str,
) -> None:
    """Write CC0-1.0 IOSCO / national securities regulators directory JSON."""
    path = Path(output_path)
    isos = sorted({r["iso2"] for r in regulators})
    payload = {
        "source_id": "IOSCO-DIRECTORY",
        "license": "CC0-1.0 (Wikidata Structured Directory Metadata — Q1502826 / Q105062392 / Q1752939)",
        "canonical_url": IOSCO_CANONICAL_DIRECTORY_URL,
        "generated_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "jurisdiction_count": len(isos),
        "regulator_count": len(regulators),
        "regulators": list(regulators),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def seed_iosco_securities_snapshot(
    store: AuthorityLedgerStore,
    snapshot_path: Path | str,
) -> RosterSeedSummary:
    """Seed `IOSCO-DIRECTORY` securities/VASP regulators into `country_authorities`."""
    payload = json.loads(Path(snapshot_path).read_text(encoding="utf-8"))
    raw_items = payload.get("regulators") or []
    entries = [
        {
            "country": str(item.get("country") or item.get("iso2") or ""),
            "agency_name": str(item.get("regulator_name") or ""),
            "website_url": str(item.get("url") or ""),
        }
        for item in raw_items
    ]
    return seed_directory_entries(
        store=store,
        entries=entries,
        role=CountryAuthorityRole.SECURITIES_VASP_REGULATOR,
        voucher_source_id="IOSCO-DIRECTORY",
        voucher_evidence_url=str(payload.get("canonical_url") or IOSCO_CANONICAL_DIRECTORY_URL),
        voucher_domains=frozenset({"iosco.org", "wikidata.org"}),
        id_prefix="IOSCO",
    )


def _parse_rss_pub_date(raw_date: str | None) -> tuple[str | None, int | None]:
    if not raw_date:
        return (None, None)
    text = raw_date.strip()
    try:
        dt = parsedate_to_datetime(text)
        return (dt.strftime("%Y-%m-%d"), dt.year)
    except (TypeError, ValueError):
        m = re.match(r"^(20\d{2}-\d{2}-\d{2})", text)
        if m:
            return (m.group(1), int(m.group(1)[:4]))
    return (None, None)


def harvest_rss_feed_urls(
    *,
    source_id: str,
    feed_base_url: str,
    max_pages: int = 8,
    fetcher: SinglePassFetcher | None = None,
) -> list[CatalogUrlEntry]:
    """
    Single-pass `robots.txt`-compliant RSS 2.0 / Atom XML feed harvester for WordPress/CMS
    observatories (e.g. `https://globalinitiative.net/feed/?paged=1..N` for `GITOC-REP`).
    """
    active_fetcher: SinglePassFetcher = fetcher or (
        lambda u: urllib_single_pass_fetch(u, timeout_sec=18, max_bytes=4_000_000)
    )
    parsed_base = urllib.parse.urlsplit(feed_base_url)
    robots_url = f"{parsed_base.scheme}://{parsed_base.netloc}/robots.txt"
    rob_res = active_fetcher(robots_url)
    rp = urllib.robotparser.RobotFileParser()
    if rob_res.status == 200 and rob_res.body:
        rp.parse(rob_res.body.decode("utf-8", errors="replace").splitlines())
    else:
        rp.allow_all = True

    entries_by_url: dict[str, CatalogUrlEntry] = {}

    for page in range(1, max_pages + 1):
        sep = "&" if "?" in feed_base_url else "?"
        page_url = feed_base_url if page == 1 else f"{feed_base_url}{sep}paged={page}"
        if not rp.can_fetch(USER_AGENT, page_url):
            break
        res = active_fetcher(page_url)
        if res.status != 200 or not res.body:
            break
        try:
            root = safe_xml_fromstring(res.body)
        except (SecurityViolationError, ValueError):
            break

        items_found = 0
        for item in root.iter():
            tag_low = item.tag.rsplit("}", 1)[-1].lower()
            if tag_low not in ("item", "entry"):
                continue
            link_val = ""
            title_val = ""
            pub_raw = ""
            for child in item:
                ctag = child.tag.rsplit("}", 1)[-1].lower()
                if ctag == "link":
                    link_val = (child.text or child.attrib.get("href") or "").strip()
                elif ctag == "title":
                    title_val = (child.text or "").strip()
                elif ctag in ("pubdate", "published", "updated"):
                    pub_raw = (child.text or "").strip()

            if not link_val or not rp.can_fetch(USER_AGENT, link_val):
                continue
            items_found += 1
            url_isos = list(extract_jurisdictions_from_url(link_val))
            title_isos = [c for c in extract_iso_codes_from_text(title_val) if c not in url_isos]
            all_isos = tuple(url_isos + title_isos)
            lastmod, pub_yr = _parse_rss_pub_date(pub_raw)
            det_yr = pub_yr or extract_vintage_year(link_val, lastmod)
            entries_by_url[link_val] = CatalogUrlEntry(
                url=link_val,
                source_id=source_id,
                primary_iso=all_isos[0] if all_isos else None,
                jurisdictions=all_isos,
                detected_year=det_yr,
                lastmod=lastmod,
                content_type=infer_content_type(link_val),
            )

        if items_found == 0:
            break

    return list(entries_by_url.values())


def save_investigative_feeds_snapshot_json(
    entries: Iterable[CatalogUrlEntry],
    output_path: Path | str,
) -> None:
    """Persist ISO-tagged investigative feed URLs (`OXPECKERS` & `GITOC-REP`) for portable seeding."""
    path = Path(output_path)
    iso_entries = [e for e in entries if e.jurisdictions]
    iso_entries.sort(key=lambda e: (e.source_id, e.primary_iso or "", e.url))
    payload = {
        "sources": sorted({e.source_id for e in iso_entries}),
        "generated_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "entry_count": len(iso_entries),
        "entries": [
            {
                "url": e.url,
                "source_id": e.source_id,
                "primary_iso": e.primary_iso,
                "jurisdictions": list(e.jurisdictions),
                "detected_year": e.detected_year,
                "lastmod": e.lastmod,
                "content_type": e.content_type,
            }
            for e in iso_entries
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def seed_investigative_feeds_snapshot(
    ledger: AuthorityLedgerStore,
    snapshot_path: Path | str,
) -> int:
    """Seed ISO-tagged `OXPECKERS` & `GITOC-REP` catalog leads into `AuthorityLedgerStore`."""
    payload = json.loads(Path(snapshot_path).read_text(encoding="utf-8"))
    entries = [
        CatalogUrlEntry(
            url=item["url"],
            source_id=item["source_id"],
            primary_iso=item.get("primary_iso"),
            jurisdictions=tuple(item.get("jurisdictions") or ()),
            detected_year=item.get("detected_year"),
            lastmod=item.get("lastmod"),
            content_type=item.get("content_type", "HTML"),
        )
        for item in (payload.get("entries") or ())
    ]
    return ledger.upsert_catalog_urls(entries)
