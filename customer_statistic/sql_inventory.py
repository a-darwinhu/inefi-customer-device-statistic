"""Read-only current SQL inventory and group relationships.

The snapshot describes current query observations, not historical memberships or
unenrollment timestamps. Connection strings and driver messages are never logged.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
from typing import Callable
import uuid

from .config import ConfigError
from .exporter import ExportError, safe_path, write_bytes, write_json
from .queries import utc_text


class SqlInventoryError(ExportError):
    """A safe error whose text never contains driver credentials or response bodies."""


CUSTOMER_SQL = """SELECT DISTINCT
    c.cid AS customer_id,
    c.customername AS customer_name,
    l.customeridentity AS customer_identity
FROM dbo.licenses AS l
INNER JOIN dbo.customers AS c ON c.customername = l.customername
WHERE l.customeridentity = ?;
"""

DEVICES_SQL = """SELECT
    n.CustomerId AS customer_id,
    n.NodeId AS node_id,
    n.DeviceId AS device_id,
    n.DeviceName AS device_name,
    n.ModelId AS model_id,
    model.ModelName AS model,
    n.StateId AS state_id,
    state.StateName AS state_name,
    n.RegisterDate AS registered_at_sql,
    n.LastUpdate AS last_update_sql
FROM dbo.ViperNode AS n
LEFT JOIN dbo.ViperModelList AS model ON model.ModelId = n.ModelId
LEFT JOIN dbo.ViperNodeState AS state ON state.StateId = n.StateId
WHERE n.CustomerId = ?
ORDER BY n.DeviceId;
"""

GROUPS_SQL = """SELECT
    g.CustomerId AS customer_id,
    g.GroupId AS group_id,
    g.GroupName AS group_name,
    g.GroupUUID AS group_uuid,
    g.StatusId AS status_id
FROM dbo.ViperGroup AS g
WHERE g.CustomerId = ?
ORDER BY g.GroupId;
"""

MEMBERSHIPS_SQL = """SELECT DISTINCT
    n.CustomerId AS customer_id,
    n.DeviceId AS device_id,
    g.GroupId AS group_id
FROM dbo.ViperNode AS n
INNER JOIN dbo.ViperGroupNodeRelationship AS membership
    ON membership.NodeId = n.NodeId
LEFT JOIN dbo.ViperGroup AS g
    ON g.GroupId = membership.GroupId
   AND g.CustomerId = n.CustomerId
WHERE n.CustomerId = ?
ORDER BY n.DeviceId, g.GroupId;
"""

RELATIONSHIPS_SQL = """SELECT DISTINCT
    child.CustomerId AS customer_id,
    parent.GroupId AS parent_group_id,
    child.GroupId AS child_group_id
FROM dbo.ViperGroup2GroupRelationship AS hierarchy
INNER JOIN dbo.ViperGroup AS child
    ON child.GroupId = hierarchy.SlaveGroupId
LEFT JOIN dbo.ViperGroup AS parent
    ON parent.GroupId = hierarchy.MasterGroupId
   AND parent.CustomerId = child.CustomerId
WHERE child.CustomerId = ?
ORDER BY parent.GroupId, child.GroupId;
"""

QUERY_TEMPLATES = {
    "customer": CUSTOMER_SQL, "devices": DEVICES_SQL, "groups": GROUPS_SQL,
    "memberships": MEMBERSHIPS_SQL, "relationships": RELATIONSHIPS_SQL,
}


def _odbc_value(value: str) -> str:
    """ODBC brace quoting keeps delimiters and closing braces within one value."""
    return "{" + str(value).replace("}", "}}") + "}"


def _positive_int(value, label: str) -> int:
    if isinstance(value, bool):
        raise SqlInventoryError(f"SQL returned an invalid {label}.")
    try:
        number = int(value)
    except (ValueError, TypeError, OverflowError):
        raise SqlInventoryError(f"SQL returned an invalid {label}.") from None
    if number <= 0 or isinstance(value, (float, Decimal)) and number != value:
        raise SqlInventoryError(f"SQL returned an invalid {label}.")
    return number


def _setting(settings, name: str, default=""):
    return getattr(settings, name, default)


def _parse_connection_string(value: str) -> dict[str, str]:
    """Parse ODBC braces or ADO.NET quotes without splitting password delimiters."""
    if not isinstance(value, str) or len(value) > 65536 or "\0" in value:
        raise ConfigError("SQL_CONNECTION_STRING is not a supported connection string.")
    fields, cursor, length = {}, 0, len(value)
    while cursor < length:
        while cursor < length and (value[cursor].isspace() or value[cursor] == ";"):
            cursor += 1
        if cursor == length:
            break
        begin = cursor
        while cursor < length and value[cursor] not in "=;\r\n":
            cursor += 1
        if cursor == length or value[cursor] != "=":
            raise ConfigError("SQL_CONNECTION_STRING has an invalid key/value pair.")
        key = re.sub(r"[\s_-]+", "", value[begin:cursor].strip().casefold())
        if not key:
            raise ConfigError("SQL_CONNECTION_STRING has an empty keyword.")
        cursor += 1
        while cursor < length and value[cursor].isspace():
            cursor += 1
        if cursor < length and value[cursor] in "{'\"":
            opening = value[cursor]
            closing = "}" if opening == "{" else opening
            cursor += 1
            pieces = []
            closed = False
            while cursor < length:
                character = value[cursor]
                if character == closing:
                    if cursor + 1 < length and value[cursor + 1] == closing:
                        pieces.append(closing)
                        cursor += 2
                        continue
                    cursor += 1
                    closed = True
                    break
                pieces.append(character)
                cursor += 1
            if not closed:
                raise ConfigError("SQL_CONNECTION_STRING has an unterminated quoted or braced value.")
            result = "".join(pieces)
            while cursor < length and value[cursor].isspace():
                cursor += 1
            if cursor < length and value[cursor] != ";":
                raise ConfigError("SQL_CONNECTION_STRING has trailing text after a quoted value.")
        else:
            begin = cursor
            while cursor < length and value[cursor] != ";":
                cursor += 1
            result = value[begin:cursor].strip()
        if key in fields:
            raise ConfigError("SQL_CONNECTION_STRING repeats a keyword.")
        fields[key] = result
        if cursor < length:
            cursor += 1
    return fields


def _direct_connection_string(settings, value: str) -> str:
    aliases = {
        "server": "Server", "datasource": "Server", "address": "Server", "addr": "Server", "networkaddress": "Server",
        "database": "Database", "initialcatalog": "Database", "driver": "Driver",
        "uid": "UID", "userid": "UID", "username": "UID", "user": "UID", "pwd": "PWD", "password": "PWD",
        "authentication": "Authentication", "trustedconnection": "Trusted_Connection", "integratedsecurity": "Trusted_Connection",
        "encrypt": "Encrypt", "trustservercertificate": "TrustServerCertificate", "applicationintent": "ApplicationIntent",
        "app": "APP", "applicationname": "APP", "connectiontimeout": "Connection Timeout", "connecttimeout": "Connection Timeout",
    }
    # These ADO.NET client behaviors are unnecessary for sequential read-only SELECTs.
    ignored = {"persistsecurityinfo", "multipleactiveresultsets", "marsconnection", "pooling", "packetsize", "workstationid", "wsid"}
    fields = {}
    for name, content in _parse_connection_string(value).items():
        if name in ignored:
            continue
        canonical = aliases.get(name)
        if canonical is None:
            raise ConfigError("SQL_CONNECTION_STRING contains an unsupported keyword. Use a SQL Server ODBC or ADO.NET connection string.")
        if canonical in fields:
            raise ConfigError("SQL_CONNECTION_STRING repeats equivalent keywords.")
        fields[canonical] = content
    if not fields.get("Server") or not fields.get("Database"):
        raise ConfigError("SQL_CONNECTION_STRING must provide Server/Data Source and Database/Initial Catalog.")
    driver = fields.get("Driver") or str(_setting(settings, "sql_odbc_driver", "ODBC Driver 18 for SQL Server"))
    if not re.fullmatch(r"ODBC Driver (17|18) for SQL Server", driver, re.IGNORECASE):
        raise ConfigError("SQL_CONNECTION_STRING requires Microsoft ODBC Driver 17 or 18 for SQL Server.")
    encrypt = fields.get("Encrypt", "yes").strip().casefold()
    if encrypt not in {"true", "yes", "1", "mandatory", "strict"}:
        raise ConfigError("SQL_CONNECTION_STRING must enable Encrypt=yes/true.")
    if encrypt == "strict" and "18" not in driver:
        raise ConfigError("Encrypt=strict requires Microsoft ODBC Driver 18.")
    trust = fields.get("TrustServerCertificate", "no").strip().casefold()
    if trust not in {"false", "no", "0"}:
        raise ConfigError("SQL_CONNECTION_STRING must set TrustServerCertificate=no/false.")
    intent = fields.get("ApplicationIntent", "ReadOnly").strip().casefold().replace(" ", "")
    if intent != "readonly":
        raise ConfigError("SQL_CONNECTION_STRING must use ApplicationIntent=ReadOnly when explicitly supplied.")
    trusted = fields.get("Trusted_Connection", "no").strip().casefold()
    if trusted not in {"true", "yes", "1", "sspi", "false", "no", "0"}:
        raise ConfigError("SQL_CONNECTION_STRING has an unsupported Integrated Security value.")
    integrated = trusted in {"true", "yes", "1", "sspi"}
    auth = re.sub(r"[\s_-]+", "", fields.get("Authentication", "").casefold())
    if auth and auth not in {"sqlpassword", "activedirectoryserviceprincipal", "activedirectoryintegrated"}:
        raise ConfigError("SQL_CONNECTION_STRING authentication must be SQL password, service principal or integrated authentication.")
    if integrated and (fields.get("UID") or fields.get("PWD") or auth):
        raise ConfigError("SQL_CONNECTION_STRING combines conflicting integrated and explicit authentication settings.")
    if not integrated and auth != "activedirectoryintegrated" and (not fields.get("UID") or not fields.get("PWD")):
        raise ConfigError("SQL_CONNECTION_STRING must include User ID/UID and Password/PWD for its authentication mode.")
    timeout = int(_setting(settings, "sql_timeout", 30))
    if not 1 <= timeout <= 600:
        raise ConfigError("SQL_TIMEOUT_SECONDS must be between 1 and 600.")
    parts = ["Driver=" + _odbc_value(driver), "Server=" + _odbc_value(fields["Server"]),
             "Database=" + _odbc_value(fields["Database"]), "Encrypt=" + ("strict" if encrypt == "strict" else "yes"),
             "TrustServerCertificate=no", "ApplicationIntent=ReadOnly",
             "APP=" + _odbc_value(fields.get("APP", "inefi-customer-device-statistic")), "Connection Timeout=" + str(timeout)]
    if integrated:
        parts.append("Trusted_Connection=yes")
    else:
        if fields.get("UID"):
            parts.append("UID=" + _odbc_value(fields["UID"]))
        if fields.get("PWD"):
            parts.append("PWD=" + _odbc_value(fields["PWD"]))
        modes = {"": "SqlPassword", "sqlpassword": "SqlPassword", "activedirectoryserviceprincipal": "ActiveDirectoryServicePrincipal", "activedirectoryintegrated": "ActiveDirectoryIntegrated"}
        parts.append("Authentication=" + modes[auth])
    return ";".join(parts) + ";"


def connection_string(settings) -> str:
    """Construct an encrypted ODBC string. Never print or persist the return value."""
    validator = getattr(settings, "validate_sql", None)
    if callable(validator):
        validator()
    direct = _setting(settings, "sql_connection_string")
    if direct:
        return _direct_connection_string(settings, direct)
    server = str(_setting(settings, "sql_server")).strip()
    database = str(_setting(settings, "sql_database")).strip()
    driver = str(_setting(settings, "sql_odbc_driver", "ODBC Driver 18 for SQL Server")).strip()
    mode = str(_setting(settings, "sql_auth_mode", "sql-password")).strip()
    if not server or not database or not driver:
        raise ConfigError("Set SQL_SERVER, SQL_DATABASE and SQL_ODBC_DRIVER in settings_local.py or the environment.")
    try:
        port, timeout = int(_setting(settings, "sql_port", 1433)), int(_setting(settings, "sql_timeout", 30))
    except (TypeError, ValueError, OverflowError):
        raise ConfigError("SQL_PORT and SQL_TIMEOUT_SECONDS must be valid quoted integers.") from None
    if not 1 <= port <= 65535 or not 1 <= timeout <= 600:
        raise ConfigError("SQL_PORT or SQL_TIMEOUT_SECONDS is outside the supported range.")
    if any(char in server + database + driver for char in "\r\n\0"):
        raise ConfigError("SQL connection settings contain invalid control characters.")
    if "\\" in server or "," in server:
        endpoint = server
    else:
        endpoint = (server if server.lower().startswith("tcp:") else "tcp:" + server) + "," + str(port)
    fields = ["Driver=" + _odbc_value(driver), "Server=" + _odbc_value(endpoint),
              "Database=" + _odbc_value(database), "Encrypt=yes", "TrustServerCertificate=no",
              "ApplicationIntent=ReadOnly", "APP=" + _odbc_value("inefi-customer-device-statistic"),
              "Connection Timeout=" + str(timeout)]
    if mode == "sql-password":
        username, password = _setting(settings, "sql_username"), _setting(settings, "sql_password")
        if not username or not password:
            raise ConfigError("Set SQL_USERNAME and SQL_PASSWORD for SQL_AUTH_MODE=sql-password.")
        fields.extend(["UID=" + _odbc_value(username), "PWD=" + _odbc_value(password), "Authentication=SqlPassword"])
    elif mode == "active-directory-service-principal":
        client, secret = _setting(settings, "client_id"), _setting(settings, "client_secret")
        if not client or not secret:
            raise ConfigError("Set APP_REGISTRATION_CLIENT_ID and APP_REGISTRATION_CLIENT_SECRET for SQL service-principal authentication.")
        fields.extend(["UID=" + _odbc_value(client), "PWD=" + _odbc_value(secret),
                       "Authentication=ActiveDirectoryServicePrincipal"])
    elif mode == "windows":
        fields.append("Trusted_Connection=yes")
    else:
        raise ConfigError("SQL_AUTH_MODE must be sql-password, active-directory-service-principal or windows.")
    return ";".join(fields) + ";"


def _driver_error(exc: Exception, operation: str) -> SqlInventoryError:
    state = exc.args[0] if exc.args else None
    state_text = f" (SQLSTATE {state})" if isinstance(state, str) and re.fullmatch(r"[0-9A-Z]{5}", state) else ""
    return SqlInventoryError(
        f"SQL {operation} failed{state_text}. Check the server, database, authentication, read permissions and network access. "
        "Driver response details were omitted to protect credentials. The previous inventory was preserved."
    )


def _select(connection, sql: str, parameters: tuple, timeout: int) -> list[dict]:
    cursor = None
    try:
        cursor = connection.cursor()
        cursor.execute(sql, parameters)
        description = cursor.description
        if not description:
            raise SqlInventoryError("SQL did not return the expected inventory result set.")
        names = [item[0] for item in description]
        if any(not isinstance(name, str) for name in names) or len(set(names)) != len(names):
            raise SqlInventoryError("SQL returned invalid inventory column definitions.")
        result = []
        for row in cursor.fetchall():
            if len(row) != len(names):
                raise SqlInventoryError("SQL returned an incomplete inventory row.")
            result.append(dict(zip(names, row)))
        return result
    except SqlInventoryError:
        raise
    except Exception as exc:
        raise _driver_error(exc, "inventory query") from None
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass


def _date_value(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _text(value, label: str, *, allow_empty: bool = False) -> str:
    if value is None and allow_empty:
        return ""
    if not isinstance(value, str) or not allow_empty and not value.strip():
        raise SqlInventoryError(f"SQL returned an invalid {label}.")
    return value.strip()


def _tenant_rows(rows: list[dict], customer_id: int) -> None:
    for row in rows:
        if _positive_int(row.get("customer_id"), "customer ID") != customer_id:
            raise SqlInventoryError("SQL returned a different customer's inventory. The snapshot was rejected.")


def _normalize(devices_raw: list[dict], groups_raw: list[dict], memberships_raw: list[dict],
               relationships_raw: list[dict], customer_id: int) -> tuple[list, list, list, list]:
    for rows in (devices_raw, groups_raw, memberships_raw, relationships_raw):
        _tenant_rows(rows, customer_id)
    devices, groups = [], []
    device_ids, group_ids, node_ids = set(), set(), set()
    for row in devices_raw:
        device_id = _text(row.get("device_id"), "device ID")
        node_id = _positive_int(row.get("node_id"), "node ID")
        if device_id in device_ids or node_id in node_ids:
            raise SqlInventoryError("SQL returned duplicate device or node identifiers. The snapshot was rejected.")
        device_ids.add(device_id)
        node_ids.add(node_id)
        devices.append({
            "device_id": device_id, "node_id": node_id,
            "device_name": _text(row.get("device_name"), "device name", allow_empty=True),
            "model_id": _positive_int(row.get("model_id"), "model ID"),
            "model": _text(row.get("model"), "model name", allow_empty=True),
            "state_id": _positive_int(row.get("state_id"), "node state ID"),
            "state_name": _text(row.get("state_name"), "node state name", allow_empty=True),
            "registered_at_sql": _date_value(row.get("registered_at_sql")),
            "last_update_sql": _date_value(row.get("last_update_sql")),
            "current_sql_presence": "present",
        })
    for row in groups_raw:
        group_id = _positive_int(row.get("group_id"), "group ID")
        if group_id in group_ids:
            raise SqlInventoryError("SQL returned duplicate group identifiers. The snapshot was rejected.")
        group_ids.add(group_id)
        groups.append({"group_id": group_id, "group_name": _text(row.get("group_name"), "group name"),
                       "group_uuid": _text(row.get("group_uuid"), "group UUID", allow_empty=True),
                       "status_id": _positive_int(row.get("status_id"), "group status ID")})
    memberships, seen = [], set()
    for row in memberships_raw:
        device_id, group_id = _text(row.get("device_id"), "membership device ID"), _positive_int(row.get("group_id"), "membership group ID")
        if device_id not in device_ids or group_id not in group_ids:
            raise SqlInventoryError("SQL inventory changed during the read or contains an unresolved membership. Retry the read; the previous snapshot was preserved.")
        pair = device_id, group_id
        if pair not in seen:
            memberships.append({"device_id": device_id, "group_id": group_id})
            seen.add(pair)
    relationships, seen = [], set()
    for row in relationships_raw:
        parent = _positive_int(row.get("parent_group_id"), "parent group ID")
        child = _positive_int(row.get("child_group_id"), "child group ID")
        if parent not in group_ids or child not in group_ids:
            raise SqlInventoryError("SQL inventory changed during the read or contains an unresolved group relationship. Retry the read; the previous snapshot was preserved.")
        pair = parent, child
        if pair not in seen:
            relationships.append({"parent_group_id": parent, "child_group_id": child})
            seen.add(pair)
    return (sorted(devices, key=lambda row: row["device_id"]), sorted(groups, key=lambda row: row["group_id"]),
            sorted(memberships, key=lambda row: (row["device_id"], row["group_id"])),
            sorted(relationships, key=lambda row: (row["parent_group_id"], row["child_group_id"])))


def import_sql_inventory(settings, *, connector=None, progress: Callable[[str], None] | None = None) -> dict:
    """Fetch all current customer devices/groups with parameterized SELECT statements."""
    tell = progress or (lambda _: None)
    identity = settings.customer_identity
    customer_dir = Path(settings.customer_dir).resolve()
    binding = safe_path(customer_dir, "customer.json")
    if not binding.is_file() or json.loads(binding.read_text(encoding="utf-8-sig")).get("customer_identity") != identity:
        raise SqlInventoryError("Initialize the matching customer folder before importing SQL inventory.")
    metadata = safe_path(customer_dir, "metadata")
    queries = safe_path(customer_dir, "queries")
    if metadata != customer_dir / "metadata" or queries != customer_dir / "queries":
        raise SqlInventoryError("SQL inventory output folders must not be aliases into other customer output.")
    current_path = safe_path(metadata, "sql_inventory.json")
    if current_path != metadata / "sql_inventory.json":
        raise SqlInventoryError("SQL inventory target must be a regular customer metadata path.")
    # Validate all configuration before importing a connector or opening a network connection.
    dsn = connection_string(settings)
    timeout = int(_setting(settings, "sql_timeout", 30))
    if connector is None:
        try:
            import pyodbc
        except ImportError:
            raise ConfigError("Install pyodbc in the project environment before importing SQL inventory.") from None
        # A driver explicitly supplied in the private connection string takes priority.
        driver = _parse_connection_string(dsn).get("driver", "")
        if driver.casefold() not in {name.casefold() for name in pyodbc.drivers()}:
            raise ConfigError("The configured SQL_ODBC_DRIVER is not installed. Install Microsoft ODBC Driver for SQL Server or select an installed version.")
        connector = pyodbc.connect
    started = datetime.now(timezone.utc)
    tell("Reading current SQL customer inventory and group relationships; no database changes will be made.")
    connection = None
    try:
        try:
            connection = connector(dsn, autocommit=True, timeout=timeout)
            connection.timeout = timeout
        except Exception as exc:
            raise _driver_error(exc, "connection") from None
        customer_rows = _select(connection, CUSTOMER_SQL, (identity,), timeout)
        candidates = {}
        for row in customer_rows:
            cid = _positive_int(row.get("customer_id"), "customer ID")
            found_identity = _text(row.get("customer_identity"), "customer identity")
            if found_identity.casefold() != identity.casefold():
                raise SqlInventoryError("SQL resolved a different customer identity. No inventory snapshot was saved.")
            candidates[cid] = _text(row.get("customer_name"), "customer name")
        if len(candidates) != 1:
            raise SqlInventoryError("SQL customer identity did not resolve to exactly one customer. No inventory snapshot was saved.")
        customer_id, sql_name = next(iter(candidates.items()))
        params = (customer_id,)
        devices_raw = _select(connection, DEVICES_SQL, params, timeout)
        groups_raw = _select(connection, GROUPS_SQL, params, timeout)
        memberships_raw = _select(connection, MEMBERSHIPS_SQL, params, timeout)
        relationships_raw = _select(connection, RELATIONSHIPS_SQL, params, timeout)
        devices, groups, memberships, relationships = _normalize(devices_raw, groups_raw, memberships_raw, relationships_raw, customer_id)
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
        dsn = ""
    completed = datetime.now(timezone.utc)
    snapshot_id = completed.strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:12]
    document = {
        "schema_version": 1, "snapshot_id": snapshot_id,
        "customer_identity": identity, "customer_id": customer_id, "customer_name": settings.customer_name,
        "sql_customer_name": sql_name, "source": "sql", "snapshot_kind": "current_inventory",
        "complete": True, "verified": True, "observed_at_utc": utc_text(started),
        "started_at_utc": utc_text(started), "completed_at_utc": utc_text(completed),
        "devices": devices, "groups": groups, "memberships": memberships, "relationships": relationships,
        "counts": {"devices": len(devices), "groups": len(groups), "memberships": len(memberships), "relationships": len(relationships)},
        "missing_device_interpretation": {
            "classification": "absent_current_inventory", "label": "Unenrolled (not in current SQL)",
            "basis": "User identifies devices absent from ViperNode as already unenrolled. Absence is evaluated only against a complete successful customer query.",
            "unenrolled_at_utc": None,
        },
        "consistency": "Separate parameterized SELECT observations during the stated read window; not a transactional historical snapshot.",
        "limitations": [
            "These are current SQL memberships and relationships, not group assignments at historical telemetry timestamps.",
            "A successful read proves which rows the configured SQL identity returned, not an independently verified absence of row-level permission filters.",
            "Absence from the current ViperNode query does not establish an unenrollment date or last historical group.",
            "A present ViperNode row can be inactive or pre-enrolled; current SQL presence alone is not an active-enrollment claim.",
            "SQL RegisterDate and LastUpdate are preserved as returned. Naive SQL datetime values are not silently labeled UTC.",
            "ApplicationIntent=ReadOnly is a routing intent; a least-privilege SQL reader account is still required.",
        ],
        "query_sha256": {name: hashlib.sha256(sql.encode()).hexdigest() for name, sql in QUERY_TEMPLATES.items()},
    }
    metadata.mkdir(parents=True, exist_ok=True)
    queries.mkdir(parents=True, exist_ok=True)
    history = safe_path(metadata, "sql_inventory_history")
    if history != metadata / "sql_inventory_history":
        raise SqlInventoryError("SQL inventory history must not be an alias into other output.")
    # Save inspectable parameterized templates without credentials or query-result values.
    for name, sql in QUERY_TEMPLATES.items():
        write_bytes(safe_path(queries, f"sql_inventory_{name}.sql"),
                    ("-- Read-only parameterized SELECT. Bind customer_identity (customer lookup) or customer_id.\n" + sql).encode("utf-8"))
    if current_path.exists():
        write_bytes(safe_path(history, snapshot_id + "_previous.json"), current_path.read_bytes())
    # Replacement is atomic; a failed read or write leaves the previous current file intact.
    write_json(current_path, document)
    tell(f"SQL inventory saved: {len(devices)} current device rows, {len(groups)} groups and {len(relationships)} parent-child relationships.")
    return document

