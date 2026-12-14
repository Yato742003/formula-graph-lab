from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.sync_openapi_types import (  # noqa: E402
    OPENAPI_OUTPUT_PATH,
    TS_OUTPUT_PATH,
    render_openapi_json,
    render_typescript_types,
)

from app.auth import ServiceActor  # noqa: E402
from app.models import ContractReviewCreateRequest, ReviewedFormulaContract  # noqa: E402
from app.routers.evidence import make_contract_review  # noqa: E402


def test_generated_openapi_and_ts_types_are_up_to_date() -> None:
    assert OPENAPI_OUTPUT_PATH.is_file(), (
        f"Missing {OPENAPI_OUTPUT_PATH}. Run `python scripts/sync_openapi_types.py`."
    )
    assert TS_OUTPUT_PATH.is_file(), (
        f"Missing {TS_OUTPUT_PATH}. Run `python scripts/sync_openapi_types.py`."
    )
    assert OPENAPI_OUTPUT_PATH.read_text(encoding="utf-8") == render_openapi_json(), (
        "services/graph-api/openapi.json is out of sync with app.main:app. "
        "Run `python scripts/sync_openapi_types.py`."
    )
    assert TS_OUTPUT_PATH.read_text(encoding="utf-8") == render_typescript_types(), (
        "lib/generated/graph-api-types.ts is out of sync with app.main:app. "
        "Run `python scripts/sync_openapi_types.py`."
    )


def test_reviewed_formula_contract_feature_output_domain_round_trip() -> None:
    fn_contract = ReviewedFormulaContract(
        name="phi",
        category="function",
        shape=[64],
        feature_rank=16,
        feature_output_domain="strictly_positive_real",
        domain="real",
    )
    assert fn_contract.model_dump(mode="json")["feature_output_domain"] == "strictly_positive_real"

    scalar_contract = ReviewedFormulaContract(name="x", category="scalar", shape=[])
    assert "feature_output_domain" not in scalar_contract.model_dump(mode="json")

    actor = ServiceActor(actor_id="human-1", role="researcher")
    body = ContractReviewCreateRequest(
        workspace_id="ws-1",
        equation_uuid=str(uuid4()),
        symbol_name="phi",
        decision="accepted",
        reviewed_contract=fn_contract,
        evidence=["source-anchor:S2.E1"],
    )
    review = make_contract_review(body, actor)
    assert review.reviewed_contract is not None
    assert review.reviewed_contract.feature_output_domain == "strictly_positive_real"

    with pytest.raises(ValidationError, match="positive output"):
        ReviewedFormulaContract(
            name="phi",
            category="function",
            shape=[64],
            feature_rank=16,
            domain="real",
        )
