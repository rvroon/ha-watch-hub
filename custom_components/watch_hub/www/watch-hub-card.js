/* Watch Hub card: every service's Continue watching and Watchlist in one place. */

const SECTIONS = [
  { key: "continue_watching", label: "Continue watching", empty: "Nothing in progress." },
  { key: "watchlist", label: "Watchlist", empty: "Nothing saved to watch." },
];

/* Takes the place of the watchlist when it is asked for. */
const SEEN = { key: "seen", label: "Seen" };

/* Narrow down the lists. Pressing the active one again shows everything. */
const TYPES = [
  { key: "movie", label: "Movies", icon: "mdi:movie", empty: "No movies here." },
  { key: "show", label: "TV shows", icon: "mdi:television-box", empty: "No TV shows here." },
];

/* Icons of the custom-brand-icons package, by service. */
const ICONS = {
  apple_tv: "phu:apple-tv",
  hbo_max: "phu:hbo-max",
  netflix: "phu:netflix",
  plex: "phu:plex",
  prime_video: "phu:prime-video",
  skyshowtime: "phu:sky-showtime",
  videoland: "phu:videoland",
};

const iconsInstalled = () => Boolean(window.customIcons?.phu || window.customIconsets?.phu);

const SIGNED_FOR_SECONDS = 24 * 60 * 60;
const RETRY_SECONDS = 5;

const STYLE = `
  :host { display: block; container-type: inline-size; }
  ha-card { padding: 16px; overflow: hidden; }
  header { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; }
  h2 { margin: 0; flex: 1 1 auto; font-size: var(--ha-font-size-2xl, 24px); font-weight: 400;
       color: var(--ha-card-header-color, var(--primary-text-color)); }
  .filters, .types { display: flex; flex-wrap: wrap; gap: 8px; }
  button { font: inherit; font-size: 14px; min-height: 36px; padding: 0 14px; border-radius: 18px;
           border: 1px solid var(--divider-color); background: none;
           color: var(--primary-text-color); cursor: pointer; }
  button[aria-pressed="true"] { background: var(--primary-color); border-color: var(--primary-color);
           color: var(--text-primary-color, #fff); }
  button.icon { display: grid; place-items: center; min-width: 44px; padding: 0 6px;
                --mdc-icon-size: 30px; }
  .top { flex: 1 1 auto; display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .types button { display: grid; place-items: center; min-width: 44px; padding: 0 6px; --mdc-icon-size: 22px; }
  .types ha-icon { display: block; height: 22px; }
  button.refresh { display: grid; place-items: center; flex: none; width: 36px; padding: 0;
                   margin-inline-start: auto; --mdc-icon-size: 20px; }
  .refresh ha-icon { display: block; height: 20px; }
  .refresh[aria-busy="true"] { cursor: default; }
  .refresh[aria-busy="true"] ha-icon { animation: spin 1s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  @media (prefers-reduced-motion: reduce) {
    .refresh[aria-busy="true"] ha-icon { animation: none; opacity: 0.5; }
  }
  h3 { margin: 20px 0 10px; font-size: 16px; font-weight: 500; color: var(--primary-text-color); }
  h3 span { color: var(--secondary-text-color); font-weight: 400; margin-inline-start: 4px; }
  p { margin: 0; color: var(--secondary-text-color); }
  .notice { margin-top: 12px; }
  .row { display: flex; gap: 12px; overflow-x: auto; padding: 4px; margin: -4px;
         scroll-snap-type: x proximity; scroll-padding: 4px; scrollbar-width: thin; }
  .tile { position: relative; min-width: 0; }
  .row .tile { flex: 0 0 216px; scroll-snap-align: start; }
  .grid { display: grid; gap: 14px 12px; grid-template-columns: repeat(auto-fill, minmax(112px, 1fr)); }
  a { display: block; min-width: 0; color: inherit; text-decoration: none; border-radius: 8px; }
  a:focus-visible, button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .art { position: relative; overflow: hidden; border-radius: 8px;
         background: var(--secondary-background-color); }
  .row .art { aspect-ratio: 16 / 9; }
  .grid .art { aspect-ratio: 2 / 3; }
  .art img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }
  .fallback { position: absolute; inset: 0; display: grid; place-items: center; padding: 10px;
              text-align: center; font-size: 14px; color: var(--secondary-text-color); }
  .bar { position: absolute; inset: auto 0 0; height: 4px; background: rgba(0, 0, 0, 0.55); }
  .bar i { display: block; height: 100%; background: var(--primary-color); }
  a.rating { position: absolute; top: 6px; inset-inline-end: 6px; padding: 3px 7px; border-radius: 6px;
             background: rgba(0, 0, 0, 0.75); color: #fff; font-size: 12px; font-weight: 500;
             line-height: 1.4; }
  .service { position: absolute; top: 6px; inset-inline-start: 6px; display: grid; padding: 0 4px;
             border-radius: 6px; background: rgba(0, 0, 0, 0.75); color: #fff; --mdc-icon-size: 23px; }
  .service ha-icon { display: block; height: 23px; }
  .rating span { color: #f5c518; }
  /* Covers the picture, to put the buttons in its corners */
  .corner { position: absolute; top: 0; inset-inline: 0; aspect-ratio: 2 / 3; pointer-events: none; }
  .row .corner { aspect-ratio: 16 / 9; }
  .corner button { position: absolute; bottom: 6px; inset-inline-end: 6px; display: grid; place-items: center;
                   width: 36px; height: 36px; padding: 0; border: 0; background: rgba(0, 0, 0, 0.75);
                   color: #fff; pointer-events: auto; --mdc-icon-size: 22px; }
  .corner button.play { inset-inline: 6px auto; }
  .watching .corner button { bottom: 10px; }
  .corner button:disabled { opacity: 0.5; cursor: default; }
  .corner ha-icon { display: block; height: 22px; }
  .buttons { display: flex; flex-wrap: wrap; gap: 8px; }
  .hint { margin-bottom: 10px; }
  .heading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
             gap: 4px 12px; margin: 20px 0 10px; }
  .heading h3 { margin: 0; }
  .title { color: var(--primary-text-color); margin-top: 6px; font-size: 14px; line-height: 1.3; }
  .title, .detail { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .detail { font-size: 12px; line-height: 1.4; color: var(--secondary-text-color); }
  /* By the width of the card and not of the screen, as a dashboard can have columns */
  @container (max-width: 480px) {
    /* All services on one line of a phone */
    .filters.icons { flex: 1 1 100%; gap: 5px; }
    .filters.icons button { flex: 1 1 33px; min-width: 33px; max-width: 48px; padding: 0; }
  }
  @container (min-width: 700px) {
    ha-card { padding: 20px; }
    .row { gap: 16px; }
    .row .tile { flex-basis: 260px; }
    .grid { gap: 20px 16px; grid-template-columns: repeat(auto-fill, minmax(128px, 1fr)); }
    .title { font-size: 15px; }
    .detail { font-size: 13px; }
  }
  @container (min-width: 1100px) {
    .row .tile { flex-basis: 300px; }
    .grid { grid-template-columns: repeat(auto-fill, minmax(164px, 1fr)); }
  }
`;

const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter(Boolean));
  return node;
};

const timeLeft = (minutes) => {
  if (minutes == null) return null;
  const hours = Math.floor(minutes / 60);
  return `${hours ? `${hours} h ` : ""}${minutes % 60} min left`;
};

const rating = ({ imdb_id: id, imdb_rating: value, imdb_votes: votes, title }) => {
  if (!id) return null;
  const node = el("a", {
    className: "rating",
    href: `https://www.imdb.com/title/${encodeURIComponent(id)}/`,
    target: "_blank",
    rel: "noopener noreferrer",
  });
  if (value == null) {
    node.textContent = "IMDb";
    node.title = `${title} on IMDb`;
  } else {
    node.append(el("span", { textContent: "★ ", ariaHidden: "true" }), value.toFixed(1));
    node.title = `${title}: IMDb rating ${value.toFixed(1)}, ${votes.toLocaleString()} votes`;
  }
  node.ariaLabel = node.title;
  return node;
};

class WatchHubCard extends HTMLElement {
  static getStubConfig() {
    return {};
  }

  static getConfigForm() {
    return {
      schema: [
        { name: "title", selector: { text: {} } },
        {
          name: "show",
          selector: {
            select: {
              mode: "dropdown",
              options: [
                { value: "both", label: "Both lists" },
                ...SECTIONS.map(({ key, label }) => ({ value: key, label })),
              ],
            },
          },
        },
        { name: "service_icons", selector: { boolean: {} } },
        { name: "sort_by_rating", selector: { boolean: {} } },
        {
          name: "apple_tv",
          selector: { entity: { filter: { integration: "apple_tv", domain: "media_player" } } },
        },
        { name: "max_items", selector: { number: { min: 1, max: 500, mode: "box" } } },
      ],
      computeLabel: ({ name }) =>
        ({
          title: "Title",
          show: "Show",
          service_icons: "Show services as icons (needs custom-brand-icons)",
          sort_by_rating: "Sort the watchlist by IMDb rating",
          apple_tv: "Apple TV to play titles on",
          max_items: "Titles per list",
        })[name],
    };
  }

  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._services = null;
    this._filter = null;
    this._type = null;
    this._refreshing = false;
    this._showSeen = false;
    this._signed = new Map();
  }

  setConfig(config) {
    const shows = ["both", ...SECTIONS.map(({ key }) => key)];
    if (config.show && !shows.includes(config.show)) {
      throw new Error(`"show" must be one of: ${shows.join(", ")}`);
    }
    this._config = { title: "Watch Hub", show: "both", ...config };
    this._byRating = Boolean(config.sort_by_rating);
    this._render();
    if (config.service_icons) this._awaitIcons();
  }

  set hass(hass) {
    this._hass = hass;
    this._subscribe();
  }

  connectedCallback() {
    this._subscribe();
  }

  disconnectedCallback() {
    clearTimeout(this._retry);
    this._attempt = null;
    this._listen(null);
    this._subscription?.then((unsubscribe) => unsubscribe?.());
    this._subscription = null;
  }

  getCardSize() {
    return 8;
  }

  getGridOptions() {
    // The whole width of a section, also when it spans more columns
    return { columns: "full", min_columns: 6 };
  }

  /* The icons can load later than this card. Until then it shows the names. */
  async _awaitIcons() {
    if (iconsInstalled() || this._awaitingIcons) return;
    this._awaitingIcons = true;
    for (let i = 0; i < 40 && !iconsInstalled(); i += 1) {
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
    this._awaitingIcons = false;
    if (iconsInstalled()) this._render();
  }

  /* Without an icon, the caller shows the name of the service. */
  _icon(service) {
    const icon = this._config.service_icons && iconsInstalled() && ICONS[service];
    return icon ? el("ha-icon", { icon, ariaHidden: "true" }) : null;
  }

  /* Home Assistant accepts connections before Watch Hub has started, so the
     subscription can fail after a restart. It is tried again until it works. */
  _subscribe() {
    if (this._subscription || !this._hass || !this.isConnected) return;
    const { connection } = this._hass;
    this._listen(connection);
    // Tells whether an answer still belongs to the last subscription
    const attempt = (this._attempt = {});
    this._subscription = connection
      .subscribeMessage(
        ({ services }) => {
          if (this._attempt !== attempt) return;
          this._services = services;
          this._error = false;
          this._render();
        },
        { type: "watch_hub/subscribe" },
        // Done here, as Home Assistant's own way gives up after one failure
        { resubscribe: false },
      )
      .catch(() => {
        if (this._attempt !== attempt) return;
        this._error = true;
        this._render();
        this._retry = setTimeout(() => this._resubscribe(), RETRY_SECONDS * 1000);
      });
  }

  _resubscribe() {
    clearTimeout(this._retry);
    this._subscription = null;
    this._subscribe();
  }

  /* "ready" comes after each reconnect, when the old subscription is gone. */
  _listen(connection) {
    if (this._connection === connection) return;
    this._onReady ??= () => this._resubscribe();
    this._connection?.removeEventListener?.("ready", this._onReady);
    this._connection = connection;
    connection?.addEventListener?.("ready", this._onReady);
  }

  /* Home Assistant's own images need a signed address; others are public. */
  async _setImage(img, source) {
    if (!source.startsWith("/api/")) {
      img.src = source;
      return;
    }
    const known = this._signed.get(source);
    if (!known || known.until < Date.now()) {
      this._signed.set(source, {
        until: Date.now() + (SIGNED_FOR_SECONDS / 2) * 1000,
        path: this._hass.callWS({
          type: "auth/sign_path",
          path: source,
          expires: SIGNED_FOR_SECONDS,
        }),
      });
    }
    try {
      img.src = this._hass.hassUrl((await this._signed.get(source).path).path);
    } catch {
      this._signed.delete(source);
      img.remove();
    }
  }

  /* Marks a title as seen, or puts it back. The new lists arrive by themselves. */
  _seenButton(item, seen) {
    const label = seen ? "Seen it" : "Put back";
    const button = el(
      "button",
      { type: "button", title: label, ariaLabel: `${label}: ${item.title}` },
      el("ha-icon", { icon: seen ? "mdi:check" : "mdi:undo", ariaHidden: "true" }),
    );
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        await this._hass.callWS({
          type: "watch_hub/set_seen",
          entry_id: item.service.entry_id,
          item_id: item.id,
          seen,
        });
        this.shadowRoot.querySelector(".seen")?.focus();
      } catch {
        button.disabled = false;
        this._notify(`Couldn't change "${item.title}". Try again after the lists refresh.`);
      }
    });
    return button;
  }

  /* Reads the lists of every service again. What changed arrives by itself. */
  _refreshButton() {
    const label = this._refreshing ? "Refreshing…" : "Refresh the lists";
    const button = el(
      "button",
      { type: "button", className: "refresh", title: label, ariaLabel: label },
      el("ha-icon", { icon: "mdi:sync", ariaHidden: "true" }),
    );
    // Not disabled, as that would take the focus away
    button.setAttribute("aria-busy", String(this._refreshing));
    button.addEventListener("click", async () => {
      if (this._refreshing) return;
      this._refreshing = true;
      this._render();
      try {
        await this._hass.callService("watch_hub", "refresh", {}, undefined, false);
      } catch (error) {
        this._notify(error?.message || "Couldn't refresh the lists.");
      }
      this._refreshing = false;
      this._render();
    });
    return button;
  }

  _typeButtons() {
    const group = el("div", { className: "types", role: "group", ariaLabel: "Type" });
    for (const { key, label, icon } of TYPES) {
      const button = el(
        "button",
        { type: "button", title: label, ariaLabel: label },
        el("ha-icon", { icon, ariaHidden: "true" }),
      );
      button.setAttribute("aria-pressed", String(this._type === key));
      button.addEventListener("click", () => {
        this._type = this._type === key ? null : key;
        this._render();
        this.shadowRoot.querySelectorAll(".types button")[TYPES.findIndex((type) => type.key === key)]?.focus();
      });
      group.append(button);
    }
    return group;
  }

  _notify(message) {
    this.dispatchEvent(
      new CustomEvent("hass-notification", { detail: { message }, bubbles: true, composed: true }),
    );
  }

  /* Plays a title on the Apple TV, or opens the app when its titles can't be opened. */
  _playButton(item) {
    const { entry_id, name } = item.service;
    const opensTitle = item.opens_on_tv;
    const label = opensTitle ? "Play on Apple TV" : `Open ${name} on Apple TV`;
    const button = el(
      "button",
      {
        type: "button",
        className: "play",
        title: label,
        ariaLabel: opensTitle ? `${label}: ${item.title}` : label,
      },
      el("ha-icon", { icon: opensTitle ? "mdi:play" : "mdi:television", ariaHidden: "true" }),
    );
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const { opened_title: opened } = await this._hass.callWS({
          type: "watch_hub/play",
          entry_id,
          item_id: item.id,
          entity_id: this._config.apple_tv,
        });
        if (!opened) this._notify(`${name} is open. Find "${item.title}" there yourself.`);
      } catch (error) {
        this._notify(error?.message || `Couldn't play "${item.title}".`);
      }
      button.disabled = false;
    });
    return button;
  }

  _tile(item, { key, watching, landscape, showService }) {
    const art = el("div", { className: "art" });
    art.append(el("div", { className: "fallback", textContent: item.title, ariaHidden: "true" }));
    const source = landscape ? item.image || item.poster : item.poster || item.image;
    if (source) {
      const img = el("img", { alt: "", loading: "lazy", referrerPolicy: "no-referrer" });
      img.addEventListener("error", () => img.remove());
      art.append(img);
      this._setImage(img, source);
    }
    if (watching && item.progress != null) {
      const fill = el("i");
      fill.style.width = `${item.progress}%`;
      art.append(el("div", { className: "bar" }, fill));
    }
    const icon = showService && this._icon(item.service.service);
    if (icon) {
      const { name } = item.service;
      art.append(el("div", { className: "service", role: "img", ariaLabel: name, title: name }, icon));
    }
    const details = [
      [showService && !icon && item.service.name, watching && timeLeft(item.minutes_left)],
      [watching && item.episode],
    ]
      .map((parts) => parts.filter(Boolean).join(" · "))
      .filter(Boolean);
    const link = el(
      "a",
      { href: item.url, target: "_blank", rel: "noopener noreferrer", title: item.title },
      art,
      el("div", { className: "title", textContent: item.title }),
      ...details.map((textContent) => el("div", { className: "detail", textContent })),
    );
    const buttons = [
      this._config.apple_tv && this._playButton(item),
      !watching && this._seenButton(item, key === "watchlist"),
    ].filter(Boolean);
    return el(
      "div",
      { className: watching ? "tile watching" : "tile" },
      link,
      rating(item),
      buttons.length && el("div", { className: "corner" }, ...buttons),
    );
  }

  _section({ key, label, empty }, services, showService) {
    // Take turns, so one service with a long list doesn't push out the others
    const lists = services.map((service) =>
      (service[key] || []).map((item) => ({ ...item, service })),
    );
    const items = [];
    for (let i = 0; i < Math.max(0, ...lists.map((list) => list.length)); i += 1) {
      items.push(...lists.filter((list) => i < list.length).map((list) => list[i]));
    }
    // Titles of which that isn't known come last, and keep taking turns
    if (key === "continue_watching") items.sort((a, b) => (b.last_watched ?? 0) - (a.last_watched ?? 0));
    const sortable = key !== "continue_watching" && items.some((item) => item.imdb_rating != null);
    if (sortable && this._byRating) {
      items.sort((a, b) => (b.imdb_rating ?? -1) - (a.imdb_rating ?? -1));
    }
    const watching = key === "continue_watching";
    // Above the watchlist it is a single line, on its own it fills the card
    const landscape = watching && this._config.show === "both";
    const shown = items.slice(0, this._config.max_items || undefined);
    const heading = el("h3", { textContent: label });
    heading.append(el("span", { textContent: String(items.length) }));
    let sort = null;
    if (sortable) {
      sort = el("button", { type: "button", className: "sort", textContent: "Best rated first" });
      sort.setAttribute("aria-pressed", String(this._byRating));
      sort.addEventListener("click", () => {
        this._byRating = !this._byRating;
        this._render();
        this.shadowRoot.querySelector(".sort")?.focus();
      });
    }
    let seen = null;
    const seenCount = services.reduce((sum, service) => sum + (service.seen || []).length, 0);
    if (!watching && seenCount) {
      seen = el("button", { type: "button", className: "seen", textContent: `Seen (${seenCount})` });
      seen.setAttribute("aria-pressed", String(this._showSeen));
      seen.addEventListener("click", () => {
        this._showSeen = !this._showSeen;
        this._render();
        this.shadowRoot.querySelector(".seen")?.focus();
      });
    }
    return el(
      "section",
      {},
      el("div", { className: "heading" }, heading, el("div", { className: "buttons" }, sort, seen)),
      key === "seen" && el("p", { className: "hint", textContent: "Series return when there is a new episode." }),
      shown.length
        ? el(
            "div",
            { className: landscape ? "row" : "grid" },
            ...shown.map((item) => this._tile(item, { key, watching, landscape, showService })),
          )
        : el("p", { textContent: empty }),
    );
  }

  _render() {
    if (!this._config) return;
    const scroll = this.shadowRoot.querySelector(".row")?.scrollLeft;
    const services = this._services || [];
    if (!services.some(({ entry_id: id }) => id === this._filter)) this._filter = null;
    const sections = SECTIONS.filter(({ key }) => ["both", key].includes(this._config.show));
    const keys = sections.flatMap(({ key }) => (key === "watchlist" ? [key, SEEN.key] : [key]));
    const types = new Set(
      services.flatMap((service) => keys.flatMap((key) => (service[key] || []).map(({ type }) => type))),
    );
    // Without both types there is nothing to choose
    const canFilterType = TYPES.every(({ key }) => types.has(key));
    if (!canFilterType) this._type = null;
    const type = TYPES.find(({ key }) => key === this._type);
    const active = services
      .filter(({ entry_id: id }) => !this._filter || id === this._filter)
      .map((service) => {
        if (!type) return service;
        const lists = keys.map((key) => [key, (service[key] || []).filter((item) => item.type === type.key)]);
        return { ...service, ...Object.fromEntries(lists) };
      });

    const refreshFocused = this.shadowRoot.activeElement?.classList.contains("refresh");
    const header = el("header");
    header.append(
      el(
        "div",
        { className: "top" },
        this._config.title && el("h2", { textContent: this._config.title }),
        services.length && !this._error && this._refreshButton(),
      ),
    );
    if (canFilterType) header.append(this._typeButtons());
    if (services.length > 1) {
      const button = (id, name, icon) => {
        const node = el("button", { type: "button" }, icon || name);
        if (icon) Object.assign(node, { className: "icon", title: name, ariaLabel: name });
        node.setAttribute("aria-pressed", String(this._filter === id));
        node.addEventListener("click", () => {
          this._filter = id;
          this._render();
          [...this.shadowRoot.querySelectorAll(".filters button")]
            .find((other) => other.getAttribute("aria-pressed") === "true")
            ?.focus();
        });
        return node;
      };
      const icons = services.map(({ service }) => this._icon(service));
      header.append(
        el(
          "div",
          // Names are too long to share a line on a phone
          { className: icons.every(Boolean) ? "filters icons" : "filters" },
          button(null, "All"),
          ...services.map((service, i) => button(service.entry_id, service.name, icons[i])),
        ),
      );
    }

    const card = el("ha-card", {}, header);
    const notice = (textContent) => card.append(el("p", { className: "notice", textContent }));
    if (this._error) {
      notice("Watch Hub isn't running. Check it under Settings > Devices & services.");
    } else if (!this._services) {
      notice("Loading…");
    } else if (!services.length) {
      notice("No services yet. Add one under Settings > Devices & services > Watch Hub.");
    } else {
      const stale = active.filter(({ available }) => !available).map(({ name }) => name);
      if (stale.length) {
        notice(`Couldn't update ${stale.join(", ")}. Showing the last known lists.`);
      }
      if (!active.some(({ seen }) => seen?.length)) this._showSeen = false;
      for (const section of sections) {
        const shown = section.key === "watchlist" && this._showSeen ? SEEN : section;
        const { empty } = type || section;
        card.append(this._section({ ...shown, empty }, active, services.length > 1));
      }
    }
    this.shadowRoot.replaceChildren(el("style", { textContent: STYLE }), card);
    const row = this.shadowRoot.querySelector(".row");
    if (row && scroll) row.scrollLeft = scroll;
    if (refreshFocused) this.shadowRoot.querySelector(".refresh")?.focus();
  }
}

if (!customElements.get("watch-hub-card")) {
  customElements.define("watch-hub-card", WatchHubCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "watch-hub-card",
    name: "Watch Hub",
    description: "Continue watching and Watchlist of all your streaming services.",
  });
}
