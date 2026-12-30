"""Join current SQL memberships to retained PM data without rewriting raw records."""

from __future__ import annotations

from collections import defaultdict, deque
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
from typing import Any

from .exporter import ExportError, safe_path
from .queries import parse_utc, utc_text


class GroupHierarchyError(ExportError):
    """The raw-data catalog cannot safely receive group metadata."""


MAX_PATH_DEPTH = 100
MAX_PATHS_PER_GROUP = 128
MAX_TOTAL_PATHS = 50000

LIMITATIONS = [
    "SQL group membership is a current snapshot at the displayed observation time. It is not the group assignment at each historical telemetry timestamp.",
    "A device absent from a successful complete SQL inventory is labelled unenrolled/not in current SQL under the supplied customer policy. Its unenrollment date is unknown.",
    "Raw CSV devices and records are retained even when they are absent from SQL or have invalid/missing group relationships.",
    "Group names are display text. Filters must use group IDs because different groups can have identical names.",
    "SQL inventory is a read-only current lookup, not a historical audit. Concurrent database changes can make separately read device, membership and relationship rows inconsistent; visible relationship warnings require review.",
    "SQL ViperNode.RegisterDate is the ViperNode/Portal record creation timestamp as stored. Inactive pre-enrollment and bundle records can receive it before activation. Its timezone is unconfirmed; it does not confirm activation, DPS or IoT Hub enrollment and does not set enrollment cohorts.",
]


def _gid(value: Any) -> int:
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit() and int(value) > 0:
        return int(value)
    raise ValueError("Invalid group identifier.")


def _label(group: dict) -> str:
    return group["group_name"] or f"(unnamed group #{group['group_id']})"


def _read_snapshot(customer_dir: Path, identity: str, descriptor: dict) -> tuple[dict | None, str | None]:
    path = safe_path(customer_dir, "metadata/sql_inventory.json")
    if not path.is_file():
        return None, "A verified complete SQL inventory has not been imported; current membership and unenrollment status are unavailable."
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(snapshot, dict):
            raise ValueError()
        if (snapshot.get("schema_version") != 1 or snapshot.get("customer_identity") != identity
                or type(snapshot.get("customer_id")) is not int or snapshot["customer_id"] <= 0
                or snapshot.get("complete") is not True
                or snapshot.get("verified") is not True or snapshot.get("source") != "sql"
                or snapshot.get("snapshot_kind") != "current_inventory"
                or not isinstance(snapshot.get("snapshot_id"), str) or not snapshot["snapshot_id"]
                or snapshot.get("stale") is True or snapshot.get("refresh_failed") is True):
            raise ValueError()
        observed = parse_utc(snapshot["observed_at_utc"])
        if observed < parse_utc(descriptor["end_utc"]):
            return None, "The SQL snapshot predates the raw export end. Refresh SQL inventory before treating membership or absence as current."
        if observed > datetime.now(timezone.utc) + timedelta(minutes=5):
            return None, "The SQL snapshot observation time is in the future; current inventory status is unavailable."
        for key in ("devices", "groups", "memberships", "relationships"):
            if not isinstance(snapshot.get(key), list) or any(not isinstance(item, dict) for item in snapshot[key]):
                raise ValueError()
        return snapshot, None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None, "The SQL inventory is incomplete, invalid, or belongs to another customer. It was not used for current membership or unenrollment inference."


def _catalog_devices(descriptor: dict, identity: str) -> list[dict]:
    if not isinstance(descriptor, dict) or descriptor.get("customer_identity") != identity:
        raise GroupHierarchyError("The PM catalog belongs to another customer.")
    devices = descriptor.get("devices")
    if (not isinstance(devices, list) or any(not isinstance(row, dict)
            or not isinstance(row.get("device_id"), str) or not row["device_id"] for row in devices)):
        raise GroupHierarchyError("The PM catalog has invalid device rows.")
    if len({row["device_id"] for row in devices}) != len(devices):
        raise GroupHierarchyError("The PM catalog repeats a device ID.")
    try:
        if parse_utc(descriptor["start_utc"]) >= parse_utc(descriptor["end_utc"]):
            raise ValueError()
    except (ValueError, KeyError, TypeError, AttributeError):
        raise GroupHierarchyError("The PM catalog has an invalid export window.") from None
    return devices


def _previous_group(row: dict) -> str:
    source = row.get("metadata_source", {})
    source = source.get("group_name", {}) if isinstance(source, dict) else {}
    previous = row.get("group_name")
    if (isinstance(previous, str) and previous and not
            (isinstance(source, dict) and source.get("kind") in {"sql_inventory", "sql_current"})):
        return previous
    previous = row.get("historical_group_name")
    return previous if isinstance(previous, str) else ""


def _clear_current(row: dict):
    previous = _previous_group(row)
    row.update(group_name="", group_ids=[], group_names=[], group_paths=[], group_path="",
               group_path_entries=[], group_ancestor_ids=[], group_membership_scope="unavailable",
               group_membership_observed_at_utc=None, current_sql_present=None,
               sql_device_id=None, current_sql_device_name=None, sql_state_id=None,
               sql_model_id=None, sql_registered_at=None, registered_at_sql=None,
               sql_registered_at_timezone=None, unenrolled_at_utc=None, group_hierarchy_status="unavailable",
               sql_device_id_case_normalized=False, inventory_warning="")
    if previous:
        row["historical_group_name"] = previous
        row["historical_group_note"] = "Previously supplied non-SQL group text; not proof of membership at each telemetry timestamp."
    sources = row.get("metadata_source")
    sources = deepcopy(sources) if isinstance(sources, dict) else {}
    sources["group_name"] = {"kind": "unknown"}
    sources["sql_registered_at"] = {"kind": "unknown"}
    row["metadata_source"] = sources
    plural_sources = row.get("metadata_sources")
    plural_sources = deepcopy(plural_sources) if isinstance(plural_sources, dict) else {}
    plural_sources["group_name"] = {"kind": "unknown"}
    plural_sources["sql_registered_at"] = {"kind": "unknown"}
    row["metadata_sources"] = plural_sources


def _unavailable(output: dict, reason: str) -> dict:
    for row in output["devices"]:
        _clear_current(row)
        row.update(inventory_status="sql_inventory_unavailable", inventory_status_label="SQL inventory unavailable")
    output["group_hierarchy"] = {
        "available": False, "source": "sql", "scope": "current", "snapshot_id": None,
        "observed_at_utc": None, "groups": [], "edges": [], "roots": [],
        "unassigned_device_count": 0, "not_in_current_sql_count": 0,
        "unknown_count": len(output["devices"]), "raw_device_count": len(output["devices"]),
        "warnings": [reason], "limitations": list(LIMITATIONS),
    }
    return output


def _components(nodes: set[int], children: dict[int, set[int]], parents: dict[int, set[int]]) -> list[list[int]]:
    """Iterative strongly-connected components avoid recursion on deep/bad trees."""
    visited, finished = set(), []
    for root in sorted(nodes):
        if root in visited:
            continue
        visited.add(root)
        stack = [(root, iter(sorted(children[root] & nodes)))]
        while stack:
            node, iterator = stack[-1]
            following = next(iterator, None)
            if following is None:
                finished.append(node)
                stack.pop()
            elif following not in visited:
                visited.add(following)
                stack.append((following, iter(sorted(children[following] & nodes))))
    visited, output = set(), []
    for root in reversed(finished):
        if root in visited:
            continue
        component, stack = [], [root]
        visited.add(root)
        while stack:
            node = stack.pop()
            component.append(node)
            for following in parents[node] & nodes:
                if following not in visited:
                    visited.add(following)
                    stack.append(following)
        if len(component) > 1 or root in children[root]:
            output.append(sorted(component))
    return sorted(output)


def _reachable(start: int, children: dict[int, set[int]], nodes: set[int]) -> set[int]:
    seen, stack = set(), [start]
    while stack:
        node = stack.pop()
        if node not in nodes or node in seen:
            continue
        seen.add(node)
        stack.extend(children[node] - seen)
    return seen


def _build_graph(snapshot: dict) -> tuple[dict, dict[int, dict], dict[str, dict], dict[str, set[int]]]:
    warnings, groups, sql_devices, folded = [], {}, {}, defaultdict(list)
    for raw in snapshot["groups"]:
        key = _gid(raw.get("group_id"))
        if key in groups or not isinstance(raw.get("group_name"), str):
            raise ValueError("Duplicate or invalid SQL group.")
        groups[key] = {"group_id": key, "group_name": raw["group_name"],
                       "group_uuid": raw.get("group_uuid") if isinstance(raw.get("group_uuid"), str) else "",
                       "status_id": raw.get("status_id") if type(raw.get("status_id")) is int else None}
    for raw in snapshot["devices"]:
        identity = raw.get("device_id")
        if not isinstance(identity, str) or not identity or identity in sql_devices:
            raise ValueError("Duplicate or invalid SQL device.")
        sql_devices[identity] = raw
        folded[identity.casefold()].append(identity)
    memberships: dict[str, set[int]] = defaultdict(set)
    unknown_memberships = []
    for raw in snapshot["memberships"]:
        identity = raw.get("device_id")
        if identity not in sql_devices:
            possible = folded.get(identity.casefold(), []) if isinstance(identity, str) else []
            if len(possible) != 1:
                raise ValueError("SQL membership references a missing/ambiguous SQL device.")
            identity = possible[0]
        group_id = _gid(raw.get("group_id"))
        memberships[identity].add(group_id)
        if group_id not in groups:
            unknown_memberships.append({"device_id": identity, "group_id": group_id})
    parents, children = defaultdict(set), defaultdict(set)
    edges = set()
    duplicate_edges = 0
    for raw in snapshot["relationships"]:
        edge = _gid(raw.get("parent_group_id")), _gid(raw.get("child_group_id"))
        if edge in edges:
            duplicate_edges += 1
        edges.add(edge)
    for parent, child in edges:
        parents[child].add(parent)
        children[parent].add(child)
    nodes = set(groups)
    missing_ids = sorted({key for edge in edges for key in edge if key not in nodes}
                         | {item["group_id"] for item in unknown_memberships})
    orphan_ids = sorted(node for node in nodes if parents[node] - nodes)
    cycle_components = _components(nodes, children, parents)
    cycle_ids = {node for component in cycle_components for node in component}
    roots = sorted(node for node in nodes if not parents[node])
    paths: dict[int, set[tuple[int, ...]]] = defaultdict(set)
    limited, total = set(), 0
    queue = deque((root, (root,)) for root in roots)
    while queue:
        node, chain = queue.popleft()
        if node in cycle_ids or chain in paths[node]:
            continue
        if len(chain) > MAX_PATH_DEPTH or len(paths[node]) >= MAX_PATHS_PER_GROUP:
            limited.add(node)
            continue
        if total >= MAX_TOTAL_PATHS:
            limited.add(node)
            limited.update(item[0] for item in queue)
            break
        paths[node].add(chain)
        total += 1
        for child in sorted(children[node] & nodes):
            if child not in chain:
                queue.append((child, chain + (child,)))
    bad_ancestry = set()
    for node in set(orphan_ids) | cycle_ids:
        bad_ancestry.update(_reachable(node, children, nodes))
    limited_descendants = set()
    for node in limited:
        limited_descendants.update(_reachable(node, children, nodes))
    for key, group in groups.items():
        chain_list = sorted(paths[key])
        status = ("cycle" if key in cycle_ids else "orphan" if key in orphan_ids
                  else "path_limit" if key in limited_descendants else "unresolved" if not chain_list
                  else "partial" if key in bad_ancestry else "valid")
        notes = []
        if key in cycle_ids:
            notes.append("This group participates in a cycle; no complete root path is asserted.")
        if parents[key] - nodes:
            notes.append("A referenced parent group is absent from the SQL group list.")
        if status in {"unresolved", "partial"}:
            notes.append("Some ancestor chains cannot be resolved to a verified root.")
        if key in limited_descendants:
            notes.append("Root paths exceed a configured depth/path budget; the displayed paths may be incomplete.")
        if not group["group_name"]:
            notes.append("The SQL group name is empty; an explicit placeholder is used for display.")
        group.update(parent_group_ids=sorted(parents[key]), child_group_ids=sorted(children[key]),
                     path_ids=[list(chain) for chain in chain_list],
                     paths=[" / ".join(_label(groups[node]) for node in chain) for chain in chain_list],
                     hierarchy_status=status, warnings=notes)
    if duplicate_edges:
        warnings.append(f"{duplicate_edges} duplicate relationship row(s) were collapsed by group IDs.")
    if missing_ids:
        warnings.append("Some relationships or memberships reference missing SQL groups; affected paths are unavailable.")
    if cycle_components:
        warnings.append("Group relationship cycles were detected; cycle paths are not presented as a valid tree.")
    if limited_descendants:
        warnings.append("Some group paths exceeded safety limits. The affected nodes are retained and marked path_limit.")
    return {
        "groups": [groups[key] for key in sorted(groups)],
        "edges": [{"parent_group_id": parent, "child_group_id": child} for parent, child in sorted(edges)],
        "roots": roots, "orphan_group_ids": orphan_ids, "missing_group_ids": missing_ids,
        "cycle_group_ids": sorted(cycle_ids), "cycle_components": cycle_components,
        "path_limited_group_ids": sorted(limited_descendants),
        "invalid_memberships": unknown_memberships, "warnings": warnings,
    }, groups, sql_devices, memberships


def enrich_group_catalog(customer_dir: Path, descriptor: dict, identity: str) -> dict:
    """Return a copy with current SQL paths; never change raw CSVs or input metadata."""
    _catalog_devices(descriptor, identity)
    directory = Path(customer_dir).resolve()
    try:
        binding = json.loads(safe_path(directory, "customer.json").read_text(encoding="utf-8-sig"))
        manifest = json.loads(safe_path(directory, "export_manifest.json").read_text(encoding="utf-8-sig"))
        if (binding.get("customer_identity") != identity or manifest.get("customer_identity") != identity
                or manifest.get("run_id") != descriptor.get("run_id")
                or any(parse_utc(manifest[key]) != parse_utc(descriptor[key]) for key in ("start_utc", "end_utc"))):
            raise ValueError()
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        raise GroupHierarchyError("The PM catalog does not match the customer folder's current export run.") from None
    output = deepcopy(descriptor)
    snapshot, reason = _read_snapshot(directory, identity, descriptor)
    if snapshot is None:
        return _unavailable(output, reason or "Current SQL inventory is unavailable.")
    try:
        graph, groups, sql_devices, memberships = _build_graph(snapshot)
    except (ValueError, TypeError, KeyError, AttributeError):
        return _unavailable(output, "The SQL inventory contains inconsistent device/group identifiers. Current membership and unenrollment inference were disabled.")
    observed = utc_text(parse_utc(snapshot["observed_at_utc"]))
    folded: dict[str, list[str]] = defaultdict(list)
    for sql_id in sql_devices:
        folded[sql_id.casefold()].append(sql_id)
    case_collisions = sorted(sorted(values) for values in folded.values() if len(values) > 1)
    if case_collisions:
        graph["warnings"].append("Some SQL device IDs differ only by letter case. Only exact matches or unique case-insensitive matches are used.")
    graph["casefold_collision_groups"] = case_collisions
    raw_direct: dict[int, set[str]] = defaultdict(set)
    sql_direct: dict[int, set[str]] = defaultdict(set)
    for sql_id, group_ids in memberships.items():
        for group_id in group_ids:
            sql_direct[group_id].add(sql_id)
    absent = unassigned = unknown = 0
    for row in output["devices"]:
        original_id = row["device_id"]
        _clear_current(row)
        possible = [original_id] if original_id in sql_devices else folded.get(original_id.casefold(), [])
        if len(possible) > 1:
            unknown += 1
            row.update(inventory_status="sql_inventory_unavailable", inventory_status_label="Ambiguous SQL device match",
                       group_hierarchy_status="ambiguous_device_id", inventory_warning="Multiple SQL identifiers match this raw device ID without case sensitivity.")
            continue
        if not possible:
            absent += 1
            row.update(inventory_status="not_in_current_sql", inventory_status_label="Unenrolled (not in current SQL)",
                       current_sql_present=False, group_membership_scope="current_sql_snapshot",
                       group_membership_observed_at_utc=observed,
                       group_hierarchy_status="not_in_current_sql",
                       inventory_warning="Absent from the complete SQL snapshot. The unenrollment date and historical group at telemetry time are unknown.")
            provenance = {"kind": "sql_current", "source": "Absent from verified current SQL inventory",
                          "observed_at_utc": observed, "snapshot_id": snapshot["snapshot_id"]}
            row["metadata_source"]["group_name"] = dict(provenance)
            row["metadata_sources"]["group_name"] = dict(provenance)
            continue
        sql_id = possible[0]
        sql_row = sql_devices[sql_id]
        registered = sql_row.get("registered_at_sql", sql_row.get("sql_registered_at"))
        registered = registered if isinstance(registered, str) and registered.strip() else None
        ids = sorted(memberships.get(sql_id, set()), key=lambda key: (_label(groups[key]).casefold(), key) if key in groups else ("", key))
        entries = []
        ancestors = set()
        for group_id in ids:
            raw_direct[group_id].add(original_id)
            node = groups.get(group_id)
            if node:
                for chain, text in zip(node["path_ids"], node["paths"]):
                    entries.append({"group_id": group_id, "group_ids": list(chain), "path": text})
                    ancestors.update(chain)
            ancestors.add(group_id)
        paths = [entry["path"] for entry in entries]
        statuses = {groups[key]["hierarchy_status"] for key in ids if key in groups}
        group_status = ("unassigned" if not ids else "unresolved_membership" if any(key not in groups for key in ids)
                        else "valid" if statuses <= {"valid"} else "partial" if paths else "unresolved")
        names = [groups[key]["group_name"] for key in ids if key in groups]
        if not ids:
            unassigned += 1
        row.update(group_ids=ids, group_names=names, group_paths=paths, group_path=" | ".join(paths),
                   group_path_entries=entries, group_ancestor_ids=sorted(ancestors),
                   group_name=" | ".join(names), group_hierarchy_status=group_status,
                   inventory_status="present_in_current_sql" if ids else "present_unassigned",
                   inventory_status_label="In current SQL" if ids else "In current SQL · no group assignment",
                   current_sql_present=True, sql_device_id=sql_id,
                   current_sql_device_name=sql_row.get("device_name") if isinstance(sql_row.get("device_name"), str) else None,
                   sql_state_id=sql_row.get("state_id"), sql_model_id=sql_row.get("model_id"),
                   sql_registered_at=registered, registered_at_sql=registered,
                   sql_registered_at_timezone="unconfirmed" if registered else None,
                   group_membership_scope="current_sql_snapshot", group_membership_observed_at_utc=observed)
        provenance = {"kind": "sql_current", "source": "Current SQL group membership",
                      "observed_at_utc": observed, "snapshot_id": snapshot["snapshot_id"]}
        row["metadata_source"]["group_name"] = dict(provenance)
        row["metadata_sources"]["group_name"] = dict(provenance)
        registration_source = ({"kind": "sql_current", "source": "metadata/sql_inventory.json",
                                "field_path": "ViperNode.RegisterDate", "observed_at_utc": observed,
                                "snapshot_id": snapshot["snapshot_id"], "timezone_status": "unconfirmed"}
                               if registered else {"kind": "unknown"})
        row["metadata_source"]["sql_registered_at"] = dict(registration_source)
        row["metadata_sources"]["sql_registered_at"] = dict(registration_source)
        if original_id != sql_id:
            row["sql_device_id_case_normalized"] = True
        if group_status not in {"valid", "unassigned"}:
            row["inventory_warning"] = "The SQL device exists, but some assigned group paths are invalid or incomplete."
        prior = row.get("historical_group_name")
        if isinstance(prior, str) and prior and prior != row["group_name"]:
            note = "Current SQL membership differs from previously supplied non-SQL group text; that text remains historical/manual reference only."
            row["inventory_warning"] = (row["inventory_warning"] + " " + note).strip()
    nodes = set(groups)
    count_parents = defaultdict(set, {key: set(group["parent_group_ids"]) for key, group in groups.items()})
    raw_rollup, sql_rollup = defaultdict(set), defaultdict(set)
    for group_id in set(raw_direct) | set(sql_direct):
        for ancestor in _reachable(group_id, count_parents, nodes):
            raw_rollup[ancestor].update(raw_direct[group_id])
            sql_rollup[ancestor].update(sql_direct[group_id])
    for group_id, group in groups.items():
        group["raw_device_count"] = len(raw_direct[group_id])
        group["sql_device_count"] = len(sql_direct[group_id])
        group["raw_descendant_device_count"] = len(raw_rollup[group_id])
        group["sql_descendant_device_count"] = len(sql_rollup[group_id])
    graph.update(available=True, source="sql", scope="current", snapshot_id=snapshot["snapshot_id"],
                 observed_at_utc=observed, customer_id=snapshot.get("customer_id"),
                 raw_device_count=len(output["devices"]), sql_device_count=len(sql_devices),
                 unassigned_device_count=unassigned, not_in_current_sql_count=absent, unknown_count=unknown,
                 in_current_sql_count=len(output["devices"]) - absent - unknown,
                 unresolved_group_device_count=sum(row["group_hierarchy_status"] not in {"valid", "unassigned", "not_in_current_sql"} for row in output["devices"]),
                 limitations=list(LIMITATIONS))
    if unknown:
        graph["warnings"].append("Some raw device IDs matched multiple SQL identifiers by case; those devices remain unknown rather than unenrolled.")
    output["group_hierarchy"] = graph
    return output

