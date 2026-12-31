/* Test the card in a page without Home Assistant. */

import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { JSDOM } from "jsdom";

const SOURCE = await readFile(
  new URL("../custom_components/watch_hub/www/watch-hub-card.js", import.meta.url),
  "utf8",
);

const title = (id, extra = {}) => ({
  id, title: `Title ${id}`, type: "show", url: `https://example.com/${id}`, opens_on_tv: true, ...extra,
});

const service = (key, lists = {}) => ({
  entry_id: key, service: key, name: key, available: true,
  continue_watching: [], watchlist: [], seen: [], ...lists,
});

/* Returns the card with these services, and what it asked of Home Assistant. */
async function show(services, config = {}, { icons = false } = {}) {
  const { window } = new JSDOM("<!doctype html><body></body>", { runScripts: "outside-only" });
  if (icons) window.customIcons = { phu: {} };
  window.eval(SOURCE);
  const calls = [];
  let send;
  const card = window.document.createElement("watch-hub-card");
  card.setConfig(config);
  card.hass = {
    connection: {
      subscribeMessage: async (callback) => {
        send = callback;
        return () => {};
      },
    },
    callWS: async (message) => {
      calls.push(message);
      return { opened_title: true };
    },
    callService: async (...args) => calls.push(args.slice(0, 2)),
  };
  window.document.body.append(card);
  send({ services });
  const all = (selector) => [...card.shadowRoot.querySelectorAll(selector)];
  const texts = (selector) => all(selector).map((node) => node.textContent);
  return { card, window, calls, send, all, texts };
}

test("services take turns in a list", async () => {
  const { texts } = await show(
    [
      service("plex", { watchlist: [title("a"), title("b")] }),
      service("netflix", { watchlist: [title("c")] }),
    ],
    { show: "watchlist" },
  );
  assert.deepEqual(texts(".title"), ["Title a", "Title c", "Title b"]);
});

test("the last watched first, then what isn't known", async () => {
  const { texts } = await show([
    service("plex", { continue_watching: [title("a"), title("b", { last_watched: 100 })] }),
    service("netflix", { continue_watching: [title("c", { last_watched: 200 }), title("d")] }),
  ]);
  assert.deepEqual(texts(".title"), ["Title c", "Title b", "Title a", "Title d"]);
});

test("tries again after a restart of Home Assistant", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  const { window } = new JSDOM("<!doctype html><body></body>", { runScripts: "outside-only" });
  window.setTimeout = setTimeout;
  window.clearTimeout = clearTimeout;
  window.eval(SOURCE);
  const card = window.document.createElement("watch-hub-card");
  card.setConfig({});
  let running = false;
  let ready;
  let tries = 0;
  const connection = {
    addEventListener: (_, listener) => (ready = listener),
    removeEventListener: () => (ready = null),
    subscribeMessage: async (callback, message, options) => {
      tries += 1;
      assert.equal(options.resubscribe, false);
      if (!running) throw new Error("unknown_command");
      queueMicrotask(() =>
        callback({ services: [service("plex", { continue_watching: [title(`${tries}`)] })] }),
      );
      return () => {};
    },
  };
  const shown = () => card.shadowRoot.textContent;
  card.hass = { connection };
  window.document.body.append(card);
  await settle();
  assert.match(shown(), /isn't running/);
  // Home Assistant sends its state often, which is no reason to try each time
  card.hass = { connection };
  await settle();
  assert.equal(tries, 1);
  running = true;
  t.mock.timers.tick(5000);
  await settle();
  assert.match(shown(), /Title 2/);
  ready();
  await settle();
  assert.match(shown(), /Title 3/);
  card.remove();
  assert.equal(ready, null);
});

test("one service at a time", async () => {
  const { all, texts } = await show([
    service("plex", { watchlist: [title("a")] }),
    service("netflix", { watchlist: [title("b")] }),
  ]);
  all(".filters button")[2].click();
  assert.deepEqual(texts(".title"), ["Title b"]);
  assert.equal(all(".filters button")[2].getAttribute("aria-pressed"), "true");
});

test("films or series, only with both", async () => {
  const film = title("film", { type: "movie" });
  const both = await show([service("plex", { watchlist: [title("a"), film] })]);
  both.all(".types button")[0].click();
  assert.deepEqual(both.texts(".title"), ["Title film"]);
  const one = await show([service("plex", { watchlist: [title("a")] })]);
  assert.equal(one.all(".types").length, 0);
});

test("best rated first", async () => {
  const list = [title("a", { imdb_rating: 5, imdb_id: "tt1", imdb_votes: 1 }), title("none"),
    title("b", { imdb_rating: 9, imdb_id: "tt2", imdb_votes: 1 })];
  const { all, texts } = await show([service("plex", { watchlist: list })]);
  all(".sort")[0].click();
  assert.deepEqual(texts(".title"), ["Title b", "Title a", "Title none"]);
});

test("logos share one line, names don't", async () => {
  const services = [service("plex"), service("netflix")];
  const config = { service_icons: true };
  const logos = await show(services, config, { icons: true });
  assert.equal(logos.all(".filters.icons").length, 1);
  assert.equal(logos.all(".filters button")[1].title, "plex");
  const names = await show([service("plex"), service("netflix")]);
  assert.equal(names.all(".filters.icons").length, 0);
  // A service without a logo shows its name, which may need the second line
  const mixed = await show([...services, service("another")], config, { icons: true });
  assert.equal(mixed.all(".filters.icons").length, 0);
});

test("buttons ask Home Assistant", async () => {
  const { all, calls } = await show(
    [service("plex", { watchlist: [title("a")] })],
    { apple_tv: "media_player.tv" },
  );
  all(".corner button:not(.play)")[0].click();
  all(".corner .play")[0].click();
  all(".refresh")[0].click();
  // Copied, as the object is from the page
  assert.deepEqual({ ...calls[0] }, { type: "watch_hub/set_seen", entry_id: "plex", item_id: "a", seen: true });
  assert.equal(calls[1].type, "watch_hub/play");
  assert.equal(calls[1].entity_id, "media_player.tv");
  assert.deepEqual([...calls[2]], ["watch_hub", "refresh"]);
});

test("titles are text and not HTML", async () => {
  const { all, texts } = await show([
    service("plex", { watchlist: [title("a", { title: "<img src=x onerror=alert(1)>" })] }),
  ]);
  assert.deepEqual(texts(".title"), ["<img src=x onerror=alert(1)>"]);
  assert.equal(all(".title img").length, 0);
});

test("says when a service couldn't update", async () => {
  const { texts } = await show([service("plex", { available: false, watchlist: [title("a")] })]);
  assert.match(texts(".notice")[0], /Couldn't update plex/);
});
