"""Fail-closed OAuth 2.1 (PKCE + DCR) and DNS-rebinding security for ``fgl-mcp``.

Uses the official ``mcp.server.auth`` Authorization Server interfaces with:
- Owner-authenticated HTML consent flow (CSRF + constant-time secret verification)
- Stateless HMAC-SHA256 signed access & refresh tokens bound to RFC 8707 resource URL
- Strict redirect URI validation (HTTPS or loopback HTTP only)
- Explicit ``TransportSecuritySettings`` host/origin allowlisting (never disables DNS
  rebinding protection).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import html
import json
import os
import secrets
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

MIN_SECRET_BYTES = 32
ACCESS_TOKEN_TTL_SECONDS = 3_600
REFRESH_TOKEN_TTL_SECONDS = 30 * 24 * 3_600
AUTH_CODE_TTL_SECONDS = 60
PENDING_TX_TTL_SECONDS = 300
MAX_REGISTERED_CLIENTS = 128
MAX_PENDING_TXS = 128
MAX_AUTH_CODES = 256
MAX_REVOKED_JTIS = 2_048
MAX_TX_ATTEMPTS = 5
MAX_GLOBAL_FAILED_ATTEMPTS_PER_MIN = 20
DEFAULT_SCOPE = "mcp:tools"
CSRF_COOKIE_NAME = "fgl_mcp_oauth_csrf"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})

_CONSENT_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; base-uri 'none'; script-src 'none'; "
        "style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"
    ),
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


def _consent_page_headers(redirect_uri: str) -> dict[str, str]:
    """Allow Chromium to follow HTTPS (and validated loopback) OAuth redirect chains."""
    parsed = urlparse(redirect_uri)
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
    form_targets = ["'self'", "https:"]
    if origin.startswith("http://"):
        form_targets.append(origin)
    return {
        **_CONSENT_SECURITY_HEADERS,
        "Content-Security-Policy": (
            "default-src 'none'; base-uri 'none'; script-src 'none'; "
            f"style-src 'unsafe-inline'; form-action {' '.join(form_targets)}; "
            "frame-ancestors 'none'"
        ),
    }


def is_loopback_host(host: str) -> bool:
    """Return True only when ``host`` targets local loopback."""
    return host.strip().lower() in _LOOPBACK_HOSTS


def normalize_allowed_host(raw: str) -> str:
    """Validate and normalize a single hostname (optionally with ``:port`` or ``:*``)."""
    candidate = raw.strip().lower()
    if not candidate:
        raise ValueError("Allowed host must not be empty.")
    if "://" in candidate or "/" in candidate or any(ch.isspace() for ch in candidate):
        raise ValueError(f"Allowed host must be a bare host[:port], not a URL: {raw!r}")
    if candidate in {"*", "*:*"}:
        raise ValueError("Wildcard host '*' is forbidden; pass explicit hostnames.")
    # Reject bare wildcards like *.example.com (only exact hosts or host:* are supported)
    host_only = candidate[:-2] if candidate.endswith(":*") else candidate
    if "*" in host_only:
        raise ValueError(f"Unsupported wildcard in allowed host: {raw!r}")
    parsed = urlparse(f"https://{host_only}")
    if not parsed.hostname:
        raise ValueError(f"Invalid allowed host: {raw!r}")
    return candidate


def build_transport_security(
    *,
    allowed_hosts: list[str] | None = None,
    allowed_origins: list[str] | None = None,
    issuer_url: str | None = None,
) -> TransportSecuritySettings:
    """Build DNS-rebinding-protected ``TransportSecuritySettings`` with explicit allowlists."""
    hosts: list[str] = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    origins: list[str] = [
        "http://127.0.0.1:*",
        "http://localhost:*",
        "http://[::1]:*",
    ]

    def _add_host(raw_host: str) -> None:
        norm = normalize_allowed_host(raw_host)
        if norm.endswith(":*"):
            base = norm[:-2]
            for entry in (base, norm):
                if entry not in hosts:
                    hosts.append(entry)
            for origin in (f"https://{base}", f"https://{base}:*"):
                if origin not in origins:
                    origins.append(origin)
            return

        if norm not in hosts:
            hosts.append(norm)
        parsed = urlparse(f"https://{norm}")
        if parsed.port is None:
            wildcard_port = f"{norm}:*"
            if wildcard_port not in hosts:
                hosts.append(wildcard_port)
            for origin in (f"https://{norm}", f"https://{norm}:*"):
                if origin not in origins:
                    origins.append(origin)
        else:
            origin = f"https://{norm}"
            if origin not in origins:
                origins.append(origin)

    if issuer_url:
        parsed_issuer = urlparse(issuer_url)
        if parsed_issuer.hostname:
            netloc = parsed_issuer.netloc.lower()
            if not is_loopback_host(parsed_issuer.hostname):
                _add_host(netloc)
            issuer_origin = f"{parsed_issuer.scheme}://{netloc}"
            if issuer_origin not in origins:
                origins.append(issuer_origin)

    for raw in allowed_hosts or []:
        _add_host(raw)

    for raw_origin in allowed_origins or []:
        cleaned = raw_origin.strip().rstrip("/")
        if not cleaned:
            continue
        parsed_origin = urlparse(cleaned)
        if parsed_origin.scheme not in {"http", "https"} or not parsed_origin.netloc:
            raise ValueError(f"Invalid allowed origin: {raw_origin!r}")
        if parsed_origin.scheme == "http" and not is_loopback_host(parsed_origin.hostname or ""):
            raise ValueError(f"Non-loopback allowed origin must use https://: {raw_origin!r}")
        if cleaned not in origins:
            origins.append(cleaned)

    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=origins,
    )


def validate_issuer_url(raw_url: str) -> str:
    """Validate OAuth issuer URL (HTTPS required except loopback HTTP for local testing)."""
    cleaned = raw_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("FGL_MCP_OAUTH_ISSUER_URL must be an absolute https:// URL.")
    if parsed.query or parsed.fragment:
        raise ValueError("FGL_MCP_OAUTH_ISSUER_URL must not include query or fragment.")
    if parsed.scheme == "http" and not is_loopback_host(parsed.hostname):
        raise ValueError(
            "FGL_MCP_OAUTH_ISSUER_URL must use https:// for non-loopback hosts."
        )
    return cleaned


def validate_redirect_uri(uri: str) -> None:
    """Reject insecure or malformed redirect URIs (HTTPS or loopback HTTP only)."""
    parsed = urlparse(uri)
    if parsed.fragment:
        raise ValueError("Redirect URI must not contain a fragment.")
    if parsed.scheme == "https":
        if not parsed.hostname:
            raise ValueError("HTTPS redirect URI requires a hostname.")
        return
    if parsed.scheme == "http" and is_loopback_host(parsed.hostname or ""):
        return
    raise ValueError(
        f"Redirect URI must use https:// (or loopback http:// for local dev): {uri!r}"
    )


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + pad).encode("ascii"))


@dataclass
class _PendingConsent:
    client_id: str
    client_name: str
    params: AuthorizationParams
    csrf_token: str
    expires_at: float
    failed_attempts: int = 0


class FormulaGraphOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    """Single-owner OAuth 2.1 Authorization Server provider for ``fgl-mcp``."""

    def __init__(
        self,
        *,
        issuer_url: str,
        owner_secret: str,
        signing_secret: str,
        resource_server_url: str | None = None,
        access_token_ttl: int = ACCESS_TOKEN_TTL_SECONDS,
        refresh_token_ttl: int = REFRESH_TOKEN_TTL_SECONDS,
        state_file: str | os.PathLike[str] | None = None,
    ) -> None:
        self.issuer_url = validate_issuer_url(issuer_url)
        self.resource_server_url = (
            resource_server_url.rstrip("/") if resource_server_url else f"{self.issuer_url}/mcp"
        )
        owner_bytes = owner_secret.encode("utf-8")
        signing_bytes = signing_secret.encode("utf-8")
        if len(owner_bytes) < MIN_SECRET_BYTES:
            raise ValueError(
                f"FGL_MCP_OAUTH_OWNER_SECRET must be at least {MIN_SECRET_BYTES} UTF-8 bytes."
            )
        if len(signing_bytes) < MIN_SECRET_BYTES:
            raise ValueError(
                f"FGL_MCP_OAUTH_SIGNING_SECRET must be at least {MIN_SECRET_BYTES} UTF-8 bytes."
            )
        if hmac.compare_digest(owner_bytes, signing_bytes):
            raise ValueError(
                "FGL_MCP_OAUTH_SIGNING_SECRET must differ from FGL_MCP_OAUTH_OWNER_SECRET."
            )
        self._owner_secret = owner_bytes
        self._signing_key = signing_bytes
        self._access_token_ttl = access_token_ttl
        self._refresh_token_ttl = refresh_token_ttl

        # ponytail: in-memory DCR, auth code, consent, and revocation caches;
        # ceiling: single-instance Cloud Run (--min-instances=1, <=128 DCR clients);
        # upgrade: back with Redis/D1/Firestore if scaling across multiple replicas.
        self._clients: OrderedDict[str, OAuthClientInformationFull] = OrderedDict()
        self._pending: OrderedDict[str, _PendingConsent] = OrderedDict()
        self._auth_codes: OrderedDict[str, AuthorizationCode] = OrderedDict()
        self._revoked_jtis: OrderedDict[str, float] = OrderedDict()
        self._failed_timestamps: deque[float] = deque()
        # DCR clients + revoked jtis survive restarts when a state file is configured;
        # short-lived consent/auth-code state stays in RAM by design.
        self._state_file = Path(state_file) if state_file else None
        self._load_state()

    def _load_state(self) -> None:
        if self._state_file is None or not self._state_file.exists():
            return
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
            clients = [OAuthClientInformationFull.model_validate(c) for c in data["clients"]]
            revoked = {str(k): float(v) for k, v in data["revoked_jtis"].items()}
        except Exception as exc:
            raise ValueError(
                f"Corrupt OAuth state file {self._state_file}: {exc}. "
                "Delete it to force clients to re-register."
            ) from exc
        now = time.time()
        for client in clients[-MAX_REGISTERED_CLIENTS:]:
            if client.client_id:
                self._clients[client.client_id] = client
        for jti, exp in sorted(revoked.items(), key=lambda kv: kv[1])[-MAX_REVOKED_JTIS:]:
            if exp > now:
                self._revoked_jtis[jti] = exp

    def _save_state(self) -> None:
        if self._state_file is None:
            return
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "clients": [c.model_dump(mode="json") for c in self._clients.values()],
            "revoked_jtis": dict(self._revoked_jtis),
        }
        tmp = self._state_file.with_name(self._state_file.name + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)
        os.replace(tmp, self._state_file)

    def build_auth_settings(self) -> AuthSettings:
        """Build ``FastMCP`` ``AuthSettings`` with RFC 7591 DCR, RFC 7009 revoke, and RFC 8707."""
        return AuthSettings(
            issuer_url=AnyHttpUrl(self.issuer_url),
            resource_server_url=AnyHttpUrl(self.resource_server_url),
            validate_token_resource=True,
            required_scopes=[DEFAULT_SCOPE],
            client_registration_options=ClientRegistrationOptions(
                enabled=True,
                valid_scopes=[DEFAULT_SCOPE],
                default_scopes=[DEFAULT_SCOPE],
            ),
            revocation_options=RevocationOptions(enabled=True),
        )

    def _prune_expired(self, now: float) -> None:
        for key in [k for k, v in self._pending.items() if v.expires_at <= now]:
            self._pending.pop(key, None)
        for key in [k for k, v in self._auth_codes.items() if v.expires_at <= now]:
            self._auth_codes.pop(key, None)
        for key in [k for k, exp in self._revoked_jtis.items() if exp <= now]:
            self._revoked_jtis.pop(key, None)
        cutoff = now - 60.0
        while self._failed_timestamps and self._failed_timestamps[0] < cutoff:
            self._failed_timestamps.popleft()

    def _sign_token(self, prefix: str, claims: dict[str, Any]) -> str:
        payload = _b64u_encode(
            json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        signing_input = f"{prefix}.{payload}".encode("ascii")
        sig = _b64u_encode(hmac.new(self._signing_key, signing_input, hashlib.sha256).digest())
        return f"{prefix}.{payload}.{sig}"

    def _verify_token(self, expected_prefix: str, token: str) -> dict[str, Any] | None:
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != expected_prefix:
            return None
        prefix, payload, sig = parts
        signing_input = f"{prefix}.{payload}".encode("ascii")
        expected_sig = _b64u_encode(
            hmac.new(self._signing_key, signing_input, hashlib.sha256).digest()
        )
        if not hmac.compare_digest(sig, expected_sig):
            return None
        try:
            claims = json.loads(_b64u_decode(payload).decode("utf-8"))
        except Exception:
            return None
        if not isinstance(claims, dict):
            return None
        now = time.time()
        self._prune_expired(now)
        exp = claims.get("exp")
        jti = claims.get("jti")
        if not isinstance(exp, int) or exp <= now or not isinstance(jti, str) or not jti:
            return None
        if jti in self._revoked_jtis:
            return None
        if claims.get("iss") != self.issuer_url:
            return None
        return claims

    def _resolve_resource(self, requested: str | None) -> str:
        if requested is None:
            return self.resource_server_url
        normalized = requested.rstrip("/")
        if normalized not in {self.resource_server_url, self.issuer_url}:
            raise ValueError(f"Unsupported OAuth resource indicator: {requested!r}")
        return self.resource_server_url

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self._clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not client_info.redirect_uris:
            raise RegistrationError(
                error="invalid_redirect_uri",
                error_description="At least one redirect_uri is required.",
            )
        for uri in client_info.redirect_uris:
            try:
                validate_redirect_uri(str(uri))
            except ValueError as exc:
                raise RegistrationError(
                    error="invalid_redirect_uri",
                    error_description=str(exc),
                ) from exc
        if client_info.client_id is None:
            raise RegistrationError(
                error="invalid_client_metadata",
                error_description="Missing client_id.",
            )
        while len(self._clients) >= MAX_REGISTERED_CLIENTS:
            self._clients.popitem(last=False)
        self._clients[client_info.client_id] = client_info
        self._save_state()

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        try:
            validate_redirect_uri(str(params.redirect_uri))
            resolved_resource = self._resolve_resource(params.resource)
        except ValueError as exc:
            raise AuthorizeError(
                error="invalid_request",
                error_description=str(exc),
            ) from exc

        now = time.time()
        self._prune_expired(now)
        while len(self._pending) >= MAX_PENDING_TXS:
            self._pending.popitem(last=False)

        tx_id = secrets.token_urlsafe(24)
        csrf_token = secrets.token_urlsafe(24)
        normalized_params = params.model_copy(
            update={
                "resource": resolved_resource,
                "scopes": params.scopes or [DEFAULT_SCOPE],
            }
        )
        self._pending[tx_id] = _PendingConsent(
            client_id=client.client_id or "",
            client_name=client.client_name or client.client_id or "MCP Client",
            params=normalized_params,
            csrf_token=csrf_token,
            expires_at=now + PENDING_TX_TTL_SECONDS,
        )
        return f"{self.issuer_url}/oauth/consent?tx={tx_id}"

    async def handle_consent_get(self, request: Request) -> Response:
        now = time.time()
        self._prune_expired(now)
        tx_id = request.query_params.get("tx", "").strip()
        pending = self._pending.get(tx_id)
        if pending is None:
            return HTMLResponse(
                "<!doctype html><html><body><h1>Authorization session expired</h1>"
                "<p>Restart the connection from your MCP client.</p></body></html>",
                status_code=400,
                headers=_CONSENT_SECURITY_HEADERS,
            )
        return self._render_consent_page(tx_id, pending, error_message=None)

    async def handle_consent_post(self, request: Request) -> Response:
        now = time.time()
        self._prune_expired(now)
        form = await request.form()
        tx_id = str(form.get("tx", "")).strip()
        pending = self._pending.get(tx_id)
        if pending is None:
            return HTMLResponse(
                "<!doctype html><html><body><h1>Authorization session expired</h1>"
                "<p>Restart the connection from your MCP client.</p></body></html>",
                status_code=400,
                headers=_CONSENT_SECURITY_HEADERS,
            )

        csrf_cookie = request.cookies.get(CSRF_COOKIE_NAME, "")
        csrf_form = str(form.get("csrf_token", ""))
        if (
            not csrf_cookie
            or not hmac.compare_digest(csrf_cookie, pending.csrf_token)
            or not hmac.compare_digest(csrf_form, pending.csrf_token)
        ):
            return HTMLResponse(
                "<!doctype html><html><body><h1>Invalid CSRF token</h1>"
                "<p>Reload the consent screen and try again.</p></body></html>",
                status_code=403,
                headers=_CONSENT_SECURITY_HEADERS,
            )

        decision = str(form.get("decision", "")).strip().lower()
        if decision == "deny":
            self._pending.pop(tx_id, None)
            redirect_url = construct_redirect_uri(
                str(pending.params.redirect_uri),
                error="access_denied",
                error_description="Owner denied authorization request.",
                state=pending.params.state,
            )
            return RedirectResponse(
                url=redirect_url,
                status_code=303,
                headers={"Cache-Control": "no-store"},
            )

        if len(self._failed_timestamps) >= MAX_GLOBAL_FAILED_ATTEMPTS_PER_MIN:
            return HTMLResponse(
                "<!doctype html><html><body><h1>Too many failed attempts</h1>"
                "<p>Wait 60 seconds before retrying.</p></body></html>",
                status_code=429,
                headers=_CONSENT_SECURITY_HEADERS,
            )

        submitted_secret = str(form.get("owner_secret", "")).strip().encode("utf-8")
        if not hmac.compare_digest(submitted_secret, self._owner_secret):
            pending.failed_attempts += 1
            self._failed_timestamps.append(now)
            if pending.failed_attempts >= MAX_TX_ATTEMPTS:
                self._pending.pop(tx_id, None)
                redirect_url = construct_redirect_uri(
                    str(pending.params.redirect_uri),
                    error="access_denied",
                    error_description="Maximum authorization attempts exceeded.",
                    state=pending.params.state,
                )
                return RedirectResponse(
                    url=redirect_url,
                    status_code=303,
                    headers={"Cache-Control": "no-store"},
                )
            return self._render_consent_page(
                tx_id,
                pending,
                error_message="Invalid owner secret.",
                status_code=401,
            )

        self._pending.pop(tx_id, None)
        while len(self._auth_codes) >= MAX_AUTH_CODES:
            self._auth_codes.popitem(last=False)

        code = f"fgl_ac1_{secrets.token_urlsafe(32)}"
        self._auth_codes[code] = AuthorizationCode(
            code=code,
            scopes=list(pending.params.scopes or [DEFAULT_SCOPE]),
            expires_at=now + AUTH_CODE_TTL_SECONDS,
            client_id=pending.client_id,
            code_challenge=pending.params.code_challenge,
            redirect_uri=pending.params.redirect_uri,
            redirect_uri_provided_explicitly=pending.params.redirect_uri_provided_explicitly,
            resource=pending.params.resource or self.resource_server_url,
            subject="owner",
        )
        redirect_url = construct_redirect_uri(
            str(pending.params.redirect_uri),
            code=code,
            state=pending.params.state,
        )
        return RedirectResponse(
            url=redirect_url,
            status_code=303,
            headers={"Cache-Control": "no-store"},
        )

    def _render_consent_page(
        self,
        tx_id: str,
        pending: _PendingConsent,
        *,
        error_message: str | None,
        status_code: int = 200,
    ) -> HTMLResponse:
        client_label = html.escape(pending.client_name)
        redirect_label = html.escape(str(pending.params.redirect_uri))
        scopes_label = html.escape(" ".join(pending.params.scopes or [DEFAULT_SCOPE]))
        error_html = (
            f'<p style="color:#b91c1c;font-weight:600">{html.escape(error_message)}</p>'
            if error_message
            else ""
        )
        body = (
            "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Authorize FormulaGraph Lab MCP</title>"
            "<style>body{font-family:system-ui,sans-serif;max-width:480px;margin:48px auto;"
            "padding:24px;color:#0f172a;background:#f8fafc}main{background:#fff;padding:24px;"
            "border:1px solid #cbd5e1;border-radius:10px}code{word-break:break-all;"
            "background:#f1f5f9;padding:2px 4px;border-radius:4px}input[type=password]{"
            "width:100%;padding:10px;margin:8px 0 16px;box-sizing:border-box}"
            "button{padding:10px 16px;margin-right:8px;cursor:pointer}</style></head><body>"
            "<main><h1>Authorize FormulaGraph Lab MCP</h1>"
            f"<p><strong>Client:</strong> <code>{client_label}</code></p>"
            f"<p><strong>Redirect URI:</strong> <code>{redirect_label}</code></p>"
            f"<p><strong>Scopes:</strong> <code>{scopes_label}</code></p>"
            f"{error_html}"
            "<form method='post' action='/oauth/consent'>"
            f"<input type='hidden' name='tx' value='{html.escape(tx_id)}'>"
            f"<input type='hidden' name='csrf_token' value='{html.escape(pending.csrf_token)}'>"
            "<label for='owner_secret'>Owner secret</label>"
            "<input id='owner_secret' name='owner_secret' type='password' autocomplete='off' "
            "required>"
            "<button type='submit' name='decision' value='approve'>Approve</button>"
            "<button type='submit' name='decision' value='deny' formnovalidate>Deny</button>"
            "</form></main></body></html>"
        )
        response = HTMLResponse(
            body,
            status_code=status_code,
            headers=_consent_page_headers(str(pending.params.redirect_uri)),
        )
        response.set_cookie(
            key=CSRF_COOKIE_NAME,
            value=pending.csrf_token,
            max_age=PENDING_TX_TTL_SECONDS,
            httponly=True,
            secure=self.issuer_url.startswith("https://"),
            samesite="lax",
            path="/oauth/consent",
        )
        return response

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        self._prune_expired(time.time())
        record = self._auth_codes.get(authorization_code)
        if record is None or record.client_id != client.client_id:
            return None
        return record

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        self._auth_codes.pop(authorization_code.code, None)
        resource = authorization_code.resource or self.resource_server_url
        return self._issue_token_pair(
            client_id=client.client_id or authorization_code.client_id,
            scopes=list(authorization_code.scopes),
            resource=resource,
            subject=authorization_code.subject or "owner",
        )

    def _issue_token_pair(
        self,
        *,
        client_id: str,
        scopes: list[str],
        resource: str,
        subject: str,
    ) -> OAuthToken:
        now = int(time.time())
        access_claims = {
            "iss": self.issuer_url,
            "sub": subject,
            "client_id": client_id,
            "scopes": scopes,
            "resource": resource,
            "iat": now,
            "exp": now + self._access_token_ttl,
            "jti": secrets.token_urlsafe(16),
        }
        refresh_claims = {
            "iss": self.issuer_url,
            "sub": subject,
            "client_id": client_id,
            "scopes": scopes,
            "resource": resource,
            "iat": now,
            "exp": now + self._refresh_token_ttl,
            "jti": secrets.token_urlsafe(16),
        }
        return OAuthToken(
            access_token=self._sign_token("fgl_at1", access_claims),
            token_type="Bearer",
            expires_in=self._access_token_ttl,
            scope=" ".join(scopes),
            refresh_token=self._sign_token("fgl_rt1", refresh_claims),
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        claims = self._verify_token("fgl_rt1", refresh_token)
        if claims is None or claims.get("client_id") != client.client_id:
            return None
        scopes = claims.get("scopes")
        if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes):
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=str(claims["client_id"]),
            scopes=list(scopes),
            expires_at=int(claims["exp"]),
            resource=str(claims.get("resource") or self.resource_server_url),
            subject=str(claims.get("sub") or "owner"),
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        # Rotate refresh token by revoking the presented one immediately.
        await self.revoke_token(refresh_token)
        effective_scopes = scopes or list(refresh_token.scopes)
        return self._issue_token_pair(
            client_id=client.client_id or refresh_token.client_id,
            scopes=effective_scopes,
            resource=refresh_token.resource or self.resource_server_url,
            subject=refresh_token.subject or "owner",
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        claims = self._verify_token("fgl_at1", token)
        if claims is None:
            return None
        scopes = claims.get("scopes")
        if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes):
            return None
        return AccessToken(
            token=token,
            client_id=str(claims["client_id"]),
            scopes=list(scopes),
            expires_at=int(claims["exp"]),
            resource=str(claims.get("resource") or self.resource_server_url),
            subject=str(claims.get("sub") or "owner"),
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        prefix = "fgl_at1" if isinstance(token, AccessToken) else "fgl_rt1"
        claims = self._verify_token(prefix, token.token)
        if claims is None:
            return
        jti = str(claims["jti"])
        exp = float(claims["exp"])
        while len(self._revoked_jtis) >= MAX_REVOKED_JTIS:
            self._revoked_jtis.popitem(last=False)
        self._revoked_jtis[jti] = exp
        self._save_state()
