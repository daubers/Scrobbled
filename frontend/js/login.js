import { api, apiBase, describeError, getToken, safeNext, setToken } from "./api.js";
import { errorBox, replace } from "./dom.js";
import { publicPage } from "./layout.js";

publicPage();
const params = new URLSearchParams(location.search);
const next = safeNext(params.get("next"));
if (getToken()) location.replace(next);

const form = document.getElementById("login");
const messages = document.getElementById("messages");

// Why single sign-on failed, as the API reports it in ?error=.
const SSO_ERRORS = {
  cancelled: "Sign-in was cancelled.",
  state_invalid: "That sign-in attempt expired or didn't start here. Try again.",
  token_invalid: "The identity provider's answer couldn't be verified. Try again.",
  idp_error: "The identity provider couldn't be reached or returned an error. Try again later.",
  provisioning_disabled: "There's no account for that sign-in, and new accounts can't be created this way.",
};

// The code and error came from a redirect; don't leave them in the address bar or history.
function tidyUrl() {
  const keep = new URLSearchParams();
  if (params.get("next")) keep.set("next", params.get("next"));
  const query = keep.toString();
  history.replaceState(null, "", location.pathname + (query ? `?${query}` : ""));
}

const code = params.get("code");
const error = params.get("error");
if (error) {
  replace(messages, errorBox(SSO_ERRORS[error] ?? "Single sign-on failed. Try again."));
  tidyUrl();
}

if (code) {
  tidyUrl();
  try {
    const { token } = await api("/auth/oidc/exchange", { method: "POST", auth: false, body: { code } });
    setToken(token);
    location.replace(next);
  } catch (err) {
    replace(messages, errorBox(describeError(err)));
  }
}

// Offer single sign-on only when the server has it switched on.
api("/auth/oidc/providers", { auth: false })
  .then(({ enabled, label }) => {
    if (!enabled) return;
    const button = document.getElementById("sso-button");
    button.textContent = `Sign in with ${label}`;
    const target = new URL(`${apiBase}/api/v1/auth/oidc/login`);
    if (params.get("next")) target.searchParams.set("next", next);
    button.href = target.toString();
    document.getElementById("sso").hidden = false;
  })
  .catch(() => {}); // password sign-in still works

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = form.querySelector("button");
  button.disabled = true;
  replace(messages);
  try {
    const { token } = await api("/auth/login", {
      method: "POST",
      auth: false,
      body: { username: form.elements.username.value.trim(), password: form.elements.password.value },
    });
    setToken(token);
    location.href = next;
  } catch (error) {
    replace(messages, errorBox(describeError(error)));
    button.disabled = false;
  }
});
