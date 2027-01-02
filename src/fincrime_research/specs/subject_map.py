"""
Subject Map YAML Schema & DAG Loader (`UD-004`, Milestone M5).

Extends the `must_cover` / `may_cover` / `must_not_cover` compliance section specification
vocabulary across multi-authority sources (`fatf_rag.db` truth, `indices_vault.db`, stitched
Tier-0 chunks, and Tier-1 live web/PDF slices) with topological DAG ordering and conditional
child-slot activation.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

import yaml

from fincrime_research.models import (
    AuthorityTier,
    JurisdictionLens,
    SlotClass,
    SlotVerdict,
    TemporalMode,
)


class SectionTaxonomyCategory(str, Enum):
    """Clean-room section taxonomy classification (`UD-017`)."""

    FOUNDATIONAL_CONTROL_BASELINE = "FOUNDATIONAL_CONTROL_BASELINE"
    FINCEN_NATIONAL_PRIORITY = "FINCEN_NATIONAL_PRIORITY"


class ResolutionMechanism(str, Enum):
    """How a Subject Map slot resolves its authoritative fact claim."""

    DETERMINISTIC_FATF_TRUTH = "deterministic_fatf_truth"
    DETERMINISTIC_INDEX_VAULT = "deterministic_index_vault"
    VALIDATED_CLAIM = "validated_claim"


_TIER_LOOKUP: dict[str, AuthorityTier] = {
    "T1": AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
    "1": AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
    "T1_STATUTORY_SUPRANATIONAL": AuthorityTier.T1_STATUTORY_SUPRANATIONAL,
    "T2": AuthorityTier.T2_INSTITUTIONAL_INDEX,
    "2": AuthorityTier.T2_INSTITUTIONAL_INDEX,
    "T2_INSTITUTIONAL_INDEX": AuthorityTier.T2_INSTITUTIONAL_INDEX,
    "T3": AuthorityTier.T3_INVESTIGATIVE_TYPOLOGY,
    "3": AuthorityTier.T3_INVESTIGATIVE_TYPOLOGY,
    "T3_INVESTIGATIVE_TYPOLOGY": AuthorityTier.T3_INVESTIGATIVE_TYPOLOGY,
}


@dataclass(frozen=True)
class SubjectSlotSpec:
    """Single required (`must_cover`) or conditional/optional (`may_cover`) subject node."""

    slot_id: str
    description: str
    required: bool
    slot_class: SlotClass
    minimum_tier: AuthorityTier
    temporal_mode: TemporalMode
    resolution: ResolutionMechanism
    fatf_metric: str | None = None
    sub_criterion: str | None = None
    index_id: str | None = None
    indicator_id: str | None = None
    trigger_patterns: tuple[str, ...] = ()
    allowed_lenses: frozenset[JurisdictionLens] = frozenset()
    allowed_source_ids: frozenset[str] = frozenset()
    depends_on: str | None = None
    activate_on_verdicts: frozenset[SlotVerdict] = frozenset({SlotVerdict.RESOLVED})


@dataclass(frozen=True)
class MustNotCoverFence:
    """Negative scope fence (`D2_must_not_cover_zero`) preventing cross-section bleed."""

    fence_id: str
    belongs_to: str
    forbidden_patterns: tuple[str, ...]


@dataclass(frozen=True)
class SubjectMapSpec:
    """Parsed multi-source Subject Map DAG for one Country Risk Report section."""

    section_id: str
    version: str
    title: str
    purpose: str
    slots: tuple[SubjectSlotSpec, ...]
    must_not_cover: tuple[MustNotCoverFence, ...]
    taxonomy_category: SectionTaxonomyCategory = (
        SectionTaxonomyCategory.FOUNDATIONAL_CONTROL_BASELINE
    )
    fincen_priority_name: str | None = None
    statutory_basis: str | None = None

    def slot_by_id(self) -> dict[str, SubjectSlotSpec]:
        return {s.slot_id: s for s in self.slots}

    def topological_slots(self) -> tuple[SubjectSlotSpec, ...]:
        """Return slots ordered so every `depends_on` parent precedes its child slots."""
        by_id = self.slot_by_id()
        visited: dict[str, int] = {}  # 1 = visiting, 2 = visited
        ordered: list[SubjectSlotSpec] = []

        def visit(sid: str) -> None:
            state = visited.get(sid, 0)
            if state == 1:
                raise ValueError(f"Circular dependency detected in Subject Map '{self.section_id}' at '{sid}'.")
            if state == 2:
                return
            visited[sid] = 1
            slot = by_id[sid]
            if slot.depends_on is not None:
                if slot.depends_on not in by_id:
                    raise ValueError(
                        f"Slot '{sid}' depends on unknown slot '{slot.depends_on}' in '{self.section_id}'."
                    )
                visit(slot.depends_on)
            visited[sid] = 2
            ordered.append(slot)

        for s in self.slots:
            visit(s.slot_id)
        return tuple(ordered)


def _parse_slot(raw: Mapping[str, Any], required: bool) -> SubjectSlotSpec:
    sid = str(raw["id"]).strip()
    desc = str(raw["description"]).strip()
    slot_class = SlotClass(str(raw.get("slot_class", "statutory")).strip().lower())
    raw_tier = str(raw.get("minimum_tier", "T1")).strip().upper()
    if raw_tier not in _TIER_LOOKUP:
        raise ValueError(f"Invalid minimum_tier '{raw_tier}' on slot '{sid}'.")
    min_tier = _TIER_LOOKUP[raw_tier]

    temporal = TemporalMode(
        str(raw.get("temporal_mode", "IN_FORCE_VERIFIED")).strip().upper()
    )
    res_mech = ResolutionMechanism(
        str(raw.get("resolution", "validated_claim")).strip().lower()
    )

    if res_mech == ResolutionMechanism.DETERMINISTIC_FATF_TRUTH and not raw.get("fatf_metric"):
        raise ValueError(f"Slot '{sid}' uses deterministic_fatf_truth without 'fatf_metric'.")
    if res_mech == ResolutionMechanism.DETERMINISTIC_INDEX_VAULT and (
        not raw.get("index_id") or not raw.get("indicator_id")
    ):
        raise ValueError(
            f"Slot '{sid}' uses deterministic_index_vault without 'index_id' and 'indicator_id'."
        )

    raw_verdicts = raw.get("activate_on_verdicts")
    verdicts = (
        frozenset(SlotVerdict(str(v).strip().upper()) for v in raw_verdicts)
        if raw_verdicts
        else frozenset({SlotVerdict.RESOLVED})
    )

    raw_lenses = raw.get("allowed_lenses") or ()
    allowed_lenses = frozenset(JurisdictionLens(str(v).strip().upper()) for v in raw_lenses)
    raw_sources = raw.get("allowed_source_ids") or ()
    allowed_source_ids = frozenset(str(v).strip().upper() for v in raw_sources)

    return SubjectSlotSpec(
        slot_id=sid,
        description=desc,
        required=required,
        slot_class=slot_class,
        minimum_tier=min_tier,
        temporal_mode=temporal,
        resolution=res_mech,
        fatf_metric=str(raw["fatf_metric"]).strip() if raw.get("fatf_metric") else None,
        sub_criterion=str(raw["sub_criterion"]).strip() if raw.get("sub_criterion") else None,
        index_id=str(raw["index_id"]).strip() if raw.get("index_id") else None,
        indicator_id=str(raw["indicator_id"]).strip() if raw.get("indicator_id") else None,
        trigger_patterns=tuple(str(p) for p in raw.get("trigger_patterns", ())),
        allowed_lenses=allowed_lenses,
        allowed_source_ids=allowed_source_ids,
        depends_on=str(raw["depends_on"]).strip() if raw.get("depends_on") else None,
        activate_on_verdicts=verdicts,
    )


def load_subject_map_yaml(path_or_yaml_text: Path | str) -> SubjectMapSpec:
    """Load and DAG-validate a Subject Map YAML file or raw YAML string."""
    if isinstance(path_or_yaml_text, Path) or (
        "\n" not in path_or_yaml_text and Path(path_or_yaml_text).is_file()
    ):
        raw_text = Path(path_or_yaml_text).read_text(encoding="utf-8")
    else:
        raw_text = str(path_or_yaml_text)

    doc = yaml.safe_load(raw_text)
    if not isinstance(doc, dict):
        raise ValueError("Subject Map YAML root must be a mapping.")

    slots: list[SubjectSlotSpec] = []
    seen_ids: set[str] = set()
    for item in doc.get("must_cover", []) or []:
        parsed = _parse_slot(item, required=True)
        if parsed.slot_id in seen_ids:
            raise ValueError(f"Duplicate slot id '{parsed.slot_id}' in Subject Map.")
        seen_ids.add(parsed.slot_id)
        slots.append(parsed)

    for item in doc.get("may_cover", []) or []:
        parsed = _parse_slot(item, required=False)
        if parsed.slot_id in seen_ids:
            raise ValueError(f"Duplicate slot id '{parsed.slot_id}' in Subject Map.")
        seen_ids.add(parsed.slot_id)
        slots.append(parsed)

    fences: list[MustNotCoverFence] = []
    for raw_f in doc.get("must_not_cover", []) or []:
        fences.append(
            MustNotCoverFence(
                fence_id=str(raw_f["id"]).strip(),
                belongs_to=str(raw_f["belongs_to"]).strip(),
                forbidden_patterns=tuple(str(p) for p in raw_f.get("forbidden_patterns", ())),
            )
        )

    raw_cat = str(
        doc.get("taxonomy_category", SectionTaxonomyCategory.FOUNDATIONAL_CONTROL_BASELINE.value)
    ).strip().upper()
    taxonomy_cat = SectionTaxonomyCategory(raw_cat)

    spec = SubjectMapSpec(
        section_id=str(doc["section_id"]).strip(),
        version=str(doc.get("version", "0.1")),
        title=str(doc["title"]).strip(),
        purpose=str(doc.get("purpose", "")).strip(),
        slots=tuple(slots),
        must_not_cover=tuple(fences),
        taxonomy_category=taxonomy_cat,
        fincen_priority_name=(
            str(doc["fincen_priority_name"]).strip() if doc.get("fincen_priority_name") else None
        ),
        statutory_basis=(
            str(doc["statutory_basis"]).strip() if doc.get("statutory_basis") else None
        ),
    )
    # Force topological DAG validation at load time
    spec.topological_slots()
    return spec
