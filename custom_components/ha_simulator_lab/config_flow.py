"""Config and options flow for HA Simulator Lab."""

from __future__ import annotations

import ipaddress
import urllib.parse
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow

from .const import (
    CONF_DEFAULT_SSID,
    CONF_ORCHESTRATOR_URL,
    CONF_REGISTER_SIDEBAR,
    DEFAULT_ORCHESTRATOR_URL,
    DEFAULT_REGISTER_SIDEBAR,
    DEFAULT_SSID,
    DOMAIN,
)

_BLOCKED_METADATA_HOSTS = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "169.254.169.254",
    }
)


def validate_http_url(raw_url: str, *, allow_empty: bool = False) -> str:
    """Validate an HTTP(S) URL against malformed inputs and link-local/metadata SSRF."""
    url = str(raw_url or "").strip()
    if not url:
        if allow_empty:
            return ""
        raise ValueError("URL is required")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL scheme must be http or https")
    if parsed.username or parsed.password:
        raise ValueError("Embedded credentials are not allowed")
    if parsed.query or parsed.fragment:
        raise ValueError("Query parameters and fragments are not allowed")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Hostname is required")
    if host in _BLOCKED_METADATA_HOSTS:
        raise ValueError("Blocked metadata host")
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None and ip_obj.is_link_local:
        raise ValueError("Link-local IP addresses are not allowed")
    try:
        port = parsed.port
    except ValueError as err:
        raise ValueError("Invalid port") from err
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("Port must be between 1 and 65535")
    return url.rstrip("/")


def validate_orchestrator_url(raw_url: str) -> str:
    """Validate optional orchestrator URL; empty string enables standalone mode."""
    return validate_http_url(raw_url, allow_empty=True)


class HaSimulatorLabConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle config flow for HA Simulator Lab."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                clean_url = validate_orchestrator_url(
                    str(user_input.get(CONF_ORCHESTRATOR_URL, ""))
                )
            except ValueError:
                errors[CONF_ORCHESTRATOR_URL] = "invalid_url"
            else:
                await self.async_set_unique_id(DOMAIN)
                self._abort_if_unique_id_configured(reload_on_update=False)
                return self.async_create_entry(
                    title="HA Simulator Lab",
                    data={
                        CONF_DEFAULT_SSID: str(
                            user_input.get(CONF_DEFAULT_SSID) or DEFAULT_SSID
                        ).strip()
                        or DEFAULT_SSID,
                        CONF_ORCHESTRATOR_URL: clean_url,
                        CONF_REGISTER_SIDEBAR: bool(
                            user_input.get(
                                CONF_REGISTER_SIDEBAR, DEFAULT_REGISTER_SIDEBAR
                            )
                        ),
                    },
                )

        schema = vol.Schema(
            {
                vol.Optional(CONF_DEFAULT_SSID, default=DEFAULT_SSID): str,
                vol.Optional(
                    CONF_ORCHESTRATOR_URL, default=DEFAULT_ORCHESTRATOR_URL
                ): str,
                vol.Optional(
                    CONF_REGISTER_SIDEBAR, default=DEFAULT_REGISTER_SIDEBAR
                ): bool,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return HaSimulatorLabOptionsFlow(config_entry)


class HaSimulatorLabOptionsFlow(OptionsFlow):
    """Handle options flow for HA Simulator Lab."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        self._entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        current = {**getattr(self._entry, "data", {}), **getattr(self._entry, "options", {})}

        if user_input is not None:
            try:
                clean_url = validate_orchestrator_url(
                    str(user_input.get(CONF_ORCHESTRATOR_URL, ""))
                )
            except ValueError:
                errors[CONF_ORCHESTRATOR_URL] = "invalid_url"
            else:
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_DEFAULT_SSID: str(
                            user_input.get(CONF_DEFAULT_SSID) or DEFAULT_SSID
                        ).strip()
                        or DEFAULT_SSID,
                        CONF_ORCHESTRATOR_URL: clean_url,
                        CONF_REGISTER_SIDEBAR: bool(
                            user_input.get(
                                CONF_REGISTER_SIDEBAR, DEFAULT_REGISTER_SIDEBAR
                            )
                        ),
                    },
                )

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_DEFAULT_SSID,
                    default=str(current.get(CONF_DEFAULT_SSID, DEFAULT_SSID)),
                ): str,
                vol.Optional(
                    CONF_ORCHESTRATOR_URL,
                    default=str(
                        current.get(CONF_ORCHESTRATOR_URL, DEFAULT_ORCHESTRATOR_URL)
                    ),
                ): str,
                vol.Optional(
                    CONF_REGISTER_SIDEBAR,
                    default=bool(
                        current.get(CONF_REGISTER_SIDEBAR, DEFAULT_REGISTER_SIDEBAR)
                    ),
                ): bool,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
