// Loaded into Patchright's driver with `node --require`; see driver_guard.py.
//
// The driver puts a proxy's username and password in the slot meant for a website login,
// and answers every login prompt from that slot, a website's own included. This changes
// the two places that read it, as the file is loaded, so a website never gets them. A
// website login in a session without a proxy login works as before. Nothing on disk
// changes.
//
// Two more changes, each on its own: one keeps the driver alive when a tab closes at once, the
// other keeps a form from being sent again.
"use strict";
const fs = require("fs");
const Module = require("module");
const path = require("path");

const LOGIN = [
  // Pages. The website's prompt is cancelled, so the page gets its 401 at once instead
  // of waiting for a login box that nobody sees.
  ["const shouldProvideCredentials = this._shouldProvideCredentials(event.request.url);", `
        const context = (this._page || this._serviceWorker).browserContext;
        const withhold = event.authChallenge.source !== "Proxy" && !!(context._options.proxy || context._browser.options.proxy)?.username;
        if (withhold) this._attemptedAuthentications.add(event.requestId);
        const shouldProvideCredentials = !withhold && this._shouldProvideCredentials(event.request.url);`],
  // context.request and page.request, which plugins can use.
  ["httpCredentials: this._context._options.httpCredentials,",
    "httpCredentials: (this._context._options.proxy || this._context._browser.options.proxy)?.username ? void 0 : this._context._options.httpCredentials,"],
];

// When a tab closes while the driver sets it up, like a window that closes itself or the tab of a
// download, this call fails and nobody catches that: Node ends, and with it all sessions of the
// daemon. Fixed in Patchright 1.64.4: take it out with the update.
const TABS = [
  ["this._networkManager.setRequestInterception(true);",
    "this._networkManager.setRequestInterception(true).catch(() => {});"],
];

// While a route is set, by `vb route` or by a plugin, the driver switches Chrome's cache off. If the
// tab then goes back to the answer to a form, Chrome doesn't say that it hasn't kept it: it sends the
// form again. The driver holds each request, so it can stop this one. Chrome (since 134) announces
// which ones belong to such a step, for each frame, before it asks for them. If a service worker
// answers for the page, it sends the form in a request of its own: that one has only the address in
// common with the page's. So for a step to a form that is on its way, the address is kept too.
const FORMS = [
  [`eventsHelper.addEventListener(session2, "Fetch.requestPaused", this._onRequestPaused.bind(this, sessionInfo)),`, `
          eventsHelper.addEventListener(session2, "Page.frameStartedNavigating", (e) => {
            if (/^(historyDifferent|restore)/.test(e.navigationType)) (this._vbSteps ??= new Map()).set(e.loaderId, "");
          }),
          eventsHelper.addEventListener(session2, "Network.requestWillBeSent", (e) => {
            if (e.request.method === "POST" && this._vbSteps?.has(e.requestId)) this._vbSteps.set(e.requestId, e.request.url);
          }),
          eventsHelper.addEventListener(session2, "Network.responseReceived", (e) => this._vbSteps?.delete(e.requestId)),
          eventsHelper.addEventListener(session2, "Network.loadingFailed", (e) => this._vbSteps?.delete(e.requestId)),
          eventsHelper.addEventListener(session2, "Fetch.requestPaused", this._onRequestPaused.bind(this, sessionInfo)),`],
  ["if (this._alreadyTrackedNetworkIds.has(event.networkId)) return;", `
        if (this._alreadyTrackedNetworkIds.has(event.networkId)) return;
        const pages = this._page ? [this._page] : this._serviceWorker.browserContext.pages();
        if (event.request.method === "POST" && pages.some((page) => {
          const steps = page.delegate._networkManager._vbSteps;
          return steps?.size && (page.needsRequestInterception() || page.browserContext._harRecorders?.size)
            && (this._page ? steps.has(event.networkId) : [...steps.values()].includes(event.request.url));
        })) {
          sessionInfo.session._sendMayFail("Fetch.failRequest", { requestId: event.requestId, errorReason: "Failed" });
          return;
        }`],
];

// Only the driver needs these two settings. Chrome, and whatever it opens, gets back what
// the user had. A worker thread loads this file again, finds nothing, and carries on.
const given = process.env.VIBATCHIUM_DRIVER_GUARD;
if (given) {
  const [report, userOptions] = JSON.parse(given);
  delete process.env.VIBATCHIUM_DRIVER_GUARD;
  if (userOptions === null) delete process.env.NODE_OPTIONS;
  else process.env.NODE_OPTIONS = userOptions;

  const compile = Module.prototype._compile;
  Module.prototype._compile = function (content, filename, ...rest) {
    if (path.basename(filename) === "coreBundle.js") {
      // All edits of a change, or none. Gives what is wrong, or nothing.
      const change = (edits) => {
        const found = edits.map(([before]) => content.split(before).length - 1);
        if (found.some((n) => n !== 1)) return `found ${found.join(" and ")} times`;
        for (const [before, after] of edits) content = content.replace(before, () => after);
        return "";
      };
      const login = change(LOGIN), tabs = change(TABS), forms = change(FORMS);
      // r+ fills in the file Python made and never creates one. Failing to write must not
      // stop the driver: without an answer, only a proxy with a login is refused.
      try {
        // Exactly "ok" when all is well: a daemon of 0.24.0 that goes on after an update loads
        // this file too, and takes anything else for a no.
        const lines = [login || "ok", tabs && `tabs: ${tabs}`, forms && `forms: ${forms}`];
        fs.writeFileSync(report, lines.filter(Boolean).join("\n"), { flag: "r+" });
      } catch {}
    }
    return compile.call(this, content, filename, ...rest);
  };
}
