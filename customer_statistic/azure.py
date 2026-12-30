"""Small read-only Azure client; tokens stay in process memory."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import http.client
import json
import shutil
import socket
import subprocess
import time
from urllib import error, parse, request

from .config import ConfigError, Settings


class AzureError(RuntimeError):
    pass


class SplitRequired(AzureError):
    """A window must be split; its response must not be committed."""


@dataclass
class HttpResult:
    data: dict
    size: int


def _json_request(url: str, *, data: bytes | None = None, headers: dict | None = None,
                  timeout: int = 120, max_bytes: int = 48 * 1024 * 1024, retries: int = 3) -> HttpResult:
    # Never follow redirects with bearer tokens or credentials.
    class NoRedirect(request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, hdrs, newurl):
            return None
    opener = request.build_opener(NoRedirect())
    for attempt in range(retries + 1):
        try:
            req = request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
            with opener.open(req, timeout=timeout) as response:
                raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise SplitRequired("Response exceeds the local size budget; split the time window.")
            try:
                payload = json.loads(raw)
            except (ValueError, UnicodeError):
                raise SplitRequired("Azure returned an invalid or incomplete JSON response.") from None
            if not isinstance(payload, dict):
                raise AzureError("Azure returned an unexpected response shape.")
            return HttpResult(payload, len(raw))
        except error.HTTPError as exc:
            status = exc.code
            retry_after = exc.headers.get("Retry-After", "")
            exc.close()
            if status == 429 and attempt < retries:
                try:
                    delay = max(1, min(float(retry_after), 30))
                except ValueError:
                    delay = min(2 ** attempt, 10)
                time.sleep(delay)
                continue
            if status in {408, 413, 500, 502, 503, 504}:
                raise SplitRequired(f"Azure HTTP {status}; retry with a smaller window.") from None
            if status in {401, 403}:
                raise AzureError(f"Azure HTTP {status}: verify the configured tenant, API audience, and Reader access to the telemetry resource/workspace.") from None
            raise AzureError(f"Azure HTTP {status}. Response body omitted to avoid leaking credentials or query data.") from None
        except (TimeoutError, socket.timeout):
            raise SplitRequired("Azure request timed out; split the time window.") from None
        except (http.client.HTTPException, ConnectionError):
            raise SplitRequired("Azure response was interrupted; retry with a smaller time window.") from None
        except error.URLError:
            if attempt < retries:
                time.sleep(min(2 ** attempt, 10))
                continue
            raise AzureError("Cannot connect to Azure. Check network access and retry; committed windows remain resumable.") from None
    raise AzureError("Azure retry budget exhausted.")


class TokenProvider:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._tokens: dict[str, tuple[str, float]] = {}

    def get(self, audience: str) -> str:
        cached = self._tokens.get(audience)
        if cached and cached[1] > time.time() + 120:
            return cached[0]
        settings = self.settings
        if settings.auth_mode == "azure-cli":
            az = shutil.which("az")
            if not az:
                raise ConfigError("Azure CLI is not installed. Use client-secret authentication or install/login to Azure CLI.")
            command = [az, "account", "get-access-token", "--resource", audience, "--output", "json"]
            if settings.tenant_id:
                command.extend(["--tenant", settings.tenant_id])
            if settings.subscription:
                command.extend(["--subscription", settings.subscription])
            try:
                result = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
                payload = json.loads(result.stdout) if result.returncode == 0 else {}
                token = payload.get("accessToken", "")
                expires = float(payload.get("expires_on", time.time() + 300))
            except (OSError, subprocess.TimeoutExpired, ValueError):
                raise AzureError("Could not obtain an Azure CLI token. Run az login for the configured tenant/subscription.") from None
            if not token:
                raise AzureError("Azure CLI authentication failed. Run az login for the configured tenant/subscription; CLI output was not logged.")
        else:
            form = parse.urlencode({"grant_type": "client_credentials", "client_id": settings.client_id,
                                    "client_secret": settings.client_secret, "scope": audience + "/.default"}).encode()
            payload = _json_request(
                f"https://login.microsoftonline.com/{settings.tenant_id}/oauth2/v2.0/token",
                data=form, headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=settings.timeout,
            ).data
            token = payload.get("access_token", "")
            expires = time.time() + int(payload.get("expires_in", 300))
            if not token:
                raise AzureError("Azure did not return an access token. Verify client-secret configuration.")
        self._tokens[audience] = token, expires
        return token


def decode_tables(payload: dict) -> list[dict]:
    if payload.get("error") or payload.get("partialError") or payload.get("errors"):
        # Azure can report PartialError with HTTP 200. Never accept its partial rows.
        detail = payload.get("error")
        code = str(detail.get("code", "")) if isinstance(detail, dict) else ""
        if code.lower() in {"badargumenterror", "syntaxerror", "semanticerror", "pathnotfounderror", "insufficientaccesserror"}:
            raise AzureError(f"Azure rejected the query ({code}); verify resource and schema. No partial rows were saved.")
        raise SplitRequired("Azure reported partial query results; split the time window.")
    tables = payload.get("tables")
    if not isinstance(tables, list) or not tables:
        raise SplitRequired("Azure response is missing the result table.")
    for table in tables:
        if not isinstance(table, dict):
            raise SplitRequired("Azure response contains an invalid table.")
        name = str(table.get("name", ""))
        if name.lower() in {"querystatus", "querycompletioninformation"}:
            try:
                cols = [c["name"].lower() for c in table.get("columns", [])]
            except (TypeError, KeyError, AttributeError):
                raise SplitRequired("Azure query status metadata is malformed.") from None
            for row in table.get("rows", []):
                values = dict(zip(cols, row))
                severity = values.get("severity")
                if severity is not None:
                    try:
                        if int(severity) <= 2:
                            raise SplitRequired("Azure query status indicates an incomplete result.")
                    except (ValueError, TypeError):
                        raise SplitRequired("Azure query status could not be validated.") from None
    primary = [t for t in tables if t.get("name") == "PrimaryResult"]
    if len(primary) != 1:
        raise SplitRequired("Azure response is missing a unique PrimaryResult table.")
    table = primary[0]
    try:
        columns = [column["name"] for column in table.get("columns", [])]
    except (KeyError, TypeError):
        raise SplitRequired("Azure response column definitions are malformed.") from None
    if (not columns or any(not isinstance(column, str) for column in columns)
            or len(set(columns)) != len(columns) or not isinstance(table.get("rows"), list)):
        raise SplitRequired("Azure response table is malformed.")
    output = []
    for row in table["rows"]:
        if not isinstance(row, list) or len(row) != len(columns):
            raise SplitRequired("Azure response contains an incomplete row.")
        output.append(dict(zip(columns, row)))
    return output


class AzureQueryClient:
    def __init__(self, settings: Settings):
        settings.validate_azure()
        self.settings = settings
        self.tokens = TokenProvider(settings)
        self.app_id = settings.app_id

    def resolve_application(self) -> str:
        if self.app_id:
            return self.app_id
        s = self.settings
        url = f"https://management.azure.com/subscriptions/{s.subscription}/providers/Microsoft.Insights/components?api-version=2015-05-01"
        matches = []
        while url:
            parsed = parse.urlparse(url)
            if parsed.scheme != "https" or parsed.hostname != "management.azure.com":
                raise AzureError("Azure returned an unexpected resource-list continuation URL.")
            payload = _json_request(url, headers={"Authorization": "Bearer " + self.tokens.get("https://management.azure.com")}, timeout=s.timeout).data
            for resource in payload.get("value", []):
                if resource.get("name", "").casefold() == s.resource_name.casefold():
                    matches.append(resource)
            url = payload.get("nextLink", "")
        if len(matches) != 1:
            raise ConfigError("Application Insights resource name did not resolve uniquely. Set APP_INSIGHTS_APP_ID explicitly.")
        self.app_id = matches[0].get("properties", {}).get("AppId", "")
        if not self.app_id:
            raise AzureError("The Application Insights resource did not return its AppId.")
        return self.app_id

    def query(self, kql: str) -> list[dict]:
        app_id = self.resolve_application()
        payload = _json_request(
            f"https://api.applicationinsights.io/v1/apps/{parse.quote(app_id, safe='')}/query",
            data=json.dumps({"query": kql}).encode(),
            headers={"Authorization": "Bearer " + self.tokens.get("https://api.applicationinsights.io"),
                     "Content-Type": "application/json", "Prefer": f"wait={self.settings.timeout}"},
            timeout=self.settings.timeout + 15,
        ).data
        return decode_tables(payload)

