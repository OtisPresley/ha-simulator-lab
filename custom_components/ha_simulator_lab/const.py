"""Constants, templates, and generic home presets for HA Simulator Lab."""

from __future__ import annotations

from typing import Any

DOMAIN = "ha_simulator_lab"
INTEGRATION_VERSION = "0.1.0-beta.1"
PROFILE_SCHEMA_VERSION = 1

CONF_DEFAULT_SSID = "default_ssid"
CONF_ORCHESTRATOR_URL = "orchestrator_url"
CONF_REGISTER_SIDEBAR = "register_sidebar"

DEFAULT_SSID = "LabWiFi"
DEFAULT_ORCHESTRATOR_URL = ""
DEFAULT_REGISTER_SIDEBAR = True

PLATFORMS: list[str] = [
    "light",
    "switch",
    "binary_sensor",
    "sensor",
    "lock",
    "cover",
    "fan",
    "media_player",
    "camera",
    "climate",
    "vacuum",
    "alarm_control_panel",
    "device_tracker",
]

STORAGE_VERSION = 1
STORAGE_KEY_VIRTUAL_HOME = f"{DOMAIN}_virtual_home"

CARD_URL_BASE = "/ha_simulator_lab_card"
CARD_JS_FILENAME = "ha-simulator-lab-card.js"
SIDEBAR_URL_PATH = "ha-simulator-lab"
SIDEBAR_TITLE = "Simulator Lab"
SIDEBAR_ICON = "mdi:flask-outline"

MAX_BULK_GENERATE = 100

CAMERA_SCENES: tuple[str, ...] = (
    "normal",
    "motion",
    "person",
    "pet",
    "package",
    "vehicle",
    "night",
)

DEMO_TRACKS: list[tuple[str, str, str]] = [
    ("Neon Drift", "Synth Collective", "Lab Sessions"),
    ("Cloudline", "Horizon Audio", "Sandbox"),
    ("Quiet Morning", "Ambient Works", "Daylight"),
    ("Night Pulse", "Vector Beats", "After Hours"),
    ("Open Signal", "Analog Field", "Broadcast"),
]

VIRTUAL_DEVICE_TEMPLATES: dict[str, dict[str, Any]] = {
    "light": {
        "platform": "light",
        "label": "Dimmable Smart Light",
        "default_state": {"is_on": False, "brightness": 200},
    },
    "switch": {
        "platform": "switch",
        "label": "Smart Outlet / Switch",
        "default_state": {"is_on": False},
    },
    "lock": {
        "platform": "lock",
        "label": "Smart Deadbolt Lock",
        "default_state": {"is_locked": True},
    },
    "motion_sensor": {
        "platform": "binary_sensor",
        "device_class": "motion",
        "label": "Motion Binary Sensor",
        "default_state": {"is_on": False},
    },
    "occupancy_sensor": {
        "platform": "binary_sensor",
        "device_class": "occupancy",
        "label": "Room Occupancy Sensor",
        "default_state": {"is_on": False},
    },
    "door_sensor": {
        "platform": "binary_sensor",
        "device_class": "door",
        "label": "Door / Window Contact Sensor",
        "default_state": {"is_on": False},
    },
    "leak_sensor": {
        "platform": "binary_sensor",
        "device_class": "moisture",
        "label": "Water Leak / Moisture Sensor",
        "default_state": {"is_on": False},
    },
    "temperature_sensor": {
        "platform": "sensor",
        "device_class": "temperature",
        "unit": "°F",
        "label": "Room Temperature Sensor",
        "default_state": {"value": 71.0},
    },
    "humidity_sensor": {
        "platform": "sensor",
        "device_class": "humidity",
        "unit": "%",
        "label": "Room Humidity Sensor",
        "default_state": {"value": 45.0},
    },
    "power_sensor": {
        "platform": "sensor",
        "device_class": "power",
        "unit": "W",
        "label": "Energy / Power Meter",
        "default_state": {"value": 120.0},
    },
    "battery_sensor": {
        "platform": "sensor",
        "device_class": "battery",
        "unit": "%",
        "label": "Battery Level Sensor",
        "default_state": {"value": 92.0},
    },
    "cover": {
        "platform": "cover",
        "device_class": "blind",
        "label": "Motorized Shade / Garage Cover",
        "default_state": {"is_closed": False, "position": 100},
    },
    "fan": {
        "platform": "fan",
        "label": "Multi-Speed Ceiling Fan",
        "default_state": {"is_on": False, "percentage": 50},
    },
    "media_player": {
        "platform": "media_player",
        "label": "Virtual Media Player",
        "default_state": {
            "playback_state": "idle",
            "media_title": "Neon Drift",
            "media_artist": "Synth Collective",
            "media_album_name": "Lab Sessions",
            "volume_level": 0.65,
            "is_volume_muted": False,
            "track_index": 0,
        },
    },
    "camera": {
        "platform": "camera",
        "label": "Procedural Virtual Camera",
        "default_state": {
            "is_on": True,
            "is_recording": False,
            "motion_detection_enabled": True,
            "image_file": "",
            "scene": "normal",
            "overlay_timestamp": True,
        },
    },
    "climate": {
        "platform": "climate",
        "label": "Smart Thermostat",
        "default_state": {
            "hvac_mode": "heat_cool",
            "target_temperature": 71.0,
            "current_temperature": 70.5,
        },
    },
    "vacuum": {
        "platform": "vacuum",
        "label": "Robot Vacuum",
        "default_state": {
            "activity": "docked",
            "battery_pct": 100,
        },
    },
    "alarm_control_panel": {
        "platform": "alarm_control_panel",
        "label": "Security Alarm Panel",
        "default_state": {
            "alarm_state": "disarmed",
        },
    },
    "mobile_tracker": {
        "platform": "device_tracker",
        "label": "Mobile Presence Tracker (GPS)",
        "default_state": {
            "away": False,
            "battery_pct": 86,
        },
    },
}

HOME_PRESETS: dict[str, dict[str, Any]] = {
    "apartment": {
        "label": "1BR Apartment (1 floor, 4 rooms)",
        "floors": [
            {"name": "Main Floor", "level": 1, "icon": "mdi:home-floor-1"},
        ],
        "areas": [
            {"name": "Living Room", "floor": "Main Floor", "icon": "mdi:sofa"},
            {"name": "Kitchen", "floor": "Main Floor", "icon": "mdi:silverware-fork-knife"},
            {"name": "Bedroom", "floor": "Main Floor", "icon": "mdi:bed"},
            {"name": "Entryway", "floor": "Main Floor", "icon": "mdi:door"},
        ],
    },
    "suburban_home": {
        "label": "Suburban Home (2 floors, 10 rooms)",
        "floors": [
            {"name": "First Floor", "level": 1, "icon": "mdi:home-floor-1"},
            {"name": "Second Floor", "level": 2, "icon": "mdi:home-floor-2"},
            {"name": "Exterior", "level": 0, "icon": "mdi:tree"},
        ],
        "areas": [
            {"name": "Living Room", "floor": "First Floor", "icon": "mdi:sofa"},
            {"name": "Kitchen", "floor": "First Floor", "icon": "mdi:silverware-fork-knife"},
            {"name": "Dining Room", "floor": "First Floor", "icon": "mdi:table-chair"},
            {"name": "Office", "floor": "First Floor", "icon": "mdi:desk"},
            {"name": "Garage", "floor": "First Floor", "icon": "mdi:garage"},
            {"name": "Primary Bedroom", "floor": "Second Floor", "icon": "mdi:bed-king"},
            {"name": "Guest Bedroom", "floor": "Second Floor", "icon": "mdi:bed"},
            {"name": "Hallway", "floor": "Second Floor", "icon": "mdi:corridor"},
            {"name": "Front Yard", "floor": "Exterior", "icon": "mdi:home-outline"},
            {"name": "Back Yard", "floor": "Exterior", "icon": "mdi:flower"},
        ],
    },
    "smart_office": {
        "label": "Smart Office (1 floor, 6 zones)",
        "floors": [
            {"name": "Office Suite", "level": 1, "icon": "mdi:office-building"},
        ],
        "areas": [
            {"name": "Lobby", "floor": "Office Suite", "icon": "mdi:door-open"},
            {"name": "Conference Room", "floor": "Office Suite", "icon": "mdi:presentation"},
            {"name": "Open Workspace", "floor": "Office Suite", "icon": "mdi:desk"},
            {"name": "Break Room", "floor": "Office Suite", "icon": "mdi:coffee"},
            {"name": "Server Closet", "floor": "Office Suite", "icon": "mdi:server"},
            {"name": "Lab Bench", "floor": "Office Suite", "icon": "mdi:flask"},
        ],
    },
}

PROCEDURAL_NAME_SUFFIXES: dict[str, list[str]] = {
    "light": ["Ceiling Light", "Lamp", "Recessed Lights", "Accent Light", "Sconce"],
    "switch": ["Outlet", "Smart Plug", "Wall Switch", "Power Strip"],
    "lock": ["Deadbolt", "Smart Lock", "Entry Lock"],
    "motion_sensor": ["Motion Sensor", "PIR Sensor"],
    "occupancy_sensor": ["Occupancy Sensor", "Presence Sensor"],
    "door_sensor": ["Door Sensor", "Contact Sensor", "Window Sensor"],
    "leak_sensor": ["Leak Sensor", "Moisture Sensor"],
    "temperature_sensor": ["Temperature Sensor", "Temp Probe"],
    "humidity_sensor": ["Humidity Sensor", "Hygrometer"],
    "power_sensor": ["Power Meter", "Energy Monitor"],
    "battery_sensor": ["Battery Monitor", "Battery Sensor"],
    "cover": ["Roller Shade", "Smart Blinds", "Motorized Shade"],
    "fan": ["Ceiling Fan", "Air Circulator"],
    "media_player": ["Speaker", "Media Player", "Soundbar"],
    "camera": ["Camera", "Security Cam"],
    "climate": ["Thermostat", "Climate Zone"],
    "vacuum": ["Robot Vacuum", "Floor Vac"],
    "alarm_control_panel": ["Alarm Panel", "Security Keypad"],
    "mobile_tracker": ["Phone Tracker", "Tablet Tracker", "Watch Tracker"],
}
