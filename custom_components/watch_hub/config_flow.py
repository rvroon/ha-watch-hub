"""Config flow for Watch Hub."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_API_KEY, CONF_COUNTRY, CONF_TOKEN
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    CountrySelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_DEVICE_ID,
    CONF_PROFILE_ID,
    CONF_SERVER_ID,
    CONF_SERVICE,
    DOMAIN,
)
from .coordinator import async_loaded_services
from .providers.apple_tv import AppleTvProvider
from .providers.base import ProviderAuthError, ProviderError, WatchData
from .providers.max import MaxProvider
from .providers.netflix import NetflixProvider
from .providers.plex import PlexProvider
from .providers.prime_video import PrimeVideoProvider
from .providers.skyshowtime import SkyShowtimeProvider
from .providers.videoland import VideolandProvider, create_device_id
from .providers.web import Profile, WebProvider
from .tmdb import NAME as TMDB_NAME
from .tmdb import SERVICE as TMDB_SERVICE
from .tmdb import InvalidKeyError, LookupFailed, Tmdb

_LOGGER = logging.getLogger(__name__)

PLEX_DOMAIN = "plex"
TMDB_KEY_URL = "https://www.themoviedb.org/settings/api"

# Fewer titles than this say too little about whose lists they are
ENOUGH_TITLES = 3

SECRET = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
)
API_KEY_SCHEMA = vol.Schema({vol.Required(CONF_API_KEY): SECRET})


def _select(options: dict[str, str]) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=[
                SelectOptionDict(value=value, label=label)
                for value, label in options.items()
            ]
        )
    )


def _title_ids(data: WatchData) -> set[str]:
    items = (*data.continue_watching, *data.watchlist, *data.seen)
    return {item.id for item in items}


class WatchHubConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a streaming service. Each service is an entry of its own.

    The steps of a service are named after its key: "netflix", "netflix_profile"
    and "netflix_reauth". The same goes for its errors: "netflix_missing_cookies",
    "netflix_invalid_auth" and "netflix_cannot_connect".
    """

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        # What goes into the config entry, once the service accepted it
        self._data: dict[str, Any] = {}
        self._profiles: list[Profile] = []
        self._default_profile = ""
        self._titles: set[str] = set()
        self._videoland_device_id = create_device_id()
        self._link_device_id = ""
        self._link_guest = ""
        self._link_code = ""
        self._link_url = ""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a service."""
        return self.async_show_menu(
            step_id="user",
            menu_options=[
                "apple_tv",
                "netflix",
                "prime_video",
                "skyshowtime",
                "hbo_max",
                "videoland",
                "plex",
                "tmdb",
            ],
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """The service has ended the session."""
        step = getattr(self, f"async_step_{entry_data[CONF_SERVICE]}_reauth")
        result: ConfigFlowResult = await step()
        return result

    # What the services have in common

    async def _async_try(
        self, service: type[WebProvider], data: dict[str, Any]
    ) -> str | None:
        """Try to sign in with the data. Return the key of an error."""
        provider = service.create(self.hass, data)
        try:
            if service.has_profiles:
                (
                    self._profiles,
                    self._default_profile,
                ) = await provider.async_get_profiles()
            else:
                self._titles = _title_ids(await provider.async_fetch())
        except ProviderAuthError:
            return f"{service.key}_invalid_auth"
        except ProviderError as err:
            _LOGGER.warning("%s could not be read: %s", service.name, err)
            return f"{service.key}_cannot_connect"
        finally:
            provider.detach()
        # The service may have renewed the cookies during the test
        self._data = {**data, **(provider.renewed_credentials() or {})}
        return None

    async def _async_try_pasted(
        self, service: type[WebProvider], text: str, data: dict[str, Any]
    ) -> str | None:
        """Try what the user pasted. Return the key of an error."""
        try:
            credentials = service.parse_credentials(text)
        except ValueError:
            return f"{service.key}_missing_{service.credentials}"
        return await self._async_try(
            service, {**data, service.credentials: credentials}
        )

    async def _async_sign_in(
        self,
        service: type[WebProvider],
        user_input: dict[str, Any] | None,
        *,
        default_country: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> ConfigFlowResult | None:
        """Ask for the session of the user. Return None once it works."""
        fields: dict[vol.Marker, Any] = {vol.Required(service.credentials): SECRET}
        errors: dict[str, str] = {}
        data = data or {}
        if user_input is not None:
            if default_country:
                default_country = user_input[CONF_COUNTRY]
                data = {**data, CONF_COUNTRY: default_country}
            error = await self._async_try_pasted(
                service, user_input[service.credentials], data
            )
            if not error:
                return None
            errors["base"] = error
        elif default_country:
            default_country = self.hass.config.country or default_country
        if default_country:
            country = vol.Required(CONF_COUNTRY, default=default_country)
            fields[country] = CountrySelector()
        return self.async_show_form(
            step_id=service.key, data_schema=vol.Schema(fields), errors=errors
        )

    async def _async_choose_profile(
        self, service: type[WebProvider], user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Choose whose lists to read."""
        names = {profile.id: profile.name for profile in self._profiles}
        if user_input is not None:
            profile_id = user_input[CONF_PROFILE_ID]
            await self.async_set_unique_id(f"{service.key}_{profile_id}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=f"{service.name} ({names[profile_id]})",
                data={
                    CONF_SERVICE: service.key,
                    **self._data,
                    CONF_PROFILE_ID: profile_id,
                },
            )
        default = self._default_profile
        if default not in names:
            default = next(iter(names))
        return self.async_show_form(
            step_id=f"{service.key}_profile",
            data_schema=vol.Schema(
                {vol.Required(CONF_PROFILE_ID, default=default): _select(names)}
            ),
        )

    async def _async_sign_in_again(
        self, service: type[WebProvider], user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Ask for a new session after the service ended the old one."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            # Without the profile, which another account doesn't have
            data = {k: v for k, v in entry.data.items() if k != CONF_PROFILE_ID}
            error = await self._async_try_pasted(
                service, user_input[service.credentials], data
            )
            if not error and self._is_other_account(service):
                error = (
                    "wrong_account"
                    if service.has_profiles
                    else f"{service.key}_wrong_account"
                )
            if not error:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={service.credentials: self._data[service.credentials]},
                )
            errors["base"] = error
        return self.async_show_form(
            step_id=f"{service.key}_reauth",
            data_schema=vol.Schema({vol.Required(service.credentials): SECRET}),
            errors=errors,
            description_placeholders={"name": entry.title},
        )

    def _is_other_account(self, service: type[WebProvider]) -> bool:
        """Tell if the new session is of another account than the entry."""
        entry = self._get_reauth_entry()
        if service.has_profiles:
            return entry.data[CONF_PROFILE_ID] not in {p.id for p in self._profiles}
        # Without profiles, only the titles can tell
        known = next(
            (
                _title_ids(loaded.runtime_data.data)
                for loaded in async_loaded_services(self.hass)
                if loaded.entry_id == entry.entry_id
            ),
            set(),
        )
        return len(known) >= ENOUGH_TITLES and not known & self._titles

    # Apple TV

    async def async_step_apple_tv(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the token of an Apple TV session."""
        service = AppleTvProvider
        if form := await self._async_sign_in(service, user_input, default_country="US"):
            return form
        self._async_abort_entries_match({CONF_TOKEN: self._data[CONF_TOKEN]})
        # Apple doesn't tell whose token it is. Two accounts can share titles,
        # but not have exactly the same ones.
        for entry in async_loaded_services(self.hass):
            if (
                entry.data[CONF_SERVICE] == service.key
                and len(self._titles) >= ENOUGH_TITLES
                and _title_ids(entry.runtime_data.data) == self._titles
            ):
                return self.async_abort(reason="already_configured")
        return self.async_create_entry(
            title=service.name, data={CONF_SERVICE: service.key, **self._data}
        )

    async def async_step_apple_tv_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the token of a new session."""
        return await self._async_sign_in_again(AppleTvProvider, user_input)

    # Netflix

    async def async_step_netflix(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies of a Netflix session."""
        form = await self._async_sign_in(NetflixProvider, user_input)
        return form or await self.async_step_netflix_profile()

    async def async_step_netflix_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose whose lists to read."""
        return await self._async_choose_profile(NetflixProvider, user_input)

    async def async_step_netflix_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies again after Netflix ended the session."""
        return await self._async_sign_in_again(NetflixProvider, user_input)

    # SkyShowtime

    async def async_step_skyshowtime(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies of a SkyShowtime session and the country."""
        form = await self._async_sign_in(
            SkyShowtimeProvider, user_input, default_country="NL"
        )
        return form or await self.async_step_skyshowtime_profile()

    async def async_step_skyshowtime_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose whose lists to read."""
        return await self._async_choose_profile(SkyShowtimeProvider, user_input)

    async def async_step_skyshowtime_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies again after SkyShowtime ended the session."""
        return await self._async_sign_in_again(SkyShowtimeProvider, user_input)

    # Prime Video

    async def async_step_prime_video(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies of a Prime Video session."""
        form = await self._async_sign_in(PrimeVideoProvider, user_input)
        return form or await self.async_step_prime_video_profile()

    async def async_step_prime_video_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose whose lists to read."""
        return await self._async_choose_profile(PrimeVideoProvider, user_input)

    async def async_step_prime_video_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies again after Amazon ended the session."""
        return await self._async_sign_in_again(PrimeVideoProvider, user_input)

    # Videoland

    async def async_step_videoland(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies of a Videoland session."""
        form = await self._async_sign_in(
            VideolandProvider,
            user_input,
            data={CONF_DEVICE_ID: self._videoland_device_id},
        )
        return form or await self.async_step_videoland_profile()

    async def async_step_videoland_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose whose lists to read."""
        return await self._async_choose_profile(VideolandProvider, user_input)

    async def async_step_videoland_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies again after Videoland ended the session."""
        return await self._async_sign_in_again(VideolandProvider, user_input)

    # HBO Max

    async def _async_start_link(self) -> str | None:
        """Start a device link. Return the key of an error."""
        self._link_device_id = str(uuid.uuid4())
        provider = MaxProvider.create(self.hass, {CONF_DEVICE_ID: self._link_device_id})
        try:
            (
                self._link_code,
                self._link_url,
                self._link_guest,
            ) = await provider.async_start_link()
        except ProviderError as err:
            _LOGGER.warning("HBO Max link could not be started: %s", err)
            return "hbo_max_cannot_connect"
        finally:
            provider.detach()
        return None

    async def _async_finish_link(self) -> str | None:
        """Check whether the device is linked yet. Return the key of an error."""
        data = {CONF_DEVICE_ID: self._link_device_id}
        provider = MaxProvider.create(self.hass, data)
        try:
            if not await provider.async_poll_link(self._link_guest):
                return "hbo_max_not_linked"
            (
                self._profiles,
                self._default_profile,
            ) = await provider.async_get_profiles()
        except ProviderError as err:
            _LOGGER.warning("HBO Max could not be read: %s", err)
            return "hbo_max_cannot_connect"
        finally:
            provider.detach()
        self._data = {**data, CONF_TOKEN: provider.token}
        return None

    async def async_step_hbo_max(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Link Home Assistant to the account with a device code."""
        errors: dict[str, str] = {}
        if user_input is None:
            error = await self._async_start_link()
        elif not (error := await self._async_finish_link()):
            return await self.async_step_hbo_max_profile()
        if error == "hbo_max_not_linked":
            errors["base"] = error
        elif error:
            return self.async_abort(reason=error)
        return self.async_show_form(
            step_id="hbo_max",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"code": self._link_code, "url": self._link_url},
        )

    async def async_step_hbo_max_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose whose lists to read."""
        return await self._async_choose_profile(MaxProvider, user_input)

    async def async_step_hbo_max_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Link the device again after HBO Max dropped it."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is None:
            error = await self._async_start_link()
        elif not (error := await self._async_finish_link()):
            if not self._is_other_account(MaxProvider):
                return self.async_update_reload_and_abort(
                    entry, data_updates=self._data
                )
            # This code is used up, so another account needs a new one
            errors["base"] = "wrong_account"
            error = await self._async_start_link()
        if error == "hbo_max_not_linked":
            errors["base"] = error
        elif error:
            return self.async_abort(reason=error)
        return self.async_show_form(
            step_id="hbo_max_reauth",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={
                "name": entry.title,
                "code": self._link_code,
                "url": self._link_url,
            },
        )

    # TMDB

    async def _async_check_tmdb(self, key: str) -> str | None:
        """Try the key. Return the key of an error."""
        try:
            await Tmdb(async_get_clientsession(self.hass), key).async_check()
        except InvalidKeyError:
            return "tmdb_invalid_auth"
        except LookupFailed as err:
            _LOGGER.warning("TMDB could not be added: %s", err)
            return "tmdb_cannot_connect"
        return None

    async def async_step_tmdb(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a TMDB key, for the ratings and new episodes."""
        await self.async_set_unique_id(TMDB_SERVICE)
        self._abort_if_unique_id_configured()
        errors: dict[str, str] = {}
        if user_input is not None:
            key = user_input[CONF_API_KEY].strip()
            if not (error := await self._async_check_tmdb(key)):
                return self.async_create_entry(
                    title=TMDB_NAME,
                    data={CONF_SERVICE: TMDB_SERVICE, CONF_API_KEY: key},
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="tmdb",
            data_schema=API_KEY_SCHEMA,
            errors=errors,
            description_placeholders={"url": TMDB_KEY_URL},
        )

    async def async_step_tmdb_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for another key after TMDB refused the old one."""
        errors: dict[str, str] = {}
        if user_input is not None:
            key = user_input[CONF_API_KEY].strip()
            if not (error := await self._async_check_tmdb(key)):
                return self.async_update_reload_and_abort(
                    self._get_reauth_entry(), data_updates={CONF_API_KEY: key}
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="tmdb_reauth",
            data_schema=API_KEY_SCHEMA,
            errors=errors,
            description_placeholders={"url": TMDB_KEY_URL},
        )

    # Plex

    async def async_step_plex(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a server of the Plex integration."""
        servers = {
            entry.unique_id: entry.data.get("server", entry.title)
            for entry in self.hass.config_entries.async_loaded_entries(PLEX_DOMAIN)
            if entry.unique_id
        }
        if not servers:
            return self.async_abort(reason="plex_not_set_up")

        if user_input is not None:
            server_id = user_input[CONF_SERVER_ID]
            await self.async_set_unique_id(f"{PlexProvider.key}_{server_id}")
            self._abort_if_unique_id_configured()
            title = PlexProvider.name
            if len(servers) > 1:
                title = f"{title} ({servers[server_id]})"
            return self.async_create_entry(
                title=title,
                data={CONF_SERVICE: PlexProvider.key, CONF_SERVER_ID: server_id},
            )

        return self.async_show_form(
            step_id="plex",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SERVER_ID, default=next(iter(servers))): _select(
                        servers
                    )
                }
            ),
        )
