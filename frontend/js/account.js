import { api, apiBase, describeError, upload } from "./api.js";
import { avatarImage } from "./avatar.js";
import { errorBox, h, replace } from "./dom.js";
import { signedInPage } from "./layout.js";

const root = document.getElementById("avatar-panel");
const messages = document.getElementById("messages");

const SOURCES = {
  upload: "An image you uploaded.",
  gravatar: "Your Gravatar, copied to this server.",
  none: "You haven't set a profile image yet.",
};

const passwordRoot = document.getElementById("password-panel");
const timezoneRoot = document.getElementById("timezone-panel");
const ssoSection = document.getElementById("sso-section");
const ssoRoot = document.getElementById("sso-panel");

const SSO_ERRORS = {
  cancelled: "Connecting was cancelled.",
  state_invalid: "That attempt expired. Try connecting again.",
  token_invalid: "The identity provider's answer couldn't be verified. Try again.",
  idp_error: "The identity provider couldn't be reached or returned an error. Try again later.",
  already_linked: "That single sign-on account is already connected to a different user here.",
  already_connected: "You've already connected a single sign-on account. Disconnect it first.",
};

let user = await signedInPage("account.html");
let sso = await api("/auth/oidc/providers", { auth: false }).catch(() => ({ enabled: false, label: "" }));
render();
renderPassword();
renderTimezone();
renderSso();
reportRedirect();

// Returning from the identity provider: say how it went, then clean the address bar.
function reportRedirect() {
  const params = new URLSearchParams(location.search);
  if (params.get("oidc") === "linked") {
    say(h("p", { class: "notice notice-ok" }, "Your single sign-on account is connected."));
  } else if (params.get("oidc_error")) {
    say(errorBox(SSO_ERRORS[params.get("oidc_error")] ?? "Connecting your single sign-on account failed."));
  } else {
    return;
  }
  history.replaceState(null, "", location.pathname);
}

async function refreshUser() {
  user = await api("/auth/me").catch(() => user);
}

function renderPassword() {
  const field = (id, label, autocomplete) =>
    h(
      "div",
      { class: "field" },
      h("label", { for: id }, label),
      h("input", { id, name: id, type: "password", autocomplete, required: true }),
    );
  const form = h(
    "form",
    { class: "stacked-form account-section", novalidate: true },
    user.has_password ? field("current_password", "Current password", "current-password") : null,
    field("new_password", user.has_password ? "New password" : "Password", "new-password"),
    h("button", { class: "button", type: "submit" }, user.has_password ? "Change password" : "Set password"),
  );
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector("button");
    button.disabled = true;
    const body = { new_password: form.elements.new_password.value };
    if (user.has_password) body.current_password = form.elements.current_password.value;
    const wasSet = user.has_password;
    try {
      await api("/auth/password", { method: "PUT", body });
      say(
        h(
          "p",
          { class: "notice notice-ok" },
          wasSet ? "Password changed. Other devices have been signed out." : "Password set.",
        ),
      );
      await refreshUser();
      renderPassword();
      renderSso();
    } catch (error) {
      say(errorBox(describeError(error)));
      button.disabled = false;
    }
  });
  replace(
    passwordRoot,
    user.has_password
      ? null
      : h(
          "p",
          { class: "muted" },
          "You sign in with single sign-on and have no password. Set one to use a Last.fm-compatible app that asks for a username and password, or to sign in without single sign-on.",
        ),
    form,
  );
}

// The timezone decides where your Year Unwrapped starts and ends: New Year on your clock.
function renderTimezone() {
  const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const known = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
  const zones = known.includes("UTC") ? known : ["UTC", ...known];
  const input = h("input", {
    id: "timezone",
    name: "timezone",
    type: "text",
    list: "timezone-list",
    value: user.timezone,
    autocomplete: "off",
    spellcheck: "false",
    required: true,
  });
  const useBrowser = h("button", { type: "button", class: "button button-quiet" }, `Use my browser's (${browserZone})`);
  useBrowser.addEventListener("click", () => {
    input.value = browserZone;
    input.focus();
  });
  const form = h(
    "form",
    { class: "stacked-form account-section", novalidate: true },
    h(
      "div",
      { class: "field" },
      h("label", { for: "timezone" }, "Timezone"),
      input,
      h("datalist", { id: "timezone-list" }, zones.map((zone) => h("option", { value: zone }))),
      h("p", { class: "hint" }, "A name like Europe/London. Your Year Unwrapped runs from 1 January to 31 December on this clock. Reports already built keep the timezone they were built in."),
    ),
    h("div", { class: "button-row" }, h("button", { class: "button", type: "submit" }, "Save timezone"), browserZone ? useBrowser : null),
  );
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    try {
      user = await api("/auth/timezone", { method: "PUT", body: { timezone: input.value.trim() } });
      say(h("p", { class: "notice notice-ok" }, `Timezone saved: ${user.timezone}.`));
      input.value = user.timezone;
    } catch (error) {
      say(errorBox(describeError(error)));
    }
    button.disabled = false;
  });
  replace(timezoneRoot, form);
}

function renderSso() {
  // Hide the section on servers without single sign-on, unless a link is left over.
  ssoSection.hidden = !(sso.enabled || user.oidc_linked);
  if (ssoSection.hidden) return;
  const label = sso.label || "single sign-on";

  let action;
  if (user.oidc_linked) {
    action = h(
      "button",
      {
        type: "button",
        class: "button button-quiet",
        disabled: !user.has_password,
        onclick: async (event) => {
          event.target.disabled = true;
          try {
            await api("/auth/oidc/link", { method: "DELETE" });
            say(h("p", { class: "notice notice-ok" }, "Single sign-on disconnected."));
          } catch (error) {
            say(errorBox(describeError(error)));
          }
          await refreshUser();
          renderSso();
        },
      },
      "Disconnect",
    );
  } else {
    action = h(
      "button",
      {
        type: "button",
        class: "button",
        onclick: async (event) => {
          event.target.disabled = true;
          try {
            const { url } = await api("/auth/oidc/link", { method: "POST" });
            location.href = `${apiBase}${url}`;
          } catch (error) {
            say(errorBox(describeError(error)));
            event.target.disabled = false;
          }
        },
      },
      `Connect ${label}`,
    );
  }

  replace(
    ssoRoot,
    h(
      "p",
      {},
      user.oidc_linked
        ? `Your account is connected to ${label}. You can sign in with it.`
        : `Connect your ${label} account to sign in with it instead of a password.`,
    ),
    user.oidc_linked && !user.has_password
      ? h("p", { class: "muted" }, "Set a password above before disconnecting, so you still have a way to sign in.")
      : null,
    h("div", { class: "button-row" }, action),
  );
}

function say(notice) {
  replace(messages, notice);
}

// Runs a change, adopts the user it returns (or refetches), and redraws everything that
// shows the image - this panel and the one in the page header.
async function change(action, done) {
  const buttons = root.querySelectorAll("button");
  buttons.forEach((button) => (button.disabled = true));
  try {
    user = (await action()) ?? (await api("/auth/me"));
    say(h("p", { class: "notice notice-ok" }, done));
  } catch (error) {
    say(errorBox(describeError(error)));
    // The change may have half-happened, or the page was out of date: show what's true now.
    user = await api("/auth/me").catch(() => user);
  }
  render();
  const slot = document.querySelector(".account-avatar");
  if (slot) replace(slot, avatarImage(user, "avatar-sm"));
}

function render() {
  const file = h("input", { type: "file", accept: "image/jpeg,image/png,image/webp", hidden: true });
  file.addEventListener("change", () => {
    if (!file.files[0]) return;
    const data = new FormData();
    data.append("file", file.files[0]);
    change(() => upload("/me/avatar", data, undefined, "PUT"), "Profile image updated.");
  });

  const buttons = [
    h("button", { type: "button", class: "button", onclick: () => file.click() }, "Upload image"),
    user.gravatar_enabled
      ? h(
          "button",
          {
            type: "button",
            class: "button button-quiet",
            onclick: () => change(() => api("/me/avatar/gravatar", { method: "POST" }), "Now using your Gravatar."),
          },
          user.avatar_source === "gravatar" ? "Refresh Gravatar" : "Use my Gravatar",
        )
      : null,
    user.has_avatar
      ? h(
          "button",
          {
            type: "button",
            class: "button button-quiet",
            onclick: () => change(() => api("/me/avatar", { method: "DELETE" }), "Profile image removed."),
          },
          "Remove",
        )
      : null,
  ];

  replace(
    root,
    h(
      "div",
      { class: "avatar-row" },
      avatarImage(user, "avatar-lg"),
      h(
        "div",
        { class: "avatar-body" },
        h("p", {}, SOURCES[user.avatar_source] ?? SOURCES.none),
        h("p", { class: "muted" }, "JPEG, PNG or WebP. Only you see it, unless you choose to share it on your fediverse profile."),
        h("div", { class: "button-row" }, buttons, file),
        user.gravatar_enabled
          ? h(
              "p",
              { class: "muted" },
              "Using Gravatar makes this server ask Gravatar for the picture linked to your email address, sending it a hash of that address (not the address itself). Your browser never contacts Gravatar.",
            )
          : null,
      ),
    ),
  );
}
