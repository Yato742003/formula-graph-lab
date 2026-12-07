"""Persistence store facade preserving public exports and Neo4jResearchStore."""

from __future__ import annotations

from app.lineage import LineageCycleError
from app.research_repo.base import ResearchBaseMixin
from app.research_repo.candidate_ops import CandidateOpsMixin
from app.research_repo.compatibility import CompatibilityMixin
from app.research_repo.compiler import CompilerMixin
from app.research_repo.errors import (
    IdempotencyConflictError,
    ParentSpecNotFoundError,
    ProposalGenerationBudgetExceededError,
    ProposalGenerationInProgressError,
    ResearchAuthorizationError,
    ResearchReferenceNotFoundError,
    ResearchStoreError,
    ResearchValidationError,
)
from app.research_repo.evolution import EvolutionMixin
from app.research_repo.lineage import LineageMixin
from app.research_repo.proposals import ProposalsMixin
from app.research_repo.specs import ProblemSpecsMixin

__all__ = [
    "IdempotencyConflictError",
    "LineageCycleError",
    "Neo4jResearchStore",
    "ParentSpecNotFoundError",
    "ProposalGenerationBudgetExceededError",
    "ProposalGenerationInProgressError",
    "ResearchAuthorizationError",
    "ResearchReferenceNotFoundError",
    "ResearchStoreError",
    "ResearchValidationError",
]


class Neo4jResearchStore(
    ProblemSpecsMixin,
    LineageMixin,
    CompatibilityMixin,
    ProposalsMixin,
    CandidateOpsMixin,
    CompilerMixin,
    EvolutionMixin,
    ResearchBaseMixin,
):
    """Atomic research writes scoped strictly to workspace groups."""
