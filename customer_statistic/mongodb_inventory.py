"""Read-only, customer-scoped MongoDB latest documents and export comparisons.

MongoDB stores current replacement documents. These snapshots never reconstruct
history or infer enrollment state; SQL remains the current inventory authority.
"""

from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime, timezone
from decimal import Decimal
import io
import json
import math
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qsl, urlsplit
import uuid

from .analysis import _dt, _sample
from .config import ConfigError, validate_identity
from .exporter import ExportError, file_hash, safe_path, write_bytes, write_json
from .pm_export import _manifest, _verified_rows
from .queries import utc_text


CONTENT_TYPES = ("dynamicData", "staticData", "deviceStatus")
LIMITATIONS = [
    "MongoDB documents describe latest stored values observed during this read, not 30-day history.",
    "MongoDB lastupdate is a server processing/update timestamp; export timestamps describe retained trace observations.",
    "Missing MongoDB documents do not establish unenrollment or a device's current connectivity; current SQL inventory is authoritative.",
    "Metric differences between observations at different times do not establish a device fault or explain its cause.",
    "The bounded read can observe concurrent document updates; it is not a transactional point-in-time snapshot.",
]


class MongoInventoryError(ExportError):
    """A safe error that never includes a MongoDB URI or driver response body."""


def _object(path: Path) -> dict:
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        raise MongoInventoryError("A required customer metadata file is missing or invalid.") from None
    if not isinstance(result, dict):
        raise MongoInventoryError("Customer metadata must contain a JSON object.")
    return result


def _metadata(directory: Path) -> Path:
    root = Path(directory).resolve()
    target = safe_path(root, "metadata")
    if target != root / "metadata":
        raise MongoInventoryError("MongoDB metadata must use the real customer metadata folder.")
    return target


def _file(parent: Path, name: str) -> Path:
    target = safe_path(parent, name)
    if target != parent.resolve() / name:
        raise MongoInventoryError("A MongoDB output path aliases another output location.")
    return target


def _device_key(value: object, identity: str) -> str:
    if (not isinstance(value, str) or not value or any(ord(c) < 32 for c in value)
            or not value.casefold().endswith("-" + identity.casefold())
            or len(value) <= len(identity) + 1):
        raise MongoInventoryError("A device ID is missing the requested customer identity suffix.")
    return value.casefold()


def _source_scope(directory: Path, identity: str) -> tuple[dict, dict, dict, dict[str, str], str]:
    """Verify SQL plus catalog provenance before constructing any database query."""
    validate_identity(identity)
    metadata = _metadata(directory)
    sql = _object(_file(metadata, "sql_inventory.json"))
    if (sql.get("customer_identity") != identity or sql.get("verified") is not True
            or sql.get("complete") is not True or sql.get("source") != "sql"
            or sql.get("snapshot_kind") != "current_inventory"
            or not isinstance(sql.get("devices"), list) or not sql.get("snapshot_id")):
        raise MongoInventoryError("A verified complete current SQL inventory for this customer is required.")
    manifest, _, manifest_sha = _manifest(directory, identity)
    catalog_path = safe_path(directory, "PM/pm_export.json")
    catalog = _object(catalog_path)
    if (catalog.get("customer_identity") != identity or catalog.get("run_id") != manifest.get("run_id")
            or catalog.get("manifest_sha256") != manifest_sha
            or catalog.get("start_utc") != manifest.get("start_utc")
            or catalog.get("end_utc") != manifest.get("end_utc")
            or catalog.get("total_records") != manifest.get("row_count")
            or not isinstance(catalog.get("devices"), list)
            or catalog.get("device_count") != len(catalog["devices"])):
        raise MongoInventoryError("The PM device catalog does not match the current frozen customer export.")
    targets: dict[str, str] = {}
    for row in sql["devices"]:
        if not isinstance(row, dict):
            raise MongoInventoryError("The current SQL inventory has an invalid device row.")
        device = row.get("device_id")
        targets[_device_key(device, identity)] = device
    catalog_keys, paths, total = set(), set(), 0
    for row in catalog["devices"]:
        if not isinstance(row, dict):
            raise MongoInventoryError("The PM device catalog has an invalid device row.")
        device = row.get("device_id")
        key = _device_key(device, identity)
        if key in catalog_keys:
            raise MongoInventoryError("The PM device catalog repeats a device ID.")
        catalog_keys.add(key)
        relative = row.get("relative_path")
        if (not isinstance(relative, str) or not relative.startswith("raw_dynamic_data/devices/")
                or ".." in relative or not relative.endswith(".csv")):
            raise MongoInventoryError("The PM catalog references an invalid device CSV path.")
        path = safe_path(directory / "PM", relative)
        if (path in paths or not path.is_file() or path.stat().st_size != row.get("size_bytes")
                or file_hash(path) != row.get("sha256")):
            raise MongoInventoryError("A PM device CSV changed or is missing; MongoDB lookup was stopped.")
        paths.add(path)
        count = row.get("record_count")
        if type(count) is not int or count < 0:
            raise MongoInventoryError("A PM device record count is invalid.")
        total += count
        targets[key] = device  # Retained telemetry spelling has priority over SQL casing.
    if total != manifest["row_count"]:
        raise MongoInventoryError("PM device record counts do not reconcile with the frozen export.")
    return sql, manifest, catalog, targets, manifest_sha


def _uri_options(uri: object) -> dict:
    if not isinstance(uri, str) or not uri.strip():
        raise ConfigError("MONGODB_CONNECTION_STRING is required for a MongoDB snapshot.")
    try:
        parsed = urlsplit(uri)
        if parsed.scheme not in {"mongodb", "mongodb+srv"} or not parsed.netloc or parsed.fragment:
            raise ValueError
        pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise ConfigError("MONGODB_CONNECTION_STRING is not a supported MongoDB URI.") from None
    options = {}
    for key, value in pairs:
        name = key.casefold()
        if name in options:
            raise ConfigError("MongoDB URI options must not repeat.")
        options[name] = value.casefold()
    for name in ("tls", "ssl"):
        if name in options and options[name] not in {"true", "1"}:
            raise ConfigError("MongoDB requires TLS encryption.")
    for name in ("tlsinsecure", "tlsallowinvalidcertificates", "tlsallowinvalidhostnames",
                 "ssl_match_hostname", "ssl_cert_reqs"):
        if name in options:
            secure = {"false", "0"} if name.startswith("tls") else {"true", "1", "cert_required", "2"}
            if options[name] not in secure:
                raise ConfigError("MongoDB certificate and hostname verification must remain enabled.")
    return {"tls": True, "tlsAllowInvalidCertificates": False, "tlsAllowInvalidHostnames": False}


def _bson():
    try:
        from bson import json_util
    except ImportError:
        raise MongoInventoryError("MongoDB snapshots require pymongo; install the project's dependencies.") from None
    return json_util


def _stamp(value: object) -> tuple[float, str]:
    if hasattr(value, "to_decimal"):
        value = value.to_decimal()
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise MongoInventoryError("A MongoDB document has a nonnumeric lastupdate timestamp.")
    try:
        numeric = float(value)
        if not math.isfinite(numeric):
            raise ValueError
        result = datetime.fromtimestamp(numeric, timezone.utc)
    except (ValueError, OverflowError, OSError):
        raise MongoInventoryError("A MongoDB document has an invalid lastupdate timestamp.") from None
    return numeric, utc_text(result)


def _provider_failure(error: Exception) -> str:
    """Expose only an allowlisted driver class and integral service error code."""
    names = {"ServerSelectionTimeoutError", "NetworkTimeout", "ExecutionTimeout", "OperationFailure",
             "ConfigurationError", "InvalidURI", "ConnectionFailure", "AutoReconnect", "AuthenticationFailure"}
    name = type(error).__name__
    label = name if name in names else "driver error"
    code = getattr(error, "code", None)
    suffix = f"; code {code}" if type(code) is int else ""
    return f"MongoDB read failed ({label}{suffix}). Check connectivity, read permission, TLS and the private connection settings."


def import_mongodb_snapshot(settings, *, client_factory=None,
                            progress: Callable[[str], None] | None = None) -> dict:
    """Capture only latest stored documents for verified customer-scoped IDs."""
    directory, identity = Path(settings.customer_dir).resolve(), settings.customer_identity
    sql, manifest, catalog, targets, manifest_sha = _source_scope(directory, identity)
    metadata = _metadata(directory)
    sql_sha = file_hash(_file(metadata, "sql_inventory.json"))
    catalog_sha = file_hash(safe_path(directory, "PM/pm_export.json"))
    uri = getattr(settings, "mongodb_connection_string", "")
    options = _uri_options(uri)
    timeout = getattr(settings, "mongodb_timeout", 30)
    if type(timeout) is not int or not 1 <= timeout <= 600:
        raise ConfigError("MONGODB_TIMEOUT must be an integer between 1 and 600 seconds.")
    database = getattr(settings, "mongodb_database", "") or "contents"
    collection = (getattr(settings, "mongodb_collection", "") or sql.get("sql_customer_name")
                  or sql.get("customer_name"))
    if (not isinstance(database, str) or not database or not isinstance(collection, str) or not collection
            or any(ord(c) < 32 for c in database + collection) or "$" in database + collection
            or any(c in database for c in '/\\. "')):
        raise ConfigError("MongoDB database and collection names are missing or invalid.")
    json_util = _bson()
    if client_factory is None:
        try:
            from pymongo import MongoClient
        except ImportError:
            raise MongoInventoryError("MongoDB snapshots require pymongo; install the project's dependencies.") from None
        client_factory = MongoClient
    cap = max(20, len(targets) * 20)
    started, client, cursor = utc_text(datetime.now(timezone.utc)), None, None
    latest, examined = {}, 0
    if progress:
        progress(f"Reading current MongoDB documents for {len(targets)} scoped devices.")
    try:
        if targets:
            client = client_factory(uri, **options, serverSelectionTimeoutMS=timeout * 1000,
                                    connectTimeoutMS=timeout * 1000, socketTimeoutMS=timeout * 1000,
                                    appname="inefi-customer-device-statistic", connect=False)
            # Exact values plus lowercase spellings accommodate known SQL/telemetry casing differences.
            query_ids = sorted({value for rows in (sql["devices"], catalog["devices"]) for row in rows
                                for value in (row["device_id"], row["device_id"].lower())})
            query = {"deviceId": {"$in": query_ids}, "contentType": {"$in": list(CONTENT_TYPES)}}
            cursor = client[database][collection].find(query, max_time_ms=timeout * 1000)
            cursor = cursor.limit(cap + 1).batch_size(min(200, cap + 1))
            for document in cursor:
                examined += 1
                if examined > cap:
                    raise MongoInventoryError("MongoDB returned more than the bounded document limit; no snapshot was published.")
                if not isinstance(document, dict):
                    raise MongoInventoryError("MongoDB returned an invalid document.")
                key = _device_key(document.get("deviceId"), identity)
                kind = document.get("contentType")
                if key not in targets or kind not in CONTENT_TYPES:
                    raise MongoInventoryError("MongoDB returned a document outside the requested customer device scope.")
                numeric, stamp = _stamp(document.get("lastupdate"))
                # Canonical Extended JSON preserves BSON types and is never evaluated.
                canonical = json.loads(json_util.dumps(document, json_options=json_util.CANONICAL_JSON_OPTIONS))
                signature = json.dumps(canonical, sort_keys=True, ensure_ascii=False)
                previous = latest.get((key, kind))
                if previous is None or (numeric, signature) > previous[:2]:
                    latest[key, kind] = (numeric, signature, canonical, stamp)
    except (MongoInventoryError, ConfigError):
        raise
    except Exception as error:
        raise MongoInventoryError(_provider_failure(error)) from None
    finally:
        for resource in (cursor, client):
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    pass
    completed = utc_text(datetime.now(timezone.utc))
    if (sql_sha != file_hash(_file(metadata, "sql_inventory.json"))
            or catalog_sha != file_hash(safe_path(directory, "PM/pm_export.json"))
            or manifest_sha != file_hash(safe_path(directory, "export_manifest.json"))):
        raise MongoInventoryError("Customer source metadata changed during the MongoDB read; no snapshot was published.")
    devices, counts = [], Counter()
    for key, device in sorted(targets.items()):
        documents, stamps = {}, {}
        for kind in CONTENT_TYPES:
            value = latest.get((key, kind))
            if value:
                documents[kind], stamps[kind] = value[2], value[3]
                counts[kind] += 1
        devices.append({"device_id": device, "documents": documents,
                        "lastupdate_utc": stamps, "mongo_available": bool(documents),
                        "mongo_presence": "documents_observed" if documents else "no_documents_observed"})
    snapshot_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ_") + uuid.uuid4().hex[:10]
    snapshot = {"schema_version": 1, "snapshot_id": snapshot_id, "source": "mongodb",
                "snapshot_kind": "latest_stored_documents", "verified": True, "complete": True,
                "customer_identity": identity, "customer_name": settings.customer_name,
                "sql_customer_id": sql.get("customer_id"), "sql_snapshot_id": sql["snapshot_id"],
                "sql_inventory_sha256": sql_sha, "pm_catalog_sha256": catalog_sha,
                "export_run_id": manifest["run_id"], "export_manifest_sha256": manifest_sha,
                "scope": "Verified current SQL inventory plus verified PM retained-export devices.",
                "query_started_at_utc": started, "query_completed_at_utc": completed,
                "observed_at_utc": completed, "document_encoding": "MongoDB Canonical Extended JSON",
                "documents_examined": examined, "document_limit": cap,
                "latest_document_count": len(latest), "document_counts": dict(counts),
                "target_device_count": len(targets), "devices": devices, "limitations": list(LIMITATIONS)}
    history = _file(metadata, "mongodb_inventory_history")
    write_json(_file(history, snapshot_id + ".json"), snapshot)
    write_json(_file(metadata, "mongodb_inventory.json"), snapshot)
    if progress:
        progress(f"Saved {len(latest)} latest MongoDB documents for {len(targets)} scoped devices.")
    return snapshot


def _metrics(sample: dict | None) -> dict:
    if sample is None:
        return {"cpu_usage": None, "cpu_temperature": None, "uptime_seconds": None,
                "peripheral_count": None, "peripheral_error_count": None,
                "peripheral_disconnected_count": None, "peripheral_unknown_count": None,
                "peripheral_healthy_count": None}
    result = {name: sample[name] for name in ("cpu_usage", "cpu_temperature", "uptime_seconds")}
    known = sample["has_peripherals"] and sample["missing_peripheral_ids"] == 0
    result["peripheral_count"] = len(sample["peripherals"]) if known else None
    counts = Counter(item["category"] for item in sample["peripherals"].values())
    for category in ("error", "disconnected", "unknown", "healthy"):
        result["peripheral_" + category + "_count"] = counts[category] if known else None
    return result


def compare_mongodb_snapshot(customer_dir: Path, identity: str) -> dict:
    """Compare latest Mongo dynamic values with each device's latest retained raw row."""
    directory = Path(customer_dir).resolve()
    validate_identity(identity)
    metadata = _metadata(directory)
    snapshot = _object(_file(metadata, "mongodb_inventory.json"))
    manifest, leaves, manifest_sha = _manifest(directory, identity)
    if (snapshot.get("customer_identity") != identity or snapshot.get("source") != "mongodb"
            or snapshot.get("verified") is not True or snapshot.get("complete") is not True
            or snapshot.get("snapshot_kind") != "latest_stored_documents"
            or snapshot.get("export_run_id") != manifest["run_id"]
            or snapshot.get("export_manifest_sha256") != manifest_sha
            or snapshot.get("sql_inventory_sha256") != file_hash(_file(metadata, "sql_inventory.json"))
            or not isinstance(snapshot.get("devices"), list)):
        raise MongoInventoryError("The MongoDB snapshot is not bound to this customer's current verified export.")
    targets = {}
    for device in snapshot["devices"]:
        if not isinstance(device, dict) or not isinstance(device.get("documents"), dict):
            raise MongoInventoryError("The MongoDB snapshot has an invalid device entry.")
        key = _device_key(device.get("device_id"), identity)
        if key in targets:
            raise MongoInventoryError("The MongoDB snapshot repeats a device.")
        targets[key] = device
    latest, scanned = {}, 0
    for leaf in leaves:
        for _, row in _verified_rows(directory, leaf, identity, "dynamic"):
            key = _device_key(row["device_id"], identity)
            if key not in targets:
                raise MongoInventoryError("Current export contains a device outside the captured MongoDB query scope.")
            stamp = _dt(row["logged_at_utc"])
            if stamp is None:
                raise MongoInventoryError("A retained export observation has an invalid timestamp.")
            # Raw timestamp text preserves submicrosecond ordering for otherwise tied observations.
            rank = (stamp, row["logged_at_utc"])
            if key not in latest or rank > latest[key][0]:
                latest[key] = (rank, row)
            scanned += 1
    if scanned != manifest["row_count"]:
        raise MongoInventoryError("Retained export rows do not reconcile with the current manifest.")
    json_util, results, summary = _bson(), [], Counter()
    for key, item in sorted(targets.items()):
        export = latest.get(key)
        raw = export[1] if export else None
        dynamic = item["documents"].get("dynamicData")
        mongo, mongo_stamp, source_stamp = None, None, None
        if dynamic is not None:
            try:
                mongo = json_util.loads(json.dumps(dynamic))
                if not isinstance(mongo, dict) or _device_key(mongo.get("deviceId"), identity) != key or mongo.get("contentType") != "dynamicData":
                    raise MongoInventoryError("A cached MongoDB document is outside its recorded device scope.")
                _, source_stamp = _stamp(mongo.get("lastupdate"))
                mongo_stamp = _dt(source_stamp)
            except MongoInventoryError:
                raise
            except Exception:
                raise MongoInventoryError("A cached MongoDB document has invalid Extended JSON.") from None
        payload = mongo.get("viperdata") if mongo else None
        if mongo is not None and not isinstance(payload, dict):
            raise MongoInventoryError("A cached MongoDB dynamic document has no object viperdata payload.")
        export_sample = _sample(raw, raw["dynamic_data"], export[0][0]) if raw else None
        mongo_sample = _sample({}, payload, mongo_stamp) if mongo else None
        export_metrics, mongo_metrics = _metrics(export_sample), _metrics(mongo_sample)
        if mongo is None:
            status = "mongo_dynamic_not_observed"
        elif raw is None:
            status = "export_dynamic_not_observed"
        elif mongo_stamp > export[0][0]:
            status = "mongo_newer_observation"
        elif mongo_stamp < export[0][0]:
            status = "mongo_older_observation"
        else:
            status = "same_observation_timestamp"
        result = {"device_id": item["device_id"], "status": status,
                  "mongo_available": bool(item["documents"]), "mongo_dynamic_available": mongo is not None,
                  "export_dynamic_available": raw is not None,
                  "export_logged_at_utc": raw["logged_at_utc"] if raw else None,
                  "mongodb_lastupdate_utc": source_stamp, "changed_fields": [],
                  "limitations": list(LIMITATIONS)}
        for metric in export_metrics:
            before, after = export_metrics[metric], mongo_metrics[metric]
            result["export_" + metric], result["mongo_" + metric] = before, after
            result[metric + "_delta"] = after - before if before is not None and after is not None else None
            if before is not None and after is not None and before != after:
                result["changed_fields"].append(metric)
        summary[status] += 1
        summary["devices_with_comparable_metrics"] += int(any(
            export_metrics[name] is not None and mongo_metrics[name] is not None for name in export_metrics))
        summary["devices_with_metric_differences"] += bool(result["changed_fields"])
        results.append(result)
    comparison = {"available": True, "schema_version": 1, "snapshot_id": snapshot["snapshot_id"],
                  "customer_identity": identity, "observed_at_utc": snapshot["observed_at_utc"],
                  "generated_at_utc": utc_text(datetime.now(timezone.utc)),
                  "scope": "Latest stored MongoDB dynamic document versus latest retained export row per device; not a history comparison.",
                  "export_run_id": manifest["run_id"], "export_manifest_sha256": manifest_sha,
                  "mongodb_inventory_sha256": file_hash(_file(metadata, "mongodb_inventory.json")),
                  "sql_inventory_sha256": snapshot["sql_inventory_sha256"],
                  "sql_snapshot_id": snapshot["sql_snapshot_id"],
                  "raw_rows_verified": scanned, "device_count": len(results),
                  "summary": dict(summary), "devices": results, "limitations": list(LIMITATIONS)}
    buffer = io.StringIO(newline="")
    fields = [name for name in results[0] if name != "limitations"] if results else ["device_id", "status"]
    writer = csv.DictWriter(buffer, fieldnames=fields, lineterminator="\r\n")
    writer.writeheader()
    for row in results:
        output = {name: row.get(name) for name in fields}
        output["changed_fields"] = "; ".join(row["changed_fields"])
        for name, value in output.items():
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")):
                output[name] = "'" + value
        writer.writerow(output)
    csv_path = _file(metadata, "mongodb_comparison.csv")
    write_bytes(csv_path, buffer.getvalue().encode("utf-8-sig"))
    comparison["comparison_csv_sha256"] = file_hash(csv_path)
    write_json(_file(metadata, "mongodb_comparison.json"), comparison)
    return comparison


def load_mongodb_comparison(customer_dir: Path, identity: str) -> dict | None:
    """Validate saved comparison provenance without rescanning the retained raw data.

    Missing files mean this optional feature is unavailable. Invalid or changed
    files fail closed; callers should omit the comparison until it is rebuilt.
    """
    directory = Path(customer_dir).resolve()
    validate_identity(identity)
    metadata = _metadata(directory)
    comparison_path = _file(metadata, "mongodb_comparison.json")
    if not comparison_path.is_file():
        return None
    comparison = _object(comparison_path)
    snapshot_path, sql_path = (_file(metadata, "mongodb_inventory.json"),
                               _file(metadata, "sql_inventory.json"))
    snapshot, sql = _object(snapshot_path), _object(sql_path)
    manifest, _, digest = _manifest(directory, identity)
    csv_path = _file(metadata, "mongodb_comparison.csv")
    if (comparison.get("available") is not True or comparison.get("customer_identity") != identity
            or comparison.get("schema_version") != 1 or not isinstance(comparison.get("devices"), list)
            or comparison.get("device_count") != len(comparison["devices"])
            or comparison.get("snapshot_id") != snapshot.get("snapshot_id")
            or snapshot.get("customer_identity") != identity or sql.get("customer_identity") != identity
            or snapshot.get("verified") is not True or snapshot.get("complete") is not True
            or snapshot.get("source") != "mongodb" or snapshot.get("snapshot_kind") != "latest_stored_documents"
            or sql.get("verified") is not True or sql.get("complete") is not True or sql.get("source") != "sql"
            or comparison.get("mongodb_inventory_sha256") != file_hash(snapshot_path)
            or comparison.get("sql_inventory_sha256") != file_hash(sql_path)
            or comparison.get("sql_inventory_sha256") != snapshot.get("sql_inventory_sha256")
            or comparison.get("sql_snapshot_id") != sql.get("snapshot_id")
            or comparison.get("export_run_id") != manifest["run_id"]
            or comparison.get("export_manifest_sha256") != digest
            or snapshot.get("export_manifest_sha256") != digest
            or comparison.get("raw_rows_verified") != manifest["row_count"]
            or not csv_path.is_file() or comparison.get("comparison_csv_sha256") != file_hash(csv_path)):
        raise MongoInventoryError("Saved MongoDB comparison files changed or do not match the current customer export and snapshots.")
    for row in comparison["devices"]:
        if not isinstance(row, dict):
            raise MongoInventoryError("The saved MongoDB comparison contains an invalid device row.")
        _device_key(row.get("device_id"), identity)
    return comparison
