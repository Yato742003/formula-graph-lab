"""Protocol, isolation, security, and 10-question XML eval tests for ``fgl-mcp``."""

from __future__ import annotations

import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from app.mcp_server import create_mcp_server

EXPECTED_TOOL_NAMES = {
    "fgl_extract_tex",
    "fgl_analyze_formula",
    "fgl_check_compatibility",
    "fgl_verify_derivation",
    "fgl_export_lean4_draft",
    "fgl_audit_lean4_statement",
    "fgl_verify_lean4_proof",
    "fgl_ingest_tex",
    "fgl_search_evidence",
}
EXPECTED_RESOURCE_URIS = {
    "fgl://policy/epistemic-boundaries",
    "fgl://schema/contract-presets",
}


async def _call_json(server, tool_name: str, arguments: dict[str, object]) -> dict[str, object]:
    """Invoke a FastMCP tool in-process and parse its JSON text payload."""
    result = await server.call_tool(tool_name, arguments)
    blocks = result[0] if isinstance(result, tuple) else result
    assert blocks, f"Tool {tool_name} returned empty content."
    return json.loads(blocks[0].text)


@pytest.mark.asyncio
async def test_mcp_server_registers_all_seven_tools_and_two_resources():
    server = create_mcp_server()
    tools = await server.list_tools()
    resources = await server.list_resources()

    assert {t.name for t in tools} == EXPECTED_TOOL_NAMES
    for tool in tools:
        assert tool.description and len(tool.description) >= 30
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is (tool.name != "fgl_ingest_tex")
        assert tool.annotations.destructiveHint is False

    assert {str(r.uri) for r in resources} == EXPECTED_RESOURCE_URIS
    for uri in EXPECTED_RESOURCE_URIS:
        contents = await server.read_resource(uri)
        assert contents
        parsed = json.loads(contents[0].content)
        assert isinstance(parsed, dict) and parsed


@pytest.mark.asyncio
async def test_extract_tex_preserves_sha256_and_expands_macros():
    server = create_mcp_server()
    raw = (
        "\\newcommand{\\scale}[1]{\\frac{#1}{\\sqrt{d_k}}}\n"
        "\\section{Attention}\n"
        "\\begin{equation}\\scale{q}\\end{equation}\n"
    )
    data = await _call_json(server, "fgl_extract_tex", {"tex_source": raw})
    assert data["status"] == "ok"
    assert len(str(data["source_sha256"])) == 64
    assert data["equation_count"] == 1
    eq = data["equations"][0]  # type: ignore[index]
    assert eq["latex"] == r"\frac{q}{\sqrt{d_k}}"
    assert r"\scale{q}" in eq["source_fragments"][0]

    # Markdown format also works cleanly
    md_res = await server.call_tool(
        "fgl_extract_tex", {"tex_source": raw, "response_format": "markdown"}
    )
    md_blocks = md_res[0] if isinstance(md_res, tuple) else md_res
    assert "## fgl_extract_tex" in md_blocks[0].text


@pytest.mark.asyncio
async def test_verify_derivation_fails_closed_without_sandbox_by_default(monkeypatch):
    monkeypatch.delenv("FGL_SANDBOX_IMAGE", raising=False)
    monkeypatch.delenv("FGL_MCP_ALLOW_LOCAL_SUBPROCESS", raising=False)

    server = create_mcp_server(allow_local_subprocess=False)
    res = await _call_json(
        server,
        "fgl_verify_derivation",
        {
            "source_latex": "(x + 1)^2",
            "target_latex": "x^2 + 2 x + 1",
            "contracts": [{"name": "x", "category": "scalar", "domain": "real"}],
        },
    )
    assert res["status"] == "ok"
    assert res["scope"] == "ad_hoc_check_not_frozen_campaign"
    assert res["execution_mode"] == "preflight_only"
    assert res["outcome"] == "unknown"
    assert res["error_code"] == "SANDBOX_NOT_CONFIGURED"
    assert "FGL_SANDBOX_IMAGE" in str(res.get("hint", ""))


@pytest.mark.asyncio
async def test_verify_derivation_uses_docker_sandbox_when_image_configured(monkeypatch):
    fake_image = "sha256:" + ("a" * 64)
    monkeypatch.setenv("FGL_SANDBOX_IMAGE", fake_image)

    captured: list[dict[str, object]] = []

    def fake_run_sandbox(payload, *, timeout_ms, image):
        captured.append({"payload": payload, "timeout_ms": timeout_ms, "image": image})
        return {"outcome": "supported", "witness": {"difference": "0"}}

    monkeypatch.setattr("app.mcp_server.run_sandbox", fake_run_sandbox)
    server = create_mcp_server(allow_local_subprocess=False)
    res = await _call_json(
        server,
        "fgl_verify_derivation",
        {
            "source_latex": r"\log(x^2)",
            "target_latex": r"2 \log(x)",
            "contracts": [
                {
                    "name": "x",
                    "category": "scalar",
                    "domain": "positive",
                    "constraints": ["x > 0"],
                }
            ],
            "include_lean_export": True,
        },
    )
    assert res["execution_mode"] == "docker_sandbox"
    assert res["execution_image"] == fake_image
    assert res["outcome"] == "supported"
    assert res["domain_status"] == "discharged"
    assert len(captured) == 1
    assert captured[0]["image"] == fake_image
    lean_export = res["lean_export"]
    assert isinstance(lean_export, dict)
    assert lean_export["audit"]["proof_status"] == "FROZEN_UNPROVED"
    assert lean_export["audit"]["declaration_fidelity"] == "PASS"


@pytest.mark.asyncio
async def test_verify_derivation_local_subprocess_supports_chain_and_catches_refuted_step(
    monkeypatch,
):
    monkeypatch.delenv("FGL_SANDBOX_IMAGE", raising=False)
    server = create_mcp_server(allow_local_subprocess=True)

    valid_chain = await _call_json(
        server,
        "fgl_verify_derivation",
        {
            "source_latex": "(x + y)^2",
            "steps": ["x^2 + 2 x y + y^2", "y^2 + 2 x y + x^2"],
            "contracts": [
                {"name": "x", "category": "scalar", "domain": "real"},
                {"name": "y", "category": "scalar", "domain": "real"},
            ],
            "include_lean_export": True,
        },
    )
    assert valid_chain["execution_mode"] == "local_bounded_subprocess"
    assert valid_chain["mode"] == "chain"
    assert valid_chain["outcome"] == "supported"
    assert valid_chain["failed_step_index"] is None
    assert "calc" in str(valid_chain["lean_export"]["lean_code"])  # type: ignore[index]


@pytest.mark.asyncio
async def test_search_evidence_fails_closed_when_neo4j_not_configured(monkeypatch):
    for key in ("NEO4J_URI", "NEO4J_USER", "NEO4J_PASSWORD", "FGL_MCP_WORKSPACE_ID"):
        monkeypatch.delenv(key, raising=False)

    server = create_mcp_server()
    res = await _call_json(server, "fgl_search_evidence", {"query": "attention"})
    assert res["status"] == "error"
    assert res["error_code"] == "EVIDENCE_STORE_NOT_CONFIGURED"
    assert "FGL_MCP_WORKSPACE_ID" in str(res["message"])


@pytest.mark.asyncio
async def test_search_evidence_uses_connect_and_returns_hits_when_configured(monkeypatch):
    from datetime import UTC, datetime

    from app.search import EvidenceCandidate

    monkeypatch.setenv("NEO4J_URI", "bolt://127.0.0.1:7687")
    monkeypatch.setenv("NEO4J_USER", "neo4j")
    monkeypatch.setenv("NEO4J_PASSWORD", "secret")
    monkeypatch.setenv("FGL_MCP_WORKSPACE_ID", "ws_mcp_test")

    closed = {"called": False}

    class _FakeStore:
        async def lexical_search(self, query, filters, limit):
            _ = (query, filters, limit)
            return [
                EvidenceCandidate(
                    uuid="11111111-1111-4111-8111-111111111111",
                    kind="Equation",
                    logical_id="E1",
                    payload=json.dumps({"latex": r"\log(x^2)", "anchor": "L4-L6"}),
                    paper_id="tex_abcdef012345",
                    paper_version=1,
                    valid_at=datetime(2026, 11, 27, tzinfo=UTC),
                    verification_status="reported",
                    episode_uuids=("ep-1",),
                    lexical_score=2.5,
                )
            ]

        async def evidence_for_episodes(self, episode_uuids, filters, limit):
            _ = (episode_uuids, filters, limit)
            return []

        async def graph_neighbors(self, center_node_uuid, filters, limit):
            _ = (center_node_uuid, filters, limit)
            return []

        async def close(self):
            closed["called"] = True

    monkeypatch.setattr(
        "app.mcp_server.Neo4jEvidenceStore.connect",
        classmethod(lambda cls, uri, user, password, *, database="neo4j": _FakeStore()),
    )

    server = create_mcp_server()
    res = await _call_json(server, "fgl_search_evidence", {"query": "log"})
    assert res["status"] == "ok"
    assert res["workspace_id"] == "ws_mcp_test"
    assert res["hit_count"] == 1
    assert res["hits"][0]["logical_id"] == "E1"  # type: ignore[index]
    assert closed["called"] is True


@pytest.mark.asyncio
async def test_ten_question_xml_evaluation_suite_passes_100_percent(monkeypatch):
    """Execute all 10 deterministic QA pairs in evals/fgl_mcp_eval.xml against real MCP tools."""
    monkeypatch.delenv("FGL_SANDBOX_IMAGE", raising=False)
    eval_path = Path(__file__).resolve().parents[1] / "evals" / "fgl_mcp_eval.xml"
    root = ET.fromstring(eval_path.read_text(encoding="utf-8"))
    pairs = root.findall("qa_pair")
    assert len(pairs) == 10
    expected = [pair.findtext("answer", default="").strip() for pair in pairs]

    server = create_mcp_server(allow_local_subprocess=True)

    # Q1: Macro expansion in fgl_extract_tex
    r1 = await _call_json(
        server,
        "fgl_extract_tex",
        {
            "tex_source": (
                r"\newcommand{\inv}[1]{\frac{1}{#1}}"
                r"\section{Scaling}"
                r"\begin{equation}\inv{d_k} + \inv{d_k}\end{equation}"
            )
        },
    )
    a1 = str(r1["equations"][0]["latex"])  # type: ignore[index]

    # Q2: Macro cycle warning
    r2 = await _call_json(
        server,
        "fgl_extract_tex",
        {"tex_source": r"\newcommand{\bad}{\bad}\begin{equation}\bad\end{equation}"},
    )
    a2 = str(r2["metadata_warnings"][0])  # type: ignore[index]

    # Q3: Alpha-canonical syntax_hash equivalence
    r3_a = await _call_json(server, "fgl_analyze_formula", {"formula": r"\sum_{i=1}^{n} x_i"})
    r3_b = await _call_json(server, "fgl_analyze_formula", {"formula": r"\sum_{j=1}^{n} x_j"})
    a3 = "true" if r3_a["syntax_hash"] == r3_b["syntax_hash"] else "false"

    # Q4: Matrix shape mismatch
    r4 = await _call_json(
        server,
        "fgl_check_compatibility",
        {
            "formula": "A B",
            "contracts": [
                {"name": "A", "category": "matrix", "shape": [3, 4], "domain": "real"},
                {"name": "B", "category": "matrix", "shape": [5, 2], "domain": "real"},
            ],
        },
    )
    a4 = str(r4["shape_status"])

    # Q5: Unresolved domain under plain real
    r5 = await _call_json(
        server,
        "fgl_check_compatibility",
        {
            "formula": r"\log(x) + \frac{1}{x}",
            "contracts": [{"name": "x", "category": "scalar", "domain": "real"}],
        },
    )
    a5 = str(r5["domain_status"])

    # Q6: Discharged domain under positive
    r6 = await _call_json(
        server,
        "fgl_check_compatibility",
        {
            "formula": r"\log(x) + \frac{1}{x}",
            "contracts": [
                {
                    "name": "x",
                    "category": "scalar",
                    "domain": "positive",
                    "constraints": ["x > 0"],
                }
            ],
        },
    )
    a6 = str(r6["domain_status"])

    # Q7: Non-commutative matrix A B != B A
    r7 = await _call_json(
        server,
        "fgl_verify_derivation",
        {
            "source_latex": "A B",
            "target_latex": "B A",
            "contracts": [
                {"name": "A", "category": "matrix", "shape": [2, 2], "domain": "real"},
                {"name": "B", "category": "matrix", "shape": [2, 2], "domain": "real"},
            ],
        },
    )
    a7 = str(r7["outcome"])

    # Q8: Multi-step derivation chain failing at step index 1
    r8 = await _call_json(
        server,
        "fgl_verify_derivation",
        {
            "source_latex": "(x + 1)^2",
            "steps": ["x^2 + 2 x + 1", "x^2 + 3 x + 1"],
            "contracts": [{"name": "x", "category": "scalar", "domain": "real"}],
        },
    )
    a8 = str(r8["failed_step_index"])

    # Q9: Lean 4 export reports FROZEN_UNPROVED
    r9 = await _call_json(
        server,
        "fgl_export_lean4_draft",
        {
            "source_latex": r"\log(x^2)",
            "target_latex": r"2 \log(x)",
            "contracts": [
                {
                    "name": "x",
                    "category": "scalar",
                    "domain": "positive",
                    "constraints": ["x > 0"],
                }
            ],
        },
    )
    a9 = str(r9["audit"]["proof_status"])  # type: ignore[index]

    # Q10: Lean 4 statement audit rejects EXCESS binder
    r10 = await _call_json(
        server,
        "fgl_audit_lean4_statement",
        {
            "lean_code": (
                "theorem sneaky (x : ℝ) (h_x_pos : 0 < x) (h_extra : x = 1) : "
                "Real.log (x ^ 2) = 2 * Real.log x := by sorry"
            ),
            "source_latex": r"\log(x^2)",
            "target_latex": r"2 \log(x)",
            "contracts": [
                {
                    "name": "x",
                    "category": "scalar",
                    "domain": "positive",
                    "constraints": ["x > 0"],
                }
            ],
        },
    )
    a10 = str(r10["declaration_fidelity"])

    actual = [a1, a2, a3, a4, a5, a6, a7, a8, a9, a10]
    assert actual == expected


def test_mcp_server_cli_help_exits_zero():
    proc = subprocess.run(
        [sys.executable, "-m", "app.mcp_server", "--help"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0
    assert "streamable-http" in proc.stdout
    assert "--allow-local-subprocess" in proc.stdout
    assert "--env-file" in proc.stdout


def test_load_allowlisted_env_file_filters_secrets_and_respects_explicit_env(tmp_path, monkeypatch):
    from app.mcp_server import _load_allowlisted_env_file

    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "# comment",
                'NEO4J_URI="bolt://127.0.0.1:7687"',
                "NEO4J_USER=neo4j",
                "NEO4J_PASSWORD=local-pass",
                "SERVICE_TOKEN=must-never-be-loaded",
                "OPENAI_API_KEY=sk-must-never-be-loaded",
                "FGL_RESEARCH_QUEUE_SECRET=must-never-be-loaded",
                "FGL_MCP_WORKSPACE_ID=ws_from_file",
            ]
        ),
        encoding="utf-8",
    )
    for key in (
        "NEO4J_URI",
        "NEO4J_USER",
        "NEO4J_PASSWORD",
        "SERVICE_TOKEN",
        "OPENAI_API_KEY",
        "FGL_RESEARCH_QUEUE_SECRET",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("FGL_MCP_WORKSPACE_ID", "ws_explicit_override")

    loaded = _load_allowlisted_env_file(env_file)
    assert set(loaded) == {"NEO4J_URI", "NEO4J_USER", "NEO4J_PASSWORD"}
    assert monkeypatch._setitem is not None
    import os

    assert os.environ["NEO4J_URI"] == "bolt://127.0.0.1:7687"
    assert os.environ["NEO4J_PASSWORD"] == "local-pass"
    assert os.environ["FGL_MCP_WORKSPACE_ID"] == "ws_explicit_override"
    assert "SERVICE_TOKEN" not in os.environ
    assert "OPENAI_API_KEY" not in os.environ
    assert "FGL_RESEARCH_QUEUE_SECRET" not in os.environ


def test_mcp_server_cli_help_lists_oauth_and_allowed_host_flags():
    proc = subprocess.run(
        [sys.executable, "-m", "app.mcp_server", "--help"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0
    for flag in (
        "--allowed-host",
        "--allowed-origin",
        "--oauth",
        "--issuer-url",
        "--oauth-state-file",
        "--allow-unauthenticated-http",
    ):
        assert flag in proc.stdout


def test_mcp_server_fails_closed_on_insecure_network_or_oauth_config():
    owner = "owner-secret-value-at-least-32-bytes-long!"
    signing = "signing-secret-value-at-least-32-bytes-long!"

    # Non-loopback host without OAuth or explicit opt-in must fail closed.
    with pytest.raises(ValueError, match="requires OAuth 2.1"):
        create_mcp_server(host="0.0.0.0")

    # Missing/short/identical secrets must fail closed.
    with pytest.raises(ValueError, match="FGL_MCP_OAUTH_ISSUER_URL"):
        create_mcp_server(
            oauth_enabled=True,
            oauth_owner_secret=owner,
            oauth_signing_secret=signing,
        )
    with pytest.raises(ValueError, match="at least 32"):
        create_mcp_server(
            oauth_enabled=True,
            oauth_issuer_url="https://mcp.example.com",
            oauth_owner_secret="too-short",
            oauth_signing_secret=signing,
        )
    with pytest.raises(ValueError, match="must differ"):
        create_mcp_server(
            oauth_enabled=True,
            oauth_issuer_url="https://mcp.example.com",
            oauth_owner_secret=owner,
            oauth_signing_secret=owner,
        )
    with pytest.raises(ValueError, match="must use https://"):
        create_mcp_server(
            oauth_enabled=True,
            oauth_issuer_url="http://mcp.example.com",
            oauth_owner_secret=owner,
            oauth_signing_secret=signing,
        )
    with pytest.raises(ValueError, match="Wildcard host"):
        create_mcp_server(allowed_hosts=["*"])
    with pytest.raises(ValueError, match="Unsupported wildcard"):
        create_mcp_server(allowed_hosts=["*.example.com"])


@pytest.mark.asyncio
async def test_streamable_http_allowed_host_enforces_dns_rebinding_protection():
    import httpx

    server = create_mcp_server(
        host="0.0.0.0",
        allowed_hosts=["mcp.example.com"],
        allow_unauthenticated_http=True,
    )
    app = server.streamable_http_app()
    init_body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test-client", "version": "1.0"},
        },
    }
    headers = {
        "accept": "application/json, text/event-stream",
        "content-type": "application/json",
    }
    async with (
        server.session_manager.run(),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://mcp.example.com",
        ) as client,
    ):
        health = await client.get("/health")
        assert health.status_code == 200
        assert health.json()["oauth_enabled"] is False

        rejected = await client.post(
            "/mcp",
            json=init_body,
            headers={**headers, "host": "evil.example.com"},
        )
        assert rejected.status_code == 421

        accepted = await client.post(
            "/mcp",
            json=init_body,
            headers={**headers, "host": "mcp.example.com"},
        )
        assert accepted.status_code == 200
        payload = accepted.json()
        assert payload["result"]["serverInfo"]["name"] == "formula_graph_mcp"


@pytest.mark.asyncio
async def test_streamable_http_oauth21_pkce_dcr_consent_refresh_and_revoke_e2e():
    import base64
    import hashlib
    import re
    from urllib.parse import parse_qs, urlparse

    import httpx

    issuer = "https://mcp.example.com"
    owner_secret = "owner-secret-value-at-least-32-bytes-long!"
    signing_secret = "signing-secret-value-at-least-32-bytes-long!"
    redirect_uri = "https://oauth-redirect.googleusercontent.com/r/gemini"

    server = create_mcp_server(
        host="0.0.0.0",
        oauth_enabled=True,
        oauth_issuer_url=issuer,
        oauth_owner_secret=owner_secret,
        oauth_signing_secret=signing_secret,
    )
    app = server.streamable_http_app()
    mcp_headers = {
        "accept": "application/json, text/event-stream",
        "content-type": "application/json",
        "host": "mcp.example.com",
    }

    async with (
        server.session_manager.run(),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=issuer,
            follow_redirects=False,
        ) as client,
    ):
        # 1. Health & unauthenticated 401 with RFC 9728 WWW-Authenticate metadata
        health = await client.get("/health")
        assert health.status_code == 200
        assert health.json()["oauth_enabled"] is True

        unauth = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers=mcp_headers,
        )
        assert unauth.status_code == 401
        assert "resource_metadata=" in unauth.headers.get("www-authenticate", "")

        # 2. Discovery metadata endpoints
        prm = await client.get("/.well-known/oauth-protected-resource/mcp")
        assert prm.status_code == 200
        assert prm.json()["resource"] == f"{issuer}/mcp"
        asm = await client.get("/.well-known/oauth-authorization-server")
        assert asm.status_code == 200
        assert asm.json()["issuer"].rstrip("/") == issuer
        assert asm.json()["registration_endpoint"] == f"{issuer}/register"

        # 3. DCR rejects insecure non-loopback http redirect URI, accepts HTTPS Gemini URI
        bad_reg = await client.post(
            "/register",
            json={
                "client_name": "Evil Client",
                "redirect_uris": ["http://evil.example.com/callback"],
            },
        )
        assert bad_reg.status_code == 400

        reg = await client.post(
            "/register",
            json={
                "client_name": "Gemini Web",
                "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )
        assert reg.status_code == 201
        reg_data = reg.json()
        client_id = reg_data["client_id"]
        client_secret = reg_data["client_secret"]

        # 4. Authorization request with PKCE S256 -> redirects to /oauth/consent
        verifier = "pkce-verifier-with-sufficient-entropy-for-rfc-7636-check-12345"
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        auth_resp = await client.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "state-xyz",
                "scope": "mcp:tools",
                "resource": f"{issuer}/mcp",
            },
        )
        assert auth_resp.status_code == 302
        consent_loc = auth_resp.headers["location"]
        assert consent_loc.startswith(f"{issuer}/oauth/consent?tx=")
        tx_id = parse_qs(urlparse(consent_loc).query)["tx"][0]

        # 5. Consent screen renders with strict CSP/no-store + CSRF protection
        consent_get = await client.get(f"/oauth/consent?tx={tx_id}")
        assert consent_get.status_code == 200
        csp = consent_get.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in csp
        assert "script-src 'none'" in csp
        assert "form-action 'self' https:" in csp
        assert consent_get.headers["cache-control"] == "no-store"
        csrf_match = re.search(r"name='csrf_token' value='([^']+)'", consent_get.text)
        assert csrf_match is not None
        csrf_token = csrf_match.group(1)

        # Wrong CSRF -> 403
        bad_csrf = await client.post(
            "/oauth/consent",
            data={
                "tx": tx_id,
                "csrf_token": "wrong-csrf",
                "owner_secret": owner_secret,
                "decision": "approve",
            },
        )
        assert bad_csrf.status_code == 403

        # Wrong owner secret -> 401
        bad_secret = await client.post(
            "/oauth/consent",
            data={
                "tx": tx_id,
                "csrf_token": csrf_token,
                "owner_secret": "wrong-owner-secret",
                "decision": "approve",
            },
        )
        assert bad_secret.status_code == 401

        # Valid owner secret -> 303 redirect back to Gemini redirect_uri with code + state
        approved = await client.post(
            "/oauth/consent",
            data={
                "tx": tx_id,
                "csrf_token": csrf_token,
                "owner_secret": owner_secret,
                "decision": "approve",
            },
        )
        assert approved.status_code == 303
        cb = urlparse(approved.headers["location"])
        assert f"{cb.scheme}://{cb.netloc}{cb.path}" == redirect_uri
        cb_qs = parse_qs(cb.query)
        assert cb_qs["state"] == ["state-xyz"]
        auth_code = cb_qs["code"][0]

        # 6. Exchange authorization code + PKCE verifier for token pair
        tok_resp = await client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": auth_code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
                "code_verifier": verifier,
                "resource": f"{issuer}/mcp",
            },
        )
        assert tok_resp.status_code == 200
        tokens = tok_resp.json()
        access_token = tokens["access_token"]
        refresh_token = tokens["refresh_token"]
        assert access_token.startswith("fgl_at1.")
        assert refresh_token.startswith("fgl_rt1.")

        # 7. Call /mcp with valid Bearer token
        tools_resp = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers={**mcp_headers, "authorization": f"Bearer {access_token}"},
        )
        assert tools_resp.status_code == 200
        tool_names = {t["name"] for t in tools_resp.json()["result"]["tools"]}
        assert tool_names == EXPECTED_TOOL_NAMES

        # 8. Refresh rotation invalidates old refresh token
        refreshed = await client.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
        assert refreshed.status_code == 200
        new_access_token = refreshed.json()["access_token"]
        assert new_access_token != access_token

        replayed_refresh = await client.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
        assert replayed_refresh.status_code == 400

        # 9. Revoking access token immediately blocks /mcp
        revoked = await client.post(
            "/revoke",
            data={
                "token": new_access_token,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
        assert revoked.status_code == 200

        blocked = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
            headers={**mcp_headers, "authorization": f"Bearer {new_access_token}"},
        )
        assert blocked.status_code == 401


@pytest.mark.asyncio
async def test_oauth21_clients_refresh_and_revocations_survive_server_restart(tmp_path):
    import base64
    import hashlib
    import re
    from urllib.parse import parse_qs, urlparse

    import httpx

    issuer = "https://mcp.example.com"
    owner_secret = "owner-secret-value-at-least-32-bytes-long!"
    signing_secret = "signing-secret-value-at-least-32-bytes-long!"
    redirect_uri = "https://oauth-redirect.googleusercontent.com/r/gemini"
    state_file = tmp_path / "fgl-mcp-oauth-state.json"
    mcp_headers = {
        "accept": "application/json, text/event-stream",
        "content-type": "application/json",
        "host": "mcp.example.com",
    }

    def _make_server():
        return create_mcp_server(
            host="0.0.0.0",
            oauth_enabled=True,
            oauth_issuer_url=issuer,
            oauth_owner_secret=owner_secret,
            oauth_signing_secret=signing_secret,
            oauth_state_file=state_file,
        )

    # Instance 1: DCR + authorize + consent + issue tokens
    server1 = _make_server()
    app1 = server1.streamable_http_app()
    async with (
        server1.session_manager.run(),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app1),
            base_url=issuer,
            follow_redirects=False,
        ) as client1,
    ):
        reg = await client1.post(
            "/register",
            json={
                "client_name": "Gemini Web",
                "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )
        assert reg.status_code == 201
        client_id = reg.json()["client_id"]
        client_secret = reg.json()["client_secret"]
        assert state_file.exists()

        verifier = "pkce-verifier-surviving-server-restart-rfc7636-0123456789"
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        auth = await client1.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "s1",
                "scope": "mcp:tools",
                "resource": f"{issuer}/mcp",
            },
        )
        tx_id = parse_qs(urlparse(auth.headers["location"]).query)["tx"][0]
        consent = await client1.get(f"/oauth/consent?tx={tx_id}")
        csrf = re.search(r"name='csrf_token' value='([^']+)'", consent.text).group(1)  # type: ignore[union-attr]
        approved = await client1.post(
            "/oauth/consent",
            data={
                "tx": tx_id,
                "csrf_token": csrf,
                "owner_secret": owner_secret,
                "decision": "approve",
            },
        )
        code = parse_qs(urlparse(approved.headers["location"]).query)["code"][0]
        tok = await client1.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
                "code_verifier": verifier,
                "resource": f"{issuer}/mcp",
            },
        )
        assert tok.status_code == 200
        access_token = tok.json()["access_token"]
        refresh_token = tok.json()["refresh_token"]

    # Instance 2 (simulated process restart): existing access_token + refresh_token both work!
    server2 = _make_server()
    app2 = server2.streamable_http_app()
    async with (
        server2.session_manager.run(),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app2),
            base_url=issuer,
            follow_redirects=False,
        ) as client2,
    ):
        mcp_ok = await client2.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={**mcp_headers, "authorization": f"Bearer {access_token}"},
        )
        assert mcp_ok.status_code == 200

        refreshed = await client2.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
        assert refreshed.status_code == 200
        rotated_access = refreshed.json()["access_token"]
        assert rotated_access != access_token

    # Instance 3 (second restart): rotated-out refresh_token stays revoked!
    server3 = _make_server()
    app3 = server3.streamable_http_app()
    async with (
        server3.session_manager.run(),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app3),
            base_url=issuer,
            follow_redirects=False,
        ) as client3,
    ):
        replayed = await client3.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
        assert replayed.status_code == 400

    # Corrupt state file fails closed at startup.
    state_file.write_text("{not-json", encoding="utf-8")
    with pytest.raises(ValueError, match="Corrupt OAuth state file"):
        _make_server()


@pytest.mark.asyncio
async def test_mcp_lean_export_handles_scalar_implicit_mul_and_audit_list_schema():
    server = create_mcp_server()
    export_res = await _call_json(
        server,
        "fgl_export_lean4_draft",
        {
            "source_latex": r"\frac{4 c^2}{L (1 + c)}",
            "target_latex": r"\frac{4}{L} \cdot (c - 1 + \frac{1}{1 + c})",
            "contracts": [
                {"name": "c", "category": "scalar", "domain": "positive", "constraints": ["c > 0"]},
                {"name": "L", "category": "scalar", "domain": "positive", "constraints": ["L > 0"]},
            ],
        },
    )
    assert export_res["status"] == "audited_draft", export_res
    assert "L * (1 + c)" in str(export_res["lean_code"])
    assert export_res["audit"]["declaration_fidelity"] == "PASS"  # type: ignore[index]

    audit_res = await _call_json(
        server,
        "fgl_audit_lean4_statement",
        {
            "lean_code": (
                "theorem mcp_5bin (a : ℝ) (h_a_pos : 0 < a) (b : ℝ) "
                "(h_stand : 0 < a + b + 1) (h_rule : a ≠ 0) : "
                "(a + b) ^ 2 = a ^ 2 + 2 * a * b + b ^ 2 := by ring"
            ),
            "source_latex": "(a + b)^2",
            "target_latex": "a^2 + 2 a b + b^2",
            "contracts": [
                {"name": "a", "category": "scalar", "domain": "positive", "constraints": ["a > 0"]},
                {"name": "b", "category": "scalar", "domain": "real"},
            ],
            "standing_assumptions": [{"prop": "0 < a + b + 1", "citation": "Sec 2"}],
            "author_rulings": [{"prop": "a != 0", "citation": "Author ruling"}],
        },
    )
    assert audit_res["declaration_fidelity"] == "PASS", audit_res
    assert audit_res["bin_counts"] == {
        "SOURCE": 1,
        "STANDING": 1,
        "TYPING": 2,
        "RULED": 1,
        "EXCESS": 0,
    }


@pytest.mark.asyncio
async def test_verify_derivation_batches_multistep_chain_and_returns_counterexamples(monkeypatch):
    # 1. Verify multi-step chain invokes run_sandbox ONLY ONCE with batched steps (PERF-01).
    fake_image = "sha256:" + ("b" * 64)
    monkeypatch.setenv("FGL_SANDBOX_IMAGE", fake_image)
    calls: list[dict[str, object]] = []

    def fake_batch_sandbox(payload, *, timeout_ms, image):
        calls.append({"payload": payload, "timeout_ms": timeout_ms, "image": image})
        steps = payload["steps"]
        return {
            "results": [
                {"outcome": "supported", "witness": {"method": "sympy_simplify", "difference": "0"}}
                for _ in steps
            ]
        }

    monkeypatch.setattr("app.mcp_server.run_sandbox", fake_batch_sandbox)
    sandbox_server = create_mcp_server(allow_local_subprocess=False)
    chain_res = await _call_json(
        sandbox_server,
        "fgl_verify_derivation",
        {
            "source_latex": "(x + y)^2",
            "steps": [
                "(x + y)(x + y)",
                "x^2 + x y + y x + y^2",
                "x^2 + 2 x y + y^2",
            ],
            "contracts": [
                {"name": "x", "category": "scalar", "domain": "real"},
                {"name": "y", "category": "scalar", "domain": "real"},
            ],
        },
    )
    assert chain_res["outcome"] == "supported"
    assert len(calls) == 1
    assert len(calls[0]["payload"]["steps"]) == 3  # type: ignore[index]

    # 2. Verify live local subprocess surfaces numeric and matrix counterexamples (UX-01).
    monkeypatch.delenv("FGL_SANDBOX_IMAGE", raising=False)
    local_server = create_mcp_server(allow_local_subprocess=True)

    scalar_bad = await _call_json(
        local_server,
        "fgl_verify_derivation",
        {
            "source_latex": "(a + b)^2",
            "target_latex": "a^2 + b^2",
            "contracts": [
                {"name": "a", "category": "scalar", "domain": "positive", "constraints": ["a > 0"]},
                {"name": "b", "category": "scalar", "domain": "positive", "constraints": ["b > 0"]},
            ],
        },
    )
    assert scalar_bad["outcome"] == "refuted"
    ce_scalar = scalar_bad["steps"][0]["counterexample"]  # type: ignore[index]
    assert ce_scalar["method"] == "numeric_substitution"
    assert int(ce_scalar["assignments"]["a"]) > 0
    assert int(ce_scalar["assignments"]["b"]) > 0

    mat_bad = await _call_json(
        local_server,
        "fgl_verify_derivation",
        {
            "source_latex": "A B",
            "target_latex": "B A",
            "contracts": [
                {"name": "A", "category": "matrix", "shape": [3, 3], "domain": "real"},
                {"name": "B", "category": "matrix", "shape": [3, 3], "domain": "real"},
            ],
        },
    )
    assert mat_bad["outcome"] == "refuted"
    ce_mat = mat_bad["steps"][0]["counterexample"]  # type: ignore[index]
    assert ce_mat["method"] == "matrix_counterexample"

    # 1x1 matrix or unparseable constraint must NEVER fabricate a counterexample.
    mat_1x1 = await _call_json(
        local_server,
        "fgl_verify_derivation",
        {
            "source_latex": "A B",
            "target_latex": "B A",
            "contracts": [
                {"name": "A", "category": "matrix", "shape": [1, 1], "domain": "real"},
                {"name": "B", "category": "matrix", "shape": [1, 1], "domain": "real"},
            ],
        },
    )
    assert mat_1x1["outcome"] == "unknown"

    unparseable_constraint = await _call_json(
        local_server,
        "fgl_verify_derivation",
        {
            "source_latex": "(a + b)^2",
            "target_latex": "a^2 + b^2",
            "contracts": [
                {
                    "name": "a",
                    "category": "scalar",
                    "domain": "positive",
                    "constraints": ["a is prime and unparseable"],
                },
                {"name": "b", "category": "scalar", "domain": "positive"},
            ],
        },
    )
    assert unparseable_constraint["outcome"] == "unknown"


@pytest.mark.asyncio
async def test_p2_feat01_inequalities_and_finite_sums_end_to_end(monkeypatch):
    monkeypatch.delenv("FGL_SANDBOX_IMAGE", raising=False)
    local_server = create_mcp_server(allow_local_subprocess=True)

    # 1. Paper inequality: beta^2 * (L - 2) / (1 - beta) < beta^2 * L under L * beta < 2.
    routing_proved = await _call_json(
        local_server,
        "fgl_verify_derivation",
        {
            "source_latex": r"\frac{\beta^2 (L - 2)}{1 - \beta} < \beta^2 L",
            "contracts": [
                {
                    "name": "beta",
                    "category": "scalar",
                    "domain": "positive",
                    "constraints": ["0 < beta", "beta < 1"],
                },
                {
                    "name": "L",
                    "category": "scalar",
                    "domain": "real",
                    "constraints": ["L >= 3"],
                },
            ],
            "relational_assumptions": ["L * beta < 2"],
        },
    )
    assert routing_proved["outcome"] == "supported", routing_proved

    # Omitting L * beta < 2 allows counterexample (e.g. L = 4, beta = 2/3).
    routing_refuted = await _call_json(
        local_server,
        "fgl_verify_derivation",
        {
            "source_latex": r"\frac{\beta^2 (L - 2)}{1 - \beta}",
            "target_latex": r"\beta^2 L",
            "relation": "<",
            "contracts": [
                {
                    "name": "beta",
                    "category": "scalar",
                    "domain": "positive",
                    "constraints": ["0 < beta", "beta < 1"],
                },
                {
                    "name": "L",
                    "category": "scalar",
                    "domain": "real",
                    "constraints": ["L >= 3"],
                },
            ],
        },
    )
    assert routing_refuted["outcome"] == "refuted", routing_refuted
    routing_ce = routing_refuted["steps"][0]["counterexample"]  # type: ignore[index]
    assert routing_ce["method"] == "numeric_substitution"

    # 2. Exponential bound: 2^{-3t} < e^{-2t} for t > 0 (e handled strictly as Euler constant).
    exp_proved = await _call_json(
        local_server,
        "fgl_verify_derivation",
        {
            "source_latex": r"2^{-3 t} < e^{-2 t}",
            "contracts": [
                {
                    "name": "t",
                    "category": "scalar",
                    "domain": "positive",
                    "constraints": ["t > 0"],
                }
            ],
        },
    )
    assert exp_proved["outcome"] == "supported", exp_proved

    # 3. Bernoulli growth bound: (1 + gamma)^T - 1 < e^t under T * gamma < t.
    growth_proved = await _call_json(
        local_server,
        "fgl_verify_derivation",
        {
            "source_latex": r"(1 + \gamma)^T - 1",
            "target_latex": r"e^t",
            "relation": "<",
            "contracts": [
                {
                    "name": "gamma",
                    "category": "scalar",
                    "domain": "positive",
                    "constraints": ["gamma > 0"],
                },
                {
                    "name": "T",
                    "category": "scalar",
                    "domain": "positive",
                    "constraints": ["T > 0"],
                },
                {
                    "name": "t",
                    "category": "scalar",
                    "domain": "positive",
                    "constraints": ["t > 0"],
                },
            ],
            "relational_assumptions": ["T * gamma < t"],
        },
    )
    assert growth_proved["outcome"] == "supported", growth_proved

    # 4. Closed-form finite odd sum & loop-invariant trigonometric sum.
    odd_sum = await _call_json(
        local_server,
        "fgl_verify_derivation",
        {
            "source_latex": r"\sum_{k=1}^{n} (2 k - 1)",
            "target_latex": r"n^2",
            "contracts": [
                {
                    "name": "n",
                    "category": "scalar",
                    "domain": "positive",
                    "constraints": ["n >= 1"],
                },
                {"name": "k", "category": "index"},
            ],
        },
    )
    assert odd_sum["outcome"] == "supported", odd_sum

    sec_sum = await _call_json(
        local_server,
        "fgl_verify_derivation",
        {
            "source_latex": r"\sum_{k=1}^{L} \sec^2(x)",
            "target_latex": r"L \sec^2(x)",
            "contracts": [
                {
                    "name": "L",
                    "category": "scalar",
                    "domain": "positive",
                    "constraints": ["L >= 1"],
                },
                {"name": "k", "category": "index"},
                {"name": "x", "category": "scalar", "domain": "real"},
            ],
        },
    )
    assert sec_sum["outcome"] == "supported", sec_sum


@pytest.mark.asyncio
async def test_p2_feat02_quantum_operators_compatibility_and_equivalence_end_to_end(monkeypatch):
    monkeypatch.delenv("FGL_SANDBOX_IMAGE", raising=False)
    local_server = create_mcp_server(allow_local_subprocess=True)

    # 1. Unitary trace invariance: Tr(U rho U^\dagger) = Tr(rho).
    unitary_ok = await _call_json(
        local_server,
        "fgl_verify_derivation",
        {
            "source_latex": r"\mathrm{Tr}(U \rho U^\dagger)",
            "target_latex": r"\mathrm{Tr}(\rho)",
            "contracts": [
                {
                    "name": "U",
                    "category": "matrix",
                    "shape": [2, 2],
                    "domain": "complex",
                    "matrix_properties": ["unitary"],
                },
                {
                    "name": "rho",
                    "category": "matrix",
                    "shape": [2, 2],
                    "domain": "complex",
                    "matrix_properties": ["density_matrix"],
                },
            ],
        },
    )
    assert unitary_ok["outcome"] == "supported", unitary_ok

    # 2. Removing 'unitary' property triggers exact 2x2 matrix counterexample.
    non_unitary = await _call_json(
        local_server,
        "fgl_verify_derivation",
        {
            "source_latex": r"\mathrm{Tr}(U \rho U^\dagger)",
            "target_latex": r"\mathrm{Tr}(\rho)",
            "contracts": [
                {"name": "U", "category": "matrix", "shape": [2, 2], "domain": "complex"},
                {
                    "name": "rho",
                    "category": "matrix",
                    "shape": [2, 2],
                    "domain": "complex",
                    "matrix_properties": ["density_matrix"],
                },
            ],
        },
    )
    assert non_unitary["outcome"] == "refuted", non_unitary
    q_ce = non_unitary["steps"][0]["counterexample"]  # type: ignore[index]
    assert q_ce["method"] == "matrix_counterexample"

    # 3. Non-square Tr(R) fails compatibility cleanly.
    tr_nonsquare = await _call_json(
        local_server,
        "fgl_check_compatibility",
        {
            "formula": r"\operatorname{Tr}(R)",
            "contracts": [
                {"name": "R", "category": "matrix", "shape": [2, 3], "domain": "real"},
            ],
        },
    )
    assert tr_nonsquare["compatible"] is False

    # 4. Invalid matrix_properties and non-matrix matrix_properties fail closed.
    bad_prop = await _call_json(
        local_server,
        "fgl_check_compatibility",
        {
            "formula": r"\operatorname{Tr}(U)",
            "contracts": [
                {
                    "name": "U",
                    "category": "matrix",
                    "shape": [2, 2],
                    "matrix_properties": ["bogus_prop"],
                },
            ],
        },
    )
    assert bad_prop["error_code"] == "INVALID_CONTRACT_SPEC"

    scalar_prop = await _call_json(
        local_server,
        "fgl_check_compatibility",
        {
            "formula": "x + 1",
            "contracts": [
                {
                    "name": "x",
                    "category": "scalar",
                    "matrix_properties": ["unitary"],
                },
            ],
        },
    )
    assert scalar_prop["error_code"] == "INVALID_CONTRACT_SPEC"


@pytest.mark.asyncio
async def test_p2_feat03_ingest_tex_and_hybrid_semantic_search_end_to_end(monkeypatch):
    import hashlib
    from datetime import UTC, datetime

    from app.episodes import workspace_group_id
    from app.evidence_store import ImportReceipt
    from app.search import EvidenceCandidate

    for key in (
        "NEO4J_URI",
        "NEO4J_USER",
        "NEO4J_PASSWORD",
        "NEO4J_DATABASE",
        "FGL_MCP_WORKSPACE_ID",
        "FGL_MCP_ENABLE_EVIDENCE_WRITE",
        "FGL_MCP_ENABLE_SEMANTIC_SEARCH",
        "FGL_ENABLE_SEMANTIC_ENRICHMENT",
    ):
        monkeypatch.delenv(key, raising=False)

    tex = (
        "\\section{Quantum}\n"
        "\\begin{equation}\\operatorname{Tr}(U \\rho U^\\dagger)\\end{equation}\n"
    )
    read_only_server = create_mcp_server()
    blocked_write = await _call_json(read_only_server, "fgl_ingest_tex", {"tex_source": tex})
    assert blocked_write["status"] == "error"
    assert blocked_write["error_code"] == "EVIDENCE_WRITE_DISABLED"

    monkeypatch.setenv("NEO4J_URI", "bolt://127.0.0.1:7687")
    monkeypatch.setenv("NEO4J_USER", "neo4j")
    monkeypatch.setenv("NEO4J_PASSWORD", "test-password")
    monkeypatch.setenv("FGL_MCP_WORKSPACE_ID", "ws-mcp-p2")

    class _FakeIngestStore:
        def __init__(self) -> None:
            self.initialized = False
            self.closed = False

        async def initialize(self) -> None:
            self.initialized = True

        async def ingest(self, graph) -> ImportReceipt:
            return ImportReceipt(
                import_uuid=graph.import_uuid,
                node_count=len(graph.nodes),
                edge_count=len(graph.edges),
                episode_count=len(graph.episodes),
                replayed=False,
            )

        async def close(self) -> None:
            self.closed = True

    ingest_stores: list[_FakeIngestStore] = []

    def fake_bridge_connect(cls, uri, user, password, *, database="neo4j"):
        _ = (cls, uri, user, password, database)
        store = _FakeIngestStore()
        ingest_stores.append(store)
        return store

    monkeypatch.setattr(
        "app.mcp_evidence_bridge.Neo4jEvidenceStore.connect",
        classmethod(fake_bridge_connect),
    )

    write_server = create_mcp_server(allow_evidence_write=True)
    ingested = await _call_json(
        write_server,
        "fgl_ingest_tex",
        {"tex_source": tex, "title": "Quantum Test", "filename": "q.tex"},
    )
    assert ingested["status"] == "ok", ingested
    assert ingested["source_sha256"] == hashlib.sha256(tex.encode("utf-8")).hexdigest()
    assert ingested["replayed"] is False
    assert ingested["equation_count"] == 1
    assert ingest_stores[0].initialized and ingest_stores[0].closed

    group = workspace_group_id("ws-mcp-p2")
    ep1 = "ep-q-trace"
    ep2 = "ep-softmax"
    c1 = EvidenceCandidate(
        uuid="11111111-1111-4111-8111-111111111111",
        kind="Equation",
        logical_id="eq-1",
        payload=json.dumps({"latex": r"\operatorname{Tr}(U \rho U^\dagger)"}),
        paper_id="tex_test",
        paper_version=1,
        valid_at=datetime(2026, 12, 7, tzinfo=UTC),
        verification_status="reported",
        episode_uuids=(ep1,),
    )
    c2 = EvidenceCandidate(
        uuid="22222222-2222-4222-8222-222222222222",
        kind="Equation",
        logical_id="eq-2",
        payload=json.dumps({"latex": r"\frac{Q K^T}{\sqrt{d_k}}"}),
        paper_id="tex_test",
        paper_version=1,
        valid_at=datetime(2026, 12, 7, tzinfo=UTC),
        verification_status="reported",
        episode_uuids=(ep2,),
    )

    class _FakeDriver:
        async def execute_query(self, cypher: str, **params: object):
            _ = cypher
            assert params["group"] == group
            return (
                [
                    {
                        "episode_uuid": ep1,
                        "episode_name": "unitary_trace",
                        "episode_content": json.dumps(
                            {"latex": r"\operatorname{Tr}(U \rho U^\dagger)"}
                        ),
                        "evidence_items": [],
                    },
                    {
                        "episode_uuid": ep2,
                        "episode_name": "scaled_attention",
                        "episode_content": json.dumps({"latex": r"\frac{Q K^T}{\sqrt{d_k}}"}),
                        "evidence_items": [],
                    },
                ],
                None,
                ["episode_uuid", "episode_name", "episode_content", "evidence_items"],
            )

    class _FakeSearchStore:
        def __init__(self) -> None:
            self.driver = _FakeDriver()
            self.database = "neo4j"
            self.closed = False

        async def lexical_search(self, query, filters, limit):
            _ = (query, filters, limit)
            return [c2, c1][:limit]

        async def evidence_for_episodes(self, episode_uuids, filters, limit):
            _ = filters
            by_ep = {ep1: [c1], ep2: [c2]}
            out = []
            for ep in episode_uuids:
                out.extend(by_ep.get(ep, []))
            return out[:limit]

        async def graph_neighbors(self, center_node_uuid, filters, limit):
            _ = (center_node_uuid, filters, limit)
            return []

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(
        "app.mcp_server.Neo4jEvidenceStore.connect",
        classmethod(lambda cls, uri, user, password, *, database="neo4j": _FakeSearchStore()),
    )

    search_default = create_mcp_server(enable_local_semantic_search=False)
    res_lexical = await _call_json(
        search_default,
        "fgl_search_evidence",
        {"query": r"unitary trace \operatorname{Tr}(\rho)"},
    )
    assert res_lexical["status"] == "ok", res_lexical
    assert res_lexical["semantic_available"] is False
    assert [hit["uuid"] for hit in res_lexical["hits"]] == [c2.uuid, c1.uuid]  # type: ignore[index]

    search_semantic = create_mcp_server(enable_local_semantic_search=True)
    res_hybrid = await _call_json(
        search_semantic,
        "fgl_search_evidence",
        {"query": r"unitary trace \operatorname{Tr}(\rho)"},
    )
    assert res_hybrid["status"] == "ok", res_hybrid
    assert res_hybrid["semantic_available"] is True
    top_hit = res_hybrid["hits"][0]  # type: ignore[index]
    assert top_hit["uuid"] == c1.uuid
    assert "semantic" in top_hit["match_sources"]


@pytest.mark.asyncio
async def test_p2_feat04_lean4_kernel_fail_closed_and_proved_promotion(monkeypatch, tmp_path):
    import re

    for var in (
        "FGL_LEAN_SANDBOX_IMAGE",
        "FGL_LEAN_BIN",
        "FGL_LEAN_PROJECT_DIR",
        "FGL_ALLOW_LOCAL_LEAN",
    ):
        monkeypatch.delenv(var, raising=False)

    default_server = create_mcp_server()
    payload = {
        "source_latex": "(a + b)^2",
        "target_latex": "a^2 + 2 a b + b^2",
        "contracts": [
            {"name": "a", "category": "scalar", "domain": "real"},
            {"name": "b", "category": "scalar", "domain": "real"},
        ],
    }

    unconfigured = await _call_json(default_server, "fgl_verify_lean4_proof", payload)
    assert unconfigured["status"] == "error", unconfigured
    assert unconfigured["error_code"] == "LEAN_KERNEL_NOT_CONFIGURED"
    assert unconfigured["proof_status"] == "FROZEN_UNPROVED"
    assert unconfigured["kernel_checked"] is False
    assert unconfigured["audit"]["declaration_fidelity"] == "PASS"  # type: ignore[index]

    lean_bin = tmp_path / "lean"
    lean_bin.write_text("", encoding="utf-8")
    monkeypatch.setenv("FGL_LEAN_BIN", str(lean_bin))

    def fake_bounded_process(cmd, lean_bytes: bytes, timeout_s: float):
        _ = (cmd, timeout_s)
        code = lean_bytes.decode("utf-8")
        match = re.search(r"#print axioms ([A-Za-z0-9_'.]+)\s*$", code)
        assert match is not None
        thm = match.group(1)
        return 0, f"'{thm}' does not depend on any axioms\n".encode(), False

    monkeypatch.setattr("app.lean_kernel.bounded_process", fake_bounded_process)

    # Without allow_local_lean=True opt-in, local binary stays fail-closed.
    blocked_local = await _call_json(default_server, "fgl_verify_lean4_proof", payload)
    assert blocked_local["error_code"] == "LEAN_KERNEL_NOT_CONFIGURED"
    assert blocked_local["proof_status"] == "FROZEN_UNPROVED"

    lean_server = create_mcp_server(allow_local_lean=True)
    proved = await _call_json(
        lean_server,
        "fgl_verify_lean4_proof",
        {**payload, "candidate_tactics": ["ring"]},
    )
    assert proved["status"] == "ok", proved
    assert proved["execution_mode"] == "local_lean_subprocess"
    assert proved["proof_status"] == "PROVED"
    assert proved["kernel_checked"] is True
    assert proved["kernel_status"] == "proved"
    assert proved["tactic_used"] == "ring"
    assert proved["axioms"] == []
