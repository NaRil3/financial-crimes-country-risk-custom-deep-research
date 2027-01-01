#!/usr/bin/env python3
"""
Single-pass Sitemap-to-ISO Harvester CLI (UD-005, UD-012).

Seeds Universal Authority Ledger v0.3 into SQLite, executes a single-pass sitemap harvest
without retries, indexes machine-readable URLs by ISO 3166-1/3166-2 code and vintage year,
and logs all non-machine-readable sites into `manual_inventory_queue` for Chromium or human
inventory.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from fincrime_research.config import Settings
from fincrime_research.ledger import AuthorityLedgerStore, SitemapHarvester, seed_v03_ledger


def render_escalation_markdown(store: AuthorityLedgerStore) -> str:
    queue = store.list_manual_inventory_queue(unresolved_only=True)
    lines = [
        "# Non-Machine-Readable Inventory Escalation Queue (`UD-012`)",
        "",
        "| Source ID | Domain | Reason Code | HTTP | Escalation Route | Target URL | Detail |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for item in queue:
        http_str = str(item.http_status) if item.http_status is not None else "ERR"
        lines.append(
            f"| `{item.source_id}` | `{item.domain}` | `{item.reason_code.value}` | "
            f"`{http_str}` | **`{item.escalation_route.value}`** | `{item.target_url}` | {item.detail} |"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    settings = Settings.from_env()
    parser = argparse.ArgumentParser(
        description="Single-pass Universal Authority Ledger Sitemap-to-ISO Harvester (UD-012)"
    )
    parser.add_argument(
        "--db",
        default=str(settings.authority_ledger_db_path),
        help="Target SQLite database path (default: AUTHORITY_LEDGER_DB_PATH)",
    )
    parser.add_argument(
        "--max-child-sitemaps",
        type=int,
        default=10,
        help="Maximum child sitemaps unrolled per <sitemapindex> (default: 10)",
    )
    parser.add_argument(
        "--queue-md",
        default="",
        help="Optional path to write Markdown report of non-machine-readable sites",
    )
    args = parser.parse_args()

    with AuthorityLedgerStore(args.db) as store:
        seed_v03_ledger(store)
        harvester = SitemapHarvester(store, max_child_sitemaps=args.max_child_sitemaps)
        reports = harvester.harvest_all_ledger_sources()

        print(
            f"{'SOURCE':<14} | {'DOMAIN':<28} | {'INDEXED':<8} | {'ISO_HIT':<8} | ESCALATION"
        )
        print("-" * 98)
        for rep in reports:
            esc = (
                f"{rep.escalation_reason.value} -> {rep.escalation_route.value}"
                if rep.escalated and rep.escalation_reason and rep.escalation_route
                else "OK (MACHINE_READABLE)"
            )
            print(
                f"{rep.source_id:<14} | {rep.domain:<28} | {rep.urls_indexed:<8} | "
                f"{rep.iso_tagged_urls:<8} | {esc}"
            )

        queue = store.list_manual_inventory_queue(unresolved_only=True)
        print(f"\nTotal domains harvested: {len(reports)} | Escalated for Chromium/Human: {len(queue)}")

        if args.queue_md:
            out_md = Path(args.queue_md)
            out_md.parent.mkdir(parents=True, exist_ok=True)
            out_md.write_text(render_escalation_markdown(store), encoding="utf-8")
            print(f"Wrote escalation report to {out_md}")


if __name__ == "__main__":
    main()
