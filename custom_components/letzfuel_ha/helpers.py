"""Small shared helpers."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry

# Home Assistant validates with probatio since 2026.9 and types its flow and
# service schemas with it. Earlier versions use voluptuous, which has the
# same API.
try:
    import probatio as vol
except ImportError:
    import voluptuous as vol  # type: ignore[no-redef, import-not-found, unused-ignore]

__all__ = ["option_value", "vol"]


def option_value(entry: ConfigEntry, key: str, default: Any = None) -> Any:
    """Read a setting, preferring the options flow value over the initial config.

    Several settings (tracked fuels, tank size, primary fuel, ...) are captured in
    the config flow but remain editable in the options flow. This keeps every
    read consistent.
    """
    if key in entry.options:
        return entry.options[key]
    if key in entry.data:
        return entry.data[key]
    return default
