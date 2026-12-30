# Copy to settings_local.py. Private, local settings. Use only quoted strings.
# Blank values use the environment. Never put credentials in this tracked example.
CUSTOMER_IDENTITY = ""
CUSTOMER_NAME = ""
SUB = ""
TENANT_ID = ""
APP_REGISTRATION_CLIENT_ID = ""
APP_REGISTRATION_CLIENT_SECRET = ""
AUTH_MODE = "client-secret"
APP_INSIGHTS_APP_ID = ""
APP_INSIGHTS_RESOURCE_NAME = ""
EXPORT_DAYS = "30"
EXPORT_SLICE_HOURS = "6"
EXPORT_MIN_SLICE_SECONDS = "60"
EXPORT_MAX_ROWS = "20000"
HTTP_TIMEOUT_SECONDS = "120"
NOTION_API_TOKEN = ""
NOTION_REQUIREMENTS_PAGE_ID = ""
ANTHROPIC_MODEL = ""
ANTHROPIC_API_KEY = ""
ANTHROPIC_WORKSPACE_ID = ""


# Read-only SQL inventory. Quoted strings only; blank values use the environment.
# SQL login: sql-password. Existing Entra app: active-directory-service-principal. Windows: windows.
SQL_SERVER = ''
SQL_DATABASE = ''
SQL_USERNAME = ''
SQL_PASSWORD = ''
SQL_AUTH_MODE = 'sql-password'
SQL_ODBC_DRIVER = 'ODBC Driver 18 for SQL Server'
SQL_PORT = '1433'
SQL_TIMEOUT_SECONDS = '30'

# Optional ODBC or common Azure SQL connection string. Takes priority over separate SQL fields.
SQL_CONNECTION_STRING = ""

# Optional read-only latest MongoDB snapshots. Blank database defaults to contents;
# blank collection uses the customer name verified by SQL.
MONGODB_CONNECTION_STRING = ''
MONGODB_DATABASE = ''
MONGODB_COLLECTION = ''
MONGODB_TIMEOUT_SECONDS = '30'
