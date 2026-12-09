"""Constants for the Vigilo integration."""

DOMAIN = "vigilo"

CONF_REFRESH_TOKEN = "refresh_token"
CONF_USER_ID = "user_id"
CONF_CODE = "code"

DEFAULT_AUTH_URL = "https://auth.prod.vigilo-oas.no"
DEFAULT_API_URL = "https://api-gw-parent-app.prod.vigilo-oas.no/"
# The web parent portal. It takes the app's access token and has the timetable the app lacks.
DEFAULT_WEB_URL = "https://web-parent.prod.vigilo-oas.no/"

REDIRECT_URI = "app://ch-parent-android.vigilo.no"

# The integration talks to Vigilo as the Android parent app (version below) does.
CLIENT_ID = "fc442667-55b1-4072-ad4d-937133874514.ANDROID"
CLIENT_SECRET = "a08d178c-ff65-4e4b-9133-45fa9546438b"
APP_VERSION = "Android 3.3.3"
USER_AGENT = "okhttp/4.10.0"

SCOPE = "openid vigiloprofile offline_access"

CONF_UPDATE_INTERVAL = "update_interval"
DEFAULT_UPDATE_INTERVAL = 360  # minutes
MIN_UPDATE_INTERVAL = 15
MAX_UPDATE_INTERVAL = 1440

# The timetable changes rarely: fetched every few days, not on every poll.
CONF_TIMETABLE_INTERVAL = "timetable_interval"
DEFAULT_TIMETABLE_INTERVAL = 7  # days
MIN_TIMETABLE_INTERVAL = 1
MAX_TIMETABLE_INTERVAL = 28

# Refresh the access token this long before it expires.
TOKEN_EXPIRY_MARGIN = 60
