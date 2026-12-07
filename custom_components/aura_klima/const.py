"""Konstanten für Aura Klima."""

from __future__ import annotations

DOMAIN = "aura_klima"
STORAGE_KEY = DOMAIN
STORAGE_VERSION = 4  # 2: Räume haben mehrere Zeitpläne (``plans``); 3: Haus-Sortierung, Gute-Nacht-Auswahl; 4: Rechte (``house.permissions``)
STORAGE_BACKUP_KEY = f"{DOMAIN}.backup_v1"
STORAGE_BACKUP_KEY_V2 = f"{DOMAIN}.backup_v2"
STORAGE_BACKUP_KEY_V3 = f"{DOMAIN}.backup_v3"

FROST_TEMP = 7.0
BOOST_TEMP = 25.0
BOOST_MINUTES = 30
MIN_WRITE_INTERVAL_S = 30
MIN_WRITE_DELTA_K = 0.5
COMPRESSOR_PROTECT_MIN = 4
TICK_SECONDS = 60

LEVELS = ("nacht", "eco", "komfort", "kuehl")
HEAT_LEVELS = ("nacht", "eco", "komfort")
MODES = ("auto", "manual", "off")
SOURCES = ("heizkoerper", "klima", "auto")
HOUSE_PLANS = ("normal", "home", "urlaub")  # "home" (Homeoffice) bleibt im Modell, die Oberfläche bietet es nicht mehr an
PERM_LEVELS = ("operate", "configure")  # Bedienen / Einrichten
PERM_MODES = ("all", "admins", "users")
ROOM_SORTS = ("floor", "name", "cold", "custom")
SCENES = {"good_night": "nacht", "good_morning": "komfort"}  # Dienst/Knopf -> Stufe
HEATING_SYSTEMS = ("unknown", "gas", "oil", "heatpump", "district")

# Zustandscodes (die Oberfläche übersetzt sie)
ST_HEAT = "heat"
ST_IDLE = "idle"
ST_WINDOW = "window"
ST_KAMIN = "kamin"
ST_OFF = "off"
ST_SUMMER = "summer"
ST_COOL = "cool"
ST_AWAY = "away"
ST_BOOST = "boost"

STATUS_CODES = (
    ST_HEAT,
    ST_IDLE,
    ST_WINDOW,
    ST_KAMIN,
    ST_OFF,
    ST_SUMMER,
    ST_COOL,
    ST_AWAY,
    ST_BOOST,
)

ISSUE_SENSOR_FAILED = "sensor_failed"
ISSUE_DEVICE_UNAVAILABLE = "device_unavailable"

# Standard-COP-Kurve Split-Klimaanlage im Heizbetrieb (Außentemperatur °C -> COP)
DEFAULT_COP_CURVE = [
    [-15, 1.9],
    [-10, 2.2],
    [-7, 2.5],
    [2, 3.2],
    [7, 3.9],
    [12, 4.6],
    [20, 5.2],
]
DEFAULT_EFFICIENCY = {"gas": 0.92, "oil": 0.88, "district": 1.0, "heatpump": 3.2}

WS_PREFIX = "aura_klima/"
