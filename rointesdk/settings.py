"""Configuration constants"""

REQUEST_TIMEOUT_SECONDS = 15

# Renew tokens this long before they expire.
TOKEN_EXPIRY_MARGIN_SECONDS = 300

AUTH_REFRESH_URL = "https://securetoken.googleapis.com/v1/token"

# Rointe Connect and Rointe Lite
CONNECT_AUTH_URL = (
    "https://www.googleapis.com/identitytoolkit/v3/relyingparty/verifyPassword"
)
CONNECT_FIREBASE_KEY = "AIzaSyBi1DFJlBr9Cezf2BwfaT-PRPYmi3X3pdA"
CONNECT_DATABASE_URL = "https://elife-prod.firebaseio.com"
CONNECT_INSTALLATIONS_PATH = "/installations2.json"
LITE_INSTALLATIONS_PATH = "/installations3.json"
CONNECT_DEVICE_PATH = "/devices/{}.json"
CONNECT_DEVICE_DATA_PATH = "/devices/{}/data.json"
CONNECT_ENERGY_PATH = "/history_statistics/{}/daily/"
CONNECT_GLOBAL_SETTINGS_PATH = "/global_settings.json"

ENERGY_STATS_MAX_TRIES = 5

# Rointe Nexa
NEXA_API_URL = "https://rointenexa.com/api"
NEXA_LOGIN_PATH = "/user/login"
NEXA_INSTALLATIONS_PATH = "/installations"
NEXA_AUTH_URL = "https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword"
NEXA_FIREBASE_KEY = "AIzaSyC0aaLXKB8Vatf2xSn1QaFH1kw7rADZlrY"
NEXA_DATABASE = "rointe-v3-prod-default-rtdb"
NEXA_DATABASE_HOST = f"{NEXA_DATABASE}.europe-west1.firebasedatabase.app"
NEXA_DEVICE_PATH = "/devices/{}.json"

# The list of devices is a separate API from their state, and rarely changes.
NEXA_INVENTORY_MAX_AGE_SECONDS = 300
# Wait this long after a failure, using the last list.
NEXA_INVENTORY_RETRY_SECONDS = 60
