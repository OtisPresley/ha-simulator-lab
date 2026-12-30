"""Media player platform for HA Simulator Lab virtual audio/video sources."""

from __future__ import annotations

from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DEMO_TRACKS, DOMAIN
from .entity import SimulatorVirtualEntity
from .virtual_devices import VirtualHomeManager

STATE_MAP: dict[str, MediaPlayerState] = {
    "playing": MediaPlayerState.PLAYING,
    "paused": MediaPlayerState.PAUSED,
    "idle": MediaPlayerState.IDLE,
    "off": MediaPlayerState.OFF,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up virtual media_player entities."""
    vmgr: VirtualHomeManager = hass.data[DOMAIN][entry.entry_id]["virtual_manager"]
    async_add_entities(
        [
            SimulatorVirtualMediaPlayer(vmgr, rec["id"])
            for rec in vmgr.get_devices_for_platform("media_player")
        ]
    )

    @callback
    def _add(rec: dict[str, Any]) -> None:
        async_add_entities([SimulatorVirtualMediaPlayer(vmgr, rec["id"])])

    vmgr.register_platform_adder("media_player", _add)


class SimulatorVirtualMediaPlayer(SimulatorVirtualEntity, MediaPlayerEntity):
    """Virtual media player entity."""

    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
        | MediaPlayerEntityFeature.PLAY_MEDIA
    )

    @property
    def state(self) -> MediaPlayerState:
        raw = str(self._state_dict.get("playback_state", "idle")).lower()
        return STATE_MAP.get(raw, MediaPlayerState.IDLE)

    @property
    def media_content_type(self) -> str:
        return MediaType.MUSIC

    @property
    def media_title(self) -> str | None:
        if self.state == MediaPlayerState.OFF:
            return None
        return str(self._state_dict.get("media_title", DEMO_TRACKS[0][0]))

    @property
    def media_artist(self) -> str | None:
        if self.state == MediaPlayerState.OFF:
            return None
        return str(self._state_dict.get("media_artist", DEMO_TRACKS[0][1]))

    @property
    def media_album_name(self) -> str | None:
        if self.state == MediaPlayerState.OFF:
            return None
        return str(self._state_dict.get("media_album_name", DEMO_TRACKS[0][2]))

    @property
    def volume_level(self) -> float:
        return max(0.0, min(1.0, float(self._state_dict.get("volume_level", 0.65))))

    @property
    def is_volume_muted(self) -> bool:
        return bool(self._state_dict.get("is_volume_muted", False))

    async def async_turn_on(self) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"playback_state": "idle"}})

    async def async_turn_off(self) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"playback_state": "off"}})

    async def async_media_play(self) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"playback_state": "playing"}})

    async def async_media_pause(self) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"playback_state": "paused"}})

    async def async_media_stop(self) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"playback_state": "idle"}})

    async def async_set_volume_level(self, volume: float) -> None:
        await self._manager.async_update_device(
            self._device_id,
            {"state": {"volume_level": round(max(0.0, min(1.0, float(volume))), 2)}},
        )

    async def async_mute_volume(self, mute: bool) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"is_volume_muted": bool(mute)}})

    async def async_media_next_track(self) -> None:
        idx = (int(self._state_dict.get("track_index", 0)) + 1) % len(DEMO_TRACKS)
        title, artist, album = DEMO_TRACKS[idx]
        await self._manager.async_update_device(
            self._device_id,
            {
                "state": {
                    "playback_state": "playing",
                    "track_index": idx,
                    "media_title": title,
                    "media_artist": artist,
                    "media_album_name": album,
                }
            },
        )

    async def async_media_previous_track(self) -> None:
        idx = (int(self._state_dict.get("track_index", 0)) - 1) % len(DEMO_TRACKS)
        title, artist, album = DEMO_TRACKS[idx]
        await self._manager.async_update_device(
            self._device_id,
            {
                "state": {
                    "playback_state": "playing",
                    "track_index": idx,
                    "media_title": title,
                    "media_artist": artist,
                    "media_album_name": album,
                }
            },
        )

    async def async_play_media(self, media_type: str, media_id: str, **kwargs: Any) -> None:
        title = str(media_id).rsplit("/", 1)[-1][:64] or "Simulated Stream"
        await self._manager.async_update_device(
            self._device_id,
            {
                "state": {
                    "playback_state": "playing",
                    "media_title": title,
                    "media_artist": f"Simulated ({media_type})",
                }
            },
        )
