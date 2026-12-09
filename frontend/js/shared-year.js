import { api } from "./api.js";
import { errorBox, h, replace } from "./dom.js";
import { publicPage } from "./layout.js";
import { renderYear } from "./year-view.js";

const root = document.getElementById("report");

// A public page: never sends visitors to sign in. The secret is in the fragment, which the
// browser doesn't send to the web server or put in a Referer header.
publicPage();

const token = decodeURIComponent(location.hash.slice(1));

if (!token) {
  showGone();
} else {
  try {
    const report = await api(`/public/year/${encodeURIComponent(token)}`, { auth: false });
    document.title = `A year in music, ${report.year} · Scrobbled`;
    // No album art here: it's fetched with a sign-in, which visitors don't have.
    replace(root, h("h1", { class: "visually-hidden" }, `A year in music, ${report.year}`), renderYear(report, { art: false }));
  } catch (error) {
    if (error.status === 404) showGone();
    else replace(root, errorBox(error.message));
  }
}

function showGone() {
  replace(
    root,
    h("h1", { class: "page-title" }, "This link doesn't work any more"),
    h("p", { class: "lede" }, "Whoever shared this year in music may have stopped sharing it, or the link was copied incompletely."),
  );
}
