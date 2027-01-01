"""
Deterministic Markdown Boundary Finite State Machines (`UD-006`, `LD-004`, Milestone M4).

Cuts 20,000-token web pages and PDFs into compact 300–1,000 token self-contained slices
with exact 1-indexed line numbers (`md_line_start..md_line_end`) and zero LLM tokens:

  1. `slice_markdown_by_heading_stack`:
     - Promotes short standalone bold lines (`**Section 4: Beneficial Ownership**`) into
       synthetic sub-headings so flat CMS pages slice cleanly.
     - Maintains a hierarchical heading breadcrumb (`H1 > H2 > H3`).
     - Enters `CAPTURING(entry_level)` when a heading matches `trigger_pattern` (or captures
       the enclosing heading section when a body paragraph matches `trigger_pattern`) and
       exits cleanly at the next heading of `level <= entry_level`.

  2. `slice_markdown_pipe_tables`:
     - Detects contiguous Markdown pipe-table blocks (`| ... |`).
     - Keeps row `0..1` (column headers + `| --- |` separator) deterministically glued to
       every body row matching `trigger_pattern` so wide compliance/statistical tables never
       lose their column headers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from fincrime_research.ingestion.extractor import FrozenMarkdownSnapshot

_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_SYNTH_BOLD_HEADING_RE = re.compile(r"^\*\*(?P<title>[^*\n]{3,90})\*\*:?\s*$")
_PIPE_ROW_RE = re.compile(r"^\|.*\|\s*$")
_PIPE_SEP_RE = re.compile(r"^\|\s*:?-{2,}:?(?:\s*\|\s*:?-{2,}:?)*\s*\|\s*$")


@dataclass(frozen=True)
class MarkdownSliceCandidate:
    """Self-contained Markdown slice anchored by 1-indexed line range inside a snapshot."""

    slice_kind: str  # 'HEADING_SECTION' | 'PIPE_TABLE'
    micro_header: str
    raw_body: str
    md_line_start: int
    md_line_end: int
    slot_hint: str | None = None


def _compile_or_pattern(patterns: Sequence[str | re.Pattern[str]]) -> re.Pattern[str]:
    if not patterns:
        raise ValueError("At least one trigger pattern is required for deterministic slicing.")
    parts: list[str] = []
    for p in patterns:
        parts.append(p.pattern if isinstance(p, re.Pattern) else f"(?:{p})")
    return re.compile("|".join(parts), re.IGNORECASE)


def _detect_heading(line: str, last_atx_depth: int) -> tuple[int, str, bool] | None:
    """Return `(level, title, is_atx)` when `line` is an ATX `#` heading or synthetic bold heading."""
    stripped = line.strip()
    m_atx = _ATX_HEADING_RE.match(stripped)
    if m_atx:
        return len(m_atx.group(1)), m_atx.group(2).strip(), True
    m_bold = _SYNTH_BOLD_HEADING_RE.match(stripped)
    if m_bold:
        # Sibling bold headings sit one level beneath the enclosing ATX `#` heading
        synth_level = min(6, max(2, last_atx_depth + 1))
        return synth_level, m_bold.group("title").strip(), False
    return None


def _format_breadcrumb(stack: list[tuple[int, str]], source_id: str | None = None) -> str:
    crumb = " > ".join(title for _, title in stack) if stack else "Document Root"
    return f"[{source_id} | {crumb}]" if source_id else f"[{crumb}]"


def slice_markdown_by_heading_stack(
    markdown_text: str,
    trigger_patterns: Sequence[str | re.Pattern[str]],
    source_id: str | None = None,
    slot_hint: str | None = None,
    max_chars_per_slice: int = 4500,
) -> list[MarkdownSliceCandidate]:
    """
    Slice hierarchical Markdown subsections using a deterministic Heading-Stack FSM.
    """
    if not markdown_text.strip():
        return []

    trigger_re = _compile_or_pattern(trigger_patterns)
    if not trigger_re.search(markdown_text):
        return []  # Fast pre-scent reject (<1 ms)

    lines = markdown_text.splitlines()

    # First pass: partition document into linear sections `(level, title, breadcrumb_stack, start_line, end_line)`
    sections: list[tuple[int, str, list[tuple[int, str]], int, int]] = []
    stack: list[tuple[int, str]] = []
    sec_start = 1
    sec_level = 0
    sec_title = "Preamble"
    sec_stack: list[tuple[int, str]] = []
    last_atx_depth = 1

    for idx0, raw_line in enumerate(lines):
        line_no = idx0 + 1
        hd = _detect_heading(raw_line, last_atx_depth=last_atx_depth)
        if hd is None:
            continue

        if line_no > sec_start:
            sections.append((sec_level, sec_title, list(sec_stack), sec_start, line_no - 1))

        lvl, title, is_atx = hd
        if is_atx:
            last_atx_depth = lvl
        while stack and stack[-1][0] >= lvl:
            stack.pop()
        stack.append((lvl, title))

        sec_start = line_no
        sec_level = lvl
        sec_title = title
        sec_stack = list(stack)

    if sec_start <= len(lines):
        sections.append((sec_level, sec_title, list(sec_stack), sec_start, len(lines)))

    # Second pass: Heading-Stack FSM capture
    #   - If a heading title itself matches `trigger_re`, capture from `start_line` through all
    #     descendant subsections until the next section with `level <= entry_level` (up to `max_chars_per_slice`).
    #   - Else if body lines inside a leaf section match `trigger_re` (non-table prose), capture that section.
    candidates: list[MarkdownSliceCandidate] = []
    covered_until_line = 0

    for i, (lvl, title, s_stack, s_start, s_end) in enumerate(sections):
        if s_end <= covered_until_line:
            continue

        heading_hit = lvl > 0 and bool(trigger_re.search(title))
        if heading_hit:
            cap_end = s_end
            acc_chars = sum(len(lines[k]) + 1 for k in range(s_start - 1, s_end))
            for j in range(i + 1, len(sections)):
                next_lvl, _, _, next_start, next_end = sections[j]
                if next_lvl > 0 and next_lvl <= lvl:
                    break
                next_chars = sum(len(lines[k]) + 1 for k in range(next_start - 1, next_end))
                if acc_chars + next_chars > max_chars_per_slice:
                    break
                cap_end = next_end
                acc_chars += next_chars

            body = "\n".join(lines[s_start - 1 : cap_end]).strip()
            if body:
                candidates.append(
                    MarkdownSliceCandidate(
                        slice_kind="HEADING_SECTION",
                        micro_header=_format_breadcrumb(s_stack, source_id=source_id),
                        raw_body=body,
                        md_line_start=s_start,
                        md_line_end=cap_end,
                        slot_hint=slot_hint,
                    )
                )
                covered_until_line = cap_end
            continue

        # Check non-table prose lines inside this immediate section for body keyword matches
        non_table_prose = "\n".join(
            ln for ln in lines[s_start - 1 : s_end] if not _PIPE_ROW_RE.match(ln.strip())
        )
        if non_table_prose.strip() and trigger_re.search(non_table_prose):
            body = "\n".join(lines[s_start - 1 : s_end]).strip()
            if len(body) > max_chars_per_slice:
                body = body[:max_chars_per_slice].rsplit("\n", 1)[0].strip()
            if body:
                candidates.append(
                    MarkdownSliceCandidate(
                        slice_kind="HEADING_SECTION",
                        micro_header=_format_breadcrumb(s_stack, source_id=source_id),
                        raw_body=body,
                        md_line_start=s_start,
                        md_line_end=s_end,
                        slot_hint=slot_hint,
                    )
                )
                covered_until_line = s_end

    return candidates


def slice_markdown_pipe_tables(
    markdown_text: str,
    trigger_patterns: Sequence[str | re.Pattern[str]],
    source_id: str | None = None,
    slot_hint: str | None = None,
) -> list[MarkdownSliceCandidate]:
    """
    Pipe-Table Header Stitcher FSM:
    Preserves Markdown table header + separator rows (`0..1`) and stitches only matching
    `| ... |` body rows (or emits the entire table if the table header/enclosing heading matches).
    """
    if "|" not in markdown_text:
        return []

    trigger_re = _compile_or_pattern(trigger_patterns)
    if not trigger_re.search(markdown_text):
        return []

    lines = markdown_text.splitlines()
    stack: list[tuple[int, str]] = []
    slices: list[MarkdownSliceCandidate] = []

    idx = 0
    n = len(lines)
    last_atx_depth = 1
    while idx < n:
        raw_line = lines[idx]
        hd = _detect_heading(raw_line, last_atx_depth=last_atx_depth)
        if hd is not None:
            lvl, title, is_atx = hd
            if is_atx:
                last_atx_depth = lvl
            while stack and stack[-1][0] >= lvl:
                stack.pop()
            stack.append((lvl, title))
            idx += 1
            continue

        if _PIPE_ROW_RE.match(raw_line.strip()):
            tbl_start = idx
            while idx < n and _PIPE_ROW_RE.match(lines[idx].strip()):
                idx += 1
            tbl_end = idx  # exclusive 0-based
            tbl_lines = [lines[k].strip() for k in range(tbl_start, tbl_end)]

            if len(tbl_lines) >= 3 and _PIPE_SEP_RE.match(tbl_lines[1]):
                header_lines = tbl_lines[:2]
                body_rows = tbl_lines[2:]
                heading_context = stack[-1][1] if stack else ""
                header_hit = bool(
                    trigger_re.search(header_lines[0]) or trigger_re.search(heading_context)
                )
                matched_rows = [r for r in body_rows if trigger_re.search(r)]

                if matched_rows:
                    stitched_rows = header_lines + matched_rows
                elif header_hit:
                    stitched_rows = header_lines + body_rows[:25]
                else:
                    stitched_rows = []

                if stitched_rows:
                    slices.append(
                        MarkdownSliceCandidate(
                            slice_kind="PIPE_TABLE",
                            micro_header=_format_breadcrumb(stack, source_id=source_id),
                            raw_body="\n".join(stitched_rows),
                            md_line_start=tbl_start + 1,
                            md_line_end=tbl_end,
                            slot_hint=slot_hint,
                        )
                    )
            continue

        idx += 1

    return slices


def slice_snapshot_deterministically(
    snapshot: FrozenMarkdownSnapshot,
    trigger_patterns: Sequence[str | re.Pattern[str]],
    slot_hint: str | None = None,
    max_chars_per_slice: int = 4500,
) -> list[MarkdownSliceCandidate]:
    """Run both Pipe-Table Stitcher FSM and Heading-Stack FSM over a `FrozenMarkdownSnapshot`."""
    if snapshot.robots_disallowed or not snapshot.markdown_body.strip():
        return []

    table_slices = slice_markdown_pipe_tables(
        snapshot.markdown_body,
        trigger_patterns=trigger_patterns,
        source_id=snapshot.source_id,
        slot_hint=slot_hint,
    )
    heading_slices = slice_markdown_by_heading_stack(
        snapshot.markdown_body,
        trigger_patterns=trigger_patterns,
        source_id=snapshot.source_id,
        slot_hint=slot_hint,
        max_chars_per_slice=max_chars_per_slice,
    )
    return table_slices + heading_slices
