// Draws a year report. Shared by the signed-in Year page and the public shared page, which
// differ only in whether album art can be fetched (it needs a sign-in) and whose timezone
// to show times in.

import { artThumb } from "./art.js";
import { h, num } from "./dom.js";

const pad = (n) => String(n).padStart(2, "0");
const plural = (n, one, many = `${one}s`) => (n === 1 ? one : many);

// Days in a report are calendar dates ("2025-01-10") on the owner's clock, so format them as
// plain dates rather than instants that the viewer's timezone could shift a day.
const calendarDay = (iso, options) =>
  new Date(`${iso}T00:00:00Z`).toLocaleDateString(undefined, { timeZone: "UTC", ...options });

export function listeningTime(seconds) {
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${num(minutes)} ${plural(minutes, "minute")}`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  const text = `${num(hours)} ${plural(hours, "hour")}`;
  return rest ? `${text} ${rest} ${plural(rest, "minute")}` : text;
}

export function renderYear(report, { art = false } = {}) {
  return [hero(report), facts(report), mostPlayed(report, art), rhythm(report)];
}

// ---- The headline numbers ------------------------------------------------------------

function hero(report) {
  const item = (value, label) => h("div", {}, h("dt", {}, label), h("dd", {}, value));
  const hours = report.listening.seconds / 3600;
  return h(
    "section",
    { class: "year-hero", "aria-labelledby": "year-hero-title" },
    h(
      "div",
      {},
      h("h2", { class: "year-hero-year", id: "year-hero-title" }, String(report.year)),
      h("p", { class: "year-hero-caption" }, "A year in music"),
    ),
    h(
      "dl",
      { class: "readouts" },
      item(num(report.plays), "scrobbles"),
      item(num(report.artists), "artists"),
      item(num(report.tracks), "tracks"),
      item(num(report.new_artists), "new artists"),
      item(num(report.active_days), "days with music"),
      item(report.listening.timed_plays ? (hours >= 10 ? num(Math.round(hours)) : hours.toFixed(1)) : "–", "hours, at least"),
    ),
  );
}

// ---- A few facts ---------------------------------------------------------------------

function facts(report) {
  const rows = [];
  const add = (label, ...value) => rows.push(h("dt", {}, label), h("dd", {}, ...value));
  const time = (iso) =>
    new Date(iso).toLocaleString(undefined, {
      timeZone: report.timezone, // the owner's own clock; the public view has none, so the viewer's
      day: "numeric",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
    });
  const play = (p) => [h("strong", {}, p.track), ` by ${p.artist}, ${time(p.played_at)}`];

  if (report.busiest_day) {
    const { date, plays } = report.busiest_day;
    add(
      "Busiest day",
      h("strong", {}, calendarDay(date, { weekday: "long", day: "numeric", month: "long" })),
      ` with ${num(plays)} ${plural(plays, "play")}`,
    );
  }
  if (report.longest_streak) {
    const { days, start, end } = report.longest_streak;
    const short = { day: "numeric", month: "short" };
    add(
      "Longest streak",
      h("strong", {}, `${num(days)} ${plural(days, "day")} in a row`),
      days > 1 ? `, ${calendarDay(start, short)} to ${calendarDay(end, short)}` : `, ${calendarDay(start, short)}`,
    );
  }
  add("First play of the year", ...play(report.first_play));
  add("Last play of the year", ...play(report.last_play));

  const { seconds, timed_plays: timed } = report.listening;
  add(
    "Time listened",
    timed
      ? [
          h("strong", {}, `At least ${listeningTime(seconds)}`),
          timed < report.plays
            ? `, counted from the ${num(timed)} of ${num(report.plays)} plays that recorded a length`
            : "",
        ]
      : "Your players didn't record how long tracks are, so there's no total.",
  );

  return h("section", { "aria-labelledby": "year-facts-title" }, h("h2", { id: "year-facts-title", class: "section-head" }, "Highlights"), h("dl", { class: "year-facts" }, rows));
}

// ---- Most played ---------------------------------------------------------------------

function mostPlayed(report, art) {
  return h(
    "section",
    { "aria-labelledby": "year-top-title" },
    h("h2", { id: "year-top-title", class: "section-head" }, "Most played"),
    h(
      "div",
      { class: "charts" },
      h("div", {}, h("h3", { class: "muted" }, "Artists"), ranking(report.top_artists, false, false)),
      h("div", {}, h("h3", { class: "muted" }, "Albums"), ranking(report.top_albums, true, art)),
      h("div", {}, h("h3", { class: "muted" }, "Tracks"), ranking(report.top_tracks, true, false)),
    ),
  );
}

function ranking(items, withArtist, withArt) {
  if (!items.length) return h("p", { class: "empty" }, "Nothing here.");
  const max = items[0].plays;
  const meterOffset = withArt ? "5.75rem" : "2.75rem";
  return h(
    "ol",
    { class: withArt ? "ranking ranking-art" : "ranking" },
    items.map((item) =>
      h(
        "li",
        {},
        withArt ? artThumb(item.artist, item.name) : null,
        h("span", { class: "rank" }, item.rank),
        h("span", { class: "name" }, item.name, withArtist ? h("span", { class: "by" }, item.artist) : null),
        h("span", { class: "plays" }, num(item.plays)),
        h("span", {
          class: "meter",
          "aria-hidden": "true",
          style: `width: calc((100% - ${meterOffset}) * ${item.plays / max})`,
        }),
      ),
    ),
  );
}

// ---- When you listen -----------------------------------------------------------------

function rhythm(report) {
  const weekday = (i) => new Date(2024, 0, 1 + i).toLocaleDateString(undefined, { weekday: "long" }); // 1 Jan 2024 was a Monday
  const busiest = (values) => values.indexOf(Math.max(...values));
  const hour = busiest(report.by_hour);
  const day = busiest(report.by_weekday);

  return h(
    "section",
    { "aria-labelledby": "year-rhythm-title" },
    h("h2", { id: "year-rhythm-title", class: "section-head" }, "When you listen"),
    h(
      "div",
      { class: "rhythm" },
      h(
        "figure",
        {},
        h("h3", { class: "muted" }, "By hour of the day"),
        bars(report.by_hour, (i) => `${pad(i)}:00`, (i) => (i % 3 === 0 ? pad(i) : "")),
        h("figcaption", {}, `Most plays came between ${pad(hour)}:00 and ${pad((hour + 1) % 24)}:00.`),
      ),
      h(
        "figure",
        {},
        h("h3", { class: "muted" }, "By day of the week"),
        bars(report.by_weekday, weekday, (i) =>
          new Date(2024, 0, 1 + i).toLocaleDateString(undefined, { weekday: "short" }),
        ),
        h("figcaption", {}, `${weekday(day)} was your busiest day of the week.`),
      ),
    ),
  );
}

// Columns of plays, tallest highlighted. Each carries its figure as text for screen readers.
function bars(values, name, short) {
  const max = Math.max(1, ...values);
  const peak = values.indexOf(Math.max(...values));
  return h(
    "ol",
    { class: "bars" },
    values.map((value, i) =>
      h(
        "li",
        { title: `${name(i)}: ${num(value)} ${plural(value, "play")}` },
        h(
          "span",
          { class: "bar-track", "aria-hidden": "true" },
          h("span", { class: i === peak ? "bar bar-peak" : "bar", style: `height: ${(value / max) * 100}%` }),
        ),
        h("span", { class: "bar-label", "aria-hidden": "true" }, short(i)),
        h("span", { class: "visually-hidden" }, `${name(i)}: ${num(value)} ${plural(value, "play")}`),
      ),
    ),
  );
}
