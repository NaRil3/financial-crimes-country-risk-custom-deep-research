"""Tier-1 Web/PDF Markdown Ingestion, Deterministic FSM Slicers, and `live_evidence.db` (Milestone M4)."""

from fincrime_research.ingestion.extractor import (
    CrawlbergKreuzbergExtractor,
    FrozenMarkdownSnapshot,
    convert_bytes_to_markdown,
)
from fincrime_research.ingestion.live_store import LiveEvidenceSlice, LiveEvidenceStore
from fincrime_research.ingestion.markdown_fsm import (
    MarkdownSliceCandidate,
    slice_markdown_by_heading_stack,
    slice_markdown_pipe_tables,
    slice_snapshot_deterministically,
)

__all__ = [
    "CrawlbergKreuzbergExtractor",
    "FrozenMarkdownSnapshot",
    "LiveEvidenceSlice",
    "LiveEvidenceStore",
    "MarkdownSliceCandidate",
    "convert_bytes_to_markdown",
    "slice_markdown_by_heading_stack",
    "slice_markdown_pipe_tables",
    "slice_snapshot_deterministically",
]
