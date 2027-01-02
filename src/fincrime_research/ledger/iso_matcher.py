"""Deterministic ISO 3166-1 / 3166-2 jurisdiction slug & vintage year extractor for URLs."""

from __future__ import annotations

import re
import urllib.parse

# Leading language/locale path prefixes stripped so '/fr/' or '/de/' never false-match country codes.
_LOCALE_PREFIX_RE = re.compile(
    r"^/(?:en|fr|es|ar|ru|de|pt|it|zh|ja|nl)(?:-[a-z]{2})?(?=/|$)",
    re.IGNORECASE,
)

# Explicit ISO-3 country hub paths (e.g., https://www.imf.org/en/Countries/PAN or /country/MLT).
_EXPLICIT_ISO3_PATH_RE = re.compile(r"/(?i:countries|country|economy)/([A-Z]{3})(?=/|$|\?)")

# Four-digit vintage year (1990-2039) bounded by non-digits.
_YEAR_RE = re.compile(r"(?<!\d)(199\d|20[0-3]\d)(?!\d)")

# ISO 3166-1 alpha-3 -> ISO 3166-1 alpha-2 lookup for explicit ISO-3 URL templates.
ISO3_TO_ISO2: dict[str, str] = {
    "AFG": "AF", "AIA": "AI", "ALB": "AL", "DZA": "DZ", "AND": "AD", "AGO": "AO", "ATG": "AG", "ARG": "AR",
    "ARM": "AM", "ABW": "AW", "AUS": "AU", "AUT": "AT", "AZE": "AZ", "BHS": "BS", "BHR": "BH",
    "BGD": "BD", "BRB": "BB", "BLR": "BY", "BEL": "BE", "BLZ": "BZ", "BEN": "BJ", "BMU": "BM",
    "BTN": "BT", "BOL": "BO", "BIH": "BA", "BWA": "BW", "BRA": "BR", "VGB": "VG", "BRN": "BN",
    "BGR": "BG", "BFA": "BF", "BDI": "BI", "CPV": "CV", "KHM": "KH", "CMR": "CM", "CAN": "CA",
    "COK": "CK", "CYM": "KY", "CAF": "CF", "TCD": "TD", "CHL": "CL", "CHN": "CN", "COL": "CO", "COM": "KM",
    "COG": "CG", "COD": "CD", "CRI": "CR", "CIV": "CI", "HRV": "HR", "CUB": "CU", "CUW": "CW",
    "CYP": "CY", "CZE": "CZ", "DNK": "DK", "DJI": "DJ", "DMA": "DM", "DOM": "DO", "ECU": "EC",
    "EGY": "EG", "SLV": "SV", "GNQ": "GQ", "ERI": "ER", "EST": "EE", "SWZ": "SZ", "ETH": "ET",
    "FJI": "FJ", "FIN": "FI", "FRA": "FR", "FRO": "FO", "GAB": "GA", "GMB": "GM", "GEO": "GE", "DEU": "DE",
    "GHA": "GH", "GIB": "GI", "GRC": "GR", "GRD": "GD", "GTM": "GT", "GGY": "GG", "GIN": "GN",
    "GNB": "GW", "GUY": "GY", "HTI": "HT", "HND": "HN", "HKG": "HK", "HUN": "HU", "ISL": "IS",
    "IND": "IN", "IDN": "ID", "IRN": "IR", "IRQ": "IQ", "IRL": "IE", "IMN": "IM", "ISR": "IL",
    "ITA": "IT", "JAM": "JM", "JPN": "JP", "JEY": "JE", "JOR": "JO", "KAZ": "KZ", "KEN": "KE",
    "KIR": "KI", "PRK": "KP", "KOR": "KR", "XKX": "XK", "KWT": "KW", "KGZ": "KG", "LAO": "LA",
    "LVA": "LV", "LBN": "LB", "LSO": "LS", "LBR": "LR", "LBY": "LY", "LIE": "LI", "LTU": "LT",
    "LUX": "LU", "MAC": "MO", "MDG": "MG", "MWI": "MW", "MYS": "MY", "MDV": "MV", "MLI": "ML",
    "MLT": "MT", "MHL": "MH", "MRT": "MR", "MSR": "MS", "MUS": "MU", "MEX": "MX", "FSM": "FM", "MDA": "MD",
    "MCO": "MC", "MNG": "MN", "MNE": "ME", "MAR": "MA", "MOZ": "MZ", "MMR": "MM", "NAM": "NA",
    "NIU": "NU", "NRU": "NR", "NPL": "NP", "NLD": "NL", "NZL": "NZ", "NIC": "NI", "NER": "NE", "NGA": "NG",
    "MKD": "MK", "NOR": "NO", "OMN": "OM", "PAK": "PK", "PLW": "PW", "PSE": "PS", "PAN": "PA",
    "PNG": "PG", "PRY": "PY", "PER": "PE", "PHL": "PH", "POL": "PL", "PRT": "PT", "QAT": "QA",
    "ROU": "RO", "RUS": "RU", "RWA": "RW", "KNA": "KN", "LCA": "LC", "VCT": "VC", "WSM": "WS",
    "SMR": "SM", "STP": "ST", "SAU": "SA", "SEN": "SN", "SRB": "RS", "SYC": "SC", "SLE": "SL",
    "SGP": "SG", "SXM": "SX", "SVK": "SK", "SVN": "SI", "SLB": "SB", "SOM": "SO", "ZAF": "ZA",
    "SSD": "SS", "ESP": "ES", "LKA": "LK", "SDN": "SD", "SUR": "SR", "SWE": "SE", "CHE": "CH",
    "SYR": "SY", "TWN": "TW", "TJK": "TJ", "TZA": "TZ", "THA": "TH", "TLS": "TL", "TGO": "TG",
    "TON": "TO", "TTO": "TT", "TUN": "TN", "TUR": "TR", "TKM": "TM", "TCA": "TC", "TUV": "TV",
    "UGA": "UG", "UKR": "UA", "ARE": "AE", "GBR": "GB", "USA": "US", "URY": "UY", "UZB": "UZ",
    "VUT": "VU", "VAT": "VA", "VEN": "VE", "VNM": "VN", "YEM": "YE", "ZMB": "ZM", "ZWE": "ZW",
}

ISO2_TO_ISO3: dict[str, str] = {v: k for k, v in ISO3_TO_ISO2.items()}

# Hyphen-normalized country, territory, offshore center & FinCrime demonym/program slugs -> ISO code.
# Longer slugs are matched first so 'democratic-republic-of-the-congo' wins over 'congo',
# 'british-virgin-islands' wins over 'virgin-islands', and 'south-sudan' wins over 'sudan'.
SLUG_TO_ISO: dict[str, str] = {
    "afghanistan": "AF",
    "albania": "AL",
    "algeria": "DZ",
    "andorra": "AD",
    "angola": "AO",
    "anguilla": "AI",
    "antigua-and-barbuda": "AG",
    "argentina": "AR",
    "armenia": "AM",
    "aruba": "AW",
    "kingdom-of-the-netherlands-aruba": "AW",
    "australia": "AU",
    "austria": "AT",
    "azerbaijan": "AZ",
    "bahamas": "BS",
    "the-bahamas": "BS",
    "bahrain": "BH",
    "bangladesh": "BD",
    "barbados": "BB",
    "belarus": "BY",
    "belarusian": "BY",
    "belgium": "BE",
    "belize": "BZ",
    "benin": "BJ",
    "bermuda": "BM",
    "bhutan": "BT",
    "bolivia": "BO",
    "bosnia-and-herzegovina": "BA",
    "bosnia": "BA",
    "botswana": "BW",
    "brazil": "BR",
    "british-virgin-islands": "VG",
    "bvi": "VG",
    "brunei": "BN",
    "brunei-darussalam": "BN",
    "bulgaria": "BG",
    "burkina-faso": "BF",
    "burundi": "BI",
    "cabo-verde": "CV",
    "cape-verde": "CV",
    "cambodia": "KH",
    "cameroon": "CM",
    "canada": "CA",
    "cayman-islands": "KY",
    "cayman": "KY",
    "central-african-republic": "CF",
    "chad": "TD",
    "chile": "CL",
    "china": "CN",
    "colombia": "CO",
    "comoros": "KM",
    "democratic-republic-of-the-congo": "CD",
    "democratic-republic-of-congo": "CD",
    "dem-republic-of-the-congo": "CD",
    "dem-rep-of-the-congo": "CD",
    "democratic-rep-of-the-congo": "CD",
    "congo-the-democratic-republic-of-the": "CD",
    "congo-dem-rep": "CD",
    "dr-congo": "CD",
    "drc": "CD",
    "republic-of-the-congo": "CG",
    "republic-of-congo": "CG",
    "congo-rep": "CG",
    "congo": "CG",
    "cook-islands": "CK",
    "costa-rica": "CR",
    "cote-divoire": "CI",
    "cote-d-ivoire": "CI",
    "ivory-coast": "CI",
    "croatia": "HR",
    "cuba": "CU",
    "curacao": "CW",
    "kingdom-of-the-netherlands-curacao-and-sint-maarten": "CW",
    "cyprus": "CY",
    "czech-republic": "CZ",
    "czechia": "CZ",
    "denmark": "DK",
    "djibouti": "DJ",
    "dominica": "DM",
    "dominican-republic": "DO",
    "ecuador": "EC",
    "egypt": "EG",
    "el-salvador": "SV",
    "equatorial-guinea": "GQ",
    "eritrea": "ER",
    "estonia": "EE",
    "eswatini": "SZ",
    "swaziland": "SZ",
    "ethiopia": "ET",
    "faroe-islands": "FO",
    "fiji": "FJ",
    "finland": "FI",
    "france": "FR",
    "gabon": "GA",
    "gambia": "GM",
    "the-gambia": "GM",
    "georgia": "GE",
    "germany": "DE",
    "ghana": "GH",
    "gibraltar": "GI",
    "greece": "GR",
    "grenada": "GD",
    "guatemala": "GT",
    "guernsey": "GG",
    "guinea-bissau": "GW",
    "guinea": "GN",
    "guyana": "GY",
    "haiti": "HT",
    "honduras": "HN",
    "hong-kong": "HK",
    "hong-kong-special-administrative-region": "HK",
    "peoples-republic-of-china-hong-kong-special-administrative-region": "HK",
    "china-p-r-hong-kong": "HK",
    "hungary": "HU",
    "iceland": "IS",
    "india": "IN",
    "indonesia": "ID",
    "iran": "IR",
    "iranian": "IR",
    "iraq": "IQ",
    "ireland": "IE",
    "isle-of-man": "IM",
    "israel": "IL",
    "italy": "IT",
    "jamaica": "JM",
    "japan": "JP",
    "jersey": "JE",
    "jordan": "JO",
    "kazakhstan": "KZ",
    "kenya": "KE",
    "kiribati": "KI",
    "democratic-peoples-republic-of-korea": "KP",
    "dem-peoples-republic-of-korea": "KP",
    "dem-peoples-rep-of-korea": "KP",
    "peoples-republic-of-korea": "KP",
    "north-korea": "KP",
    "korea-dpr": "KP",
    "dprk": "KP",
    "south-korea": "KR",
    "korea-rep": "KR",
    "republic-of-korea": "KR",
    "korea": "KR",
    "kosovo": "XK",
    "kuwait": "KW",
    "kyrgyzstan": "KG",
    "kyrgyz-republic": "KG",
    "laos": "LA",
    "lao-pdr": "LA",
    "latvia": "LV",
    "lebanon": "LB",
    "lesotho": "LS",
    "liberia": "LR",
    "libya": "LY",
    "liechtenstein": "LI",
    "lithuania": "LT",
    "luxembourg": "LU",
    "macao": "MO",
    "macau": "MO",
    "macao-special-administrative-region": "MO",
    "peoples-republic-of-china-macao-special-administrative-region": "MO",
    "china-p-r-macao": "MO",
    "madagascar": "MG",
    "malawi": "MW",
    "malaysia": "MY",
    "maldives": "MV",
    "mali": "ML",
    "malta": "MT",
    "marshall-islands": "MH",
    "mauritania": "MR",
    "mauritius": "MU",
    "mexico": "MX",
    "micronesia-federated-states-of": "FM",
    "micronesia": "FM",
    "moldova": "MD",
    "monaco": "MC",
    "mongolia": "MN",
    "montenegro": "ME",
    "montserrat": "MS",
    "morocco": "MA",
    "mozambique": "MZ",
    "myanmar": "MM",
    "burma": "MM",
    "namibia": "NA",
    "nauru": "NR",
    "naoero": "NR",
    "republic-of-naoero": "NR",
    "nepal": "NP",
    "netherlands": "NL",
    "kingdom-of-the-netherlands-the-netherlands": "NL",
    "new-zealand": "NZ",
    "nicaragua": "NI",
    "niger": "NE",
    "nigeria": "NG",
    "niue": "NU",
    "european-union": "EU",
    "euro-area": "EU",
    "euro-area-policies": "EU",
    "north-macedonia": "MK",
    "macedonia": "MK",
    "norway": "NO",
    "oman": "OM",
    "pakistan": "PK",
    "palau": "PW",
    "palestine": "PS",
    "west-bank-and-gaza": "PS",
    "panama": "PA",
    "papua-new-guinea": "PG",
    "paraguay": "PY",
    "peru": "PE",
    "philippines": "PH",
    "poland": "PL",
    "portugal": "PT",
    "qatar": "QA",
    "romania": "RO",
    "russia": "RU",
    "russian": "RU",
    "russian-federation": "RU",
    "rwanda": "RW",
    "saint-kitts-and-nevis": "KN",
    "st-kitts-and-nevis": "KN",
    "saint-lucia": "LC",
    "st-lucia": "LC",
    "saint-vincent-and-the-grenadines": "VC",
    "st-vincent-and-the-grenadines": "VC",
    "samoa": "WS",
    "san-marino": "SM",
    "sao-tome-and-principe": "ST",
    "saudi-arabia": "SA",
    "senegal": "SN",
    "serbia": "RS",
    "seychelles": "SC",
    "sierra-leone": "SL",
    "singapore": "SG",
    "sint-maarten": "SX",
    "slovakia": "SK",
    "slovak-republic": "SK",
    "the-slovak-republic": "SK",
    "slovenia": "SI",
    "solomon-islands": "SB",
    "somalia": "SO",
    "south-africa": "ZA",
    "south-sudan": "SS",
    "spain": "ES",
    "sri-lanka": "LK",
    "sudan": "SD",
    "suriname": "SR",
    "sweden": "SE",
    "switzerland": "CH",
    "swiss": "CH",
    "syria": "SY",
    "syrian": "SY",
    "taiwan": "TW",
    "tajikistan": "TJ",
    "tanzania": "TZ",
    "thailand": "TH",
    "timor-leste": "TL",
    "east-timor": "TL",
    "togo": "TG",
    "tonga": "TO",
    "trinidad-and-tobago": "TT",
    "tunisia": "TN",
    "turkey": "TR",
    "turkiye": "TR",
    "turkmenistan": "TM",
    "turks-and-caicos": "TC",
    "turks-and-caicos-islands": "TC",
    "tuvalu": "TV",
    "uganda": "UG",
    "ukraine": "UA",
    "united-arab-emirates": "AE",
    "uae": "AE",
    "dubai": "AE-DU",
    "difc": "AE-DU",
    "united-kingdom": "GB",
    "great-britain": "GB",
    "united-states": "US",
    "delaware": "US-DE",
    "uruguay": "UY",
    "uzbekistan": "UZ",
    "vanuatu": "VU",
    "vatican": "VA",
    "holy-see": "VA",
    "venezuela": "VE",
    "vietnam": "VN",
    "viet-nam": "VN",
    "yemen": "YE",
    "zambia": "ZM",
    "zimbabwe": "ZW",
}

_SORTED_SLUGS = sorted(SLUG_TO_ISO.keys(), key=len, reverse=True)
_SLUG_REGEX = re.compile(
    r"(?<![a-z0-9])(" + "|".join(re.escape(s) for s in _SORTED_SLUGS) + r")(?![a-z0-9])",
    re.IGNORECASE,
)


def extract_jurisdictions_from_url(url: str) -> tuple[str, ...]:
    """
    Deterministically extract ordered unique ISO 3166-1 / 3166-2 codes from a URL path.

    Inspects only the URL path (never the domain) and strips leading locale segments
    (e.g. `/en/`, `/fr/`) to avoid false positives.
    """
    raw_path = urllib.parse.unquote(urllib.parse.urlsplit(url).path or "")
    if not raw_path or raw_path == "/":
        return ()

    cleaned_path = _LOCALE_PREFIX_RE.sub("", raw_path)
    found: list[str] = []

    # 1. Explicit uppercase ISO-3 country hubs (e.g., /en/Countries/PAN)
    for m in _EXPLICIT_ISO3_PATH_RE.finditer(cleaned_path):
        iso2 = ISO3_TO_ISO2.get(m.group(1).upper())
        if iso2 and iso2 not in found:
            found.append(iso2)

    # 2. Normalize underscores to hyphens and match full country/offshore slugs
    normalized = cleaned_path.lower().replace("_", "-")
    for m in _SLUG_REGEX.finditer(normalized):
        iso = SLUG_TO_ISO[m.group(1).lower()]
        # If a specific ISO 3166-2 subdivision matched (e.g. AE-DU), keep it alongside or first
        if iso not in found:
            found.append(iso)

    return tuple(found)


def extract_vintage_year(url: str, lastmod: str | None = None) -> int | None:
    """
    Extract 4-digit publication/vintage year from the URL path first (preferring the last
    report year token in the slug, or the URL date folder), falling back to `lastmod`.
    """
    path = urllib.parse.urlsplit(url).path or ""
    url_years = [int(y) for y in _YEAR_RE.findall(path)]
    if url_years:
        # Prefer the most specific (latest/rightmost) year in the slug, e.g., '/2020/.../2023-cpi'
        return url_years[-1]

    if lastmod:
        lm_match = _YEAR_RE.search(lastmod)
        if lm_match:
            return int(lm_match.group(1))

    return None


def infer_content_type(url: str) -> str:
    """Classify asset format from URL path extension."""
    path_low = (urllib.parse.urlsplit(url).path or "").lower()
    if path_low.endswith(".pdf"):
        return "PDF"
    if path_low.endswith((".csv", ".xlsx", ".xls")):
        return "TABULAR"
    if path_low.endswith(".xml"):
        return "XML"
    return "HTML"


def resolve_country_label_to_iso(label: str) -> str | None:
    """
    Resolve a human-facing directory jurisdiction label (e.g., `'Russia *Suspended*'`,
    `'United Arab Emirates (the)'`, `'Timor-Leste (East Timor)'`, `'Côte D’Ivoire (Ivory Coast)'`,
    `'Republic of Naoero'`) to its canonical ISO 3166-1 / 3166-2 code.
    """
    import unicodedata

    # Strip asterisk annotations like '*Suspended*' and trailing '(the)'
    cleaned = re.sub(r"\*[^*]+\*", " ", label)
    cleaned = re.sub(r"\(\s*the\s*\)", " ", cleaned, flags=re.IGNORECASE)
    decomposed = unicodedata.normalize("NFKD", cleaned)
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    ascii_text = re.sub(r"['’`]", "", ascii_text)

    # Try full normalized slug first, then primary prefix before parenthetical alias
    candidates = [ascii_text]
    if "(" in ascii_text:
        before_paren = ascii_text.split("(", 1)[0]
        inside_paren = ascii_text.split("(", 1)[1].split(")", 1)[0]
        candidates.extend([before_paren, inside_paren])

    for cand in candidates:
        slug = re.sub(r"[^a-z0-9]+", "-", cand).strip("-")
        if slug in SLUG_TO_ISO:
            return SLUG_TO_ISO[slug]
        m = _SLUG_REGEX.search(slug)
        if m:
            return SLUG_TO_ISO[m.group(1).lower()]

    return None


def resolve_jurisdiction_codes(code_or_label: str) -> tuple[str, str, str | None]:
    """
    Resolve any ISO-2 (`'MT'`), ISO 3166-2 subdivision (`'AE-DU'`, `'US-DE'`),
    ISO-3 (`'MLT'`, `'PAN'`), or human country name (`'Malta'`, `'British Virgin Islands'`)
    into `(canonical_code, parent_iso2, iso3_or_none)`.

    Example:
      - `'MLT'` -> `('MT', 'MT', 'MLT')`
      - `'Malta'` -> `('MT', 'MT', 'MLT')`
      - `'AE-DU'` -> `('AE-DU', 'AE', 'ARE')` (subdivision retains `AE-DU` while binding to parent `ARE` FATF truth)
      - `'EU'` -> `('EU', 'EU', None)`
    """
    token = code_or_label.strip()
    if not token:
        raise ValueError("Empty jurisdiction identifier.")

    upper = token.upper()
    # 1. Explicit ISO 3166-2 subdivision code (e.g., 'AE-DU', 'US-DE')
    if re.fullmatch(r"[A-Z]{2}-[A-Z0-9]{1,3}", upper):
        parent_iso2 = upper.split("-", 1)[0]
        return upper, parent_iso2, ISO2_TO_ISO3.get(parent_iso2)

    # 2. Exact ISO-2 code
    if re.fullmatch(r"[A-Z]{2}", upper) and (upper in ISO2_TO_ISO3 or upper == "EU"):
        return upper, upper, ISO2_TO_ISO3.get(upper)

    # 3. Exact ISO-3 code
    if re.fullmatch(r"[A-Z]{3}", upper) and upper in ISO3_TO_ISO2:
        iso2 = ISO3_TO_ISO2[upper]
        return iso2, iso2, upper

    # 4. Human country name / FinCrime alias label (e.g., 'Dubai', 'Panama', 'BVI')
    resolved = resolve_country_label_to_iso(token)
    if resolved is not None:
        parent_iso2 = resolved.split("-", 1)[0]
        return resolved, parent_iso2, ISO2_TO_ISO3.get(parent_iso2)

    raise ValueError(f"Unrecognized jurisdiction code or label: '{code_or_label}'")


# High-precision prose country & FinCrime demonym patterns for multi-country advisories (UD-018 / LD-015).
# Excludes <=3-char lowercase tokens to prevent English-word false positives; matches uppercase acronyms strictly.
_TEXT_DEMONYM_TO_ISO: dict[str, str] = {
    "afghan": "AF",
    "belarusian": "BY",
    "burmese": "MM",
    "chinese": "CN",
    "colombian": "CO",
    "cuban": "CU",
    "cypriot": "CY",
    "emirati": "AE",
    "iranian": "IR",
    "iraqi": "IQ",
    "lebanese": "LB",
    "libyan": "LY",
    "maltese": "MT",
    "mexican": "MX",
    "nicaraguan": "NI",
    "north korean": "KP",
    "panamanian": "PA",
    "russian": "RU",
    "somali": "SO",
    "sudanese": "SD",
    "syrian": "SY",
    "venezuelan": "VE",
    "yemeni": "YE",
}

_UPPER_ACRONYM_TO_ISO: dict[str, str] = {
    "DPRK": "KP",
    "PRC": "CN",
    "UAE": "AE",
    "BVI": "VG",
    "DRC": "CD",
}

_PROSE_PHRASE_TO_ISO: dict[str, str] = {
    **{
        slug.replace("-", " "): iso
        for slug, iso in SLUG_TO_ISO.items()
        if len(slug) >= 4
    },
    **_TEXT_DEMONYM_TO_ISO,
}

_SORTED_PROSE_PHRASES = sorted(_PROSE_PHRASE_TO_ISO.keys(), key=len, reverse=True)
_PROSE_COUNTRY_RE = re.compile(
    r"\b(" + "|".join(re.escape(p) for p in _SORTED_PROSE_PHRASES) + r")\b",
    re.IGNORECASE,
)
_UPPER_ACRONYM_RE = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in _UPPER_ACRONYM_TO_ISO) + r")\b"
)


def extract_iso_codes_from_text(text: str) -> tuple[str, ...]:
    """
    Deterministically extract ordered unique ISO 3166-1 / 3166-2 codes mentioned in prose
    or Markdown slices (e.g., thematic FinCEN Advisories and OFAC Sanctions Program pages)
    without 2/3-letter common-word false positives.
    """
    if not text:
        return ()

    import unicodedata

    decomposed = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    ascii_text = re.sub(r"['’`]", "", ascii_text)

    found: list[str] = []
    for m in _UPPER_ACRONYM_RE.finditer(ascii_text):
        iso = _UPPER_ACRONYM_TO_ISO[m.group(1)]
        if iso not in found:
            found.append(iso)

    normalized_ws = re.sub(r"[-/\s]+", " ", ascii_text)
    for m in _PROSE_COUNTRY_RE.finditer(normalized_ws):
        iso = _PROSE_PHRASE_TO_ISO[m.group(1).lower()]
        if iso not in found:
            found.append(iso)

    return tuple(found)
