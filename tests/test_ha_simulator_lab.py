"""Unit tests for HA Simulator Lab (Phase 1 standalone integration)."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
COMP_DIR = REPO_ROOT / "custom_components" / "ha_simulator_lab"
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


def _make_manager(tmp_path: Path):
    from custom_components.ha_simulator_lab.virtual_devices import VirtualHomeManager

    hass = MagicMock()
    hass.config.path = MagicMock(side_effect=lambda *parts: str(tmp_path.joinpath(*parts)))
    hass.config.latitude = 40.0
    hass.config.longitude = -75.0

    async def _run_exec(fn, *args):
        return fn(*args)

    hass.async_add_executor_job = AsyncMock(side_effect=_run_exec)
    entry = SimpleNamespace(entry_id="entry_test")
    floors = _FakeFloorRegistry()
    areas = _FakeAreaRegistry()
    ent_reg = MagicMock()
    ent_reg.async_get_entity_id = MagicMock(side_effect=lambda p, d, u: f"{p}.{u}")
    ent_reg.async_get = MagicMock(
        return_value=SimpleNamespace(platform="ha_simulator_lab", config_entry_id="entry_test")
    )
    dev_reg = MagicMock()
    dev_reg.async_get_device_by_identifier = MagicMock(
        return_value=SimpleNamespace(id="dev_1", config_entry_id="entry_test")
    )

    mgr = VirtualHomeManager(hass, entry, default_ssid="LabWiFi")
    return hass, mgr, floors, areas, ent_reg, dev_reg


def test_metadata_translations_services_and_brand_assets() -> None:
    manifest = json.loads((COMP_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["domain"] == "ha_simulator_lab"
    assert manifest["config_flow"] is True
    assert manifest["requirements"] == []

    hacs = json.loads((REPO_ROOT / "hacs.json").read_text(encoding="utf-8"))
    assert hacs["name"] == "HA Simulator Lab"

    en = json.loads((COMP_DIR / "translations" / "en.json").read_text(encoding="utf-8"))
    services = yaml.safe_load((COMP_DIR / "services.yaml").read_text(encoding="utf-8"))
    expected_svcs = {
        "apply_preset",
        "add_device",
        "generate_devices",
        "update_device",
        "remove_device",
        "reset_devices",
    }
    assert expected_svcs <= set(services)
    assert expected_svcs <= set(en["services"])

    brand_dir = COMP_DIR / "brand"
    from PIL import Image

    expected_brand = {
        "icon.png": (256, 256),
        "icon@2x.png": (512, 512),
        "dark_icon.png": (256, 256),
        "dark_icon@2x.png": (512, 512),
        "logo.png": (1169, 256),
        "logo@2x.png": (2048, 448),
        "dark_logo.png": (1169, 256),
        "dark_logo@2x.png": (2048, 448),
    }
    for fname, dims in expected_brand.items():
        path = brand_dir / fname
        assert path.is_file(), f"Missing brand asset: {fname}"
        with Image.open(path) as img:
            assert img.size == dims, f"{fname} size {img.size} != {dims}"
            assert img.mode == "RGBA"
    for base in ("icon.png", "icon@2x.png", "logo.png", "logo@2x.png"):
        assert (brand_dir / base).read_bytes() != (brand_dir / f"dark_{base}").read_bytes()


def test_validate_orchestrator_url() -> None:
    from custom_components.ha_simulator_lab.config_flow import validate_orchestrator_url

    assert validate_orchestrator_url("") == ""
    assert validate_orchestrator_url("http://172.28.0.5:8099/") == "http://172.28.0.5:8099"
    for bad in (
        "ftp://172.28.0.5:8099",
        "http://169.254.169.254/meta",
        "http://[fe80::1]:8099",
        "http://metadata.google.internal",
        "http://user:pass@172.28.0.5:8099",
        "http://172.28.0.5:8099?x=1",
        "http://172.28.0.5:70000",
    ):
        with pytest.raises(ValueError):
            validate_orchestrator_url(bad)


@pytest.mark.asyncio
async def test_all_13_platforms_and_procedural_camera(tmp_path: Path) -> None:
    from custom_components.ha_simulator_lab.alarm_control_panel import SimulatorVirtualAlarmPanel
    from custom_components.ha_simulator_lab.binary_sensor import SimulatorVirtualBinarySensor
    from custom_components.ha_simulator_lab.camera import SimulatorVirtualCamera, _resolve_safe_image_path
    from custom_components.ha_simulator_lab.climate import SimulatorVirtualClimate
    from custom_components.ha_simulator_lab.cover import SimulatorVirtualCover
    from custom_components.ha_simulator_lab.device_tracker import SimulatorVirtualTracker
    from custom_components.ha_simulator_lab.fan import SimulatorVirtualFan
    from custom_components.ha_simulator_lab.light import SimulatorVirtualLight
    from custom_components.ha_simulator_lab.lock import SimulatorVirtualLock
    from custom_components.ha_simulator_lab.media_player import SimulatorVirtualMediaPlayer
    from custom_components.ha_simulator_lab.sensor import SimulatorVirtualSensor
    from custom_components.ha_simulator_lab.switch import SimulatorVirtualSwitch
    from custom_components.ha_simulator_lab.vacuum import SimulatorVirtualVacuum

    hass, mgr, floors, areas, ent_reg, dev_reg = _make_manager(tmp_path)
    with (
        patch("custom_components.ha_simulator_lab.virtual_devices.fr.async_get", return_value=floors),
        patch("custom_components.ha_simulator_lab.virtual_devices.ar.async_get", return_value=areas),
        patch("custom_components.ha_simulator_lab.virtual_devices.er.async_get", return_value=ent_reg),
        patch("custom_components.ha_simulator_lab.virtual_devices.dr.async_get", return_value=dev_reg),
    ):
        await mgr.async_load()
        lt = SimulatorVirtualLight(mgr, (await mgr.async_add_device("light", "Lamp"))["id"])
        await lt.async_turn_on(brightness=180)
        assert lt.is_on is True and lt.brightness == 180

        sw = SimulatorVirtualSwitch(mgr, (await mgr.async_add_device("switch", "Plug"))["id"])
        await sw.async_turn_on()
        assert sw.is_on is True

        bs_rec = await mgr.async_add_device("motion_sensor", "Hall Motion")
        bs = SimulatorVirtualBinarySensor(mgr, bs_rec["id"])
        await mgr.async_update_device(bs_rec["id"], {"is_on": True})
        assert bs.is_on is True

        s_rec = await mgr.async_add_device("temperature_sensor", "Temp")
        s = SimulatorVirtualSensor(mgr, s_rec["id"])
        await mgr.async_update_device(s_rec["id"], {"value": 72.5})
        assert s.native_value == 72.5

        lk = SimulatorVirtualLock(mgr, (await mgr.async_add_device("lock", "Door Lock"))["id"])
        await lk.async_unlock()
        assert lk.is_locked is False

        cv = SimulatorVirtualCover(mgr, (await mgr.async_add_device("cover", "Shade"))["id"])
        await cv.async_set_cover_position(position=30)
        assert cv.current_cover_position == 30 and cv.is_closed is False

        fn = SimulatorVirtualFan(mgr, (await mgr.async_add_device("fan", "Ceiling Fan"))["id"])
        await fn.async_turn_on(percentage=65)
        assert fn.is_on is True and fn.percentage == 65

        mp = SimulatorVirtualMediaPlayer(mgr, (await mgr.async_add_device("media_player", "Speaker"))["id"])
        await mp.async_media_play()
        await mp.async_media_next_track()
        assert mp.state == "playing" and mp.media_title == "Cloudline"

        cam = SimulatorVirtualCamera(mgr, (await mgr.async_add_device("camera", "Living Cam"))["id"])
        cam.hass = hass
        assert _resolve_safe_image_path(str(tmp_path), "../../etc/passwd") is None
        for scene in ("normal", "person", "night"):
            await mgr.async_update_device(cam._device_id, {"scene": scene, "is_recording": True})
            frame = await cam.async_camera_image(width=320, height=180)
            assert isinstance(frame, bytes) and frame.startswith(b"\xff\xd8\xff")
        await cam.async_turn_off()
        off_frame = await cam.async_camera_image()
        assert isinstance(off_frame, bytes) and off_frame.startswith(b"\xff\xd8\xff")

        cl = SimulatorVirtualClimate(mgr, (await mgr.async_add_device("climate", "Main Stat"))["id"])
        await cl.async_set_temperature(temperature=74.0)
        await cl.async_set_hvac_mode("heat")
        assert cl.native_target_temperature == 74.0 and cl.hvac_action == "heating"

        vc = SimulatorVirtualVacuum(mgr, (await mgr.async_add_device("vacuum", "Bot Vac"))["id"])
        await vc.async_start()
        assert vc.activity == "cleaning"
        await vc.async_return_to_base()
        assert vc.activity == "docked"

        al = SimulatorVirtualAlarmPanel(mgr, (await mgr.async_add_device("alarm_control_panel", "Alarm"))["id"])
        await al.async_alarm_arm_away()
        assert al.alarm_state == "armed_away"
        await al.async_alarm_disarm()
        assert al.alarm_state == "disarmed"

        tr = SimulatorVirtualTracker(mgr, (await mgr.async_add_device("mobile_tracker", "Phone"))["id"])
        tr.hass = hass
        assert "location_name" not in SimulatorVirtualTracker.__dict__
        assert "battery_level" not in SimulatorVirtualTracker.__dict__
        assert tr.extra_state_attributes["wifi_ssid"] == "LabWiFi"
        home_lat = tr.latitude
        await mgr.async_update_device(tr._device_id, {"away": True})
        assert tr.latitude != home_lat
        assert tr.extra_state_attributes["wifi_ssid"] == "<not connected>"


@pytest.mark.asyncio
async def test_presets_bulk_generator_profiles_and_household_sim(tmp_path: Path) -> None:
    from custom_components.ha_simulator_lab.household_sim import HouseholdActivitySimulator

    hass, mgr, floors, areas, ent_reg, dev_reg = _make_manager(tmp_path)
    with (
        patch("custom_components.ha_simulator_lab.virtual_devices.fr.async_get", return_value=floors),
        patch("custom_components.ha_simulator_lab.virtual_devices.ar.async_get", return_value=areas),
        patch("custom_components.ha_simulator_lab.virtual_devices.er.async_get", return_value=ent_reg),
        patch("custom_components.ha_simulator_lab.virtual_devices.dr.async_get", return_value=dev_reg),
    ):
        await mgr.async_load()
        preset_res = await mgr.async_apply_home_preset("apartment")
        assert preset_res["floors_created"] == 1
        assert preset_res["areas_created"] == 4

        # Even distribution across 4 rooms -> 2 lights per room
        gen_even = await mgr.async_generate_devices(
            counts={"light": 8, "motion_sensor": 4, "camera": 4},
            distribution="even",
            seed=42,
        )
        assert len(gen_even) == 16
        light_rooms = [d["area_id"] for d in gen_even if d["template_id"] == "light"]
        assert all(light_rooms.count(aid) == 2 for aid in set(light_rooms))

        # Household sim drives motion, light, and camera in active room
        hh = HouseholdActivitySimulator(hass, mgr)
        status = await hh.async_step()
        assert status["step_count"] == 1
        assert hh._active_sensor_id is not None
        assert len(hh._active_camera_ids) == 1
        assert mgr.get_device(hh._active_camera_ids[0])["state"]["scene"] == "person"
        await hh._clear_active()

        # Export / Replace-Import round-trip
        profile = mgr.export_profile("Test Export")
        assert profile["schema_version"] == 1
        assert len(profile["devices"]) == 16
        res = await mgr.async_import_profile(profile, replace=True)
        assert res["removed"] == 16
        assert res["devices_created"] == 16
        assert len(mgr.list_devices()) == 16


def test_frontend_card_js_valid_and_no_inline_handlers() -> None:
    import quickjs

    src = (COMP_DIR / "frontend" / "ha-simulator-lab-card.js").read_text(encoding="utf-8")
    assert not re.findall(r"\bon(?:click|change|input|error|load)\s*=", src, re.I)

    ctx = quickjs.Context()
    ctx.eval(
        """
        const _defs = {};
        class HTMLElement {
            attachShadow() {
                this.shadowRoot = {
                    innerHTML: '',
                    addEventListener() {},
                    querySelector() { return null; },
                };
                return this.shadowRoot;
            }
        }
        const customElements = {
            get: (k) => _defs[k] || null,
            define: (k, v) => { _defs[k] = v; },
        };
        const window = {};
        """
    )
    ctx.module(src)
    mock_data = {
        "floors": [{"floor_id": "f1", "name": "Main Floor"}],
        "areas": [{"area_id": "a1", "name": "Living Room"}],
        "devices": [
            {
                "id": "d1",
                "name": "Lamp",
                "platform": "light",
                "area_id": "a1",
                "state": {"is_on": True, "brightness": 180},
            }
        ],
        "templates": {"light": {"label": "Dimmable Light", "platform": "light"}},
        "presets": {"apartment": {"label": "1BR Apartment"}},
        "camera_scenes": ["normal", "person"],
        "household_sim": {"enabled": False, "step_count": 2, "interval_seconds": 45},
        "battery_sleep": {
            "enabled": False,
            "sleeping_count": 1,
            "cycle_count": 2,
            "interval_seconds": 120,
            "devices": [
                {"mac": "02:00:00:00:02:04", "name": "Lab Door Lock", "battery_pct": 92, "asleep": True}
            ],
        },
        "mobile_presence": {
            "enabled": False,
            "away_count": 0,
            "cycle_count": 1,
            "interval_seconds": 180,
            "devices": [
                {
                    "mac": "02:00:00:00:02:02",
                    "name": "Lab Phone",
                    "network_type": "wifi",
                    "wifi_connection": "LabWiFi",
                    "away": False,
                }
            ],
        },
        "orchestrator_url": "http://127.0.0.1:8099",
        "snapshots": [
            {
                "id": "s1",
                "name": "Core Switch Dump",
                "protocol": "snmp",
                "source_filename": "sw.snmprec",
                "item_count": 12,
                "anonymized": True,
            }
        ],
        "cloneable_domains": ["light", "switch"],
    }
    mock_orch = {
        "connected": True,
        "orchestrator_url": "http://127.0.0.1:8099",
        "network_mode": "port_multiplex",
        "ping_responder": {"enabled": True, "active_count": 9},
        "ipam": {"allocated_count": 12, "next_available_ips": {"snmp": "172.29.0.100"}},
        "scenarios": [
            {
                "id": "poe_cut_main_ap",
                "name": "Cut Main AP PoE",
                "description": "Drops AP",
                "category": "network_fault",
            }
        ],
        "auto_roam": {"enabled": False, "roam_count": 0, "interval_minutes": 60},
        "auto_outage": {"enabled": False, "scope": "clients", "cycle_count": 0, "active_outages": []},
        "telemetry_sim": {"enabled": False, "interval_seconds": 30, "ticks": 0},
        "port_stress": {"enabled": False, "mode": "errors", "if_index": 3, "error_burst": 25, "ticks": 0},
        "recent_events": [{"kind": "snmp_port_cascade", "if_index": 1, "effective_up": False}],
        "packs": [
            {
                "pack_id": "snmp",
                "display_name": "SNMP",
                "category": "open_standard",
                "running": True,
                "device_count": 1,
                "templates": {"managed_switch_8p": {"label": "8-Port"}},
            },
            {
                "pack_id": "unifi",
                "display_name": "UniFi",
                "category": "vendor_opt_in",
                "running": True,
                "device_count": 1,
                "templates": {"unifi_controller": {"label": "Controller"}},
            },
        ],
        "devices": [
            {
                "device_id": "snmp_1",
                "pack_id": "snmp",
                "template_id": "managed_switch_24p",
                "name": "Core Switch",
                "protocol": "snmp",
                "host": "127.0.0.1",
                "port": 11610,
                "online": True,
                "state": {
                    "cpu_pct": 22.5,
                    "temp_c": 40,
                    "poe_used_w": 16,
                    "poe_budget_w": 370,
                    "oid_count": 250,
                    "v3_enabled": True,
                    "ports": [
                        {
                            "if_index": 1,
                            "name": "Gi1/0/1",
                            "admin_up": True,
                            "oper_up": True,
                            "poe_supported": True,
                            "poe_enabled": True,
                            "poe_mw": 4200,
                            "in_errors": 0,
                        }
                    ],
                },
            },
            {
                "device_id": "av_1",
                "pack_id": "av_matrix",
                "template_id": "c4_8zone_amp",
                "name": "Lab C4 Amp",
                "protocol": "udp",
                "host": "127.0.0.1",
                "port": 18750,
                "online": True,
                "state": {
                    "protocol_family": "control4",
                    "model": "C4-16AMP3-B",
                    "zone_count": 8,
                    "active_zones": 1,
                    "power_save": False,
                    "zones": {
                        "1": {"name": "Zone 1", "power": "on", "source": 1, "volume_pct": 40, "muted": False}
                    },
                },
            },
            {
                "device_id": "unifi_1",
                "pack_id": "unifi",
                "template_id": "unifi_controller",
                "name": "Lab UniFi",
                "protocol": "http",
                "host": "127.0.0.1",
                "port": 18443,
                "online": True,
                "state": {
                    "ap_count": 2,
                    "ap_online_count": 2,
                    "client_count": 1,
                    "client_online_count": 1,
                    "tls_enabled": True,
                    "https_port": 18444,
                    "devices": [
                        {
                            "mac": "02:00:00:00:01:01",
                            "name": "Lab AP Main",
                            "model": "U6PRO",
                            "ip": "10.250.1.10",
                            "state": 1,
                            "uplink": {"type": "wire"},
                        },
                        {
                            "mac": "02:00:00:00:01:03",
                            "name": "Lab AP Garage",
                            "model": "U6MESH",
                            "ip": "10.250.1.12",
                            "state": 1,
                            "uplink": {"type": "wireless"},
                        },
                    ],
                    "clients": [
                        {
                            "mac": "02:00:00:00:02:01",
                            "name": "Lab Laptop",
                            "ip": "10.250.1.50",
                            "ap_mac": "02:00:00:00:01:01",
                            "is_wired": False,
                            "online": True,
                        }
                    ],
                },
            },
        ],
    }
    # Render all 5 tabs with full orchestrator/presence/snapshot fixtures
    checks = ctx.eval(
        f"""
        (() => {{
            const Panel = customElements.get('ha-simulator-lab-panel');
            const el = new Panel();
            el._data = {json.dumps(mock_data)};
            el._orch = {json.dumps(mock_orch)};
            const outputs = {{}};
            for (const tab of ['builder', 'devices', 'import', 'packs', 'profiles']) {{
                el._activeTab = tab;
                el._render();
                outputs[tab] = el.shadowRoot.innerHTML;
            }}
            return JSON.stringify({{
                bat: outputs.builder.includes('bat-device-toggle'),
                mob: outputs.builder.includes('mob-device-toggle'),
                loadSnap: outputs.import.includes('Load into Pack'),
                scenario: outputs.packs.includes('poe_cut_main_ap'),
                snmpPoe: outputs.packs.includes('snmp-port-poe'),
                avZone: outputs.packs.includes('av-zone-power'),
                unifiRoam: outputs.packs.includes('unifi-client-roam'),
                ipamPrev: outputs.packs.includes('orch-ipam-preview'),
                devicesOk: outputs.devices.includes('Lamp'),
                profilesOk: outputs.profiles.includes('Export Portable Profile'),
            }});
        }})()
        """
    )
    parsed = json.loads(checks)
    assert all(parsed.values()), f"Frontend render checks failed: {parsed}"


@pytest.mark.asyncio
async def test_device_registry_ha_2026_2_compat(tmp_path: Path) -> None:
    """Ensure area assignment and removal work when async_get_device_by_identifier is absent."""
    hass, mgr, floors, areas, ent_reg, _dev_reg = _make_manager(tmp_path)
    legacy_dev_reg = MagicMock(spec=["async_update_device", "async_remove_device"])
    stored_devices: list[SimpleNamespace] = []

    def _fake_entries_for(_reg: object, entry_id: str) -> list[SimpleNamespace]:
        return [d for d in stored_devices if entry_id in d.config_entries]

    with (
        patch("custom_components.ha_simulator_lab.virtual_devices.fr.async_get", return_value=floors),
        patch("custom_components.ha_simulator_lab.virtual_devices.ar.async_get", return_value=areas),
        patch("custom_components.ha_simulator_lab.virtual_devices.er.async_get", return_value=ent_reg),
        patch("custom_components.ha_simulator_lab.virtual_devices.dr.async_get", return_value=legacy_dev_reg),
        patch(
            "custom_components.ha_simulator_lab.virtual_devices.dr.async_entries_for_config_entry",
            side_effect=_fake_entries_for,
            create=True,
        ),
    ):
        await mgr.async_load()
        area = await mgr.async_create_room("Study")
        rec = await mgr.async_add_device("light", "Study Lamp", area_id=area["area_id"])
        stored_devices.append(
            SimpleNamespace(
                id="dev_legacy_1",
                identifiers={("ha_simulator_lab", rec["id"])},
                config_entries={"entry_test"},
            )
        )
        mgr.apply_device_area(rec["id"])
        legacy_dev_reg.async_update_device.assert_called_once_with("dev_legacy_1", area_id=area["area_id"])

        await mgr.async_remove_device(rec["id"])
        legacy_dev_reg.async_remove_device.assert_called_once_with("dev_legacy_1")


@pytest.mark.asyncio
async def test_device_presence_sim_battery_sleep_and_mobile_away(tmp_path: Path) -> None:
    from custom_components.ha_simulator_lab.device_presence_sim import DevicePresenceSimulator
    from custom_components.ha_simulator_lab.device_tracker import SimulatorMobilePresenceTracker
    from custom_components.ha_simulator_lab.sensor import (
        SimulatorBatteryPresenceSensor,
        SimulatorMobilePresenceSensor,
    )
    from custom_components.ha_simulator_lab.websocket_api import (
        ws_orchestrator_action,
        ws_update_battery_sleep,
        ws_update_mobile_presence,
    )

    hass, mgr, floors, areas, ent_reg, dev_reg = _make_manager(tmp_path)
    sync_calls: list[tuple[str, str, bool]] = []

    async def _mock_sync(mac: str, ip: str, online: bool) -> None:
        sync_calls.append((mac, ip, online))

    with (
        patch("custom_components.ha_simulator_lab.virtual_devices.fr.async_get", return_value=floors),
        patch("custom_components.ha_simulator_lab.virtual_devices.ar.async_get", return_value=areas),
        patch("custom_components.ha_simulator_lab.virtual_devices.er.async_get", return_value=ent_reg),
        patch("custom_components.ha_simulator_lab.virtual_devices.dr.async_get", return_value=dev_reg),
    ):
        await mgr.async_load()
        sim = DevicePresenceSimulator(hass, mgr, sync_client_online=_mock_sync)

        bat_mac = "02:00:00:00:02:04"
        mob_mac = "02:00:00:00:02:02"
        bat_sensor = SimulatorBatteryPresenceSensor(sim, bat_mac)
        bat_sensor.entity_id = "sensor.lab_door_lock_battery"
        mob_wifi = SimulatorMobilePresenceSensor(sim, mob_mac, "wi_fi_connection")
        mob_wifi.entity_id = "sensor.lab_phone_wifi"
        mob_net = SimulatorMobilePresenceSensor(sim, mob_mac, "network_type")
        mob_net.entity_id = "sensor.lab_phone_net"
        mob_gps = SimulatorMobilePresenceTracker(sim, mob_mac)
        mob_gps.hass = hass
        mob_gps.entity_id = "device_tracker.lab_phone"

        assert "location_name" not in SimulatorMobilePresenceTracker.__dict__
        assert "battery_level" not in SimulatorMobilePresenceTracker.__dict__
        assert mob_wifi.native_value == "LabWiFi"
        home_lat = mob_gps.latitude

        # Battery sleep
        await sim.async_set_battery_sleep(bat_mac, True)
        assert bat_sensor.extra_state_attributes["power_state"] == "asleep"
        assert sync_calls[-1] == (bat_mac, "10.250.2.53", False)

        # Mobile away/home
        await sim.async_set_mobile_away(mob_mac, True)
        assert mob_wifi.native_value == "<not connected>"
        assert mob_net.native_value == "cellular"
        assert mob_gps.latitude != home_lat
        assert sync_calls[-1] == (mob_mac, "10.250.1.51", False)

        await sim.async_set_mobile_away(mob_mac, False)
        assert mob_wifi.native_value == "LabWiFi"
        assert mob_gps.latitude == home_lat
        sim.async_stop()

        # Save a snapshot for load_snapshot WS proxy test
        snap = await mgr.async_save_snapshot(
            {
                "id": "snap_test_snmp",
                "name": "Test SNMP",
                "protocol": "snmp",
                "payload": {"oids": {"1.3.6.1.2.1.1.5.0": "SnapSwitch"}},
            }
        )

        # WS routes
        hass.data = {
            "ha_simulator_lab": {
                "entry_test": {
                    "virtual_manager": mgr,
                    "household_sim": MagicMock(),
                    "presence_sim": sim,
                    "orchestrator_url": "http://172.29.0.5:8099",
                }
            }
        }
        conn = MagicMock()
        await ws_update_battery_sleep(
            hass,
            conn,
            {"id": 10, "type": "ha_simulator_lab/update_battery_sleep", "mac": bat_mac, "asleep": False},
        )
        assert conn.send_result.call_args.args[1]["sleeping_count"] == 0

        await ws_update_mobile_presence(
            hass,
            conn,
            {"id": 11, "type": "ha_simulator_lab/update_mobile_presence", "mac": mob_mac, "away": True},
        )
        assert conn.send_result.call_args.args[1]["away_count"] == 1

        with patch(
            "custom_components.ha_simulator_lab.websocket_api._async_orch_request",
            new=AsyncMock(return_value=(200, {"ok": True})),
        ) as mock_req:
            await ws_orchestrator_action(
                hass,
                conn,
                {
                    "id": 12,
                    "type": "ha_simulator_lab/orchestrator_action",
                    "action": "run_scenario",
                    "payload": {"scenario_id": "reset_all"},
                },
            )
            assert mock_req.call_args.args[2:4] == ("POST", "/api/scenarios/run")

            await ws_orchestrator_action(
                hass,
                conn,
                {
                    "id": 13,
                    "type": "ha_simulator_lab/orchestrator_action",
                    "action": "ipam_preview",
                    "payload": {"pack_id": "snmp"},
                },
            )
            assert mock_req.call_args.args[2:4] == ("POST", "/api/ipam/preview")

            await ws_orchestrator_action(
                hass,
                conn,
                {
                    "id": 14,
                    "type": "ha_simulator_lab/orchestrator_action",
                    "action": "load_snapshot",
                    "pack_id": "snmp",
                    "payload": {"snapshot_id": snap["id"]},
                },
            )
            assert mock_req.call_args.args[2:5] == (
                "POST",
                "/api/snapshots/snmp",
                {"oids": {"1.3.6.1.2.1.1.5.0": "SnapSwitch"}},
            )


def test_ensure_lab_ping_routes() -> None:
    from unittest.mock import MagicMock

    from custom_components.ha_simulator_lab import _ensure_lab_ping_routes

    with (
        patch("custom_components.ha_simulator_lab.shutil.which", return_value="/sbin/ip"),
        patch("custom_components.ha_simulator_lab.subprocess.run") as mock_run,
    ):
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        assert _ensure_lab_ping_routes("") is False
        assert _ensure_lab_ping_routes("http://127.0.0.1:8099") is False
        assert mock_run.call_count == 0

        assert _ensure_lab_ping_routes("http://172.29.0.5:8099") is True
        mock_run.assert_called_once_with(
            ["/sbin/ip", "route", "replace", "10.250.0.0/16", "via", "172.29.0.5"],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
