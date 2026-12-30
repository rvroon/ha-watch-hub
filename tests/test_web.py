"""Test that the services read over the web treat the same answers alike."""

import json
import sys

import pytest
from yarl import URL

from custom_components.watch_hub.providers import PROVIDERS, create_provider, web
from custom_components.watch_hub.providers.base import (
    ProviderAuthError,
    ProviderError,
    WatchItem,
    not_started,
)

DATA = {
    "cookies": {"some": "cookie"},
    "token": "token",
    "country": "NL",
    "device_id": "device",
    "profile_id": "profile",
}
SERVICES = [key for key, cls in PROVIDERS.items() if issubclass(cls, web.WebProvider)]
PAGE = "<html>Something went wrong</html>"
REFUSED = json.dumps({"message": "no access"})


@pytest.mark.parametrize("service", SERVICES)
@pytest.mark.parametrize(
    ("status", "text", "sign_in_again"),
    [
        (401, REFUSED, True),
        (401, PAGE, True),
        (403, PAGE, False),
        (429, PAGE, False),
        (502, PAGE, False),
        (200, PAGE, False),
        (200, "", False),
        (200, "[]", False),
        (200, "{}", False),
    ],
)
async def test_same_answer_same_error(
    hass, monkeypatch, service, status, text, sign_in_again
):
    async def send(*args, **kwargs):
        return web.Answer(status, text, URL("https://example.com/"))

    provider = create_provider(hass, {"service": service, **DATA})
    monkeypatch.setattr(sys.modules[type(provider).__module__], "send", send)
    with pytest.raises(ProviderError) as caught:
        await provider.async_fetch()
    assert isinstance(caught.value, ProviderAuthError) is sign_in_again


def test_every_service_can_sign_in_again():
    """The config flow finds the steps by the key of the service."""
    from custom_components.watch_hub.config_flow import WatchHubConfigFlow

    for service in SERVICES:
        assert hasattr(WatchHubConfigFlow, f"async_step_{service}")
        assert hasattr(WatchHubConfigFlow, f"async_step_{service}_reauth")


def test_every_error_of_the_config_flow_has_a_text(pytestconfig):
    folder = pytestconfig.rootpath / "custom_components/watch_hub/translations"
    config = json.loads((folder / "en.json").read_text())["config"]
    for service in SERVICES:
        steps = {service, f"{service}_reauth"}
        errors = {f"{service}_cannot_connect"}
        if PROVIDERS[service].has_profiles:
            steps.add(f"{service}_profile")
        if service != "hbo_max":  # Has a code and nothing to paste
            pasted = PROVIDERS[service].credentials
            errors |= {f"{service}_invalid_auth", f"{service}_missing_{pasted}"}
        assert steps <= config["step"].keys()
        assert errors <= config["error"].keys()


@pytest.mark.parametrize(
    ("progress", "episode", "expected"),
    [
        (0, "S1:E1 Pilot", True),
        (0, "S1:E1", True),
        (1, "S1:E1 Pilot", False),
        (None, "S1:E1 Pilot", False),
        (0, "S1:E10 Later", False),
        (0, "S2:E1 Return", False),
        (0, None, False),
    ],
)
def test_not_started(progress, episode, expected):
    item = WatchItem(
        id="1", title="A", type="show", url="", progress=progress, episode=episode
    )
    assert not_started(item) is expected


@pytest.mark.parametrize("value", [None, True, "5", -3, [], {}])
def test_not_a_number(value):
    assert web.number(value) == 0


def test_reading_unknown_answers():
    assert web.dig([], "a") is None
    assert web.dig({"a": {"b": 1}}, "a", "b") == 1
    assert web.dicts({"a": 1}) == []
    assert web.dicts([1, {"a": 1}]) == [{"a": 1}]
