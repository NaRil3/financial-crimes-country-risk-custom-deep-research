"""
FinCEN AML/CFT National Priorities Clean-Room Report Taxonomy Registry (`UD-017`, `LD-014`).

Maps the open-source Country Risk Report section suite to:
  - 2 Foundational AML/CFT Control Baseline sections (`FIU & Supervision`, `Beneficial Ownership`)
  - 8 Statutory FinCEN AML/CFT National Priorities (`31 U.S.C. § 5318(h)(4)(A)` / AMLA § 6101)
"""

from __future__ import annotations

from pathlib import Path

from fincrime_research.specs.subject_map import (
    SectionTaxonomyCategory,
    SubjectMapSpec,
    load_subject_map_yaml,
)

FOUNDATIONAL_BASELINE_SECTION_IDS: tuple[str, ...] = (
    "fiu_and_aml_supervision",
    "beneficial_ownership_and_transparency",
)

# Canonical 8 statutory FinCEN AML/CFT National Priorities (31 U.S.C. § 5318(h)(4)(A), June 30, 2021)
FINCEN_NATIONAL_PRIORITY_SECTION_IDS: tuple[str, ...] = (
    "fincen_corruption",
    "fincen_cybercrime_and_virtual_assets",
    "fincen_terrorist_financing",
    "fincen_fraud",
    "fincen_transnational_criminal_organizations",
    "fincen_drug_trafficking_organizations",
    "fincen_human_trafficking_and_smuggling",
    "fincen_proliferation_financing",
)

FULL_REPORT_SECTION_IDS: tuple[str, ...] = (
    FOUNDATIONAL_BASELINE_SECTION_IDS + FINCEN_NATIONAL_PRIORITY_SECTION_IDS
)


def default_specs_dir() -> Path:
    """Resolve the repository `config/specs/` directory relative to the installed source layout."""
    return Path(__file__).resolve().parents[3] / "config" / "specs"


def resolve_section_spec_path(section_id_or_path: str | Path, specs_dir: Path | None = None) -> Path:
    direct = Path(section_id_or_path)
    if direct.is_file():
        return direct
    base = specs_dir or default_specs_dir()
    candidate = base / f"{section_id_or_path}.yaml"
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(
        f"Section spec '{section_id_or_path}' not found directly or under {base}"
    )


def load_taxonomy_specs(
    specs_dir: Path | None = None,
    *,
    include_baselines: bool = True,
    include_fincen_priorities: bool = True,
) -> tuple[SubjectMapSpec, ...]:
    """Load the ordered FinCEN National Priorities & Control Baseline Subject Map suite."""
    base = specs_dir or default_specs_dir()
    target_ids: list[str] = []
    if include_baselines:
        target_ids.extend(FOUNDATIONAL_BASELINE_SECTION_IDS)
    if include_fincen_priorities:
        target_ids.extend(FINCEN_NATIONAL_PRIORITY_SECTION_IDS)

    loaded = tuple(load_subject_map_yaml(base / f"{sid}.yaml") for sid in target_ids)
    for spec in loaded:
        if spec.section_id in FINCEN_NATIONAL_PRIORITY_SECTION_IDS:
            if spec.taxonomy_category != SectionTaxonomyCategory.FINCEN_NATIONAL_PRIORITY:
                raise ValueError(
                    f"FinCEN Priority spec '{spec.section_id}' must declare "
                    "taxonomy_category: FINCEN_NATIONAL_PRIORITY."
                )
    return loaded
