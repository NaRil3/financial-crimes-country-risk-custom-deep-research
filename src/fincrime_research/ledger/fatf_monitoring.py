"""
Deterministic FATF High-Risk ("Black List" — Call for Action) & Jurisdictions under Increased
Monitoring ("Grey List") Status Tracker (`docs/architecture.md` §6 `Slot S2.01`, `UD-028`, M15).

Because `www.fatf-gafi.org` blocks bare non-browser HTTP clients (`HTTP 403`), this module
harvests the verbatim official FATF Plenary Public Lists from two open, `robots.txt`-compliant
Tier-1 government feeds:
  1. UK HM Treasury Content REST API (`gov.uk/api/content/government/publications/money-laundering-advisory-notice-high-risk-third-countries--2/...`),
     which reproduces the complete active FATF *Jurisdictions under Increased Monitoring* and
     *High-Risk Jurisdictions subject to a Call for Action* lists after each tri-annual Plenary.
  2. US Treasury FinCEN FATF Plenary News Releases (`www.fincen.gov/news/news-releases/...`),
     which record exact Plenary removal ("Grey List exit") dates and the Russian Federation's
     ongoing FATF membership suspension.

Persists deterministic per-jurisdiction snapshots across all ISO jurisdictions into `LiveEvidenceStore`
under `FATF-MER-FUR` (`T1 · GLOBAL_MULTILATERAL`, `slot_hint='fatf_monitoring_status'`).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING, Iterable, Sequence

from fincrime_research.ledger.harvester import SinglePassFetcher, urllib_single_pass_fetch
from fincrime_research.ledger.iso_matcher import (
    ISO3_TO_ISO2,
    SLUG_TO_ISO,
    resolve_country_label_to_iso,
)
from fincrime_research.models import AuthorityTier

if TYPE_CHECKING:
    from fincrime_research.ingestion.live_store import LiveEvidenceStore

GOVUK_FATF_PUBLIC_LISTS_API_URL = (
    "https://www.gov.uk/api/content/government/publications/"
    "money-laundering-advisory-notice-high-risk-third-countries--2/"
    "money-laundering-advisory-notice-high-risk-third-countries--2"
)
CANONICAL_FATF_LISTS_URL = "https://www.fatf-gafi.org/en/countries/black-and-grey-lists.html"

_PLENARY_DATE_RE = re.compile(
    r"\bOn\s+(\d{1,2}\s+[A-Za-z]+\s+20\d{2})\s*,\s*the\s+FATF\s+published",
    re.IGNORECASE,
)
_FINCEN_REMOVAL_RE = re.compile(
    r"\bOn\s+([A-Za-z]+\s+\d{1,2},\s*20\d{2})\s*,\s*the\s+FATF\s+"
    r"(?:added\s+[^.]+?\s+and\s+)?removed\s+([^.]+?)(?:\s+from\s+its\s+list|\.)",
    re.IGNORECASE,
)

# Verified historical FATF Plenary Grey-List exits (supplemented dynamically by FinCEN Plenary releases)
_BASELINE_RECENT_GREY_LIST_EXITS: dict[str, str] = {
    "MT": "2022-06-17",  # Malta
    "ZW": "2022-03-04",  # Zimbabwe
    "PK": "2022-10-21",  # Pakistan
    "NI": "2022-10-21",  # Nicaragua
    "KH": "2023-02-24",  # Cambodia
    "MA": "2023-02-24",  # Morocco
    "KY": "2023-10-27",  # Cayman Islands
    "PA": "2023-10-27",  # Panama
    "JO": "2023-10-27",  # Jordan
    "AL": "2023-10-27",  # Albania
    "AE": "2024-02-23",  # United Arab Emirates
    "GI": "2024-02-23",  # Gibraltar
    "BB": "2024-02-23",  # Barbados
    "UG": "2024-02-23",  # Uganda
    "JM": "2024-06-28",  # Jamaica
    "TR": "2024-06-28",  # Türkiye
    "SN": "2024-10-25",  # Senegal
    "PH": "2025-02-21",  # Philippines
    "HR": "2025-06-13",  # Croatia
    "ML": "2025-06-13",  # Mali
    "TZ": "2025-06-13",  # Tanzania
    "BF": "2025-10-24",  # Burkina Faso
    "MZ": "2025-10-24",  # Mozambique
    "NG": "2025-10-24",  # Nigeria
    "ZA": "2025-10-24",  # South Africa
}

_ISO2_DISPLAY_NAMES: dict[str, str] = {}
for _slug, _iso in sorted(SLUG_TO_ISO.items(), key=lambda kv: len(kv[0])):
    if len(_iso) == 2 and _iso not in _ISO2_DISPLAY_NAMES and len(_slug) >= 4:
        _ISO2_DISPLAY_NAMES[_iso] = _slug.replace("-", " ").title()


@dataclass(frozen=True)
class FatfMonitoringStatusRecord:
    """FATF Plenary monitoring posture for a single ISO-2 jurisdiction (`Slot S2.01`)."""

    jurisdiction_iso2: str
    country_name: str
    monitoring_status: str  # HIGH_RISK_CALL_FOR_ACTION | INCREASED_MONITORING | MEMBERSHIP_SUSPENDED | NOT_LISTED
    plenary_date: str  # YYYY-MM-DD
    last_grey_list_exit_date: str | None
    summary_claim: str


def _parse_human_date(raw: str) -> str | None:
    cleaned = re.sub(r"\s+", " ", raw.strip().rstrip(",."))
    for fmt in ("%d %B %Y", "%B %d, %Y", "%d %b %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(cleaned, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def parse_govuk_fatf_lists_payload(
    payload: dict,
    *,
    extra_exit_dates: dict[str, str] | None = None,
) -> tuple[str, set[str], set[str], dict[str, str]]:
    """
    Deterministically parse HM Treasury's `gov.uk/api/content/...` HTML body into:
      `(plenary_date, grey_list_isos, black_list_isos, country_labels_by_iso)`.
    """
    body_html = str(((payload.get("details") or {}).get("body")) or "")
    plain_lines = [
        ln.strip()
        for ln in re.sub(r"<[^>]+>", "\n", body_html).splitlines()
        if ln.strip()
    ]
    joined = " ".join(plain_lines)

    plenary_date = ""
    pm = _PLENARY_DATE_RE.search(joined)
    if pm:
        plenary_date = _parse_human_date(pm.group(1)) or ""
    if not plenary_date:
        upd = str(payload.get("public_updated_at") or "")[:10]
        plenary_date = upd if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", upd) else "2026-10-30"

    grey_isos: set[str] = set()
    black_isos: set[str] = set()
    labels_by_iso: dict[str, str] = {}

    section: str | None = None
    for ln in plain_lines:
        low = ln.lower()
        if low == "jurisdictions under increased monitoring":
            section = "GREY"
            continue
        if low.startswith("high-risk jurisdictions subject to a call"):
            section = "BLACK"
            continue
        if section and (
            low.startswith("the following are also subject")
            or low.startswith("background information")
            or low.startswith("details on")
            or len(ln) > 65
        ):
            section = None
            continue

        if section in ("GREY", "BLACK"):
            iso2 = resolve_country_label_to_iso(ln)
            if iso2:
                labels_by_iso[iso2] = ln
                if section == "GREY":
                    grey_isos.add(iso2)
                else:
                    black_isos.add(iso2)

    return plenary_date, grey_isos, black_isos, labels_by_iso


def parse_fincen_plenary_exit_dates(html_texts: Iterable[str]) -> dict[str, str]:
    """Extract Grey-List removal dates (`{iso2: 'YYYY-MM-DD'}`) from FinCEN FATF Plenary releases."""
    exits = dict(_BASELINE_RECENT_GREY_LIST_EXITS)
    for html_body in html_texts:
        art = (
            html_body[html_body.find("<article") : html_body.find("</article>")]
            if "<article" in html_body
            else html_body
        )
        clean = " ".join(re.sub(r"<[^>]+>", " ", art).split())
        for m in _FINCEN_REMOVAL_RE.finditer(clean):
            dt = _parse_human_date(m.group(1))
            if not dt:
                continue
            raw_countries = re.split(r",|\band\b", m.group(2))
            for tok in raw_countries:
                cand = tok.strip(" .;:()")
                if len(cand) < 3:
                    continue
                iso2 = resolve_country_label_to_iso(cand)
                if iso2 and dt >= exits.get(iso2, ""):
                    exits[iso2] = dt
    return exits


def build_fatf_monitoring_records(
    *,
    plenary_date: str,
    grey_list_isos: set[str],
    black_list_isos: set[str],
    exit_dates_by_iso: dict[str, str] | None = None,
    labels_by_iso: dict[str, str] | None = None,
    suspended_member_isos: set[str] | None = None,
) -> list[FatfMonitoringStatusRecord]:
    """Build deterministic `FatfMonitoringStatusRecord` entries across all known ISO-2 jurisdictions."""
    exits = dict(_BASELINE_RECENT_GREY_LIST_EXITS)
    if exit_dates_by_iso:
        for k, v in exit_dates_by_iso.items():
            if v >= exits.get(k, ""):
                exits[k] = v
    labels = labels_by_iso or {}
    suspended = suspended_member_isos if suspended_member_isos is not None else {"RU"}

    all_iso2 = sorted(set(ISO3_TO_ISO2.values()) | grey_list_isos | black_list_isos | set(exits))
    records: list[FatfMonitoringStatusRecord] = []

    for iso2 in all_iso2:
        if len(iso2) != 2:
            continue
        name = labels.get(iso2) or _ISO2_DISPLAY_NAMES.get(iso2) or iso2
        exit_dt = exits.get(iso2)
        # If currently re-listed on Grey/Black list after an older exit, active listing governs
        if iso2 in black_list_isos:
            status = "HIGH_RISK_CALL_FOR_ACTION"
            measure = (
                "subject to a FATF call for countermeasures to protect the international financial system"
                if iso2 in ("IR", "KP")
                else "subject to a FATF call for enhanced due diligence measures proportionate to risks"
            )
            claim = (
                f"Listed on FATF High-Risk Jurisdictions Subject to a Call for Action ('Black List') "
                f"as of the {plenary_date} FATF Plenary ({measure})."
            )
        elif iso2 in grey_list_isos:
            status = "INCREASED_MONITORING"
            claim = (
                f"Listed on FATF Jurisdictions under Increased Monitoring ('Grey List') as of the "
                f"{plenary_date} FATF Plenary, working with FATF/FSRBs to address strategic AML/CFT/CPF deficiencies."
            )
        elif iso2 in suspended:
            status = "MEMBERSHIP_SUSPENDED"
            claim = (
                f"FATF membership of {name} ({iso2}) remains suspended as reaffirmed at the {plenary_date} "
                f"FATF Plenary (not listed on Jurisdictions under Increased Monitoring or Call for Action lists)."
            )
        else:
            status = "NOT_LISTED"
            exit_clause = (
                f"; previously exited FATF Jurisdictions under Increased Monitoring ('Grey List') on {exit_dt}"
                if exit_dt
                else ""
            )
            claim = (
                f"Not listed on FATF High-Risk Jurisdictions ('Black List') or Jurisdictions under "
                f"Increased Monitoring ('Grey List') as of the {plenary_date} FATF Plenary{exit_clause}."
            )

        records.append(
            FatfMonitoringStatusRecord(
                jurisdiction_iso2=iso2,
                country_name=name,
                monitoring_status=status,
                plenary_date=plenary_date,
                last_grey_list_exit_date=exit_dt if status == "NOT_LISTED" else None,
                summary_claim=claim,
            )
        )

    return records


def fetch_fatf_monitoring_catalog(
    *,
    fincen_plenary_urls: Sequence[str] = (),
    fetcher: SinglePassFetcher | None = None,
) -> list[FatfMonitoringStatusRecord]:
    """
    Single-pass harvest active FATF Grey/Black lists from `gov.uk/api/content/...` and optional
    FinCEN FATF Plenary news releases.
    """
    active_fetcher: SinglePassFetcher = fetcher or (
        lambda u: urllib_single_pass_fetch(u, timeout_sec=25, max_bytes=4_000_000)
    )
    res = active_fetcher(GOVUK_FATF_PUBLIC_LISTS_API_URL)
    if res.status != 200 or not res.body:
        raise RuntimeError(
            f"HM Treasury FATF Public Lists API fetch failed: {res.error or res.status}"
        )
    payload = json.loads(res.body.decode("utf-8"))
    plenary_date, grey_isos, black_isos, labels = parse_govuk_fatf_lists_payload(payload)

    fincen_htmls: list[str] = []
    for u in fincen_plenary_urls:
        f_res = active_fetcher(u)
        if f_res.status == 200 and f_res.body:
            fincen_htmls.append(f_res.body.decode("utf-8", errors="replace"))

    exits = parse_fincen_plenary_exit_dates(fincen_htmls)
    return build_fatf_monitoring_records(
        plenary_date=plenary_date,
        grey_list_isos=grey_isos,
        black_list_isos=black_isos,
        exit_dates_by_iso=exits,
        labels_by_iso=labels,
    )


def save_fatf_monitoring_snapshot_json(
    records: Sequence[FatfMonitoringStatusRecord],
    output_path: Path | str,
) -> None:
    """Persist FATF Plenary Monitoring Status JSON snapshot (`data/seeders/fatf_monitoring_status.json`)."""
    path = Path(output_path)
    plenary = records[0].plenary_date if records else datetime.now(timezone.utc).strftime("%Y-%m-%d")
    grey = sorted(r.jurisdiction_iso2 for r in records if r.monitoring_status == "INCREASED_MONITORING")
    black = sorted(r.jurisdiction_iso2 for r in records if r.monitoring_status == "HIGH_RISK_CALL_FOR_ACTION")
    suspended = sorted(r.jurisdiction_iso2 for r in records if r.monitoring_status == "MEMBERSHIP_SUSPENDED")
    payload = {
        "source_id": "FATF-MER-FUR",
        "plenary_date": plenary,
        "official_mirror_api": GOVUK_FATF_PUBLIC_LISTS_API_URL,
        "canonical_url": CANONICAL_FATF_LISTS_URL,
        "generated_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "black_list_count": len(black),
        "grey_list_count": len(grey),
        "suspended_count": len(suspended),
        "black_list_isos": black,
        "grey_list_isos": grey,
        "suspended_isos": suspended,
        "jurisdictions": [asdict(r) for r in records],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_fatf_monitoring_snapshot_json(
    snapshot_path: Path | str,
) -> list[FatfMonitoringStatusRecord]:
    """Load `FatfMonitoringStatusRecord` entries from `data/seeders/fatf_monitoring_status.json`."""
    payload = json.loads(Path(snapshot_path).read_text(encoding="utf-8"))
    return [FatfMonitoringStatusRecord(**item) for item in (payload.get("jurisdictions") or [])]


def ingest_fatf_monitoring_snapshots(
    live_store: LiveEvidenceStore,
    records: Sequence[FatfMonitoringStatusRecord],
) -> tuple[int, int]:
    """
    Persist per-jurisdiction FATF Plenary Monitoring Status snapshots (`FATF-MER-FUR`,
    `T1 · GLOBAL_MULTILATERAL`, `slot_hint='fatf_monitoring_status'`) into `LiveEvidenceStore`.
    """
    from fincrime_research.ingestion import (
        CrawlbergKreuzbergExtractor,
        slice_snapshot_deterministically,
    )

    extractor = CrawlbergKreuzbergExtractor(prefer_crawlberg=False)
    snaps = 0
    slices = 0

    for rec in records:
        md = "\n".join(
            [
                f"# FATF Plenary Monitoring Status — {rec.country_name} ({rec.jurisdiction_iso2})",
                "",
                f"## FATF High-Risk & Increased Monitoring Posture ({rec.plenary_date})",
                "",
                rec.summary_claim,
            ]
        )
        snap = extractor.snapshot_from_markdown(
            markdown_body=md,
            source_url=f"{CANONICAL_FATF_LISTS_URL}#{rec.jurisdiction_iso2.lower()}",
            source_id="FATF-MER-FUR",
            authority_tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
            jurisdiction_iso=rec.jurisdiction_iso2,
            pub_date=rec.plenary_date,
        )
        cands = slice_snapshot_deterministically(
            snap,
            ["FATF", "Increased Monitoring", "High-Risk"],
            slot_hint="fatf_monitoring_status",
        )
        saved = live_store.save_snapshot_and_slices(
            snap,
            cands,
            auto_tag_text_jurisdictions=False,
        )
        snaps += 1
        slices += len(saved)

    return snaps, slices
