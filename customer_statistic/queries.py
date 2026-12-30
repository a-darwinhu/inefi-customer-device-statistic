"""Retrieve raw telemetry before classification, so bad JSON is never silently lost."""

from datetime import datetime, timezone
import json

QUERY_VERSION = "telemetry-11005-connection-2100-v2"


def utc_text(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("Timestamps must include a timezone.")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Use an ISO timestamp with Z or an explicit UTC offset.")
    return parsed.astimezone(timezone.utc)


def build_query(customer_identity: str, start: datetime, end: datetime, *, count_only: bool = False) -> str:
    if start >= end:
        raise ValueError("start must be earlier than end")
    # JSON string syntax is compatible with KQL string literals and quotes inputs safely.
    customer = json.dumps(customer_identity, ensure_ascii=True)
    query = f'''let targetCustomer = {customer};
let getCD = (cd:dynamic, key:string) {{
    let pascalKey = strcat(toupper(substring(key, 0, 1)), substring(key, 1));
    coalesce(tostring(cd[strcat("prop__", key)]), tostring(cd[strcat("prop_", key)]),
             tostring(cd[key]), tostring(cd[tolower(key)]),
             tostring(cd[strcat("prop__", pascalKey)]), tostring(cd[pascalKey]),
             tostring(cd[strcat("prop__", tolower(key))]))
}};
traces
| where timestamp >= datetime({utc_text(start)}) and timestamp < datetime({utc_text(end)})
| extend event_id = toint(coalesce(customDimensions["EventId"], customDimensions["eventId"], customDimensions["eventid"]))
| where event_id in (11005, 2100)
| extend customer_identity = coalesce(getCD(customDimensions, "customerId"), getCD(customDimensions, "collectionId"))
| where customer_identity == targetCustomer
'''
    if count_only:
        return query + "| summarize record_count = count()\n"
    return query + '''| project logged_at_utc = timestamp, event_id, customer_identity,
    customer_name = getCD(customDimensions, "customerName"),
    device_id = getCD(customDimensions, "deviceId"),
    raw_message = message, custom_dimensions = customDimensions,
    item_count = itemCount, operation_id = operation_Id
'''

