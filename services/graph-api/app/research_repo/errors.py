"""Research store domain exceptions."""

from __future__ import annotations


class ResearchStoreError(Exception):
    """Base exception for research store operations."""


class IdempotencyConflictError(ResearchStoreError):
    """Idempotency key reused with altered intent."""


class ParentSpecNotFoundError(ResearchStoreError):
    """Parent spec not found in this workspace."""


class ResearchReferenceNotFoundError(ResearchStoreError):
    """A requested source-backed reference is absent from this workspace."""


class ResearchValidationError(ResearchStoreError):
    """A request attempts an unsupported or unsafe research state transition."""


class ResearchAuthorizationError(ResearchStoreError):
    """An authenticated caller is not authorized for a research action."""


class ProposalGenerationBudgetExceededError(ResearchStoreError):
    """Workspace's UTC-day proposal-generation reservation budget is exhausted."""


class ProposalGenerationInProgressError(ResearchStoreError):
    """The key already reserved provider work and must not be invoked again."""

