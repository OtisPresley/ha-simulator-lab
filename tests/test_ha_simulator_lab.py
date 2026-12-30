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
    for fname in ("icon.png", "icon@2x.png", "dark_icon.png", "dark_icon@2x.png"):
        assert (brand_dir / fname).is_file()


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
    ctx.eval("class HTMLElement {}; const customElements = { get: () => false, define: () => {} }; const window = {};")
    ctx.module(src)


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
