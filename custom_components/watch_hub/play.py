"""Open titles in the apps on an Apple TV box, through its integration."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from homeassistant.components.media_player import (
    ATTR_INPUT_SOURCE,
    ATTR_INPUT_SOURCE_LIST,
    ATTR_MEDIA_CONTENT_ID,
    ATTR_MEDIA_CONTENT_TYPE,
    SERVICE_PLAY_MEDIA,
    SERVICE_SELECT_SOURCE,
)
from homeassistant.components.media_player import DOMAIN as MEDIA_PLAYER_DOMAIN
from homeassistant.components.remote import ATTR_COMMAND, SERVICE_SEND_COMMAND
from homeassistant.components.remote import DOMAIN as REMOTE_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_STANDBY,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .providers.base import Provider, WatchItem

_LOGGER = logging.getLogger(__name__)

APPLE_TV = "apple_tv"
# The box takes a while to wake up, and the app to load the page of a title
WAKE_SECONDS = 10
PAGE_SECONDS = 6

# The last title sent to each Apple TV
DATA_LATEST: HassKey[dict[str, object]] = HassKey(f"{DOMAIN}_latest_play")


@callback
def _async_check(hass: HomeAssistant, entity_id: str) -> er.RegistryEntry:
    """Return the registry entry of an Apple TV that can be used now."""
    entity = er.async_get(hass).async_get(entity_id)
    if (
        entity is None
        or entity.domain != MEDIA_PLAYER_DOMAIN
        or entity.platform != APPLE_TV
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="not_an_apple_tv",
            translation_placeholders={"entity_id": entity_id},
        )
    state = hass.states.get(entity_id)
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="tv_unavailable",
            translation_placeholders={"entity_id": entity_id},
        )
    return entity


@callback
def _async_remote(hass: HomeAssistant, entity: er.RegistryEntry) -> str | None:
    """Return the remote of the same Apple TV."""
    if entity.device_id is None:
        return None
    entities = er.async_entries_for_device(er.async_get(hass), entity.device_id)
    return next(
        (
            other.entity_id
            for other in entities
            if other.domain == REMOTE_DOMAIN and other.platform == APPLE_TV
        ),
        None,
    )


def _is_off(hass: HomeAssistant, entity_id: str) -> bool:
    state = hass.states.get(entity_id)
    return state is not None and state.state in (STATE_OFF, STATE_STANDBY)


async def async_play(
    hass: HomeAssistant,
    entity_id: str,
    provider: Provider,
    item: WatchItem,
    *,
    watching: bool,
    context: Context,
) -> bool:
    """Open a title on an Apple TV, and play it where that is safe.

    Returns False when only the app was opened, without the title.
    """
    entity = _async_check(hass, entity_id)
    latest = hass.data.setdefault(DATA_LATEST, {})
    request = latest[entity_id] = object()

    async def call(domain: str, service: str, target: str, **data: str) -> None:
        await hass.services.async_call(
            domain,
            service,
            {ATTR_ENTITY_ID: target, **data},
            blocking=True,
            context=context,
        )

    if _is_off(hass, entity_id):
        await call(MEDIA_PLAYER_DOMAIN, SERVICE_TURN_ON, entity_id)
        for _ in range(WAKE_SECONDS):
            if not _is_off(hass, entity_id):
                break
            await asyncio.sleep(1)

    opened = False
    if url := provider.tv_url(item):
        try:
            await call(
                MEDIA_PLAYER_DOMAIN,
                SERVICE_PLAY_MEDIA,
                entity_id,
                **{ATTR_MEDIA_CONTENT_TYPE: "url", ATTR_MEDIA_CONTENT_ID: url},
            )
            opened = True
        except HomeAssistantError as err:
            _LOGGER.warning("%s refused the link of a title: %s", entity_id, err)
    if not opened:
        await _async_open_app(hass, entity_id, provider, call)
        return False

    # Only what is being watched starts to play with select. The page of another
    # title may have a button to buy it or to subscribe.
    if provider.tv_select and watching and (remote := _async_remote(hass, entity)):
        await asyncio.sleep(PAGE_SECONDS)
        # By now another title may have been opened, or the box turned off
        if latest.get(entity_id) is request and not _is_off(hass, entity_id):
            await call(
                REMOTE_DOMAIN,
                SERVICE_SEND_COMMAND,
                remote,
                **{ATTR_COMMAND: "select"},
            )
    return True


async def _async_open_app(
    hass: HomeAssistant,
    entity_id: str,
    provider: Provider,
    call: Callable[..., Awaitable[None]],
) -> None:
    """Open the app of a service."""
    app = provider.tv_app or provider.name
    state = hass.states.get(entity_id)
    error = "the app isn't installed"
    # Home Assistant ignores a source that isn't on the list
    if state and app in (state.attributes.get(ATTR_INPUT_SOURCE_LIST) or []):
        try:
            await call(
                MEDIA_PLAYER_DOMAIN,
                SERVICE_SELECT_SOURCE,
                entity_id,
                **{ATTR_INPUT_SOURCE: app},
            )
        except HomeAssistantError as err:
            error = str(err)
        else:
            return
    raise HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key="app_not_opened",
        translation_placeholders={"app": app, "error": error},
    )
