# Watch Hub

One Home Assistant overview of what you're watching and what you still want to
watch, with the service each title is on.

| Service | Continue watching | Watchlist | How it signs in |
| --- | --- | --- | --- |
| Apple TV | Yes | Yes | With a cookie of a browser session |
| Netflix | Yes | Yes (My List) | With the cookies of a browser session |
| Prime Video | Yes | Yes | With the cookies of a browser session |
| SkyShowtime | Yes | Yes | With the cookies of a browser session |
| HBO Max | Yes | Yes (My List) | By linking Home Assistant as a device |
| Videoland | Yes | Yes (Mijn Kijklijst) | With the cookies of a browser session |
| Plex | Yes | Yes | Through Home Assistant's Plex integration |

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

Apple doesn't tell whose session it is. Watch Hub compares the titles, to keep you from
adding the same account twice or signing in again with another one. With only a few
titles it can't tell.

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

## Prime Video

Amazon has no public API for your lists. Watch Hub loads the Prime Video website
with a session from your browser, identifies itself as Chrome and reads the two
lists every 30 minutes. That probably goes against Amazon's terms of use, and it
can stop working whenever Amazon changes its website.

This works for accounts that watch at primevideo.com. Accounts that watch at an
Amazon shop, such as amazon.com or amazon.de, aren't supported.

The setup screen explains how to copy the cookies. Use a private browser window
for it and close that window without signing out, because signing out ends the
session. To add a second profile, add Watch Hub again with a new private window.
A profile that is locked with a PIN can't be read. When the session is on another
profile than the one you chose, Watch Hub switches it back.

Prime Video tells which season you're watching but not which episode, and lists a
series on the watchlist by season.

**Treat the cookies like a password.** They give access to your Amazon session,
and are stored in the same way as the Netflix cookies above. To revoke them,
sign out of all devices in your Amazon account. When Amazon ends the session,
Home Assistant asks for new cookies.

If a list is wrong or empty, download the diagnostics of the Prime Video entry.
They count the rows and titles Watch Hub found, without naming them.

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
SkyShowtime app, or [mark it as seen](#seen-titles) in Watch Hub.

## HBO Max

HBO Max has no public API. Watch Hub links to your account the way a TV does —
you enter a code on an HBO Max page, no password — and then reads Continue
Watching and your watchlist every 30 minutes. That probably goes against HBO
Max's terms of use, and it can stop working whenever HBO Max changes its apps.

The setup screen shows a code and a link. Open the link on a device that's signed
in to HBO Max, enter the code, and Home Assistant is linked as a device. It then
holds a long-lived device token, so you only link again if you remove the device
from HBO Max. To add a second profile, add Watch Hub again.
Watch Hub reads the profiles one after the other.

**Choosing a profile changes the account's active profile.** HBO Max has no way
to read one profile's lists without making it the account's active profile, so
Watch Hub switches to the profile you pick (only when the account is on a
different one). It doesn't interrupt anything you're watching, but your apps may
open on that profile next time. With two profiles in Watch Hub, it switches back and
forth every 30 minutes. With a single profile there's no effect.

**Treat the device token like a password.** It is stored unencrypted in Home
Assistant's own configuration (`.storage`) and in its backups, never as part of
this repository, and Watch Hub keeps it and the list contents' personal details
out of logs, sensors, diagnostics and the card. To revoke it, remove the device
in your HBO Max account settings; Home Assistant then asks you to link again.

HBO Max sends 50 titles of a list at a time. Watch Hub asks for the rest, but this
wasn't tested with an account that has more. If titles are missing, download the
diagnostics of the HBO Max entry: `incomplete` names the lists that weren't read to the
end.

**This is fragile.** The endpoints and the request-signing scheme are
reverse-engineered from the GPL [slyguy](https://github.com/matthuisman/slyguy.addons)
Kodi add-on — facts only, no code copied, so the project stays MIT. See
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Videoland

Videoland has no public API. Watch Hub reads your lists the way the Videoland
website does, with a session from your browser, every 30 minutes. That may go
against Videoland's terms of use, and it can stop working whenever Videoland
changes its website.

The setup screen explains how to copy the cookies, then lets you choose a profile.
Copy them from the request named `accounts.getAccountInfo`: other requests miss some
of the cookies that are needed. Use a private browser window and close it without
signing out, because signing out ends the session. To add a second profile, add Watch
Hub again.

**Treat the cookies like a password.** They are stored in the same way as the
Netflix cookies above. When Videoland ends the session, Home Assistant asks for new
ones.

Continue watching is the row **Verder kijken** of Videoland's home page, so it also
has the next episode of a series you're watching. Videoland tells the number of an episode but not its season. Watch Hub reads up to 80 titles of the watchlist.

If a list is wrong or empty, download the diagnostics of the Videoland entry. They
count the rows and titles Watch Hub found, without naming them.

## TMDB

With a free API key of [TMDB](https://www.themoviedb.org/settings/api), Watch Hub

- shows the IMDb rating of the titles on all your lists;
- brings back [a series you've seen](#seen-titles) when it has a new episode.

To add it, choose **Add integration > Watch Hub > TMDB** and enter the key.

A title is found on IMDb by the first of these that knows it:

1. the service itself, which only Plex does;
2. [Wikidata](https://www.wikidata.org), by the id the title has at Netflix, Apple TV
   or Plex;
3. a search by title on TMDB, including translated titles and other spellings.

When titles share a name, such as Dune or The Office, Watch Hub picks the one of the
right year, or else the one that TMDB says is on that service in your country. If
that doesn't settle it, there is no rating: that is better than the rating of the
wrong title. Titles that weren't found are tried again after a week.

Wikidata and TMDB get to see the titles or their ids, but nothing about your
accounts. The ratings come from a file of about 9 MB that Home Assistant downloads
from IMDb once a day, for personal and non-commercial use.

If many ratings are missing, download the diagnostics of a service. They count how
many titles have a year, were found and have a rating, without naming them.

## Seen titles

Most services leave a series on the watchlist after you've watched all of it. Select
the check mark on a title in the card to keep it off the watchlist in Watch Hub. The
list at the service doesn't change.

A film stays away until you put it back. A series returns by itself when:

- a new episode has aired, according to TMDB. Watch Hub asks once a day. This needs
  the [TMDB](#tmdb) key, and a title that was found on IMDb;
- another episode of it is in Continue watching.

An episode can air before your service has it, so a series may return a little early.
A service that lists each season on its own, like Prime Video, has each season marked
on its own: a new season doesn't bring back the one you've seen.

**Seen** above the watchlist shows what you marked, to put titles back. When you remove
a title from the watchlist of the service, Watch Hub forgets that you marked it after
six hours. It waits, because a service sometimes leaves out a title for a while. What
you mark counts for everyone who uses your Home Assistant.

Automations can use the actions `watch_hub.mark_seen` and `watch_hub.unmark_seen`:

```yaml
action: watch_hub.mark_seen
data:
  title: Severance
```

## Play on an Apple TV

With Home Assistant's [Apple TV integration](https://www.home-assistant.io/integrations/apple_tv)
and `apple_tv` set in the [card](#card), each title gets a button that opens it on that
box. The box is turned on when it is off.

| Service | What the button does |
| --- | --- |
| Apple TV | Opens the title. What you're watching starts to play |
| HBO Max | Opens the film or series. Press select on the remote to play |
| Prime Video | Opens the film or season. Press select on the remote to play |
| SkyShowtime | Plays the film or episode, or opens the series |
| Plex | Opens what you're watching on your server. Press select on the remote to play. For the watchlist it only opens the app |
| Netflix | Only opens the app, as it ignores links to titles |
| Videoland | Only opens the app |

The first time, the Apple TV can ask whether to open the link in Plex.

An app that asks who is watching does so first. Watch Hub never picks a profile for you.
That is also why it leaves the last press on select to you, except in the Apple TV app.
There it waits a few seconds for the page and presses select, only for titles in
Continue watching: the page of another title may have a button to buy it.

The apps decide what they do with a link, so this can change with an update of an app.

Automations can use the action `watch_hub.play`. If more services have the title, it
picks one that can open it, and prefers the one you're watching it on:

```yaml
action: watch_hub.play
data:
  title: Severance
  entity_id: media_player.living_room
```

## Apple TV app

`tvos/` has an app that shows the same lists on the Apple TV itself. It needs tvOS 18 or
newer. Select a title to play it through [Home Assistant](#play-on-an-apple-tv), with the
same limits. Hold select to mark it as seen.

It isn't in the App Store, so it has to be signed with your own Apple account. With a free
account it then opens for 7 days. There are two ways to install and renew it:

- **[atvloadly](https://github.com/bitxeno/atvloadly)** renews it by itself. It runs in
  Docker, or in Home Assistant with an
  [app by someone else](https://github.com/MrAlexJRoberts/ha-atvloadly). Choose **Source**
  and then **GitHub**, and enter the address of this repository. Each release from 0.3.0 on
  has the app. It stores the sign-in of your Apple account, so use a separate one.
- **A Mac with Xcode**: pair the Apple TV in Xcode, run `tvos/install.sh`, and do so again
  within 7 days. The Mac has to be on the same network as the Apple TV.

The app asks for the address of Home Assistant and a long-lived access token, which you
create in Home Assistant under your name, in **Security**. The token can do everything
that user can, so create it with a user that isn't an administrator. The app keeps it in
the keychain of the Apple TV.

## Card

```yaml
type: custom:watch-hub-card
title: Watch Hub
show: both # or continue_watching, watchlist
apple_tv: media_player.living_room # the Apple TV box to play titles on
service_icons: false # show services as icons instead of names
sort_by_rating: false # start with the best rated titles of the watchlist
max_items: 30 # per list, leave out to show everything
```

Select a title to open it at its service. With more than one service, buttons at
the top filter the lists by service. The film and TV icons show only movies or only TV
shows; select the active one again to show everything. The round arrows
[refresh the lists](#refresh-the-lists). With [TMDB](#tmdb) added, select a rating to open
the title on IMDb, or **Best rated first** to sort the watchlist.

With only `continue_watching`, the titles show as posters, like the watchlist.

The posters get larger when the card has more room. On a tablet, give the card the whole
width: use a **Panel** view, or make its section span more columns.

`service_icons` uses the icons of
[custom-brand-icons](https://github.com/elax46/custom-brand-icons), which you install
separately. Without them the card shows the names.

## Sensors

Each service has a **Continue watching** and a **Watchlist** sensor. The state is
the number of titles, without [the ones you've seen](#seen-titles), and the `titles`
attribute holds the first 10. The lists of Plex refresh every 15 minutes and those of the
other services every 30, or [when you ask for it](#refresh-the-lists).

Services add series you haven't started to Continue watching. Watch Hub leaves out those
at 0% of the first episode of the first season. Prime Video doesn't tell the episode, so
there they stay.

Continue watching starts with what you watched last, whatever the service. Apple TV,
Netflix, Plex and SkyShowtime tell when that was, and so does HBO Max for an episode you
started. The others don't: Prime Video, Videoland, and HBO Max for the next episode of a
series. Those titles start with an estimate, going by their place on the list of the
service. From then on Watch Hub uses the moment it sees the progress or the episode
change, which can be up to half an hour late.

A service that is blocked or away for a while keeps its last lists, and is tried again at
the next refresh. Home Assistant only asks you to sign in again when the service itself
refuses the session.

Everyone who can sign in to your Home Assistant can see the lists.

## Refresh the lists

Select the round arrows on the [card](#card) to read the lists of all services right
away. Automations can do the same with the action `watch_hub.refresh`, for example
when the TV turns on:

```yaml
triggers:
  - trigger: state
    entity_id: media_player.living_room
    from: "off"
actions:
  - action: watch_hub.refresh
```

Set `config_entry_id` to refresh a single service. The action fails when a service
couldn't be read. Requests within 10 seconds of the last refresh of a service are
combined into one, to go easy on the services.

## Add a service

1. Subclass `Provider` in `custom_components/watch_hub/providers/`, or `WebProvider` of
   `providers/web.py` when it needs a session of the user. Return `WatchData` from
   `async_fetch`, and create the provider from the config entry in `create`.
2. Send requests with `send` and `check_status` of `providers/web.py`, so the service
   handles errors like the others. Use `TokenProvider` when it trades cookies for a
   token.
3. Add it to `PROVIDERS` in `providers/__init__.py`.
4. Give it its steps in `config_flow.py`, with the texts in `translations/en.json`. They
   are named after its key: `netflix`, `netflix_profile` and `netflix_reauth`.

The sensors need no changes. For an icon on the card, add one to `ICONS` in
`www/watch-hub-card.js`; without it the card shows the name. If its app on an Apple TV
opens links to titles, override `tv_url`. To help find the titles on IMDb, set `year`
and, when Wikidata has a property for the service, `catalog_id` and
`wikidata_properties`. Set `tmdb_names` to what TMDB calls the service.

## Develop

```sh
pip install -r requirements_test.txt -r requirements_lint.txt
pytest
ruff check && ruff format --check
mypy
npm ci --ignore-scripts && npm test # the card, with Node.js 22
tvos/build-ipa.sh # the Apple TV app, with Xcode
```
