"""Modular FastMCP tool/resource registrations for FormulaGraph Lab."""
from __future__ import annotations

from app.mcp_tools.evidence_tools import register_evidence_tools
from app.mcp_tools.math_tools import register_math_tools

__all__ = ["register_evidence_tools", "register_math_tools"]
