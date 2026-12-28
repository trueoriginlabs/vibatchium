// Loaded into Patchright's driver with `node --require`; see driver_guard.py.
//
// The driver puts a proxy's username and password in the slot meant for a website login,
// and answers every login prompt from that slot, a website's own included. This changes
// the two places that read it, as the file is loaded, so a website never gets them. A
// website login in a session without a proxy login works as before. Nothing on disk
// changes.
//
// A third change keeps the driver alive when a tab closes at once. It is on its own: the
// others don't need it, and it doesn't need them.
"use strict";
const fs = require("fs");
const Module = require("module");
const path = require("path");

const EDITS = [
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
const TAB_BEFORE = "this._networkManager.setRequestInterception(true);";
const TAB_AFTER = "this._networkManager.setRequestInterception(true).catch(() => {});";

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
      const found = EDITS.map(([before]) => content.split(before).length - 1);
      const ok = found.every((n) => n === 1);
      if (ok) for (const [before, after] of EDITS) content = content.replace(before, () => after);
      const tabs = content.split(TAB_BEFORE).length - 1;
      if (tabs === 1) content = content.replace(TAB_BEFORE, () => TAB_AFTER);
      // r+ fills in the file Python made and never creates one. Failing to write must not
      // stop the driver: without an answer, only a proxy with a login is refused.
      try {
        // Exactly "ok" when all is well: a daemon of 0.24.0 that goes on after an update loads
        // this file too, and takes anything else for a no.
        const answer = ok ? "ok" : `found ${found.join(" and ")} times`;
        fs.writeFileSync(report, answer + (tabs === 1 ? "" : `\nfound ${tabs} times`), { flag: "r+" });
      } catch {}
    }
    return compile.call(this, content, filename, ...rest);
  };
}
