"""Read string-only settings without executing private Python files."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import uuid
import warnings


class ConfigError(ValueError):
    """Configuration is missing or invalid. Messages never contain secret values."""


DEFAULTS = {
    "AUTH_MODE": "client-secret", "EXPORT_DAYS": "30", "EXPORT_SLICE_HOURS": "6",
    "EXPORT_MIN_SLICE_SECONDS": "60", "EXPORT_MAX_ROWS": "20000",
    "HTTP_TIMEOUT_SECONDS": "120",
    "SQL_AUTH_MODE": "sql-password", "SQL_ODBC_DRIVER": "ODBC Driver 18 for SQL Server",
    "SQL_PORT": "1433", "SQL_TIMEOUT_SECONDS": "30",
    "MONGODB_TIMEOUT_SECONDS": "30",
}
RESERVED_FOLDERS = {
    "customer_statistic", "requirements", "metadata_examples", "tests", "docs",
    "artifacts", "con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def read_private_settings(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        # Compiler warnings can include a source line containing a private secret.
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", SyntaxWarning)
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=path.name)
        if caught:
            raise ConfigError("Invalid string escape in settings_local.py. Use a raw quoted string, such as r\"...\", for connection strings containing backslashes.")
    except (SyntaxError, UnicodeError) as exc:
        raise ConfigError("settings_local.py must contain valid Python assignments to quoted strings (use # comments).") from None
    result = {}
    for node in tree.body:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
            raise ConfigError("settings_local.py permits only NAME = \"quoted string\" assignments and # comments.")
        key = node.targets[0].id
        if key in result:
            raise ConfigError(f"Duplicate setting: {key}.")
        result[key] = node.value.value
    return result


def validate_customer_name(name: str) -> str:
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", name)
            or name.endswith(".") or ".." in name
            or name.split(".")[0].lower() in RESERVED_FOLDERS):
        raise ConfigError("CUSTOMER_NAME must be a safe folder name (letters, digits, dot, dash, underscore; no reserved project/Windows names).")
    return name


def validate_identity(identity: str) -> str:
    if not identity or len(identity) > 256 or any(ord(c) < 32 for c in identity):
        raise ConfigError("CUSTOMER_IDENTITY must be a nonempty identity without control characters.")
    return identity


@dataclass(frozen=True)
class Settings:
    root: Path
    customer_identity: str
    customer_name: str
    subscription: str = ""
    tenant_id: str = ""
    client_id: str = ""
    client_secret: str = field(default="", repr=False)
    auth_mode: str = "client-secret"
    app_id: str = ""
    resource_name: str = ""
    days: int = 30
    slice_hours: float = 6
    min_slice_seconds: int = 60
    max_rows: int = 20000
    timeout: int = 120
    notion_token: str = field(default="", repr=False)
    notion_page_id: str = ""
    anthropic_model: str = ""
    anthropic_key: str = field(default="", repr=False)
    anthropic_workspace_id: str = ""
    sql_server: str = ""
    sql_database: str = ""
    sql_username: str = field(default="", repr=False)
    sql_password: str = field(default="", repr=False)
    sql_connection_string: str = field(default="", repr=False)
    sql_auth_mode: str = "sql-password"
    sql_odbc_driver: str = "ODBC Driver 18 for SQL Server"
    sql_port: int = 1433
    sql_timeout: int = 30
    mongodb_connection_string: str = field(default="", repr=False)
    mongodb_database: str = ""
    mongodb_collection: str = ""
    mongodb_timeout: int = 30

    @property
    def customer_dir(self) -> Path:
        return self.root / validate_customer_name(self.customer_name)

    def validate_customer(self) -> None:
        validate_identity(self.customer_identity)
        validate_customer_name(self.customer_name)

    def validate_azure(self) -> None:
        if self.auth_mode not in {"client-secret", "azure-cli"}:
            raise ConfigError("AUTH_MODE must be client-secret or azure-cli.")
        if self.auth_mode == "client-secret":
            for key, value in (("TENANT_ID", self.tenant_id), ("APP_REGISTRATION_CLIENT_ID", self.client_id),
                               ("APP_REGISTRATION_CLIENT_SECRET", self.client_secret)):
                if not value:
                    raise ConfigError(f"Set {key} in settings_local.py or the environment before a live export.")
        for key, value in (("TENANT_ID", self.tenant_id), ("SUB", self.subscription),
                           ("APP_REGISTRATION_CLIENT_ID", self.client_id), ("APP_INSIGHTS_APP_ID", self.app_id)):
            if value:
                try:
                    uuid.UUID(value)
                except ValueError:
                    raise ConfigError(f"{key} must be a UUID.") from None
        if not self.app_id and not (self.subscription and self.resource_name):
            raise ConfigError("Set APP_INSIGHTS_APP_ID, or SUB and APP_INSIGHTS_RESOURCE_NAME for read-only discovery.")

    def validate_sql(self) -> None:
        if self.sql_connection_string:
            # The SQL client validates/normalizes the private string without logging it.
            return
        for key, value in (("SQL_SERVER", self.sql_server), ("SQL_DATABASE", self.sql_database)):
            if not value:
                raise ConfigError(f"Set {key} in settings_local.py or the environment before importing SQL inventory.")
        if self.sql_auth_mode not in {"sql-password", "active-directory-service-principal", "windows"}:
            raise ConfigError("SQL_AUTH_MODE must be sql-password, active-directory-service-principal, or windows.")
        if not self.sql_odbc_driver:
            raise ConfigError("Set SQL_ODBC_DRIVER to an installed Microsoft SQL Server ODBC driver.")
        if self.sql_auth_mode == "sql-password":
            for key, value in (("SQL_USERNAME", self.sql_username), ("SQL_PASSWORD", self.sql_password)):
                if not value:
                    raise ConfigError(f"Set {key} for SQL login authentication.")
        if self.sql_auth_mode == "active-directory-service-principal":
            for key, value in (("APP_REGISTRATION_CLIENT_ID", self.client_id), ("APP_REGISTRATION_CLIENT_SECRET", self.client_secret)):
                if not value:
                    raise ConfigError(f"Set {key} for SQL Microsoft Entra application authentication.")


def load_settings(root: Path, overrides: dict[str, str] | None = None) -> Settings:
    local = read_private_settings(root / "settings_local.py")
    override = overrides or {}
    def get(key: str) -> str:
        return override.get(key, "").strip() or local.get(key, "").strip() or os.environ.get(key, "").strip() or DEFAULTS.get(key, "")
    def number(key: str, minimum: float, maximum: float, kind=int):
        try:
            value = kind(get(key))
        except (ValueError, OverflowError):
            raise ConfigError(f"{key} must be a quoted numeric value.") from None
        if not minimum <= value <= maximum:
            raise ConfigError(f"{key} must be between {minimum} and {maximum}.")
        return value
    return Settings(
        root=root.resolve(), customer_identity=get("CUSTOMER_IDENTITY"), customer_name=get("CUSTOMER_NAME"),
        subscription=get("SUB"), tenant_id=get("TENANT_ID"), client_id=get("APP_REGISTRATION_CLIENT_ID"),
        client_secret=get("APP_REGISTRATION_CLIENT_SECRET"), auth_mode=get("AUTH_MODE"),
        app_id=get("APP_INSIGHTS_APP_ID"), resource_name=get("APP_INSIGHTS_RESOURCE_NAME"),
        days=number("EXPORT_DAYS", 1, 365), slice_hours=number("EXPORT_SLICE_HOURS", 1/60, 24, float),
        min_slice_seconds=number("EXPORT_MIN_SLICE_SECONDS", 1, 3600), max_rows=number("EXPORT_MAX_ROWS", 1, 100000),
        timeout=number("HTTP_TIMEOUT_SECONDS", 10, 600), notion_token=get("NOTION_API_TOKEN"),
        notion_page_id=get("NOTION_REQUIREMENTS_PAGE_ID"), anthropic_model=get("ANTHROPIC_MODEL"),
        anthropic_key=get("ANTHROPIC_API_KEY"), anthropic_workspace_id=get("ANTHROPIC_WORKSPACE_ID"),
        sql_server=get("SQL_SERVER"), sql_database=get("SQL_DATABASE"), sql_username=get("SQL_USERNAME"),
        sql_password=get("SQL_PASSWORD"), sql_auth_mode=get("SQL_AUTH_MODE"), sql_odbc_driver=get("SQL_ODBC_DRIVER"),
        sql_connection_string=get("SQL_CONNECTION_STRING"),
        sql_port=number("SQL_PORT", 1, 65535), sql_timeout=number("SQL_TIMEOUT_SECONDS", 5, 300),
        mongodb_connection_string=get("MONGODB_CONNECTION_STRING"),
        mongodb_database=get("MONGODB_DATABASE"), mongodb_collection=get("MONGODB_COLLECTION"),
        mongodb_timeout=number("MONGODB_TIMEOUT_SECONDS", 5, 300),
    )

