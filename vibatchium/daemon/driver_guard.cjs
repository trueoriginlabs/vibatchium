// Loaded into Patchright's driver with `node --require`; see driver_guard.py.
//
// Changes a few lines of the driver as its file is loaded. Nothing on disk changes. Each change is
// on its own: if one of its lines isn't there exactly once, nothing of it is made, and the report
// has a line for it.
"use strict";
const fs = require("fs");
const Module = require("module");
const path = require("path");

const CHANGES = {};     // by name, as in MISSING in driver_guard.py: [the text now, the text instead]

// While a route is set, by `vb route` or by a plugin, the driver switches Chrome's cache off. If the
// tab then goes back to the answer to a form, Chrome doesn't say that it hasn't kept it: it sends the
// form again. The driver holds each request, so it can stop this one. Chrome (since 134) announces
// which ones belong to such a step, for each frame, before it asks for them. If a service worker
// answers for the page, it sends the form in a request of its own: that one has only the address in
// common with the page's. So for a step to a form that is on its way, the address is kept too.
CHANGES.forms = [
  [`eventsHelper.addEventListener(session, "Fetch.requestPaused", this._onRequestPaused.bind(this, sessionInfo)),`, `
          eventsHelper.addEventListener(session, "Page.frameStartedNavigating", (e) => {
            if (/^(historyDifferent|restore)/.test(e.navigationType)) (this._vbSteps ??= new Map()).set(e.loaderId, "");
          }),
          eventsHelper.addEventListener(session, "Network.requestWillBeSent", (e) => {
            if (e.request.method === "POST" && this._vbSteps?.has(e.requestId)) this._vbSteps.set(e.requestId, e.request.url);
          }),
          eventsHelper.addEventListener(session, "Network.responseReceived", (e) => this._vbSteps?.delete(e.requestId)),
          eventsHelper.addEventListener(session, "Network.loadingFailed", (e) => this._vbSteps?.delete(e.requestId)),
          eventsHelper.addEventListener(session, "Fetch.requestPaused", this._onRequestPaused.bind(this, sessionInfo)),`],
  ["_onRequestPaused(sessionInfo, event) {", `_onRequestPaused(sessionInfo, event) {
        const pages = this._page ? [this._page] : this._serviceWorker.browserContext.pages();
        if (event.networkId && event.request.method === "POST" && pages.some((page) => {
          const steps = page.delegate._networkManager._vbSteps;
          return steps?.size && (page.needsRequestInterception() || page.browserContext._harRecorders?.size)
            && (this._page ? steps.has(event.networkId) : [...steps.values()].includes(event.request.url));
        })) {
          sessionInfo.session._sendMayFail("Fetch.failRequest", { requestId: event.requestId, errorReason: "Failed" });
          return;
        }`],
];

// Behind a proxy with a login, Chrome asks the driver what to say to a website that wants a
// password. "Default" waits for a login box that nobody sees; "CancelAuth" gives the page its 401.
CHANGES.auth = [[`
        let response2 = "Default";
        const isProxy = event.authChallenge.source === "Proxy";`, `
        const isProxy = event.authChallenge.source === "Proxy";
        let response2 = !isProxy && this._proxyCredentials ? "CancelAuth" : "Default";`]];

// The crash of an iframe with a process of its own, such as an ad, counts as the crash of the
// page: the driver gives it up, for good, though it goes on in Chrome.
CHANGES.iframe = [[`
      _onTargetCrashed() {
        this._client._markAsCrashed();
        this._page._didCrash();`, `
      _onTargetCrashed() {
        this._client._markAsCrashed();
        if (this._isMainFrame()) this._page._didCrash();`]];

// When Chrome shows a kept page again, the driver gives its frames new numbers, but the elements
// have refs with the old ones: a click on such a ref fails, and a snapshot lacks what is in iframes.
// The place is in a string with single quotes.
CHANGES.refs = [["if (!ariaRef || ariaRef.role !== ariaNode.role ",
  "if (!ariaRef || !ariaRef.ref.startsWith(`${options.refPrefix || ``}e`) || ariaRef.role !== ariaNode.role "]];

// An open modal dialog can be used, also if it sits in a part of the page with the attribute `inert`:
// only its own attribute counts. The place is in a string, so its line breaks are written out.
const INERT = String.raw`if (e.hasAttribute("inert"))\n      return true;\n`;
CHANGES.inert = [[INERT, INERT + String.raw`    if (e.matches("dialog:modal"))\n      return false;\n`]];

// In a tab that something else has opened, such as an extension or another program, a request of an
// iframe can come before the driver knows the tab's frames. It then takes the iframe for the main
// frame, and every action in that tab waits until its limit (playwright#44977). The main frame has
// the number of the tab.
CHANGES.tabs = [["requestWillBeSentEvent.frameId && !this._page.frameManager.mainFrame()) {",
  "requestWillBeSentEvent.frameId === this._page.delegate._targetId && !this._page.frameManager.mainFrame()) {"]];

// A daemon of 0.25 or older that goes on after an update has the old Python side of the driver,
// which gives the time limit of a call in another place. Without a limit the first click on
// something that isn't there would never end, and the session would be blocked.
const MESSAGE = "const { id, guid, method: method2, params: params2, metadata } = message;";
const LIMITS = [[MESSAGE, MESSAGE + " if (metadata) metadata.timeout ??= params2?.timeout;"]];

// An error that nobody catches ends Node, and with the driver go the open pages of all sessions of
// the daemon. A page can bring that about, for example with iframes that jump quickly between two
// sites (playwright#44932). The driver is still good after it: write it down and go on.
const CAUGHT_PER_HOUR = 20;
let caught = 0, since = 0;

// What is left of a message has no addresses, logins, file names or quoted words of a page. All
// after a quote or a code like ECONNREFUSED goes, and each word with a dot, slash or the like in it,
// but not the name of a command as in "Protocol error (Page.navigate):".
const COMMAND = String.raw`(?<=Protocol error )\((?:Browser|DOM|Emulation|Fetch|Input|IO|Network|Page|Runtime|Security|Storage|Target)\.[a-zA-Z]{1,40}\):(?: |$)`;
const WORD = new RegExp(String.raw`(?<!\S)(?!${COMMAND})(?!net::ERR_\w+(?: |$))\S*[^\s.][.@/\\:=%?&#~]+[^\s.]\S*`, "g");
const plain = (message) => String(message).split(/[\r\n\u2028\u2029]/, 1)[0].slice(0, 500)
  .replace(/[\p{C}\p{Z}]+/gu, " ")
  .replace(/["'`“‘«].*/, "…")
  .replace(/\b(E[A-Z_]{3,}).*/, "$1 …")
  .replace(WORD, "…")
  .slice(0, 200).trim();

// Only places in the driver and in Node: a page's own error brings addresses of the page. The stack
// begins with the message, which may have lines that look like places.
const PLACE = /^ {4}at (?:((?:async |new )?[\w$.<>]{1,60}(?: \[as [\w$]{1,40}\])?) \()?(node:[a-z_]{1,30}(?:\/[a-z_]{1,30}){0,4}|[^()]{1,4096}):(\d{1,7}):\d{1,7}\)?$/;
function places(error, folder) {
  const stack = String(error?.stack), message = String(error?.message ?? ""), begin = stack.indexOf(message);
  if (begin < 0) return [];
  const found = [];
  for (const line of stack.slice(begin + message.length).slice(-5000).split("\n")) {
    const [, name, file, number] = PLACE.exec(line) ?? [];
    if (!file) continue;
    const ours = file.startsWith(folder + path.sep) && /^[\w.-]{1,60}$/.test(path.basename(file));
    if (!ours && !file.startsWith("node:")) continue;
    found.push(`at ${name ? name + " " : ""}(${ours ? path.basename(file) : file}:${number})`);
  }
  return found.slice(0, 4);
}

function writeDown(error, log) {
  const now = Date.now();
  if (now - since > 3600_000) [since, caught] = [now, 0];
  if (!log || ++caught > CAUGHT_PER_HOUR) return;
  try {
    const time = new Date(now - new Date(now).getTimezoneOffset() * 60_000).toISOString().slice(0, 23);
    const name = /^\w{1,40}$/.test(error?.name) ? error.name : "Error";
    const said = [`${name}: ${plain(error?.message ?? "")}`, ...places(error, path.dirname(process.mainModule.filename))];
    // By its name each time, so after a rotation of the log this is the new file.
    fs.appendFileSync(log, `${time.replace("T", " ").replace(".", ",")} vibatchium.driver ERROR `
      + `caught in the driver, which goes on: ${said.join(" | ")}\n`, { mode: 0o600 });
  } catch {}
}

// Only the driver needs these two settings. Chrome, and whatever it opens, gets back what
// the user had. A worker thread loads this file again, finds nothing, and carries on.
const given = process.env.VIBATCHIUM_DRIVER_GUARD;
if (given) {
  const [report, userOptions, isNew, log] = JSON.parse(given);
  delete process.env.VIBATCHIUM_DRIVER_GUARD;
  if (userOptions === null) delete process.env.NODE_OPTIONS;
  else process.env.NODE_OPTIONS = userOptions;

  // Not before the main script has been loaded: a driver that can't start has to end, or the
  // daemon would wait for it. A daemon of 0.25 or older doesn't say where its log is.
  setImmediate(() => process.on("uncaughtException", (error) => writeDown(error, log)));

  const compile = Module.prototype._compile;
  Module.prototype._compile = function (content, filename, ...rest) {
    if (path.basename(filename) === "coreBundle.js") {
      // A driver that keeps a proxy's login from websites has this name.
      const lines = [content.includes("_proxyCredentials") ? "ok" : "a driver from before 1.65"];
      // All edits of a change, or none.
      const change = (name, edits) => {
        const found = edits.map(([before]) => content.split(before).length - 1);
        if (found.some((n) => n !== 1)) lines.push(`${name}: found ${found.join(" and ")} times`);
        else for (const [before, after] of edits) content = content.replace(before, () => after);
      };
      for (const name in CHANGES) change(name, CHANGES[name]);
      if (!isNew) change("limits", LIMITS);
      // A daemon of 0.25 or older that goes on after an update doesn't give the third setting. It uses
      // a proxy with a login only if the first line is "ok", and 0.24.0 only if there is no other one.
      if (!isNew) lines.length = 1;
      // r+ fills in the file Python made and never creates one. Failing to write must not
      // stop the driver.
      try { fs.writeFileSync(report, lines.join("\n"), { flag: "r+" }); } catch {}
    }
    return compile.call(this, content, filename, ...rest);
  };
}
