"""Constants for the Alpha ESS integration."""

from datetime import timedelta

from homeassistant.const import Platform

DOMAIN = "alphaess"

# Return codes that mean the AppID/AppSecret pair itself is wrong, so asking the
# user to re-enter them can actually fix it: 6007 sign verification failed,
# 6010 sign is empty, 6012 appId is empty.
#
# Deliberately excludes codes that reauth cannot fix -- 6005 (appId not bound to
# that SN) and 6009 (IP whitelist) are configuration problems on the portal
# side, and prompting for credentials would send the user round in circles.
AUTH_FAILURE_CODES = {6007, 6010, 6012}
PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TIME,
]
SCAN_INTERVAL = timedelta(minutes=1)
DEFAULT_SCAN_INTERVAL_SECONDS = int(SCAN_INTERVAL.total_seconds())
MIN_SCAN_INTERVAL_SECONDS = 10
MAX_SCAN_INTERVAL_SECONDS = 3600
ALPHA_POST_REQUEST_RESTRICTION = timedelta(seconds=30)

# Alt polling mode constants
CONF_ALT_POLLING_MODE = "alt_polling_mode"
CONF_FAST_SCAN_INTERVAL_SECONDS = "fast_scan_interval_seconds"
# When on, a periodic write whose enable pair Home Assistant has no record of
# sends 1 for the unknown flag(s) instead of being refused. The escape hatch
# for systems that read gridChargeCycle/ctrDisCycle back as 0/0 (#267).
CONF_ASSUME_SCHEDULE_FLAGS = "assume_schedule_flags_enabled"
DEFAULT_FAST_SCAN_INTERVAL_SECONDS = 15
MIN_API_CALL_INTERVAL_SECONDS = 10
# AlphaESS documents 10 seconds as the minimum polling interval. Faster
# polling can be rejected with 6053 and make otherwise healthy fields appear
# missing when read errors are absorbed by the coordinator.

# The working call spacing. Live-probed 2026-08-17 on the new server
# (SN AL7011023030623): mixed and repeated reads at 0.5-5s spacing never
# returned 6053, so calls run at this pace — otherwise a two-inverter full
# poll takes minutes and app-side changes (like a work-mode switch) lag by
# up to five. Any 6053 drops the session back to the documented
# MIN_API_CALL_INTERVAL_SECONDS and retries that one call once.
FAST_API_CALL_INTERVAL_SECONDS = 1

# Debug logging writes every API response out in full. getOneDayPowerBySn can
# run to thousands of samples, so long ones are capped rather than dropped.
MAX_LOGGED_RESPONSE_CHARS = 4000
RATE_LIMIT_CODE = 6053
MIN_FAST_SCAN_INTERVAL_SECONDS = MIN_API_CALL_INTERVAL_SECONDS
MAX_FAST_SCAN_INTERVAL_SECONDS = 300

# Subentry types
SUBENTRY_TYPE_INVERTER = "inverter"
SUBENTRY_TYPE_EV_CHARGER = "ev_charger"

# Subentry data keys
CONF_SERIAL_NUMBER = "serial_number"
CONF_IP_ADDRESS = "ip_address"
CONF_PARENT_INVERTER = "parent_inverter_serial"
CONF_INVERTER_MODEL = "inverter_model"
CONF_EV_CHARGER_MODEL = "ev_charger_model"
CONF_DISABLE_NOTIFICATIONS = "disable_notifications"
CONF_CONTROL_PROFILE = "control_profile"
PROFILE_AUTOMATIC = "automatic"
PROFILE_PRICE_BASED = "price_based"
PROFILE_SELF_CONSUMPTION_PLUS = "self_consumption_plus"
PROFILE_SELF_CONSUMPTION_RESERVE = "self_consumption_reserve"
PROFILE_LEGACY_SCHEDULE_ON_NULL = "legacy_schedule_on_null"
CONF_SCAN_INTERVAL_SECONDS = "scan_interval_seconds"

KNOWN_INVERTERS = ["Storion-S5", "SMILE5-INV", "VT1000", "SMILE-T10-HV-INV", "SMILE-G3-B5-INV", "SMILE-G3-T10-INV", "SMILE-S6-HV-INV"]  # List of known inverters

KNOWN_CHARGERS = ["SMILE-EVCT11", "SMILE-EVCS7"]
# Set blacklist for certain inverters from certain sensors
INVERTER_SETTING_BLACKLIST = [
    "VT1000"]  # Blacklist sensors for setting discharge/charge amount and sending discharge and charge amount
LIMITED_INVERTER_SENSOR_LIST = [
    "Storion-S5"]  # Blacklist sensors for showing data relating to getlastpowerdata and other data points

# Inverters who do not support "getlastpowerdata"
LOWER_INVERTER_API_CALL_LIST = ["Storion-S5"]

LOCAL_API_INVERTER_BLACKLIST = []

NAME = "Alpha ESS"
ISSUE_URL = "https://github.com/CharlesGillanders/homeassistant-alphaESS/issues"

STARTUP_MESSAGE = f"""
-------------------------------------------------------------------
{NAME}
This is a custom integration!
If you have any issues with this you need to open an issue here:
{ISSUE_URL}
-------------------------------------------------------------------
"""

EV_CHARGER_STATE_KEYS = {
    1: "available",
    2: "preparing",
    3: "charging",
    4: "suspended_evse",
    5: "suspended_ev",
    6: "finishing",
    9: "faulted"
}

TCP_STATUS_KEYS = {
    0: "connected_ok",
    -1: "initialization",
    -2: "not_connected_router",
    -3: "dns_lookup_error",
    -4: "connect_fail",
    -5: "signal_too_weak",
    -6: "failed_register_base_station",
    -7: "sim_card_not_inserted",
    -8: "not_bound_plant",
    -9: "key_error",
    -10: "sn_error",
    -11: "communication_timeout",
    -12: "communication_abort_server",
    -13: "server_address_error"
}

WIFI_STATUS_KEYS = {
    0: "connection_idle",
    1: "connecting",
    2: "password_error",
    3: "ap_not_found",
    4: "connect_fail",
    5: "connected_ok"
    # All other values default to unknown_error
}

ETHERNET_STATUS_KEYS = {
    0: "link_up",
    # All other values default to link_down
}

FOUR_G_STATUS_KEYS = {
    0: "ok",
    -1: "initialization",
    -2: "connected_fail",
    -3: "connected_lost",
    -4: "connected_fail"
    # All other values default to unknown_error
}
