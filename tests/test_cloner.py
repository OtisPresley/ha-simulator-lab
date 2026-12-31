"""Unit tests for Phase 2 Live HA API Cloner & File Importer."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))


class _FakeFloorRegistry:
    def __init__(self) -> None:
        self.floors: dict[str, SimpleNamespace] = {}

    def async_list_floors(self) -> list[SimpleNamespace]:
        return list(self.floors.values())

    def async_create(self, name: str, level: int | None = None, icon: str | None = None) -> SimpleNamespace:
        fid = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
        obj = SimpleNamespace(floor_id=fid, name=name, level=level, icon=icon)
        self.floors[fid] = obj
        return obj

    def async_delete(self, floor_id: str) -> None:
        self.floors.pop(floor_id, None)


class _FakeAreaRegistry:
    def __init__(self) -> None:
        self.areas: dict[str, SimpleNamespace] = {}

    def async_list_areas(self) -> list[SimpleNamespace]:
        return list(self.areas.values())

    def async_create(self, name: str, floor_id: str | None = None, icon: str | None = None) -> SimpleNamespace:
        aid = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
        obj = SimpleNamespace(id=aid, name=name, floor_id=floor_id, icon=icon)
        self.areas[aid] = obj
        return obj

    def async_update(self, area_id: str, floor_id: str | None = None) -> SimpleNamespace:
        obj = self.areas[area_id]
        obj.floor_id = floor_id
        return obj

    def async_delete(self, area_id: str) -> None:
        self.areas.pop(area_id, None)


class _FakeResp:
    def __init__(self, status: int, payload: object) -> None:
        self.status = status
        self._payload = payload

    async def __aenter__(self) -> _FakeResp:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def json(self) -> object:
        return self._payload


class _FakeWS:
    def __init__(self, replies: list[dict[str, object]], fail_auth: bool = False) -> None:
        self._replies = list(replies)
        self._fail_auth = fail_auth
        self.sent: list[dict[str, object]] = []

    async def __aenter__(self) -> _FakeWS:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def send_json(self, msg: dict[str, object]) -> None:
        self.sent.append(msg)

    async def receive_json(self) -> dict[str, object]:
        if not self.sent:
            return {"type": "auth_required"}
        if self.sent[-1].get("type") == "auth":
            return {"type": "auth_invalid" if self._fail_auth else "auth_ok"}
        return self._replies.pop(0)


class _FakeSession:
    def __init__(self, http_resp: _FakeResp | Exception, ws: _FakeWS | Exception) -> None:
        self._http_resp = http_resp
        self._ws = ws
        self.last_headers: dict[str, str] = {}
        self.last_url: str = ""

    def get(self, url: str, headers: dict[str, str] | None = None, **_kwargs: object) -> _FakeResp:
        self.last_url = url
        self.last_headers = dict(headers or {})
        if isinstance(self._http_resp, Exception):
            raise self._http_resp
        return self._http_resp

    def ws_connect(self, _url: str, **_kwargs: object) -> _FakeWS:
        if isinstance(self._ws, Exception):
            raise self._ws
        return self._ws


def _make_runtime(tmp_path: Path):
    from custom_components.ha_simulator_lab.household_sim import HouseholdActivitySimulator
    from custom_components.ha_simulator_lab.virtual_devices import VirtualHomeManager

    hass = MagicMock()
    hass.config.path = MagicMock(side_effect=lambda *parts: str(tmp_path.joinpath(*parts)))
    hass.data = {}

    async def _run_exec(fn, *args):
        return fn(*args)

    hass.async_add_executor_job = AsyncMock(side_effect=_run_exec)
    entry = SimpleNamespace(entry_id="entry_test")
    floors = _FakeFloorRegistry()
    areas = _FakeAreaRegistry()
    ent_reg = MagicMock()
    ent_reg.entities = {}
    ent_reg.async_get_entity_id = MagicMock(side_effect=lambda p, d, u: f"{p}.{u}")
    ent_reg.async_get = MagicMock(
        return_value=SimpleNamespace(platform="ha_simulator_lab", config_entry_id="entry_test")
    )
    dev_reg = MagicMock()
    dev_reg.devices = {}
    dev_reg.async_get_device_by_identifier = MagicMock(
        return_value=SimpleNamespace(id="dev_1", config_entry_id="entry_test")
    )

    mgr = VirtualHomeManager(hass, entry, default_ssid="LabWiFi")
    hh = HouseholdActivitySimulator(hass, mgr)
    hass.data["ha_simulator_lab"] = {
        entry.entry_id: {"virtual_manager": mgr, "household_sim": hh, "orchestrator_url": ""}
    }
    return hass, mgr, floors, areas, ent_reg, dev_reg


def _sample_states() -> list[dict[str, object]]:
    return [
        {
            "entity_id": "light.alice_bedroom_lamp",
            "state": "on",
            "attributes": {"friendly_name": "Alice Bedroom Lamp", "brightness": 180},
        },
        {
            "entity_id": "binary_sensor.hall_motion",
            "state": "on",
            "attributes": {"friendly_name": "Hall Motion", "device_class": "motion"},
        },
        {
            "entity_id": "sensor.kitchen_temp",
            "state": "72.4",
            "attributes": {"friendly_name": "Kitchen Temp", "device_class": "temperature"},
        },
        {
            "entity_id": "sensor.ignored_text",
            "state": "sunny",
            "attributes": {"friendly_name": "Weather Summary"},
        },
        {
            "entity_id": "camera.driveway_cam",
            "state": "recording",
            "attributes": {
                "friendly_name": "Driveway Cam",
                "entity_picture": "/api/camera_proxy/camera.driveway_cam?token=secret123",
            },
        },
        {
            "entity_id": "media_player.den_speaker",
            "state": "playing",
            "attributes": {
                "friendly_name": "Den Speaker",
                "media_title": "Private Track",
                "media_artist": "Private Artist",
                "volume_level": 0.4,
            },
        },
        {
            "entity_id": "climate.main_stat",
            "state": "auto",
            "attributes": {"temperature": 70, "current_temperature": 69.5},
        },
        {
            "entity_id": "device_tracker.alice_phone",
            "state": "home",
            "attributes": {
                "friendly_name": "Alice Phone",
                "latitude": 38.8977,
                "longitude": -77.0365,
                "battery_level": 77,
                "wifi_ssid": "MyPrivateHomeWiFi",
            },
        },
        {
            "entity_id": "automation.morning_routine",
            "state": "on",
            "attributes": {"friendly_name": "Morning Routine"},
        },
    ]


def test_validate_http_url_ssrf_guards() -> None:
    from custom_components.ha_simulator_lab.config_flow import validate_http_url

    assert validate_http_url("http://192.168.1.10:8123/") == "http://192.168.1.10:8123"
    assert validate_http_url("https://ha.example.com") == "https://ha.example.com"
    assert validate_http_url("", allow_empty=True) == ""

    for bad in (
        "",
        "ftp://192.168.1.10:8123",
        "http://169.254.169.254/latest/meta-data",
        "http://169.254.1.2:8123",
        "http://[fe80::1]:8123",
        "http://metadata.google.internal",
        "http://user:pass@192.168.1.10:8123",
        "http://192.168.1.10:8123?token=abc",
        "http://192.168.1.10:8123#frag",
        "http://192.168.1.10:99999",
    ):
        with pytest.raises(ValueError):
            validate_http_url(bad, allow_empty=False)


@pytest.mark.asyncio
async def test_live_ha_cloner_full_registry_fallback_auth_and_timeout(tmp_path: Path) -> None:
    from custom_components.ha_simulator_lab.cloner import async_fetch_live_ha, build_profile_from_ha_data

    hass, mgr, floors, areas, ent_reg, dev_reg = _make_runtime(tmp_path)
    secret_token = "eyJhbGciOiJIUzI1NiJ9.super_secret_ephemeral_token"

    ws = _FakeWS(
        [
            {"success": True, "result": [{"floor_id": "fl1", "name": "Upstairs", "level": 2}]},
            {"success": True, "result": [{"area_id": "ar1", "name": "Alice Room", "floor_id": "fl1"}]},
            {"success": True, "result": [{"id": "d1", "area_id": "ar1"}]},
            {
                "success": True,
                "result": [
                    {"entity_id": "light.alice_bedroom_lamp", "device_id": "d1"},
                    {"entity_id": "switch.disabled_plug", "disabled_by": "user"},
                ],
            },
        ]
    )
    session = _FakeSession(_FakeResp(200, _sample_states()), ws)

    with (
        patch("custom_components.ha_simulator_lab.cloner.async_get_clientsession", return_value=session),
        patch("custom_components.ha_simulator_lab.virtual_devices.fr.async_get", return_value=floors),
        patch("custom_components.ha_simulator_lab.virtual_devices.ar.async_get", return_value=areas),
        patch("custom_components.ha_simulator_lab.virtual_devices.er.async_get", return_value=ent_reg),
        patch("custom_components.ha_simulator_lab.virtual_devices.dr.async_get", return_value=dev_reg),
    ):
        fetched = await async_fetch_live_ha(hass, ha_url="http://10.0.0.5:8123/", token=secret_token)
        assert fetched["registry_source"] == "websocket+rest"
        assert fetched["warnings"] == []
        assert session.last_headers["Authorization"] == f"Bearer {secret_token}"
        assert secret_token not in json.dumps(fetched)

        built = build_profile_from_ha_data(
            states=fetched["states"],
            floors=fetched["floors"],
            areas=fetched["areas"],
            devices=fetched["devices"],
            entities=fetched["entities"],
            anonymize=True,
        )
        prof = built["profile"]
        assert prof["floors"][0]["name"] == "Floor 1"
        assert prof["areas"][0]["name"] == "Room 1"
        assert all("Alice" not in d["name"] for d in prof["devices"])
        assert all("Private Track" not in json.dumps(d) for d in prof["devices"])
        assert all("38.8977" not in json.dumps(d) for d in prof["devices"])
        assert all("MyPrivateHomeWiFi" not in json.dumps(d) for d in prof["devices"])
        assert all("secret123" not in json.dumps(d) for d in prof["devices"])

        cam_dev = next(d for d in prof["devices"] if d["template_id"] == "camera")
        assert cam_dev["state"]["image_file"] == ""
        clim_dev = next(d for d in prof["devices"] if d["template_id"] == "climate")
        assert clim_dev["state"]["hvac_mode"] == "heat_cool"

        # Domain filter keeps only lights and sensors
        filtered = build_profile_from_ha_data(states=fetched["states"], domains=["light", "sensor"])
        assert {d["template_id"] for d in filtered["profile"]["devices"]} == {"light", "temperature_sensor"}

        # Import into VirtualHomeManager and ensure token is not in store
        await mgr.async_load()
        res = await mgr.async_import_profile(prof, replace=True)
        assert res["devices_created"] == len(prof["devices"])
        assert secret_token not in json.dumps(mgr._store.data)

    # WS failure falls back to states_only gracefully
    session_ws_fail = _FakeSession(_FakeResp(200, _sample_states()), ConnectionError("ws down"))
    with patch("custom_components.ha_simulator_lab.cloner.async_get_clientsession", return_value=session_ws_fail):
        fb = await async_fetch_live_ha(hass, ha_url="http://10.0.0.5:8123", token=secret_token)
        assert fb["registry_source"] == "states_only"
        assert fb["warnings"]

    # 401 raises ValueError without leaking token
    session_401 = _FakeSession(_FakeResp(401, {}), ws)
    with patch("custom_components.ha_simulator_lab.cloner.async_get_clientsession", return_value=session_401):
        with pytest.raises(ValueError) as exc_info:
            await async_fetch_live_ha(hass, ha_url="http://10.0.0.5:8123", token=secret_token)
        assert secret_token not in str(exc_info.value)

    # Timeout raises RuntimeError cleanly
    session_timeout = _FakeSession(TimeoutError(), ws)
    with patch("custom_components.ha_simulator_lab.cloner.async_get_clientsession", return_value=session_timeout):
        with pytest.raises(RuntimeError, match="Timed out"):
            await async_fetch_live_ha(hass, ha_url="http://10.0.0.5:8123", token=secret_token)


@pytest.mark.asyncio
async def test_file_importer_registries_profiles_snapshots_and_ws(tmp_path: Path) -> None:
    from custom_components.ha_simulator_lab.cloner import parse_uploaded_files
    from custom_components.ha_simulator_lab.websocket_api import (
        ws_clone_live_ha,
        ws_import_files,
        ws_remove_snapshot,
    )

    hass, mgr, floors, areas, ent_reg, dev_reg = _make_runtime(tmp_path)

    files = [
        {
            "filename": "core.floor_registry",
            "content": json.dumps(
                {"version": 1, "key": "core.floor_registry", "data": {"floors": [{"floor_id": "f1", "name": "Main"}]}}
            ),
        },
        {
            "filename": "core.area_registry",
            "content": json.dumps(
                {
                    "version": 1,
                    "key": "core.area_registry",
                    "data": {"areas": [{"id": "a1", "name": "Living", "floor_id": "f1"}]},
                }
            ),
        },
        {
            "filename": "core.device_registry",
            "content": json.dumps(
                {"version": 1, "key": "core.device_registry", "data": {"devices": [{"id": "d1", "area_id": "a1"}]}}
            ),
        },
        {
            "filename": "core.entity_registry",
            "content": json.dumps(
                {
                    "version": 1,
                    "key": "core.entity_registry",
                    "data": {
                        "entities": [
                            {"entity_id": "switch.desk_plug", "device_id": "d1", "original_name": "Desk Plug"},
                            {"entity_id": "lock.front_lock", "device_id": "d1", "original_name": "Front Lock"},
                        ]
                    },
                }
            ),
        },
        {
            "filename": "lab_profile.json",
            "content": json.dumps(
                {
                    "schema_version": 1,
                    "name": "Extra",
                    "floors": [],
                    "areas": [],
                    "devices": [
                        {"template_id": "fan", "name": "Real Fan Name", "area": None, "state": {"is_on": True}}
                    ],
                }
            ),
        },
        {
            "filename": "snmp_switch_snapshot.json",
            "content": json.dumps(
                {
                    "host": "core-sw-01.home.lan",
                    "ip": "192.168.10.2",
                    "mac": "AA:BB:CC:DD:EE:FF",
                    "snmp_community": "private_comm",
                    "api_token": "tok_xyz",
                    "ssid": "SecretHomeSSID",
                    "oids": {"1.3.6.1.2.1.1.1.0": "Switch at 192.168.10.2"},
                }
            ),
        },
        {
            "filename": "unifi_controller.json",
            "content": json.dumps(
                {"controllers": [{"hostname": "udm.local", "password": "pw", "ip": "192.168.10.1"}]}
            ),
        },
        {
            "filename": "mqtt_capture.json",
            "content": json.dumps({"broker": "192.168.10.5", "topics": {"home/temp": "71.5"}}),
        },
        {
            "filename": "modbus_meter.json",
            "content": json.dumps({"unit_id": 1, "registers": {"40001": 120}}),
        },
        {
            "filename": "av_matrix_zones.json",
            "content": json.dumps({"inputs": ["AppleTV"], "outputs": ["Patio"]}),
        },
    ]

    parsed = parse_uploaded_files(files, anonymize=True)
    assert parsed["profile"] is not None
    assert parsed["profile_summary"]["devices"] == 3
    assert all("Real Fan Name" not in d["name"] for d in parsed["profile"]["devices"])

    protos = {s["protocol"]: s for s in parsed["protocol_snapshots"]}
    assert {"snmp", "unifi", "mqtt", "modbus", "av_matrix"} <= set(protos)
    snmp_payload = protos["snmp"]["payload"]
    assert snmp_payload["snmp_community"] == "<redacted>"
    assert snmp_payload["api_token"] == "<redacted>"
    assert snmp_payload["ssid"] == "LabWiFi"
    assert snmp_payload["ip"].startswith("10.250.")
    assert snmp_payload["mac"].startswith("02:00:00:")
    assert "192.168.10.2" not in json.dumps(snmp_payload)

    # Snapshot persistence, listing, path traversal guard, and deletion
    with (
        patch("custom_components.ha_simulator_lab.virtual_devices.fr.async_get", return_value=floors),
        patch("custom_components.ha_simulator_lab.virtual_devices.ar.async_get", return_value=areas),
        patch("custom_components.ha_simulator_lab.virtual_devices.er.async_get", return_value=ent_reg),
        patch("custom_components.ha_simulator_lab.virtual_devices.dr.async_get", return_value=dev_reg),
    ):
        await mgr.async_load()
        conn = MagicMock()
        await ws_import_files(
            hass,
            conn,
            {"id": 1, "type": "ha_simulator_lab/import_files", "files": files, "anonymize": True, "dry_run": False},
        )
        res = conn.send_result.call_args.args[1]
        assert res["imported"]["devices_created"] == 3
        assert len(res["saved_snapshots"]) == 5
        assert len(mgr.list_snapshots()) == 5

        snap_id = res["saved_snapshots"][0]["id"]
        assert (tmp_path / ".storage" / "ha_simulator_lab" / "snapshots" / f"{snap_id}.json").is_file()

        with pytest.raises(ValueError):
            await mgr.async_remove_snapshot("../escape")

        conn.reset_mock()
        await ws_remove_snapshot(
            hass, conn, {"id": 2, "type": "ha_simulator_lab/remove_snapshot", "snapshot_id": snap_id}
        )
        assert conn.send_result.call_args.args[1]["deleted"] == snap_id
        assert len(mgr.list_snapshots()) == 4

        # ws_clone_live_ha dry_run does not mutate existing devices
        ws_empty = _FakeWS(
            [
                {"success": True, "result": []},
                {"success": True, "result": []},
                {"success": True, "result": []},
                {"success": True, "result": []},
            ]
        )
        sess = _FakeSession(_FakeResp(200, _sample_states()[:2]), ws_empty)
        conn.reset_mock()
        with patch("custom_components.ha_simulator_lab.cloner.async_get_clientsession", return_value=sess):
            await ws_clone_live_ha(
                hass,
                conn,
                {
                    "id": 3,
                    "type": "ha_simulator_lab/clone_live_ha",
                    "ha_url": "http://10.0.0.9:8123",
                    "token": "ephemeral_tok",
                    "dry_run": True,
                },
            )
        clone_res = conn.send_result.call_args.args[1]
        assert clone_res["dry_run"] is True
        assert clone_res["summary"]["devices"] == 2
        assert "imported" not in clone_res
        assert len(mgr.list_devices()) == 3


def test_cloner_retains_names_when_anonymize_false() -> None:
    from custom_components.ha_simulator_lab.cloner import build_profile_from_ha_data

    states = [
        {
            "entity_id": "light.kitchen_island",
            "state": "on",
            "attributes": {"friendly_name": "Kitchen Island Pendant", "brightness": 220},
        },
        {
            "entity_id": "sensor.office_temp",
            "state": "70.2",
            "attributes": {"friendly_name": "Office Thermostat Temp", "device_class": "temperature"},
        },
    ]
    floors = [{"floor_id": "fl_main", "name": "Main Floor", "level": 1}]
    areas = [
        {"area_id": "ar_kitch", "name": "Kitchen", "floor_id": "fl_main"},
        {"area_id": "ar_office", "name": "Home Office", "floor_id": "fl_main"},
    ]
    devices = [
        {"id": "dev_k", "area_id": "ar_kitch", "name": "Island Light"},
        {"id": "dev_o", "area_id": "ar_office", "name_by_user": "Office Sensor", "name": "TempUnit"},
    ]
    entities = [
        {"entity_id": "light.kitchen_island", "device_id": "dev_k", "original_name": "Light"},
        {
            "entity_id": "sensor.office_temp",
            "device_id": "dev_o",
            "original_name": "Temperature",
            "original_device_class": "temperature",
        },
    ]

    # When states are present with friendly_name, preserve exact friendly_name over bare original_name.
    built_live = build_profile_from_ha_data(
        states=states,
        floors=floors,
        areas=areas,
        devices=devices,
        entities=entities,
        anonymize=False,
    )
    prof_live = built_live["profile"]
    assert prof_live["floors"][0]["name"] == "Main Floor"
    assert [a["name"] for a in prof_live["areas"]] == ["Kitchen", "Home Office"]
    assert [d["name"] for d in prof_live["devices"]] == [
        "Kitchen Island Pendant",
        "Office Thermostat Temp",
    ]
    assert [d["area"] for d in prof_live["devices"]] == ["Kitchen", "Home Office"]

    # When states are absent (registry-only upload), combine device display name + entity original_name.
    built_reg = build_profile_from_ha_data(
        states=[],
        floors=floors,
        areas=areas,
        devices=devices,
        entities=entities,
        anonymize=False,
    )
    assert [d["name"] for d in built_reg["profile"]["devices"]] == [
        "Island Light",
        "Office Sensor Temperature",
    ]


@pytest.mark.asyncio
async def test_import_replace_prunes_unused_rooms_and_floors(tmp_path: Path) -> None:
    hass, mgr, floors, areas, ent_reg, dev_reg = _make_runtime(tmp_path)
    # Seed old anonymized rooms/floors plus one room assigned to another integration's device
    f_old = floors.async_create("Floor 1", level=1)
    floors.async_create("Floor 2", level=2)
    areas.async_create("Room 1", floor_id=f_old.floor_id)
    a_used = areas.async_create("Room 17", floor_id=f_old.floor_id)
    dev_reg.devices = {"ext_sw": SimpleNamespace(id="ext_sw", area_id=a_used.id)}

    profile = {
        "schema_version": 1,
        "name": "Real Home",
        "floors": [{"name": "Main Floor", "level": 1}],
        "areas": [{"name": "Kitchen", "floor": "Main Floor"}],
        "devices": [
            {"template_id": "light", "name": "Kitchen Pendant", "area": "Kitchen", "state": {"is_on": True}}
        ],
    }

    with (
        patch("custom_components.ha_simulator_lab.virtual_devices.fr.async_get", return_value=floors),
        patch("custom_components.ha_simulator_lab.virtual_devices.ar.async_get", return_value=areas),
        patch("custom_components.ha_simulator_lab.virtual_devices.er.async_get", return_value=ent_reg),
        patch("custom_components.ha_simulator_lab.virtual_devices.dr.async_get", return_value=dev_reg),
    ):
        await mgr.async_load()
        res = await mgr.async_import_profile(profile, replace=True)
        assert res["areas_removed"] == 1
        assert res["floors_removed"] == 1
        area_names = {a.name for a in areas.async_list_areas()}
        floor_names = {f.name for f in floors.async_list_floors()}
        assert "Room 1" not in area_names
        assert "Room 17" in area_names  # protected because another integration's device uses it
        assert "Kitchen" in area_names
        assert "Floor 2" not in floor_names
        assert "Floor 1" in floor_names  # kept because Room 17 is still on it
        assert "Main Floor" in floor_names

        # Simulate HA Device Registry tracking the imported Kitchen Pendant device
        dev_reg.devices["kitchen_pendant"] = SimpleNamespace(
            id="kitchen_pendant", area_id=areas.areas["kitchen"].id
        )
        # Manual remove_room works cleanly
        del_res = await mgr.async_remove_room(a_used.id)
        assert del_res["deleted"] == a_used.id
        # Now Floor 1 is orphaned and pruned cleanly, while Kitchen & Main Floor stay
        pruned = await mgr.async_prune_empty_rooms_and_floors()
        assert pruned["areas_removed"] == 0
        assert pruned["floors_removed"] == 1
        assert "Floor 1" not in {f.name for f in floors.async_list_floors()}
        assert "Main Floor" in {f.name for f in floors.async_list_floors()}
