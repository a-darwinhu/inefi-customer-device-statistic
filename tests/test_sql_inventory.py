from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from customer_statistic.config import ConfigError
from customer_statistic.exporter import write_json
from customer_statistic.sql_inventory import (
    CUSTOMER_SQL, DEVICES_SQL, GROUPS_SQL, MEMBERSHIPS_SQL, RELATIONSHIPS_SQL,
    SqlInventoryError, connection_string, import_sql_inventory,
)


IDENTITY = "test-sql-customer"
QUERIES = [CUSTOMER_SQL, DEVICES_SQL, GROUPS_SQL, MEMBERSHIPS_SQL, RELATIONSHIPS_SQL]
COLUMNS = [
    ["customer_id", "customer_name", "customer_identity"],
    ["customer_id", "node_id", "device_id", "device_name", "model_id", "model", "state_id", "state_name", "registered_at_sql", "last_update_sql"],
    ["customer_id", "group_id", "group_name", "group_uuid", "status_id"],
    ["customer_id", "device_id", "group_id"],
    ["customer_id", "parent_group_id", "child_group_id"],
]


class DbError(Exception):
    pass


class Cursor:
    def __init__(self, connection):
        self.connection = connection
        self.description = None
        self.rows = None
        self.closed = False

    def execute(self, sql, parameters):
        number = len(self.connection.calls)
        self.connection.calls.append((sql, tuple(parameters)))
        if number == self.connection.fail_at:
            raise DbError("28000", "password=never-expose-this;server=private-example")
        self.description = [(name, None, None, None, None, None, None) for name in COLUMNS[number]]
        self.rows = [tuple(row.get(name) for name in COLUMNS[number]) for row in self.connection.results[number]]
        return self

    def fetchall(self):
        return self.rows

    def close(self):
        self.closed = True


class Connection:
    def __init__(self, results, fail_at=None):
        self.results, self.fail_at = results, fail_at
        self.calls, self.cursors = [], []
        self.closed = False

    def cursor(self):
        cursor = Cursor(self)
        self.cursors.append(cursor)
        return cursor

    def close(self):
        self.closed = True


def settings(root: Path, **overrides):
    customer = root / "example"
    customer.mkdir(parents=True, exist_ok=True)
    write_json(customer / "customer.json", {"customer_identity": overrides.get("customer_identity", IDENTITY)})
    values = dict(customer_dir=customer, customer_identity=IDENTITY, customer_name="example",
                  sql_server="server.example.invalid", sql_database="inventory",
                  sql_username="read-only-user", sql_password="test-password",
                  sql_auth_mode="sql-password", sql_odbc_driver="ODBC Driver 17 for SQL Server",
                  sql_port=1433, sql_timeout=30, client_id="example-client", client_secret="example-app-secret")
    values.update(overrides)
    return SimpleNamespace(**values)


def results(identity=IDENTITY):
    return [
        [{"customer_id": 195, "customer_name": "example", "customer_identity": identity}],
        [dict(customer_id=195, node_id=10, device_id="device-1", device_name="POS 1", model_id=2,
              model="POS model", state_id=1, state_name="REGISTERED",
              registered_at_sql=datetime(2026, 12, 1, 12, 30), last_update_sql=datetime(2026, 12, 29, tzinfo=timezone.utc))],
        [dict(customer_id=195, group_id=1, group_name="MAIN", group_uuid="root", status_id=1),
         dict(customer_id=195, group_id=2, group_name="Store", group_uuid="store", status_id=1),
         dict(customer_id=195, group_id=3, group_name="Empty store", group_uuid="empty", status_id=1)],
        [dict(customer_id=195, device_id="device-1", group_id=1), dict(customer_id=195, device_id="device-1", group_id=2)],
        [dict(customer_id=195, parent_group_id=1, child_group_id=2), dict(customer_id=195, parent_group_id=1, child_group_id=3)],
    ]


class SqlInventoryTests(unittest.TestCase):
    def test_parameterized_full_inventory_preserves_multiple_groups_and_empty_group(self):
        with tempfile.TemporaryDirectory() as root:
            value = settings(Path(root))
            connection = Connection(results())
            connect_calls = []
            def connect(dsn, **kwargs):
                connect_calls.append((dsn, kwargs))
                return connection
            inventory = import_sql_inventory(value, connector=connect)
            self.assertEqual([sql for sql, _ in connection.calls], QUERIES)
            self.assertEqual(connection.calls[0][1], (IDENTITY,))
            self.assertTrue(all(parameters == (195,) for _, parameters in connection.calls[1:]))
            self.assertTrue(all(sql.lstrip().startswith("SELECT") for sql, _ in connection.calls))
            self.assertTrue(all("NOLOCK" not in sql for sql, _ in connection.calls))
            self.assertEqual(inventory["customer_id"], 195)
            self.assertEqual(inventory["counts"], {"devices": 1, "groups": 3, "memberships": 2, "relationships": 2})
            self.assertEqual(inventory["memberships"], [{"device_id": "device-1", "group_id": 1}, {"device_id": "device-1", "group_id": 2}])
            self.assertTrue(inventory["verified"] and inventory["complete"])
            self.assertEqual(inventory["snapshot_kind"], "current_inventory")
            self.assertTrue(connection.closed)
            self.assertTrue(all(cursor.closed for cursor in connection.cursors))
            self.assertEqual(connect_calls[0][1], {"autocommit": True, "timeout": 30})
            stored = json.loads((value.customer_dir / "metadata/sql_inventory.json").read_text())
            self.assertEqual(stored["snapshot_id"], inventory["snapshot_id"])
            self.assertEqual(len(list((value.customer_dir / "queries").glob("sql_inventory_*.sql"))), 5)
            self.assertNotIn(value.sql_password, json.dumps(stored))
            self.assertNotIn(value.sql_username, json.dumps(stored))

    def test_device_without_membership_is_not_dropped(self):
        with tempfile.TemporaryDirectory() as root:
            data = results(); data[3] = []
            inventory = import_sql_inventory(settings(Path(root)), connector=lambda *_a, **_k: Connection(data))
            self.assertEqual(len(inventory["devices"]), 1)
            self.assertEqual(inventory["memberships"], [])

    def test_successfully_empty_inventory_is_explicit_not_a_failed_lookup(self):
        with tempfile.TemporaryDirectory() as root:
            data = results(); data[1:] = [[], [], [], []]
            inventory = import_sql_inventory(settings(Path(root)), connector=lambda *_a, **_k: Connection(data))
            self.assertTrue(inventory["complete"] and inventory["verified"])
            self.assertEqual(inventory["counts"]["devices"], 0)
            self.assertEqual(inventory["missing_device_interpretation"]["classification"], "absent_current_inventory")
            self.assertIsNone(inventory["missing_device_interpretation"]["unenrolled_at_utc"])

    def test_naive_register_date_is_preserved_without_invented_utc(self):
        with tempfile.TemporaryDirectory() as root:
            inventory = import_sql_inventory(settings(Path(root)), connector=lambda *_a, **_k: Connection(results()))
            device = inventory["devices"][0]
            self.assertEqual(device["registered_at_sql"], "2026-12-01T12:30:00")
            self.assertNotIn("enrolled_at_utc", device)
            self.assertEqual(device["current_sql_presence"], "present")

    def test_missing_or_ambiguous_customer_preserves_previous_snapshot(self):
        for mapping in ([], [{"customer_id": 195, "customer_name": "a", "customer_identity": IDENTITY},
                             {"customer_id": 196, "customer_name": "b", "customer_identity": IDENTITY}]):
            with self.subTest(mapping=mapping), tempfile.TemporaryDirectory() as root:
                value = settings(Path(root)); previous = value.customer_dir / "metadata/sql_inventory.json"
                write_json(previous, {"previous": "must remain"}); old = previous.read_bytes()
                data = results(); data[0] = mapping
                with self.assertRaises(SqlInventoryError):
                    import_sql_inventory(value, connector=lambda *_a, **_k: Connection(data))
                self.assertEqual(previous.read_bytes(), old)
                self.assertFalse((value.customer_dir / "queries").exists())

    def test_query_failure_redacts_driver_message_and_preserves_previous(self):
        with tempfile.TemporaryDirectory() as root:
            value = settings(Path(root)); previous = value.customer_dir / "metadata/sql_inventory.json"
            write_json(previous, {"previous": True}); old = previous.read_bytes()
            connection = Connection(results(), fail_at=3)
            with self.assertRaises(SqlInventoryError) as captured:
                import_sql_inventory(value, connector=lambda *_a, **_k: connection)
            self.assertIn("SQLSTATE 28000", str(captured.exception))
            self.assertNotIn("never-expose-this", str(captured.exception))
            self.assertNotIn("private-example", str(captured.exception))
            self.assertEqual(previous.read_bytes(), old)
            self.assertTrue(connection.closed)

    def test_connection_failure_redacts_even_a_nonstandard_sqlstate(self):
        with tempfile.TemporaryDirectory() as root:
            def failure(*_a, **_k):
                raise RuntimeError("password=do-not-print-this")
            with self.assertRaises(SqlInventoryError) as captured:
                import_sql_inventory(settings(Path(root)), connector=failure)
            self.assertNotIn("do-not-print-this", str(captured.exception))

    def test_foreign_rows_or_racy_memberships_are_rejected(self):
        mutations = [lambda data: data[1][0].update(customer_id=999),
                     lambda data: data[3][0].update(group_id=999),
                     lambda data: data[3][0].update(device_id="new-device-not-read"),
                     lambda data: data[4][0].update(parent_group_id=None)]
        for mutate in mutations:
            with self.subTest(mutate=mutate), tempfile.TemporaryDirectory() as root:
                data = results(); mutate(data)
                value = settings(Path(root))
                with self.assertRaises(SqlInventoryError):
                    import_sql_inventory(value, connector=lambda *_a, **_k: Connection(data))
                self.assertFalse((value.customer_dir / "metadata/sql_inventory.json").exists())

    def test_identity_is_bound_as_parameter_not_interpolated(self):
        with tempfile.TemporaryDirectory() as root:
            injection = "x' OR 1=1 --"
            connection = Connection(results(injection))
            value = settings(Path(root), customer_identity=injection)
            import_sql_inventory(value, connector=lambda *_a, **_k: connection)
            self.assertEqual(connection.calls[0][1], (injection,))
            self.assertTrue(all(injection not in sql for sql, _ in connection.calls))

    def test_tls_and_odbc_values_cannot_inject_connection_keywords(self):
        with tempfile.TemporaryDirectory() as root:
            value = settings(Path(root), sql_username="user;Trusted_Connection=yes", sql_password="p};Encrypt=no;{")
            dsn = connection_string(value)
            self.assertIn("UID={user;Trusted_Connection=yes}", dsn)
            self.assertIn("PWD={p}};Encrypt=no;{}", dsn)
            self.assertIn("Encrypt=yes;TrustServerCertificate=no", dsn)
            self.assertIn("ApplicationIntent=ReadOnly", dsn)

    def test_service_principal_and_windows_modes_have_explicit_authentication(self):
        with tempfile.TemporaryDirectory() as root:
            value = settings(Path(root), sql_auth_mode="active-directory-service-principal")
            dsn = connection_string(value)
            self.assertIn("Authentication=ActiveDirectoryServicePrincipal", dsn)
            self.assertIn("UID={example-client}", dsn)
            self.assertNotIn("read-only-user", dsn)
            value.sql_auth_mode = "windows"
            dsn = connection_string(value)
            self.assertIn("Trusted_Connection=yes", dsn)
            self.assertNotIn("PWD=", dsn)

    def test_missing_credentials_do_not_open_connection(self):
        with tempfile.TemporaryDirectory() as root:
            calls = []
            def connector(*args, **kwargs):
                calls.append(True)
                raise AssertionError("Must not connect")
            with self.assertRaises(ConfigError):
                import_sql_inventory(settings(Path(root), sql_password=""), connector=connector)
            self.assertEqual(calls, [])

    def test_previous_snapshot_is_archived_only_after_successful_queries(self):
        with tempfile.TemporaryDirectory() as root:
            value = settings(Path(root)); previous = value.customer_dir / "metadata/sql_inventory.json"
            write_json(previous, {"snapshot_id": "old", "customer_identity": IDENTITY}); old = previous.read_bytes()
            import_sql_inventory(value, connector=lambda *_a, **_k: Connection(results()))
            backups = list((value.customer_dir / "metadata/sql_inventory_history").glob("*.json"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), old)
            self.assertNotEqual(previous.read_bytes(), old)

    def test_queries_guard_tenant_and_do_not_limit_to_telemetry_devices(self):
        self.assertIn("n.CustomerId = ?", DEVICES_SQL)
        self.assertIn("g.CustomerId = n.CustomerId", MEMBERSHIPS_SQL)
        self.assertIn("parent.CustomerId = child.CustomerId", RELATIONSHIPS_SQL)
        self.assertNotIn("n.DeviceId = ?", DEVICES_SQL)
        self.assertIn("LEFT JOIN dbo.ViperGroup AS parent", RELATIONSHIPS_SQL)
        self.assertIn("LEFT JOIN dbo.ViperGroup AS g", MEMBERSHIPS_SQL)

    def test_ado_connection_string_aliases_override_blank_separate_fields(self):
        with tempfile.TemporaryDirectory() as root:
            value = settings(Path(root), sql_server="", sql_database="", sql_username="", sql_password="",
                             sql_connection_string='Server=tcp:server.example,1433;Initial Catalog=inventory;User ID=reader;Password="p;word";Encrypt=True;TrustServerCertificate=False;Persist Security Info=False;MultipleActiveResultSets=False;Connection Timeout=45;')
            dsn = connection_string(value)
            self.assertIn("Driver={ODBC Driver 17 for SQL Server}", dsn)
            self.assertIn("Server={tcp:server.example,1433}", dsn)
            self.assertIn("Database={inventory}", dsn)
            self.assertIn("UID={reader};PWD={p;word}", dsn)
            self.assertNotIn("Persist Security", dsn)
            self.assertIn("Encrypt=yes;TrustServerCertificate=no;ApplicationIntent=ReadOnly", dsn)

    def test_quoted_and_braced_password_delimiters_are_preserved(self):
        samples = [("'p;''word'", "p;'word"), ('"p;""word"', 'p;"word'), ("{p;word}}x}", "p;word}x")]
        with tempfile.TemporaryDirectory() as root:
            for encoded, original in samples:
                with self.subTest(encoded=encoded):
                    value = settings(Path(root), sql_connection_string="Server=server;Database=db;UID=reader;PWD=" + encoded + ";")
                    dsn = connection_string(value)
                    self.assertIn("PWD={" + original.replace("}", "}}") + "}", dsn)

    def test_direct_string_rejects_insecure_or_ambiguous_keywords_without_echo(self):
        invalid = ["Encrypt=no", "TrustServerCertificate=True", "ApplicationIntent=ReadWrite",
                   "Provider=UnknownProvider", "AttachDbFilename=private-file", "Data Source=other-server",
                   "PWD='unterminated-private-value"]
        with tempfile.TemporaryDirectory() as root:
            for suffix in invalid:
                with self.subTest(suffix=suffix):
                    # Avoid duplicate PWD when testing a malformed quoted password.
                    prefix = "Server=server;Database=db;UID=reader;" + ("" if suffix.startswith("PWD=") else "PWD=private-password;")
                    value = settings(Path(root), sql_connection_string=prefix + suffix)
                    with self.assertRaises(ConfigError) as captured:
                        connection_string(value)
                    self.assertNotIn("private-password", str(captured.exception))
                    self.assertNotIn("private-file", str(captured.exception))
                    self.assertNotIn("unterminated-private-value", str(captured.exception))

    def test_direct_connection_supports_windows_and_service_principal_auth(self):
        with tempfile.TemporaryDirectory() as root:
            value = settings(Path(root), sql_connection_string="Data Source=server;Initial Catalog=db;Integrated Security=SSPI;")
            self.assertIn("Trusted_Connection=yes", connection_string(value))
            value.sql_connection_string = "Server=server;Database=db;UID=client;PWD=app-secret;Authentication=Active Directory Service Principal;"
            dsn = connection_string(value)
            self.assertIn("Authentication=ActiveDirectoryServicePrincipal", dsn)
            self.assertNotIn("SqlPassword", dsn)


if __name__ == "__main__":
    unittest.main()

