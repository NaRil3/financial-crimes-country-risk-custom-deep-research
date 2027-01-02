"""Human-ratified Universal Authority Ledger v0.3 seed definitions (UD-003, UD-010)."""

from __future__ import annotations

from fincrime_research.ledger.store import AuthorityLedgerStore
from fincrime_research.models import (
    AuthorityTier,
    IngestionMode,
    JurisdictionLens,
    LedgerSource,
    SlotClass,
    SupersessionRule,
)

LEDGER_SOURCES_V03: tuple[LedgerSource, ...] = (
    # --- A. Supranational Standard-Setters, Peer Evaluations & Multilateral Assessors ---
    LedgerSource(
        source_id="FATF-MER-FUR",
        name="FATF & 9 FSRBs — Mutual Evaluations & Follow-Up Reports",
        tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        domains=("fatf-gafi.org",),
        ingestion_mode=IngestionMode.LOCAL_SQLITE,
        supersession_rule=SupersessionRule.PRECOMPUTED_GRAPH,
        lens=JurisdictionLens.GLOBAL_MULTILATERAL,
        allowed_slot_classes=frozenset(
            {
                SlotClass.STATUTORY,
                SlotClass.COMPLIANCE_RATING,
                SlotClass.SUPERVISORY_EFFECTIVENESS,
                SlotClass.TYPOLOGY,
            }
        ),
    ),
    LedgerSource(
        source_id="FATF-TYP",
        name="FATF Typology Reports & Distilled MER Case-Study Characteristics",
        tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        domains=("fatf-gafi.org",),
        ingestion_mode=IngestionMode.LOCAL_SQLITE,
        supersession_rule=SupersessionRule.APPEND_ONLY_TIMELINE,
        lens=JurisdictionLens.GLOBAL_MULTILATERAL,
        allowed_slot_classes=frozenset({SlotClass.TYPOLOGY, SlotClass.INCIDENT_ENFORCEMENT}),
        country_keyed="THEMATIC_CROSS_COUNTRY",
    ),
    LedgerSource(
        source_id="OECD-WGB",
        name="OECD Working Group on Bribery — Phase 1-4 Country Monitoring Reports",
        tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        domains=("oecd.org", "oecd-ilibrary.org"),
        ingestion_mode=IngestionMode.VINTAGE_CORPUS,
        supersession_rule=SupersessionRule.PRECOMPUTED_GRAPH,
        lens=JurisdictionLens.GLOBAL_MULTILATERAL,
        allowed_slot_classes=frozenset(
            {
                SlotClass.STATUTORY,
                SlotClass.COMPLIANCE_RATING,
                SlotClass.SUPERVISORY_EFFECTIVENESS,
                SlotClass.INCIDENT_ENFORCEMENT,
            }
        ),
    ),
    LedgerSource(
        source_id="IMF-A4",
        name="IMF Article IV Staff Reports",
        tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        domains=("imf.org", "elibrary.imf.org"),
        ingestion_mode=IngestionMode.VINTAGE_CORPUS,
        supersession_rule=SupersessionRule.ANNUAL_VINTAGE,
        lens=JurisdictionLens.GLOBAL_MULTILATERAL,
        allowed_slot_classes=frozenset(
            {
                SlotClass.MACRO_CONTEXT,
                SlotClass.SUPERVISORY_EFFECTIVENESS,
                SlotClass.STATUTORY,
            }
        ),
    ),
    LedgerSource(
        source_id="IMF-FSAP-BCP",
        name="IMF FSAP — FSSA & DAR/ROSC on Basel Core Principles (BCP)",
        tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        domains=("imf.org", "elibrary.imf.org"),
        ingestion_mode=IngestionMode.LIVE_CRAWLBERG,
        supersession_rule=SupersessionRule.ANNUAL_VINTAGE,
        lens=JurisdictionLens.GLOBAL_MULTILATERAL,
        allowed_slot_classes=frozenset(
            {
                SlotClass.SUPERVISORY_EFFECTIVENESS,
                SlotClass.COMPLIANCE_RATING,
                SlotClass.MACRO_CONTEXT,
            }
        ),
    ),
    LedgerSource(
        source_id="WB-CORE",
        name="World Bank Documents & Reports API & Country Diagnostics",
        tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
        domains=("worldbank.org", "documents.worldbank.org", "openknowledge.worldbank.org"),
        ingestion_mode=IngestionMode.OFFICIAL_FEED_API,
        supersession_rule=SupersessionRule.ANNUAL_VINTAGE,
        lens=JurisdictionLens.GLOBAL_MULTILATERAL,
        allowed_slot_classes=frozenset(
            {SlotClass.MACRO_CONTEXT, SlotClass.SUPERVISORY_EFFECTIVENESS}
        ),
    ),
    LedgerSource(
        source_id="WB-STAR",
        name="World Bank / UNODC Stolen Asset Recovery Initiative (StAR)",
        tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
        domains=("star.worldbank.org",),
        ingestion_mode=IngestionMode.SITEMAP_DELTA,
        supersession_rule=SupersessionRule.APPEND_ONLY_TIMELINE,
        lens=JurisdictionLens.GLOBAL_MULTILATERAL,
        allowed_slot_classes=frozenset(
            {SlotClass.INCIDENT_ENFORCEMENT, SlotClass.TYPOLOGY, SlotClass.STATUTORY}
        ),
    ),
    LedgerSource(
        source_id="WB-WGI",
        name="World Bank Worldwide Governance Indicators (WGI)",
        tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
        domains=("worldbank.org",),
        ingestion_mode=IngestionMode.VINTAGE_CORPUS,
        supersession_rule=SupersessionRule.ANNUAL_VINTAGE,
        lens=JurisdictionLens.GLOBAL_MULTILATERAL,
        allowed_slot_classes=frozenset({SlotClass.RISK_INDEX}),
    ),
    # --- B. Sanctions Authorities & Sovereign Extraterritorial Assessments ---
    LedgerSource(
        source_id="UN-SANCTIONS",
        name="UN Security Council Consolidated Sanctions List",
        tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        domains=("main.un.org", "scsanctions.un.org"),
        ingestion_mode=IngestionMode.OFFICIAL_FEED_API,
        supersession_rule=SupersessionRule.SNAPSHOT_REPLACE,
        lens=JurisdictionLens.GLOBAL_MULTILATERAL,
        allowed_slot_classes=frozenset({SlotClass.SANCTIONS_DESIGNATION, SlotClass.STATUTORY}),
    ),
    LedgerSource(
        source_id="US-OFAC",
        name="US Treasury OFAC Sanctions Programs & SDN/Consolidated Feeds",
        tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        domains=("ofac.treasury.gov",),
        ingestion_mode=IngestionMode.OFFICIAL_FEED_API,
        supersession_rule=SupersessionRule.SNAPSHOT_REPLACE,
        lens=JurisdictionLens.US_CENTRIC,
        allowed_slot_classes=frozenset(
            {
                SlotClass.SANCTIONS_DESIGNATION,
                SlotClass.INCIDENT_ENFORCEMENT,
                SlotClass.TYPOLOGY,
            }
        ),
    ),
    LedgerSource(
        source_id="EU-SANCTIONS",
        name="EU Financial Sanctions Database (FSF) & EU Sanctions Map",
        tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        domains=("finance.ec.europa.eu", "data.europa.eu", "sanctionsmap.eu"),
        ingestion_mode=IngestionMode.OFFICIAL_FEED_API,
        supersession_rule=SupersessionRule.SNAPSHOT_REPLACE,
        lens=JurisdictionLens.EU_CENTRIC,
        allowed_slot_classes=frozenset({SlotClass.SANCTIONS_DESIGNATION, SlotClass.STATUTORY}),
    ),
    LedgerSource(
        source_id="UK-OFSI",
        name="UK HM Treasury OFSI & FCDO Single UK Sanctions List (UKSL)",
        tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        domains=("gov.uk", "sanctionslist.fcdo.gov.uk"),
        ingestion_mode=IngestionMode.OFFICIAL_FEED_API,
        supersession_rule=SupersessionRule.SNAPSHOT_REPLACE,
        lens=JurisdictionLens.UK_CENTRIC,
        allowed_slot_classes=frozenset(
            {SlotClass.SANCTIONS_DESIGNATION, SlotClass.INCIDENT_ENFORCEMENT}
        ),
        url_path_filter_regex=r"(?i)/(?:financial-sanctions|ofsi|the-uk-sanctions-list|uk-sanctions-list)",
    ),
    LedgerSource(
        source_id="US-INCSR",
        name="US Dept. of State International Narcotics Control Strategy Report (Vol I & II)",
        tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
        domains=("state.gov",),
        ingestion_mode=IngestionMode.VINTAGE_CORPUS,
        supersession_rule=SupersessionRule.PRECOMPUTED_GRAPH,
        lens=JurisdictionLens.US_CENTRIC,
        allowed_slot_classes=frozenset(
            {
                SlotClass.TYPOLOGY,
                SlotClass.SUPERVISORY_EFFECTIVENESS,
                SlotClass.MACRO_CONTEXT,
            }
        ),
    ),
    LedgerSource(
        source_id="US-FINCEN-ADV",
        name="FinCEN Advisories, Alerts & Section 311/9714 Special Measures",
        tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        domains=("fincen.gov",),
        ingestion_mode=IngestionMode.SITEMAP_DELTA,
        supersession_rule=SupersessionRule.APPEND_ONLY_TIMELINE,
        lens=JurisdictionLens.US_CENTRIC,
        allowed_slot_classes=frozenset(
            {
                SlotClass.TYPOLOGY,
                SlotClass.INCIDENT_ENFORCEMENT,
                SlotClass.SANCTIONS_DESIGNATION,
            }
        ),
        country_keyed="THEMATIC_CROSS_COUNTRY",
    ),
    # --- C. Specialized Research Institutes, Risk Indices & Environmental Crime ---
    LedgerSource(
        source_id="BASEL-AML",
        name="Basel Institute on Governance — Basel AML Index",
        tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
        domains=("baselgovernance.org", "index.baselgovernance.org"),
        ingestion_mode=IngestionMode.SITEMAP_DELTA,
        supersession_rule=SupersessionRule.ANNUAL_VINTAGE,
        lens=JurisdictionLens.NGO_CIVIL_SOCIETY,
        allowed_slot_classes=frozenset(
            {SlotClass.RISK_INDEX, SlotClass.SUPERVISORY_EFFECTIVENESS, SlotClass.TYPOLOGY}
        ),
    ),
    LedgerSource(
        source_id="TI-CPI",
        name="Transparency International — Corruption Perceptions Index (CPI)",
        tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
        domains=("transparency.org",),
        ingestion_mode=IngestionMode.VINTAGE_CORPUS,
        supersession_rule=SupersessionRule.ANNUAL_VINTAGE,
        lens=JurisdictionLens.NGO_CIVIL_SOCIETY,
        allowed_slot_classes=frozenset({SlotClass.RISK_INDEX, SlotClass.TYPOLOGY}),
    ),
    LedgerSource(
        source_id="GITOC-OCI",
        name="GI-TOC — Global Organized Crime Index",
        tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
        domains=("ocindex.net",),
        ingestion_mode=IngestionMode.SPA_TEMPLATE_OR_BULK,
        supersession_rule=SupersessionRule.ANNUAL_VINTAGE,
        lens=JurisdictionLens.NGO_CIVIL_SOCIETY,
        allowed_slot_classes=frozenset({SlotClass.RISK_INDEX, SlotClass.TYPOLOGY}),
    ),
    LedgerSource(
        source_id="GITOC-REP",
        name="GI-TOC — Regional Observatories & Illicit Economy Reports",
        tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
        domains=("globalinitiative.net",),
        ingestion_mode=IngestionMode.LIVE_CRAWLBERG,
        supersession_rule=SupersessionRule.APPEND_ONLY_TIMELINE,
        lens=JurisdictionLens.NGO_CIVIL_SOCIETY,
        allowed_slot_classes=frozenset({SlotClass.TYPOLOGY, SlotClass.INCIDENT_ENFORCEMENT}),
        country_keyed="THEMATIC_CROSS_COUNTRY",
    ),
    LedgerSource(
        source_id="GFI",
        name="Global Financial Integrity — TBML & Illicit Financial Flows",
        tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
        domains=("gfintegrity.org",),
        ingestion_mode=IngestionMode.SITEMAP_DELTA,
        supersession_rule=SupersessionRule.APPEND_ONLY_TIMELINE,
        lens=JurisdictionLens.NGO_CIVIL_SOCIETY,
        allowed_slot_classes=frozenset({SlotClass.TYPOLOGY, SlotClass.RISK_INDEX}),
        country_keyed="THEMATIC_CROSS_COUNTRY",
    ),
    LedgerSource(
        source_id="TJN-FSI",
        name="Tax Justice Network — Financial Secrecy Index (FSI) & CTHI",
        tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
        domains=("taxjustice.net", "fsi.taxjustice.net", "cthi.taxjustice.net"),
        ingestion_mode=IngestionMode.SPA_TEMPLATE_OR_BULK,
        supersession_rule=SupersessionRule.ANNUAL_VINTAGE,
        lens=JurisdictionLens.NGO_CIVIL_SOCIETY,
        allowed_slot_classes=frozenset(
            {SlotClass.RISK_INDEX, SlotClass.STATUTORY, SlotClass.TYPOLOGY}
        ),
    ),
    LedgerSource(
        source_id="OXPECKERS",
        name="Oxpeckers Investigative Environmental Journalism & #WildEye",
        tier=AuthorityTier.T3_INVESTIGATIVE_TYPOLOGY,
        domains=("oxpeckers.org", "global.wildeye.oxpeckers.org"),
        ingestion_mode=IngestionMode.SITEMAP_DELTA,
        supersession_rule=SupersessionRule.APPEND_ONLY_TIMELINE,
        lens=JurisdictionLens.NGO_CIVIL_SOCIETY,
        allowed_slot_classes=frozenset({SlotClass.TYPOLOGY, SlotClass.INCIDENT_ENFORCEMENT}),
        country_keyed="THEMATIC_CROSS_COUNTRY",
    ),
    LedgerSource(
        source_id="UNODC-ENV",
        name="UNODC — Wildlife, Forest & Environmental Crime Research",
        tier=AuthorityTier.T2_INSTITUTIONAL_INDEX,
        domains=("unodc.org",),
        ingestion_mode=IngestionMode.LIVE_CRAWLBERG,
        supersession_rule=SupersessionRule.APPEND_ONLY_TIMELINE,
        lens=JurisdictionLens.GLOBAL_MULTILATERAL,
        allowed_slot_classes=frozenset({SlotClass.TYPOLOGY, SlotClass.INCIDENT_ENFORCEMENT}),
        country_keyed="THEMATIC_CROSS_COUNTRY",
    ),
    LedgerSource(
        source_id="ENV-COMPANIONS",
        name="Environmental Crime Companions — EIA, TRAFFIC & Global Witness",
        tier=AuthorityTier.T3_INVESTIGATIVE_TYPOLOGY,
        domains=("eia-international.org", "traffic.org", "globalwitness.org"),
        ingestion_mode=IngestionMode.LIVE_CRAWLBERG,
        supersession_rule=SupersessionRule.APPEND_ONLY_TIMELINE,
        lens=JurisdictionLens.NGO_CIVIL_SOCIETY,
        allowed_slot_classes=frozenset({SlotClass.TYPOLOGY, SlotClass.INCIDENT_ENFORCEMENT}),
        country_keyed="THEMATIC_CROSS_COUNTRY",
    ),
    # --- D. Multilateral Country-Authority Directory Vouchers (Milestone M2) ---
    LedgerSource(
        source_id="EGMONT-ROSTER",
        name="Egmont Group of Financial Intelligence Units — Member FIU Roster",
        tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        domains=("egmontgroup.org",),
        ingestion_mode=IngestionMode.SITEMAP_DELTA,
        supersession_rule=SupersessionRule.SNAPSHOT_REPLACE,
        lens=JurisdictionLens.GLOBAL_MULTILATERAL,
        allowed_slot_classes=frozenset({SlotClass.SUPERVISORY_EFFECTIVENESS, SlotClass.TYPOLOGY}),
        country_keyed="DIRECTORY_LOOKUP",
    ),
    LedgerSource(
        source_id="BIS-DIRECTORY",
        name="Bank for International Settlements — Member Central Banks Directory",
        tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        domains=("bis.org",),
        ingestion_mode=IngestionMode.SITEMAP_DELTA,
        supersession_rule=SupersessionRule.SNAPSHOT_REPLACE,
        lens=JurisdictionLens.GLOBAL_MULTILATERAL,
        allowed_slot_classes=frozenset({SlotClass.MACRO_CONTEXT, SlotClass.SUPERVISORY_EFFECTIVENESS}),
        country_keyed="DIRECTORY_LOOKUP",
    ),
    LedgerSource(
        source_id="IOSCO-DIRECTORY",
        name="IOSCO — Ordinary & Associate Securities Regulators Directory",
        tier=AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
        domains=("iosco.org",),
        ingestion_mode=IngestionMode.SITEMAP_DELTA,
        supersession_rule=SupersessionRule.SNAPSHOT_REPLACE,
        lens=JurisdictionLens.GLOBAL_MULTILATERAL,
        allowed_slot_classes=frozenset({SlotClass.SUPERVISORY_EFFECTIVENESS, SlotClass.STATUTORY}),
        country_keyed="DIRECTORY_LOOKUP",
    ),
)


def seed_v03_ledger(store: AuthorityLedgerStore) -> int:
    """Insert or update all ratified Universal Authority Ledger v0.3 entries."""
    return store.upsert_sources(LEDGER_SOURCES_V03)
