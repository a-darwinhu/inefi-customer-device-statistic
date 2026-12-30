from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import warnings

from customer_statistic.config import ConfigError, Settings, load_settings, read_private_settings


class PrivateConnectionConfigTests(unittest.TestCase):
    def test_connection_credentials_are_omitted_from_repr(self):
        private = {key: f"private-{key}" for key in (
            "client_secret", "notion_token", "anthropic_key", "sql_username",
            "sql_password", "sql_connection_string", "mongodb_connection_string")}
        settings = Settings(root=Path("."), customer_identity="customer", customer_name="example", **private)
        for value in private.values():
            self.assertNotIn(value, repr(settings))

    def test_blank_connection_settings_use_environment_and_bound_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "settings_local.py").write_text('SQL_CONNECTION_STRING = ""\nMONGODB_CONNECTION_STRING = ""\n', encoding="utf-8")
            with patch.dict("os.environ", {"SQL_CONNECTION_STRING": "private-sql", "MONGODB_CONNECTION_STRING": "private-mongo", "MONGODB_TIMEOUT_SECONDS": "45"}, clear=True):
                settings = load_settings(root)
                self.assertEqual(settings.sql_connection_string, "private-sql")
                self.assertEqual(settings.mongodb_connection_string, "private-mongo")
                self.assertEqual(settings.mongodb_timeout, 45)
                settings.validate_sql()
            with patch.dict("os.environ", {"MONGODB_TIMEOUT_SECONDS": "0"}, clear=True):
                with self.assertRaisesRegex(ConfigError, "MONGODB_TIMEOUT_SECONDS"):
                    load_settings(root)

    def test_invalid_private_escape_does_not_emit_source_or_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings_local.py"
            path.write_text('SQL_CONNECTION_STRING = "private-secret\\q"\n', encoding="utf-8")
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                with self.assertRaises(ConfigError) as error:
                    read_private_settings(path)
            self.assertEqual(caught, [])
            self.assertNotIn("private-secret", str(error.exception))
            path.write_text('SQL_CONNECTION_STRING = r"private-secret\\q"\n', encoding="utf-8")
            self.assertEqual(read_private_settings(path)["SQL_CONNECTION_STRING"], "private-secret\\q")


if __name__ == "__main__":
    unittest.main()
