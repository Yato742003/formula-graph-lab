"""FormulaGraph Lab MCP Server (``fgl-mcp``).

Exposes FormulaGraph Lab's deterministic scientific verification engines over
Model Context Protocol (MCP) using ``FastMCP`` over ``stdio`` (default) or
``streamable-http``.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.evidence_store import Neo4jEvidenceStore as Neo4jEvidenceStore
from app.mcp_oauth import (
    FormulaGraphOAuthProvider,
    build_transport_security,
    is_loopback_host,
)
from app.mcp_tools import register_evidence_tools, register_math_tools
from app.mcp_tools.config import (
    _ALLOWLISTED_ENV_FILE_KEYS as _ALLOWLISTED_ENV_FILE_KEYS,
)
from app.mcp_tools.config import (
    _DETERMINISTIC_REVIEW_TIME as _DETERMINISTIC_REVIEW_TIME,
)
from app.mcp_tools.config import (
    MAX_CHAIN_STEPS as MAX_CHAIN_STEPS,
)
from app.mcp_tools.config import (
    SERVER_INSTRUCTIONS,
    SERVER_NAME,
    _load_allowlisted_env_file,
    _split_csv_env,
    _truthy_env,
)
from app.mcp_tools.config import (
    LeanAssumptionEntry as LeanAssumptionEntry,
)
from app.mcp_tools.config import (
    ResponseFormat as ResponseFormat,
)
from app.mcp_tools.config import (
    SymbolContractInput as SymbolContractInput,
)
from app.sandbox import run_sandbox as run_sandbox


def create_mcp_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    allow_local_subprocess: bool = False,
    allow_evidence_write: bool = False,
    enable_local_semantic_search: bool = False,
    allow_local_lean: bool = False,
    allowed_hosts: list[str] | None = None,
    allowed_origins: list[str] | None = None,
    oauth_enabled: bool = False,
    oauth_issuer_url: str | None = None,
    oauth_owner_secret: str | None = None,
    oauth_signing_secret: str | None = None,
    oauth_state_file: str | Path | None = None,
    allow_unauthenticated_http: bool = False,
) -> FastMCP:
    """Construct a configured FormulaGraph Lab ``FastMCP`` instance."""
    if not is_loopback_host(host) and not oauth_enabled and not allow_unauthenticated_http:
        raise ValueError(
            "Binding streamable-http to a non-loopback host requires OAuth 2.1 "
            "(--oauth / FGL_MCP_OAUTH_ENABLED=true). Pass --allow-unauthenticated-http "
            "only inside an isolated private network."
        )

    oauth_provider: FormulaGraphOAuthProvider | None = None
    if oauth_enabled:
        if not oauth_issuer_url:
            raise ValueError(
                "OAuth 2.1 requires --issuer-url or FGL_MCP_OAUTH_ISSUER_URL."
            )
        if not oauth_owner_secret:
            raise ValueError(
                "OAuth 2.1 requires FGL_MCP_OAUTH_OWNER_SECRET (>= 32 UTF-8 bytes)."
            )
        if not oauth_signing_secret:
            raise ValueError(
                "OAuth 2.1 requires FGL_MCP_OAUTH_SIGNING_SECRET (>= 32 UTF-8 bytes)."
            )
        oauth_provider = FormulaGraphOAuthProvider(
            issuer_url=oauth_issuer_url,
            owner_secret=oauth_owner_secret,
            signing_secret=oauth_signing_secret,
            state_file=oauth_state_file,
        )

    transport_security = build_transport_security(
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
        issuer_url=oauth_provider.issuer_url if oauth_provider else oauth_issuer_url,
    )

    server = FastMCP(
        name=SERVER_NAME,
        instructions=SERVER_INSTRUCTIONS,
        host=host,
        port=port,
        stateless_http=True,
        json_response=True,
        transport_security=transport_security,
        auth_server_provider=oauth_provider,
        auth=oauth_provider.build_auth_settings() if oauth_provider else None,
    )

    @server.custom_route("/health", methods=["GET"])
    async def health_check(_request: Request) -> Response:
        return JSONResponse(
            {
                "status": "ok",
                "service": SERVER_NAME,
                "oauth_enabled": oauth_provider is not None,
            }
        )

    if oauth_provider is not None:

        @server.custom_route("/oauth/consent", methods=["GET"], include_in_schema=False)
        async def oauth_consent_get(request: Request) -> Response:
            return await oauth_provider.handle_consent_get(request)

        @server.custom_route("/oauth/consent", methods=["POST"], include_in_schema=False)
        async def oauth_consent_post(request: Request) -> Response:
            return await oauth_provider.handle_consent_post(request)


    register_evidence_tools(
        server,
        allow_evidence_write=allow_evidence_write,
        enable_local_semantic_search=enable_local_semantic_search,
    )
    register_math_tools(
        server,
        allow_local_subprocess=allow_local_subprocess,
        allow_local_lean=allow_local_lean,
    )

    return server


mcp = create_mcp_server()


def _default_port() -> int:
    raw = os.getenv("PORT", "").strip()
    if raw:
        try:
            port = int(raw)
        except ValueError as exc:
            raise ValueError(f"Invalid PORT environment variable: {raw!r}") from exc
        if 1 <= port <= 65535:
            return port
        raise ValueError(f"PORT environment variable out of range 1..65535: {port}")
    return 8765


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="fgl-mcp",
        description="FormulaGraph Lab Model Context Protocol (MCP) server.",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="MCP transport protocol (default: stdio).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host for streamable-http transport (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Bind port for streamable-http transport (default: $PORT or 8765).",
    )
    parser.add_argument(
        "--allowed-host",
        action="append",
        dest="allowed_hosts",
        default=[],
        help=(
            "Explicit public Host header to allow under DNS rebinding protection "
            "(repeatable; also reads comma-separated FGL_MCP_ALLOWED_HOSTS)."
        ),
    )
    parser.add_argument(
        "--allowed-origin",
        action="append",
        dest="allowed_origins",
        default=[],
        help=(
            "Explicit Origin header (https://...) to allow under DNS rebinding protection "
            "(repeatable; also reads comma-separated FGL_MCP_ALLOWED_ORIGINS)."
        ),
    )
    parser.add_argument(
        "--oauth",
        action="store_true",
        help=(
            "Enable built-in OAuth 2.1 (PKCE + DCR + owner consent) for streamable-http "
            "(also enabled by FGL_MCP_OAUTH_ENABLED=true)."
        ),
    )
    parser.add_argument(
        "--issuer-url",
        default=None,
        help=(
            "Public HTTPS issuer URL for OAuth 2.1 metadata (e.g. https://mcp.example.com; "
            "also reads FGL_MCP_OAUTH_ISSUER_URL)."
        ),
    )
    parser.add_argument(
        "--oauth-state-file",
        default=None,
        help=(
            "JSON file persisting DCR clients and revoked token IDs across restarts "
            "(also reads FGL_MCP_OAUTH_STATE_FILE; defaults to .logs/fgl-mcp-oauth-state.json "
            "on loopback hosts)."
        ),
    )
    parser.add_argument(
        "--allow-unauthenticated-http",
        action="store_true",
        help=(
            "Explicitly allow unauthenticated streamable-http on a non-loopback host "
            "(use only behind a private IAM/VPN gateway)."
        ),
    )
    parser.add_argument(
        "--allow-local-subprocess",
        action="store_true",
        help=(
            "Explicitly allow bounded local no-eval SymPy subprocess execution when "
            "FGL_SANDBOX_IMAGE is unset (otherwise fails closed at preflight_only)."
        ),
    )
    parser.add_argument(
        "--allow-evidence-write",
        action="store_true",
        help=(
            "Explicitly enable controlled Neo4j .tex ingestion via fgl_ingest_tex "
            "(also reads FGL_MCP_ENABLE_EVIDENCE_WRITE=true)."
        ),
    )
    parser.add_argument(
        "--enable-local-semantic-search",
        action="store_true",
        help=(
            "Explicitly enable zero-LLM local mathematical TF-IDF semantic search alongside "
            "lexical search in fgl_search_evidence "
            "(also reads FGL_MCP_ENABLE_SEMANTIC_SEARCH=true)."
        ),
    )
    parser.add_argument(
        "--allow-local-lean",
        action="store_true",
        help=(
            "Explicitly allow opted-in local Lean 4 kernel subprocess execution when "
            "FGL_LEAN_BIN is configured (also reads FGL_ALLOW_LOCAL_LEAN=true)."
        ),
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help=(
            "Optional path to a local .env file; loads ONLY allowlisted Neo4j/MCP keys "
            "without overwriting explicit environment variables or exposing API secrets."
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.env_file:
        _load_allowlisted_env_file(args.env_file)
    port = args.port if args.port is not None else _default_port()
    allowed_hosts = [*_split_csv_env("FGL_MCP_ALLOWED_HOSTS"), *args.allowed_hosts]
    allowed_origins = [*_split_csv_env("FGL_MCP_ALLOWED_ORIGINS"), *args.allowed_origins]
    oauth_enabled = bool(args.oauth or _truthy_env("FGL_MCP_OAUTH_ENABLED"))
    issuer_url = args.issuer_url or os.getenv("FGL_MCP_OAUTH_ISSUER_URL", "").strip() or None
    oauth_state_file = (
        args.oauth_state_file
        or os.getenv("FGL_MCP_OAUTH_STATE_FILE", "").strip()
        or None
    )
    if oauth_enabled and oauth_state_file is None and is_loopback_host(args.host):
        oauth_state_file = str(Path(".logs") / "fgl-mcp-oauth-state.json")
    server = create_mcp_server(
        host=args.host,
        port=port,
        allow_local_subprocess=args.allow_local_subprocess,
        allow_evidence_write=bool(
            args.allow_evidence_write or _truthy_env("FGL_MCP_ENABLE_EVIDENCE_WRITE")
        ),
        enable_local_semantic_search=bool(
            args.enable_local_semantic_search or _truthy_env("FGL_MCP_ENABLE_SEMANTIC_SEARCH")
        ),
        allow_local_lean=bool(args.allow_local_lean or _truthy_env("FGL_ALLOW_LOCAL_LEAN")),
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
        oauth_enabled=oauth_enabled,
        oauth_issuer_url=issuer_url,
        oauth_owner_secret=os.getenv("FGL_MCP_OAUTH_OWNER_SECRET", "").strip() or None,
        oauth_signing_secret=os.getenv("FGL_MCP_OAUTH_SIGNING_SECRET", "").strip() or None,
        oauth_state_file=oauth_state_file,
        allow_unauthenticated_http=args.allow_unauthenticated_http,
    )
    server.run(transport=args.transport)
    return 0


if __name__ == "__main__":
    sys.exit(main())
