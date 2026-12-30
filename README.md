# Watch Hub

One Home Assistant overview of what you're watching and what you still want to
watch, with the service each title is on.

| Service | Continue watching | Watchlist | How it signs in |
| --- | --- | --- | --- |
| Apple TV | Yes | Yes | With a cookie of a browser session |
| Netflix | Yes | Yes (My List) | With the cookies of a browser session |
| Plex | Yes | Yes | Through Home Assistant's Plex integration |

HBO Max, SkyShowtime and Videoland aren't supported yet.

## Install

Needs Home Assistant 2026.10 or newer.

1. Go to **Settings > Marketplace** and add this repository's address as a
   custom repository, with type **Integration**.
2. Install **Watch Hub** and restart Home Assistant.
3. Go to **Settings > Devices & services > Add integration** and choose
   **Watch Hub**.
4. Edit a dashboard, add a card and choose **Watch Hub**. Reload the page first if
   the card isn't in the list.

## Apple TV

This is the Apple TV app and streaming service, not the Apple TV box. Apple has
no public API for your lists. Watch Hub reads them from tv.apple.com every
30 minutes with a session from your browser. That may go against Apple's terms
of use, and it can stop working whenever Apple changes its website.

The setup screen explains how to copy the `media-user-token` cookie. Treat it like
a password; it is stored in the same way as the Netflix cookies below. Choose
the country of your Apple Account. When Apple ends the session, Home Assistant
asks for a new token.

If a list is wrong, download the diagnostics of the Apple TV entry. They count the
titles by Apple's reason to show them, without naming them.

## Netflix

Netflix has no public API. Watch Hub loads the Netflix website with a session
from your browser, identifies itself as Chrome and reads the two lists every
30 minutes. That probably goes against Netflix's terms of use, and it can stop
working whenever Netflix changes its website.

The setup screen explains how to copy the cookies. Use a private browser window
for it and close that window without signing out, because signing out ends the
session. To add a second profile, add Watch Hub again with a new private window.
A profile that is locked with a PIN can't be read.

**Treat the cookies like a password.** You enter them in Home Assistant, which
stores them unencrypted in its own configuration (`.storage`) and in its backups. They
are never part of this repository, and Watch Hub keeps them out of logs, sensors,
diagnostics and the card. To revoke them, sign out of all devices in your
Netflix account.

When Netflix ends the session, Home Assistant asks for new cookies.

If a list is wrong or empty, download the diagnostics of the Netflix entry. They
show which rows Watch Hub found on your home page.

## SkyShowtime

SkyShowtime has no public API. Watch Hub reads your lists with a session from
your browser, signs its requests the way the SkyShowtime app does, with a key
that is built into that app, and reads Continue Watching and your watchlist every
30 minutes. That probably goes against SkyShowtime's terms of use.

Signing in with an e-mail and password isn't used, because SkyShowtime answers an
automated sign-in with a captcha. Copying a browser session gets past that, the
same way the Netflix and Apple TV services here work.

**This is fragile and the key may be withdrawn.** The signing key is the same for
every install of the app, not a secret of yours, but it is reverse-engineered: it
sits in [`providers/skyshowtime_signature.py`](custom_components/watch_hub/providers/skyshowtime_signature.py),
so anyone reading this public repository can see it. SkyShowtime can change the
key or the website at any time, and then SkyShowtime stops working here until the
new key is found. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

The setup screen explains how to copy the cookies and asks for the country your
account belongs to, then lets you choose a profile. Use a private browser window
and close it without signing out, because signing out ends the session. To add a
second profile, add Watch Hub again.

**Treat the cookies like a password.** You enter them in Home Assistant, which
stores them unencrypted in its own configuration (`.storage`) and in its backups.
They are never part of this repository, and Watch Hub keeps them and the token out
of logs, sensors, diagnostics and the card. When the session expires, Home
Assistant asks for the cookies again.

A note on the watchlist: SkyShowtime doesn't mark which titles you've finished,
so a series you fully watched stays on the list until you remove it in the
SkyShowtime app. Watch Hub can't filter those out.

## Card

```yaml
type: custom:watch-hub-card
title: Watch Hub
show: both # or continue_watching, watchlist
max_items: 30 # per list, leave out to show everything
```

Select a title to open it at its service. With more than one service, buttons at
the top filter the lists.

## Sensors

Each service has a **Continue watching** and a **Watchlist** sensor. The state is
the number of titles, and the `titles` attribute holds the first 10. The lists
refresh every 15 minutes, or 30 for Apple TV and Netflix; use the `homeassistant.update_entity` action on one of
the sensors to refresh sooner.

Everyone who can sign in to your Home Assistant can see the lists.

## Add a service

1. Subclass `Provider` in `custom_components/watch_hub/providers/` and return
   `WatchData` from `async_fetch`.
2. Add it to `PROVIDERS` in `providers/__init__.py`.
3. Give it a step in `config_flow.py`, with its texts in `translations/en.json`.

The sensors and the card need no changes.

## Develop

```sh
pip install -r requirements_test.txt
pytest
```
