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

Apple may leave out titles that can't be watched on its website, such as those
from other apps.

**The Apple TV support is new and hasn't been tried with a real account yet.** If the
watchlist stays empty, download the diagnostics of the Apple TV entry. They
show how Apple's answer is built up, without titles or your token.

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
