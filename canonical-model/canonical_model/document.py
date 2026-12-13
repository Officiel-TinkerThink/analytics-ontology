"""The document envelope and the roles that references point at.

A CanonicalDocument is one file: it says which version of the model it uses
(``model_version``), then holds any mix of physical catalog, semantic project,
queries, engineering, governance and knowledge objects. Observation records
(eval runs, check results, answers, usage, ranking signals) use the same
envelope but belong in their own file (D-INT-ENVELOPE, D-KN-OBS).
"""
from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from .core import ROLES as _CORE_ROLES, ModelElement
from .dimensional import Warehouse
from .engineering import DataProject
from .governance import (AccessPolicy, DataContract, GlossaryTerm, LineageEdge, Principal, QualityCheck, Snapshot,
                         UserAttribute)
from .governance import UsageStat, _unique
from .knowledge import (AnswerProvenance, CheckResult, CoChangeRule, DisambiguationRule, EvalRun, EvalSet,
                        KpiSanityCheck, MonitoringSignal, RankingPolicy, RankingSignals, ReferenceDocument,
                        SourceRoutingPolicy, StewardshipAnnotation, VerifiedQuery)
from .physical import DataSource
from .semantic import SemanticProject
from .sql import Query

MODEL_VERSION = "4.0.0"
"""Version of the canonical model (classes and meanings), stamped on every
saved file. SemVer rules: ``versioning.py``."""

# Roles are the "interfaces" a reference may point at (Ref -> role). In v3 a
# class declares the roles it plays (``cam_roles``) and inherits its bases'
# roles, so a subclass is accepted wherever its parent is (Liskov) and a new
# class needs no edit here (Open/Closed). ``ROLES`` is the external registry
# (empty: every class declares its own roles, D-INT-ROLES); use
# ``core.plays`` to test and ``core.role_registry`` to list.
ROLES = _CORE_ROLES


class CanonicalDocument(ModelElement):
    """One saved file: the model version it was written for, then any mix of
    physical catalog, semantic projects, queries and governance objects.

    AI fill-in guidance: never edit ``model_version`` by hand; load old files
    through ``versioning.load_document`` so they are migrated first."""

    kind: Literal["canonical_document"] = "canonical_document"
    model_version: str = Field(default=MODEL_VERSION, pattern=r"^\d+\.\d+\.\d+$", description="Version of the canonical model this document uses.")
    content: Literal["definitions", "observations", "mixed"] | None = Field(default=None, description=(
        "What this file holds (D3-17): definitions, observation records, or both. None = not declared."))
    definitions: str | None = Field(default=None, description="Observation files: path of the definitions file they observe.")
    data_sources: tuple[DataSource, ...] = ()
    projects: tuple[SemanticProject, ...] = ()
    queries: tuple[Query, ...] = ()
    principals: tuple[Principal, ...] = ()
    user_attributes: tuple[UserAttribute, ...] = ()
    access_policies: tuple[AccessPolicy, ...] = ()
    glossary: tuple[GlossaryTerm, ...] = ()
    contracts: tuple[DataContract, ...] = ()
    lineage: tuple[LineageEdge, ...] = ()
    snapshots: tuple[Snapshot, ...] = ()
    # Data engineering (ENGINEERING): dimensional warehouses, pipelines and derived artifacts.
    warehouses: tuple[Warehouse, ...] = ()
    data_projects: tuple[DataProject, ...] = ()
    # Knowledge (KNOWLEDGE) definitions.
    disambiguation_rules: tuple[DisambiguationRule, ...] = ()
    quality_checks: tuple[QualityCheck, ...] = ()
    verified_queries: tuple[VerifiedQuery, ...] = ()
    eval_sets: tuple[EvalSet, ...] = ()
    reference_documents: tuple[ReferenceDocument, ...] = ()
    routing_policies: tuple[SourceRoutingPolicy, ...] = ()
    ranking_policies: tuple[RankingPolicy, ...] = ()
    co_change_rules: tuple[CoChangeRule, ...] = ()
    monitoring_signals: tuple[MonitoringSignal, ...] = ()
    sanity_checks: tuple[KpiSanityCheck, ...] = ()
    stewardship_annotations: tuple[StewardshipAnnotation, ...] = ()
    # Observations (KNOWLEDGE, D-KN-OBS): append-only records. Keep them in
    # their own file (a CanonicalDocument holding only these), because they
    # change daily and have their own retention and access (D-INT-ENVELOPE).
    eval_runs: tuple[EvalRun, ...] = ()
    check_results: tuple[CheckResult, ...] = ()
    answers: tuple[AnswerProvenance, ...] = ()
    usage: tuple[UsageStat, ...] = ()
    ranking_signals: tuple[RankingSignals, ...] = ()

    @model_validator(mode="after")
    def _one_annotation_per_target(self) -> "CanonicalDocument":
        _unique((a.target.ref for a in self.stewardship_annotations), "annotation target")
        obs = self.observation_collections()
        defs = [f for f in type(self).model_fields if f not in OBSERVATION_COLLECTIONS and f not in _ENVELOPE_FIELDS
                and getattr(self, f)]
        if self.content == "definitions" and obs:
            raise ValueError(f"a definitions file holds observation records: {list(obs)}")
        if self.content == "observations" and defs:
            raise ValueError(f"an observations file holds definitions: {defs}")
        if self.definitions is not None and self.content != "observations":
            raise ValueError("definitions (a path) is for observation files (content: observations)")
        return self

    def observation_collections(self) -> tuple[str, ...]:
        """Names of the observation collections this document fills."""
        return tuple(f for f in OBSERVATION_COLLECTIONS if getattr(self, f))


OBSERVATION_COLLECTIONS = ("eval_runs", "check_results", "answers", "usage", "ranking_signals")
_ENVELOPE_FIELDS = ("kind", "id", "extensions", "model_version", "content", "definitions")
