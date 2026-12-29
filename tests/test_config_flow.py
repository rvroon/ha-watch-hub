"""Test adding a service."""

from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType


async def _start(hass):
    result = await hass.config_entries.flow.async_init(
        "watch_hub", context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "plex"}
    )


async def test_add_plex(hass, plex):
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"server_id": "server-1"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Plex"
    await hass.async_block_till_done()

    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"server_id": "server-1"}
    )
    assert result["reason"] == "already_configured"


async def test_without_plex(hass):
    hass.config.components |= {"frontend", "plex"}
    result = await _start(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "plex_not_set_up"
