#!/usr/bin/env python3
"""
Pre-flight robots.txt & Recursive Sitemap Reconnaissance for the Universal Authority Ledger.

Strictly respects robots.txt rules while:
  1. Checking bare and www-prefixed canonical hosts (e.g., imf.org -> www.imf.org)
  2. Unrolling nested <sitemapindex> hierarchies up to configurable depth (e.g., bis.org)
  3. Measuring <lastmod> timestamp coverage and sampling country/report URL structures
"""
import argparse
import concurrent.futures
import gzip
import json
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "src"))

from fincrime_research.security import safe_gunzip, safe_urlopen, safe_xml_fromstring, validate_http_url

DEFAULT_TARGETS = [
    ("GITOC-OCI", "ocindex.net"),
    ("GITOC-REP", "globalinitiative.net"),
    ("GFI", "gfintegrity.org"),
    ("TJN-MAIN", "taxjustice.net"),
    ("TJN-FSI", "fsi.taxjustice.net"),
    ("TJN-CTHI", "cthi.taxjustice.net"),
    ("OXPECKERS", "oxpeckers.org"),
    ("WILDEYE", "global.wildeye.oxpeckers.org"),
    ("US-FINCEN", "fincen.gov"),
    ("US-OFAC", "ofac.treasury.gov"),
    ("EU-SANCTIONS", "sanctionsmap.eu"),
    ("UK-OFSI", "gov.uk"),
    ("UN-SANCTIONS", "main.un.org"),
    ("OECD-WGB", "oecd.org"),
    ("TI-CPI", "transparency.org"),
    ("BASEL-GOV", "baselgovernance.org"),
    ("BASEL-IDX", "index.baselgovernance.org"),
    ("US-STATE", "state.gov"),
    ("IMF", "imf.org"),
    ("WB-MAIN", "worldbank.org"),
    ("WB-STAR", "star.worldbank.org"),
    ("FATF", "fatf-gafi.org"),
    ("EGMONT", "egmontgroup.org"),
    ("BIS", "bis.org"),
]

USER_AGENT = "ResearchLedgerRecon/0.2 (+https://github.com/NaRil3/financial-crimes-country-risk-custom-deep-research)"
ACCEPT_HEADER = "text/plain,application/xml,text/xml,*/*;q=0.8"

PRIORITY_RE = re.compile(
    r"(country|countries|report|publicat|advisor|incsr|profile|page|post|document|fiu|cbank)",
    re.I,
)


def fetch_bytes(url: str, timeout: int = 12, max_bytes: int = 5_000_000):
    validated_url = validate_http_url(url, allow_private_hosts=False, resolve_dns=True)
    req = urllib.request.Request(
        validated_url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": ACCEPT_HEADER,
            "Accept-Encoding": "gzip, identity",
        },
    )
    ctx = ssl.create_default_context()
    with safe_urlopen(
        req,
        timeout=timeout,
        ssl_context=ctx,
        allow_private_hosts=False,
        resolve_dns=True,
    ) as resp:
        status = resp.status
        final_url = resp.geturl()
        content_encoding = (resp.headers.get("Content-Encoding") or "").lower()
        raw = resp.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raw = raw[:max_bytes]
        if content_encoding == "gzip" or final_url.endswith(".gz"):
            try:
                raw = safe_gunzip(raw, max_decompressed_bytes=max_bytes * 2)
            except OSError:
                pass
        return status, final_url, raw, dict(resp.headers)


def parse_robots(raw_text: str, base_url: str):
    sitemaps = []
    disallow_root_wildcard = False
    crawl_delays = []
    disallow_samples = []
    current_ua = []

    for line in raw_text.splitlines():
        line_clean = line.split("#", 1)[0].strip()
        if not line_clean or ":" not in line_clean:
            continue
        k, v = line_clean.split(":", 1)
        k_low = k.strip().lower()
        v = v.strip()
        if k_low == "user-agent":
            current_ua = [v.lower()]
        elif k_low == "sitemap" and v:
            sitemaps.append(urllib.parse.urljoin(base_url, v))
        elif k_low == "crawl-delay":
            crawl_delays.append((current_ua[:], v))
        elif k_low == "disallow":
            if "*" in current_ua and v == "/":
                disallow_root_wildcard = True
            if v and len(disallow_samples) < 8:
                disallow_samples.append(f"{','.join(current_ua) or '?'}: {v}")

    rp = urllib.robotparser.RobotFileParser()
    rp.parse(raw_text.splitlines())
    return {
        "sitemaps_declared": list(dict.fromkeys(sitemaps)),
        "disallow_all_for_wildcard": disallow_root_wildcard,
        "crawl_delays": crawl_delays,
        "disallow_samples": disallow_samples,
        "rp": rp,
    }


def strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def parse_sitemap_xml(xml_bytes: bytes):
    text = xml_bytes.decode("utf-8", errors="replace").lstrip()
    if not text.startswith("<"):
        return {"kind": "non_xml", "entries": []}
    try:
        root = safe_xml_fromstring(text)
    except ET.ParseError as e:
        return {"kind": f"xml_parse_error: {e}", "entries": []}

    rtag = strip_ns(root.tag).lower()
    entries = []
    if rtag in ("sitemapindex", "urlset"):
        expected_child = "sitemap" if rtag == "sitemapindex" else "url"
        for child in root:
            if strip_ns(child.tag).lower() == expected_child:
                loc = ""
                lastmod = ""
                for sub in child:
                    st = strip_ns(sub.tag).lower()
                    if st == "loc" and sub.text:
                        loc = sub.text.strip()
                    elif st == "lastmod" and sub.text:
                        lastmod = sub.text.strip()
                if loc:
                    entries.append({"loc": loc, "lastmod": lastmod})
        return {"kind": rtag, "entries": entries}
    return {"kind": f"other:{rtag}", "entries": []}


def unroll_sitemap(sm_url: str, max_depth: int = 2, max_children_per_level: int = 3):
    """Recursively unroll <sitemapindex> nodes up to max_depth and collect <urlset> entries."""
    st, final_sm, sm_bytes, _ = fetch_bytes(sm_url, timeout=12)
    parsed = parse_sitemap_xml(sm_bytes)
    node = {
        "url": final_sm,
        "status": st,
        "kind": parsed["kind"],
        "entry_count": len(parsed["entries"]),
    }
    collected_urls = []

    if parsed["kind"] == "urlset":
        collected_urls.extend(parsed["entries"])
    elif parsed["kind"] == "sitemapindex" and max_depth > 0:
        children = parsed["entries"]
        node["child_sitemaps_sample"] = [c["loc"] for c in children[:8]]
        ranked = sorted(children, key=lambda c: (0 if PRIORITY_RE.search(c["loc"]) else 1))
        node["inspected_children"] = []
        for child in ranked[:max_children_per_level]:
            try:
                child_node, child_urls = unroll_sitemap(
                    child["loc"],
                    max_depth=max_depth - 1,
                    max_children_per_level=max_children_per_level,
                )
                node["inspected_children"].append(child_node)
                collected_urls.extend(child_urls)
            except Exception as exc:
                node["inspected_children"].append({"url": child["loc"], "error": str(exc)})

    return node, collected_urls


def inspect_domain(source_id: str, domain: str):
    result = {
        "source_id": source_id,
        "domain": domain,
        "robots_url": None,
        "robots_status": None,
        "error": None,
        "disallow_all_wildcard": False,
        "crawl_delays": [],
        "disallow_samples": [],
        "sitemaps_declared": [],
        "probed_sitemaps": [],
        "total_urls_seen": 0,
        "lastmod_ratio": 0.0,
        "pdf_urls_seen": 0,
        "sample_urls": [],
    }

    base_candidates = [f"https://{domain}"]
    if not domain.startswith("www.") and domain.count(".") == 1:
        base_candidates.append(f"https://www.{domain}")

    robots_raw = None
    active_base = base_candidates[0]
    saw_404_base = None

    for base in base_candidates:
        r_url = f"{base}/robots.txt"
        try:
            st, final_u, raw, _ = fetch_bytes(r_url, timeout=10)
            result["robots_url"] = final_u
            result["robots_status"] = st
            active_base = (
                urllib.parse.urlsplit(final_u)._replace(path="", query="", fragment="").geturl()
            )
            robots_raw = raw.decode("utf-8", errors="replace")
            result["error"] = None
            break
        except urllib.error.HTTPError as e:
            result["robots_url"] = r_url
            result["robots_status"] = e.code
            if e.code == 404:
                saw_404_base = base
                continue  # Try www.<domain> before settling on missing robots.txt
            result["error"] = f"HTTP {e.code} on robots.txt"
        except Exception as e:
            result["error"] = f"{type(e).__name__}: {e}"

    if robots_raw is None and saw_404_base is not None:
        robots_raw = ""
        active_base = saw_404_base
        result["robots_status"] = 404
        result["error"] = None

    if robots_raw is None:
        return result

    parsed_r = parse_robots(robots_raw, active_base)
    result["disallow_all_wildcard"] = parsed_r["disallow_all_for_wildcard"]
    result["crawl_delays"] = parsed_r["crawl_delays"]
    result["disallow_samples"] = parsed_r["disallow_samples"]
    result["sitemaps_declared"] = parsed_r["sitemaps_declared"]

    rp = parsed_r["rp"]
    sitemap_queue = list(parsed_r["sitemaps_declared"])

    for fallback_path in ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml"):
        candidate = f"{active_base}{fallback_path}"
        if (
            candidate not in sitemap_queue
            and not result["disallow_all_wildcard"]
            and rp.can_fetch(USER_AGENT, candidate)
        ):
            sitemap_queue.append(candidate)

    all_urls = []
    for sm_url in sitemap_queue:
        if result["disallow_all_wildcard"] and sm_url not in parsed_r["sitemaps_declared"]:
            continue
        try:
            node, urls = unroll_sitemap(sm_url, max_depth=2, max_children_per_level=3)
            if node["kind"] == "non_xml" and sm_url not in parsed_r["sitemaps_declared"]:
                continue
            result["probed_sitemaps"].append(node)
            all_urls.extend(urls)
            if all_urls:
                break
        except urllib.error.HTTPError as he:
            if sm_url in parsed_r["sitemaps_declared"]:
                result["probed_sitemaps"].append(
                    {"url": sm_url, "status": he.code, "kind": "http_error"}
                )
        except Exception as e:
            if sm_url in parsed_r["sitemaps_declared"]:
                result["probed_sitemaps"].append({"url": sm_url, "kind": f"error: {e}"})

    result["total_urls_seen"] = len(all_urls)
    if all_urls:
        with_lastmod = sum(1 for u in all_urls if u.get("lastmod"))
        result["lastmod_ratio"] = round(with_lastmod / len(all_urls), 3)
        result["pdf_urls_seen"] = sum(1 for u in all_urls if ".pdf" in u["loc"].lower())
        interesting = [u["loc"] for u in all_urls if PRIORITY_RE.search(u["loc"])]
        sample_pool = interesting[:6] + [u["loc"] for u in all_urls[:6]]
        result["sample_urls"] = list(dict.fromkeys(sample_pool))[:8]

    return result


def main():
    parser = argparse.ArgumentParser(description="Universal Authority Ledger robots.txt & sitemap recon")
    parser.add_argument(
        "--out",
        default="data/recon/recon_results.json",
        help="Output JSON path (default: data/recon/recon_results.json)",
    )
    args = parser.parse_args()

    out = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs = {
            pool.submit(inspect_domain, sid, dom): (sid, dom)
            for sid, dom in DEFAULT_TARGETS
        }
        for fut in concurrent.futures.as_completed(futs):
            out.append(fut.result())

    order = {sid: idx for idx, (sid, _) in enumerate(DEFAULT_TARGETS)}
    out.sort(key=lambda r: order[r["source_id"]])

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2) + "\n")

    print(
        f"{'SOURCE':<12} | {'DOMAIN':<28} | {'ROB':<4} | {'SM_DECL':<7} | "
        f"{'URLS_SAMP':<9} | {'LASTMOD':<7} | NOTES"
    )
    print("-" * 105)
    for r in out:
        sm_decl = len(r["sitemaps_declared"])
        kinds = ",".join(
            f"{p.get('kind')}({p.get('entry_count', p.get('status', '?'))})"
            for p in r["probed_sitemaps"]
        ) or (r["error"] or "no-sitemap")
        print(
            f"{r['source_id']:<12} | {r['domain']:<28} | {str(r['robots_status'] or 'ERR'):<4} | "
            f"{sm_decl:<7} | {r['total_urls_seen']:<9} | {r['lastmod_ratio']:<7} | {kinds[:42]}"
        )


if __name__ == "__main__":
    main()
