import { api, describeError } from "./api.js";
import { errorBox, formatDate, h, replace } from "./dom.js";
import { signedInPage } from "./layout.js";
import { renderYear } from "./year-view.js";

const messages = document.getElementById("messages");
const picker = document.getElementById("years");
const reportRoot = document.getElementById("report");
const shareSection = document.getElementById("share");
const shareRoot = document.getElementById("share-panel");

const user = await signedInPage("year.html");

try {
  const { years } = await api("/me/year");
  if (!years.length) {
    showEmpty();
  } else {
    const wanted = Number(new URLSearchParams(location.search).get("year"));
    const first = years.includes(wanted) ? wanted : years[0];
    if (years.length > 1) renderPicker(years, first);
    await load(first);
  }
} catch (error) {
  say(errorBox(describeError(error)));
}

function say(notice) {
  replace(messages, notice);
}

function showEmpty() {
  replace(
    reportRoot,
    h(
      "p",
      { class: "lede" },
      "You don't have a report yet. Your listening for each year is gathered into a report on 1 January, on the clock of your timezone, which is ",
      h("strong", {}, user.timezone),
      ". ",
      h("a", { href: "account.html" }, "Change your timezone"),
      ".",
    ),
  );
}

function renderPicker(years, active) {
  replace(
    picker,
    h("legend", { class: "visually-hidden" }, "Year"),
    years.flatMap((year) => [
      h("input", { type: "radio", name: "year", id: `year-${year}`, value: year, checked: year === active }),
      h("label", { for: `year-${year}` }, year),
    ]),
  );
  picker.hidden = false;
  picker.addEventListener("change", (event) => load(Number(event.target.value)).catch((error) => say(errorBox(describeError(error)))));
}

async function load(year) {
  const report = await api(`/me/year/${year}`);
  history.replaceState(null, "", `?year=${year}`);
  document.title = `${year} · Year · Scrobbled`;
  say(isPreview(report) ? previewNotice(report) : null);
  replace(reportRoot, renderYear(report, { art: true }), footnote(report));
  shareSection.hidden = false;
  renderShare(report);
}

// A report made before its year ended only covers the year so far; it is rebuilt on its own.
function isPreview(report) {
  return new Date(report.generated_at) < new Date(report.end);
}

function previewNotice(report) {
  return h(
    "p",
    { class: "notice" },
    `This is a preview, built on ${formatDate(report.generated_at)}. ${report.year} isn't over yet, so it only covers the year so far. The finished report replaces it after New Year.`,
  );
}

function footnote(report) {
  return h(
    "p",
    { class: "muted year-footnote" },
    `Built ${formatDate(report.generated_at)}, with the year running on ${report.timezone} time. `,
    h("a", { href: "account.html" }, "Change your timezone"),
    " for future reports; this one keeps the timezone it was built in.",
  );
}

// ---- Sharing -------------------------------------------------------------------------
// The link's secret is shown once, when it's made: the server keeps only a hash. So a report
// that is already shared offers a new link (which replaces the old) or stopping.

function renderShare(report, link = null) {
  const year = report.year;
  const run = async (button, action, done) => {
    button.disabled = true;
    try {
      const result = await action();
      say(h("p", { class: "notice notice-ok" }, done));
      return result;
    } catch (error) {
      say(errorBox(describeError(error)));
      button.disabled = false;
      return undefined;
    }
  };

  const makeLink = (label, quiet) => {
    const button = h("button", { type: "button", class: quiet ? "button button-quiet" : "button" }, label);
    button.addEventListener("click", async () => {
      const result = await run(button, () => api(`/me/year/${year}/share`, { method: "POST" }), "Your link is ready. Copy it now: it can't be shown again.");
      if (!result) return;
      const url = new URL("shared-year.html", location.href);
      url.search = "";
      url.hash = result.token;
      renderShare({ ...report, shared: true }, url.href);
    });
    return button;
  };

  const stop = h("button", { type: "button", class: "button button-quiet" }, "Stop sharing");
  stop.addEventListener("click", async () => {
    const done = await run(stop, () => api(`/me/year/${year}/share`, { method: "DELETE" }).then(() => true), "Sharing is off. The link no longer works.");
    if (done) renderShare({ ...report, shared: false });
  });

  if (link) {
    const input = h("input", { id: "share-link", type: "text", readonly: true, value: link, spellcheck: "false" });
    input.addEventListener("focus", () => input.select());
    const copy = h("button", { type: "button", class: "button" }, "Copy link");
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(link);
        copy.textContent = "Copied";
      } catch {
        input.select();
        copy.textContent = "Select and copy it";
      }
    });
    replace(
      shareRoot,
      h("p", {}, "Anyone with this link can see these numbers (not your name), until you stop sharing."),
      h("div", { class: "field" }, h("label", { for: "share-link" }, "Public link"), h("div", { class: "share-link" }, input, copy)),
      h("div", { class: "button-row" }, stop),
    );
  } else if (report.shared) {
    replace(
      shareRoot,
      h("p", {}, "This report is shared through a public link. The link can't be shown again, so make a new one if you've lost it: that replaces the old link."),
      h("div", { class: "button-row" }, makeLink("Make a new link", true), stop),
    );
  } else {
    replace(
      shareRoot,
      h("p", {}, "Make a public link to show this year to anyone. They see the numbers but not your name, and you can stop sharing at any time."),
      h("div", { class: "button-row" }, makeLink("Make a public link", false)),
    );
  }
}
