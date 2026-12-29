"""Config flow for Watch Hub."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_COUNTRY,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
)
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
    CONF_COOKIES,
    CONF_PROFILE_ID,
    CONF_SERVER_ID,
    CONF_SERVICE,
    DOMAIN,
)
from .providers import apple_tv
from .providers.apple_tv import AppleTvProvider
from .providers.base import ProviderAuthError, ProviderError
from .providers.netflix import (
    NetflixProvider,
    Profile,
    create_session,
    parse_cookies,
)
from .providers.plex import PlexProvider
from .providers.skyshowtime import Profile as SkyProfile
from .providers.skyshowtime import SkyShowtimeProvider
from .providers.skyshowtime import create_session as create_sky_session

_LOGGER = logging.getLogger(__name__)

PLEX_DOMAIN = "plex"

TOKEN_FIELD = {
    vol.Required(CONF_TOKEN): TextSelector(
        TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
    )
}

COOKIES_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_COOKIES): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off")
        )
    }
)


def _select(options: dict[str, str]) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=[
                SelectOptionDict(value=value, label=label)
                for value, label in options.items()
            ]
        )
    )


class WatchHubConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a streaming service. Each service is an entry of its own."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._cookies: dict[str, str] = {}
        self._profiles: list[Profile] = []
        self._active_profile = ""
        self._sky: dict[str, str] = {}
        self._sky_profiles: list[SkyProfile] = []
        self._sky_default = ""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a service."""
        return self.async_show_menu(
            step_id="user",
            menu_options=["apple_tv", "netflix", "skyshowtime", "plex"],
        )

    # Apple TV

    async def _async_check_apple_tv(
        self, text: str, country: str
    ) -> tuple[str, str | None]:
        """Try the token. Return it with the key of an error."""
        try:
            token = apple_tv.parse_token(text)
        except ValueError:
            return "", "apple_tv_missing_token"
        session = apple_tv.create_session(self.hass)
        try:
            await AppleTvProvider(
                session, token, country, self.hass.async_add_executor_job
            ).async_check()
        except ProviderAuthError:
            return token, "apple_tv_invalid_auth"
        except ProviderError as err:
            _LOGGER.warning("Apple TV could not be added: %s", err)
            return token, "apple_tv_cannot_connect"
        finally:
            session.detach()
        return token, None

    async def async_step_apple_tv(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the token of an Apple TV session."""
        errors: dict[str, str] = {}
        country = self.hass.config.country or "US"
        if user_input is not None:
            country = user_input[CONF_COUNTRY]
            token, error = await self._async_check_apple_tv(
                user_input[CONF_TOKEN], country
            )
            if not error:
                self._async_abort_entries_match({CONF_TOKEN: token})
                return self.async_create_entry(
                    title=AppleTvProvider.name,
                    data={
                        CONF_SERVICE: AppleTvProvider.key,
                        CONF_TOKEN: token,
                        CONF_COUNTRY: country,
                    },
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="apple_tv",
            data_schema=vol.Schema(
                {
                    **TOKEN_FIELD,
                    vol.Required(CONF_COUNTRY, default=country): CountrySelector(),
                }
            ),
            errors=errors,
        )

    async def async_step_apple_tv_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the token of a new session."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            token, error = await self._async_check_apple_tv(
                user_input[CONF_TOKEN], entry.data[CONF_COUNTRY]
            )
            if not error:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_TOKEN: token}
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="apple_tv_reauth",
            data_schema=vol.Schema(TOKEN_FIELD),
            errors=errors,
            description_placeholders={"name": entry.title},
        )

    # Netflix

    async def _async_read_netflix(self, text: str) -> str | None:
        """Try the cookies. Return the key of an error."""
        try:
            cookies = parse_cookies(text)
        except ValueError:
            return "missing_cookies"
        session = create_session(self.hass, cookies)
        provider = NetflixProvider(
            session, cookies, None, self.hass.async_add_executor_job
        )
        try:
            self._profiles, self._active_profile = await provider.async_get_profiles()
        except ProviderAuthError:
            return "invalid_auth"
        except ProviderError as err:
            _LOGGER.warning("Netflix could not be added: %s", err)
            return "cannot_connect"
        finally:
            session.detach()
        # Netflix may have renewed them during the test
        renewed = provider.renewed_credentials()
        self._cookies = renewed[CONF_COOKIES] if renewed else cookies
        return None

    async def async_step_netflix(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies of a Netflix session."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if not (error := await self._async_read_netflix(user_input[CONF_COOKIES])):
                return await self.async_step_netflix_profile()
            errors["base"] = error
        return self.async_show_form(
            step_id="netflix", data_schema=COOKIES_SCHEMA, errors=errors
        )

    async def async_step_netflix_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose whose lists to read."""
        names = {profile.id: profile.name for profile in self._profiles}
        if user_input is not None:
            profile_id = user_input[CONF_PROFILE_ID]
            await self.async_set_unique_id(f"{NetflixProvider.key}_{profile_id}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=f"{NetflixProvider.name} ({names[profile_id]})",
                data={
                    CONF_SERVICE: NetflixProvider.key,
                    CONF_COOKIES: self._cookies,
                    CONF_PROFILE_ID: profile_id,
                },
            )
        default = self._active_profile if self._active_profile in names else None
        return self.async_show_form(
            step_id="netflix_profile",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_PROFILE_ID, default=default or next(iter(names))
                    ): _select(names)
                }
            ),
        )

    # SkyShowtime

    async def _async_read_skyshowtime(
        self, username: str, password: str, country: str
    ) -> str | None:
        """Try the sign-in. Return the key of an error."""
        session = create_sky_session(self.hass)
        provider = SkyShowtimeProvider(
            session, username, password, country, None, self.hass.async_add_executor_job
        )
        try:
            self._sky_profiles, self._sky_default = await provider.async_get_profiles()
        except ProviderAuthError:
            return "skyshowtime_invalid_auth"
        except ProviderError as err:
            _LOGGER.warning("SkyShowtime could not be added: %s", err)
            return "skyshowtime_cannot_connect"
        finally:
            session.detach()
        return None

    async def async_step_skyshowtime(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the e-mail, password and country of a SkyShowtime account."""
        errors: dict[str, str] = {}
        country = self.hass.config.country or "NL"
        if user_input is not None:
            country = user_input[CONF_COUNTRY]
            error = await self._async_read_skyshowtime(
                user_input[CONF_USERNAME], user_input[CONF_PASSWORD], country
            )
            if not error:
                self._sky = {
                    CONF_USERNAME: user_input[CONF_USERNAME],
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                    CONF_COUNTRY: country,
                }
                return await self.async_step_skyshowtime_profile()
            errors["base"] = error
        return self.async_show_form(
            step_id="skyshowtime",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME): TextSelector(
                        TextSelectorConfig(
                            type=TextSelectorType.EMAIL, autocomplete="username"
                        )
                    ),
                    vol.Required(CONF_PASSWORD): TextSelector(
                        TextSelectorConfig(
                            type=TextSelectorType.PASSWORD,
                            autocomplete="current-password",
                        )
                    ),
                    vol.Required(CONF_COUNTRY, default=country): CountrySelector(),
                }
            ),
            errors=errors,
        )

    async def async_step_skyshowtime_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose whose lists to read."""
        names = {profile.id: profile.name for profile in self._sky_profiles}
        if user_input is not None:
            profile_id = user_input[CONF_PROFILE_ID]
            await self.async_set_unique_id(f"{SkyShowtimeProvider.key}_{profile_id}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=f"{SkyShowtimeProvider.name} ({names[profile_id]})",
                data={
                    CONF_SERVICE: SkyShowtimeProvider.key,
                    **self._sky,
                    CONF_PROFILE_ID: profile_id,
                },
            )
        default = self._sky_default if self._sky_default in names else None
        return self.async_show_form(
            step_id="skyshowtime_profile",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_PROFILE_ID, default=default or next(iter(names))
                    ): _select(names)
                }
            ),
        )

    async def async_step_skyshowtime_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the password again after SkyShowtime ended the session."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            error = await self._async_read_skyshowtime(
                entry.data[CONF_USERNAME],
                user_input[CONF_PASSWORD],
                entry.data[CONF_COUNTRY],
            )
            if error:
                errors["base"] = error
            elif entry.data[CONF_PROFILE_ID] not in {p.id for p in self._sky_profiles}:
                errors["base"] = "wrong_account"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )
        return self.async_show_form(
            step_id="skyshowtime_reauth",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PASSWORD): TextSelector(
                        TextSelectorConfig(
                            type=TextSelectorType.PASSWORD,
                            autocomplete="current-password",
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders={"name": entry.title},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """The service has ended the session."""
        if entry_data[CONF_SERVICE] == AppleTvProvider.key:
            return await self.async_step_apple_tv_reauth()
        if entry_data[CONF_SERVICE] == SkyShowtimeProvider.key:
            return await self.async_step_skyshowtime_reauth()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies of a new session."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            if error := await self._async_read_netflix(user_input[CONF_COOKIES]):
                errors["base"] = error
            elif entry.data[CONF_PROFILE_ID] not in {p.id for p in self._profiles}:
                errors["base"] = "wrong_account"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_COOKIES: self._cookies}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=COOKIES_SCHEMA,
            errors=errors,
            description_placeholders={"name": entry.title},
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
