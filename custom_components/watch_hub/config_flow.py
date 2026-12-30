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
    CONF_COOKIES,
    CONF_DEVICE_ID,
    CONF_PROFILE_ID,
    CONF_SERVER_ID,
    CONF_SERVICE,
    DOMAIN,
)
from .providers import apple_tv, prime_video, videoland
from .providers import max as max_provider
from .providers.apple_tv import AppleTvProvider
from .providers.base import ProviderAuthError, ProviderError
from .providers.max import MaxProvider
from .providers.max import Profile as MaxProfile
from .providers.netflix import (
    NetflixProvider,
    Profile,
    create_session,
    parse_cookies,
)
from .providers.plex import PlexProvider
from .providers.prime_video import PrimeVideoProvider
from .providers.prime_video import Profile as PrimeProfile
from .providers.skyshowtime import Profile as SkyProfile
from .providers.skyshowtime import SkyShowtimeProvider
from .providers.skyshowtime import create_session as create_sky_session
from .providers.skyshowtime import parse_cookies as parse_sky_cookies
from .providers.videoland import Profile as VideolandProfile
from .providers.videoland import VideolandProvider
from .tmdb import NAME as TMDB_NAME
from .tmdb import SERVICE as TMDB_SERVICE
from .tmdb import InvalidKeyError, LookupFailed, Tmdb

_LOGGER = logging.getLogger(__name__)

PLEX_DOMAIN = "plex"
TMDB_KEY_URL = "https://www.themoviedb.org/settings/api"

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


API_KEY_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_API_KEY): TextSelector(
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
        self._sky: dict[str, Any] = {}
        self._sky_cookies: dict[str, str] = {}
        self._sky_profiles: list[SkyProfile] = []
        self._sky_default = ""
        self._prime_cookies: dict[str, str] = {}
        self._prime_profiles: list[PrimeProfile] = []
        self._prime_default = ""
        self._videoland_cookies: dict[str, str] = {}
        self._videoland_profiles: list[VideolandProfile] = []
        self._videoland_device_id = videoland.create_device_id()
        self._max_device_id = ""
        self._max_guest = ""
        self._max_code = ""
        self._max_url = ""
        self._max_token = ""
        self._max_profiles: list[MaxProfile] = []
        self._max_default = ""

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

    async def _async_read_skyshowtime(self, text: str, country: str) -> str | None:
        """Try the cookies. Return the key of an error."""
        try:
            cookies = parse_sky_cookies(text)
        except ValueError:
            return "skyshowtime_missing_cookies"
        session = create_sky_session(self.hass)
        provider = SkyShowtimeProvider(
            session, cookies, country, None, self.hass.async_add_executor_job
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
        self._sky_cookies = cookies
        return None

    async def async_step_skyshowtime(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies of a SkyShowtime session and the country."""
        errors: dict[str, str] = {}
        country = self.hass.config.country or "NL"
        if user_input is not None:
            country = user_input[CONF_COUNTRY]
            error = await self._async_read_skyshowtime(
                user_input[CONF_COOKIES], country
            )
            if not error:
                self._sky = {
                    CONF_COOKIES: self._sky_cookies,
                    CONF_COUNTRY: country,
                }
                return await self.async_step_skyshowtime_profile()
            errors["base"] = error
        return self.async_show_form(
            step_id="skyshowtime",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_COOKIES): TextSelector(
                        TextSelectorConfig(
                            type=TextSelectorType.PASSWORD, autocomplete="off"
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
        """Ask for the cookies again after SkyShowtime ended the session."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            error = await self._async_read_skyshowtime(
                user_input[CONF_COOKIES], entry.data[CONF_COUNTRY]
            )
            if error:
                errors["base"] = error
            elif entry.data[CONF_PROFILE_ID] not in {p.id for p in self._sky_profiles}:
                errors["base"] = "wrong_account"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_COOKIES: self._sky_cookies}
                )
        return self.async_show_form(
            step_id="skyshowtime_reauth",
            data_schema=COOKIES_SCHEMA,
            errors=errors,
            description_placeholders={"name": entry.title},
        )

    # Prime Video

    async def _async_read_prime_video(self, text: str) -> str | None:
        """Try the cookies. Return the key of an error."""
        try:
            cookies = prime_video.parse_cookies(text)
        except ValueError:
            return "prime_video_missing_cookies"
        session = prime_video.create_session(self.hass, cookies)
        provider = PrimeVideoProvider(
            session, cookies, None, self.hass.async_add_executor_job
        )
        try:
            (
                self._prime_profiles,
                self._prime_default,
            ) = await provider.async_get_profiles()
        except ProviderAuthError:
            return "prime_video_invalid_auth"
        except ProviderError as err:
            _LOGGER.warning("Prime Video could not be added: %s", err)
            return "prime_video_cannot_connect"
        finally:
            session.detach()
        # Amazon may have renewed them during the test
        renewed = provider.renewed_credentials()
        self._prime_cookies = renewed[CONF_COOKIES] if renewed else cookies
        return None

    async def async_step_prime_video(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies of a Prime Video session."""
        errors: dict[str, str] = {}
        if user_input is not None:
            error = await self._async_read_prime_video(user_input[CONF_COOKIES])
            if not error:
                return await self.async_step_prime_video_profile()
            errors["base"] = error
        return self.async_show_form(
            step_id="prime_video", data_schema=COOKIES_SCHEMA, errors=errors
        )

    async def async_step_prime_video_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose whose lists to read."""
        names = {profile.id: profile.name for profile in self._prime_profiles}
        if user_input is not None:
            profile_id = user_input[CONF_PROFILE_ID]
            await self.async_set_unique_id(f"{PrimeVideoProvider.key}_{profile_id}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=f"{PrimeVideoProvider.name} ({names[profile_id]})",
                data={
                    CONF_SERVICE: PrimeVideoProvider.key,
                    CONF_COOKIES: self._prime_cookies,
                    CONF_PROFILE_ID: profile_id,
                },
            )
        default = self._prime_default if self._prime_default in names else None
        return self.async_show_form(
            step_id="prime_video_profile",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_PROFILE_ID, default=default or next(iter(names))
                    ): _select(names)
                }
            ),
        )

    async def async_step_prime_video_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies again after Amazon ended the session."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            error = await self._async_read_prime_video(user_input[CONF_COOKIES])
            if error:
                errors["base"] = error
            elif entry.data[CONF_PROFILE_ID] not in {
                p.id for p in self._prime_profiles
            }:
                errors["base"] = "wrong_account"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_COOKIES: self._prime_cookies}
                )
        return self.async_show_form(
            step_id="prime_video_reauth",
            data_schema=COOKIES_SCHEMA,
            errors=errors,
            description_placeholders={"name": entry.title},
        )

    # HBO Max

    async def _async_start_max_link(self) -> str | None:
        """Start a device link. Return the key of an error, or None."""
        self._max_device_id = str(uuid.uuid4())
        session = max_provider.create_session(self.hass)
        provider = MaxProvider(
            session, None, self._max_device_id, None, self.hass.async_add_executor_job
        )
        try:
            code, url, guest = await provider.async_start_link()
        except ProviderError as err:
            _LOGGER.warning("HBO Max link could not be started: %s", err)
            return "hbo_max_cannot_connect"
        finally:
            session.detach()
        self._max_code, self._max_url, self._max_guest = code, url, guest
        return None

    async def _async_finish_max_link(self) -> str | None:
        """Check whether the device is linked yet. Return an error key or None."""
        session = max_provider.create_session(self.hass)
        provider = MaxProvider(
            session, None, self._max_device_id, None, self.hass.async_add_executor_job
        )
        try:
            if not await provider.async_poll_link(self._max_guest):
                return "hbo_max_not_linked"
            self._max_token = provider.token or ""
            self._max_profiles, self._max_default = await provider.async_get_profiles()
        except ProviderError as err:
            _LOGGER.warning("HBO Max could not be added: %s", err)
            return "hbo_max_cannot_connect"
        finally:
            session.detach()
        return None

    async def async_step_hbo_max(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Link Home Assistant to the account with a device code."""
        errors: dict[str, str] = {}
        if user_input is None:
            if error := await self._async_start_max_link():
                return self.async_abort(reason=error)
        else:
            error = await self._async_finish_max_link()
            if not error:
                return await self.async_step_hbo_max_profile()
            if error != "hbo_max_not_linked":
                return self.async_abort(reason=error)
            errors["base"] = error
        return self.async_show_form(
            step_id="hbo_max",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"code": self._max_code, "url": self._max_url},
        )

    async def async_step_hbo_max_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose whose lists to read."""
        names = {profile.id: profile.name for profile in self._max_profiles}
        if user_input is not None:
            profile_id = user_input[CONF_PROFILE_ID]
            await self.async_set_unique_id(f"{MaxProvider.key}_{profile_id}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=f"{MaxProvider.name} ({names[profile_id]})",
                data={
                    CONF_SERVICE: MaxProvider.key,
                    CONF_TOKEN: self._max_token,
                    CONF_DEVICE_ID: self._max_device_id,
                    CONF_PROFILE_ID: profile_id,
                },
            )
        default = self._max_default if self._max_default in names else None
        return self.async_show_form(
            step_id="hbo_max_profile",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_PROFILE_ID, default=default or next(iter(names))
                    ): _select(names)
                }
            ),
        )

    async def async_step_hbo_max_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Link the device again after HBO Max dropped it."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is None:
            if error := await self._async_start_max_link():
                return self.async_abort(reason=error)
        else:
            error = await self._async_finish_max_link()
            if error and error != "hbo_max_not_linked":
                return self.async_abort(reason=error)
            if error:
                errors["base"] = error
            elif entry.data[CONF_PROFILE_ID] not in {p.id for p in self._max_profiles}:
                errors["base"] = "wrong_account"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        CONF_TOKEN: self._max_token,
                        CONF_DEVICE_ID: self._max_device_id,
                    },
                )
        return self.async_show_form(
            step_id="hbo_max_reauth",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={
                "name": entry.title,
                "code": self._max_code,
                "url": self._max_url,
            },
        )

    # Videoland

    async def _async_read_videoland(self, text: str, device_id: str) -> str | None:
        """Try the cookies. Return the key of an error."""
        try:
            cookies = videoland.parse_cookies(text)
        except ValueError:
            return "videoland_missing_cookies"
        session = videoland.create_session(self.hass)
        provider = VideolandProvider(session, cookies, device_id, None)
        try:
            self._videoland_profiles = await provider.async_get_profiles()
        except ProviderAuthError:
            return "videoland_invalid_auth"
        except ProviderError as err:
            _LOGGER.warning("Videoland could not be added: %s", err)
            return "videoland_cannot_connect"
        finally:
            session.detach()
        self._videoland_cookies = cookies
        return None

    async def async_step_videoland(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies of a Videoland session."""
        errors: dict[str, str] = {}
        if user_input is not None:
            error = await self._async_read_videoland(
                user_input[CONF_COOKIES], self._videoland_device_id
            )
            if not error:
                return await self.async_step_videoland_profile()
            errors["base"] = error
        return self.async_show_form(
            step_id="videoland", data_schema=COOKIES_SCHEMA, errors=errors
        )

    async def async_step_videoland_profile(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose whose lists to read."""
        names = {profile.id: profile.name for profile in self._videoland_profiles}
        if user_input is not None:
            profile_id = user_input[CONF_PROFILE_ID]
            await self.async_set_unique_id(f"{VideolandProvider.key}_{profile_id}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=f"{VideolandProvider.name} ({names[profile_id]})",
                data={
                    CONF_SERVICE: VideolandProvider.key,
                    CONF_COOKIES: self._videoland_cookies,
                    CONF_DEVICE_ID: self._videoland_device_id,
                    CONF_PROFILE_ID: profile_id,
                },
            )
        return self.async_show_form(
            step_id="videoland_profile",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PROFILE_ID, default=next(iter(names))): _select(
                        names
                    )
                }
            ),
        )

    async def async_step_videoland_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the cookies again after Videoland ended the session."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            error = await self._async_read_videoland(
                user_input[CONF_COOKIES], entry.data[CONF_DEVICE_ID]
            )
            if error:
                errors["base"] = error
            elif entry.data[CONF_PROFILE_ID] not in {
                p.id for p in self._videoland_profiles
            }:
                errors["base"] = "wrong_account"
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_COOKIES: self._videoland_cookies}
                )
        return self.async_show_form(
            step_id="videoland_reauth",
            data_schema=COOKIES_SCHEMA,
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
        if entry_data[CONF_SERVICE] == PrimeVideoProvider.key:
            return await self.async_step_prime_video_reauth()
        if entry_data[CONF_SERVICE] == MaxProvider.key:
            return await self.async_step_hbo_max_reauth()
        if entry_data[CONF_SERVICE] == VideolandProvider.key:
            return await self.async_step_videoland_reauth()
        if entry_data[CONF_SERVICE] == TMDB_SERVICE:
            return await self.async_step_tmdb_reauth()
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
