# Changelog

All notable changes to vibatchium are documented here. Versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Until 1.0,
minor bumps may include breaking changes; we'll always call them out here.

## [0.28.1] — 2027-01-02

### fix: a very long page takes less memory

- The check for text that reads like instructions to an agent kept a number for each character of the page, in most texts
  several. For a page with 30 MB of text, `text` and `html` took the daemon to 1.5 GB for that time, and with
  too little memory that ended it, with all its sessions. Now it is about 250 MB, and about 500 MB with a single "é" in
  it. Other texts can take more than that, nearly all of them less than before. What the check finds is the same. It
  takes a few percent longer on ordinary pages, and up to about a quarter longer on texts such as long lists of codes.

### fix: `vb serve` takes `--caps lean` and `--caps full`

- Its help promises the names of `vb mcp --caps`, and these two ended in an error. `full` is the same as `all`: no limit,
  also none on files, which `vb mcp` keeps. The help of `vb serve` says so, and its start does too, unless
  you turn the token off.

## [0.28.0] — 2027-01-02

The commands that 0.27.0 announced are gone, and 72 tools are on by default instead of 86. `extract` keeps cards and
questions that are in buttons. Jobs without `XDG_RUNTIME_DIR` use the daemon that runs already. No security fixes.

**What may change for your scripts**

- **Jobs without `XDG_RUNTIME_DIR`**, such as most cron jobs, can share the daemon with everybody else now, with its
  sessions. `vb shutdown` in such a job ends it for everybody, and the settings of the daemon are those of whoever started
  it first. When that is so: "which running copy of vb a command uses", below.
- **After the update, restart the programs that were started before it and use vb**: MCP servers, `vb serve`, bots. Until
  then, one without `XDG_RUNTIME_DIR` has a daemon of its own in `~/.cache/vibatchium`, as before. New commands without the
  setting go to that one while it lives, also in the middle of a job.

### removed: commands that 0.27.0 announced

The old commands answer with one line that says what to use instead, and do nothing.

| Removed | Instead |
|-|-|
| `vb act "click Sign up"` | `vb click "@role:button[name=Sign up]"` |
| `vb act "fill Email with a@b.test"` | `vb fill "@role:textbox[name=Email]" a@b.test` |
| `vb act "select Texas in State"` | `vb select "@label:State" --label Texas` |
| `vb act "check I agree"`, `uncheck ...`, `hover ...` | `vb check "@label:I agree"`, `vb uncheck`, `vb hover` |
| `vb act "accept the cookies"` | `vb dismiss-banners --prefer accept` |
| `vb observe`, `vb observe-clear-cache` | `vb map`, then `vb click @e3` |
| `vb handle create`, `eval`, `list`, `dispose`, `clear` | one `vb eval`, such as `vb eval "document.querySelectorAll('p').length"` |
| `vb profile list`, `new`, `use`, `delete` | `vb session list`, `new`, `use`, `delete` |
| `vb research` | `vb read URL`, or `vb explore URL -o DIR` with a folder for each page |
| `vb skill ...`, `VIBATCHIUM_SKILLS=1` | the place where your agent keeps its own instructions |
| `vb start --backend nodriver` | `vb start` |
| `vb vision-click "the blue button"` | `vb screenshot -o page.png`, find it in the picture, `vb mouse click X Y` |
| `vb vision-type "the search box" TEXT` | the same, then `vb type :focus TEXT` |

- **`research` marked text that reads like instructions to an agent** in the files that it saved. `read` and `explore`
  report it, and `explore -o` now also in the first line of its file. To have the text itself marked, run
  `vb start` and then `vb safety set wrap` first, both without `--session`, or start the daemon with `VIBATCHIUM_DEFAULT_SAFETY=wrap`.
- **vb no longer asks a language model, and no longer needs a key for one.** The extra `llm` is gone, so `vibatchium[llm]`
  gives a warning of pip and installs the rest. vb doesn't read `ANTHROPIC_API_KEY` or `VIBATCHIUM_VISION_MAX_*_USD` any more.
- On a scaled screen, and after `vb start --scale 2`, a picture has more pixels than the page: divide X and Y by what
  `vb eval devicePixelRatio` gives.
- `vb type :focus TEXT` types into the field that you clicked. For a field in an iframe, run
  `vb frame --url PART_OF_ITS_ADDRESS` first, and `vb frame --clear` after it. In a shadow root, add `--index 1`. Nothing
  types a whole text into a canvas: `vb keys a` presses one key.
- `vb clean --apply` also removes `vision-spend.json`, which nothing reads any more.
- **Your skill notes are still there**, as Markdown files in `~/.config/vibatchium/skills`. `go` and `explore` no longer
  name them. What `vb setup` installs for your agent is something else, and stays. A `--caps` with `skills` in it still works.
- **There is one backend now, patchright.** In vb's own measurements nodriver scored the same. `--backend patchright` and
  `auto` still work and mean the same. The extra `nodriver` is gone as `llm` is, and so are `scale_ignored` and
  `browser_binary_ignored` in the answer of `start`: only nodriver ignored these settings.
- `vb --json session list` has objects with a `name` where `vb --json profile list` had names. `vb start --profile` stays.
- The groups of tools `agent` and `vision` are still there, `agent` with `expect` and `dismiss_banners`, `vision` with
  `screenshot`, `screenshot_annotate` and `pdf`.
- The profiles that `research` made are still there: `vb session delete research-1`, and so on.

### changed: 72 tools by default instead of 86

- `session_switch`, `wait_ref` and `set_log_verbs` aren't in the default tools any more, and not in the groups `session`,
  `nav` and `core`. `session_use` and `wait_selector` do the same as the first two, and the refusal says so. To have
  them, add the group `devtools`. On the command line nothing changes.
- With the removed commands, the list that a client without tool search loads on each turn went from 52.7 to 45.6 KB, and
  with `--caps full` from 145 tools and 88.2 KB to 123 and 77.2 KB.

### fix: `extract` keeps a part of the page that is in a button

- Pages put cards and the questions of an FAQ into buttons, and `extract` left all of them out. Now a button's text stays
  if a heading is in it or around it, or if it has more than 200 characters. Labels such as "Add to cart" are left out as
  before; `map_compact` lists them. `read` had this rule already, and both use the same code now.
- `read` and `extract` keep a form if it holds the page. They kept none if there was another one in a button that holds
  a part of the page, and `read` not if there was one in a hidden menu. A form in a button that is kept stays with it. A
  form that has all of its text in buttons is still left out.
- What vb decides by the amount of text, such as whether a form holds the page, goes by the text beside the buttons. In
  `read` a few cards in buttons could take the place of the order form next to them.
- A page with all of its text in buttons comes as its visible text, without headings and links, as before.
- `read` opens a browser for a page that has scripts and more text in its forms than outside of them: only a browser can
  say whether such a form is the page.
- `read` lost everything after a `<noscript>` with a tag in it that has no end tag, and after an `<svg>` without one.
- **A page with half a character in it**, which a script can write, made commands such as `text`, `title` and
  `explore -o` end with an error and no text. Now there is a `?` in its place.

### fix: which running copy of vb a command uses

- **Without `XDG_RUNTIME_DIR`**, as in most cron jobs, vb used a daemon of its own under `~/.cache/vibatchium`, beside the
  one that everybody else used. Both could want the same profile. Now it is `/run/user/UID` there too, if `HOME` is your
  own and a daemon runs there, or one can stay there: the system removes that folder at your last logout, unless
  `loginctl enable-linger` is on. Elsewhere, as in Docker and on a Mac, nothing changes.
  - Such a caller stays with a daemon in the old place until that ends, because its sessions are there. That can be one
    from before, or one that a job started while you weren't logged in.
  - Limit: if you then log in and start one, there are two until the one of the job ends.
  - A program that runs on while you log in or out, such as an MCP server, looks again where the daemon is.
  - A daemon that is started directly, as by a service with `python -m vibatchium.daemon.server`, is in `~/.cache` as
    before, unless `XDG_RUNTIME_DIR` is set for it.
- **If `XDG_RUNTIME_DIR` names a folder that isn't there**, such as that of a `vb show` window that is closed, commands
  say so and start nothing. They used to start a second daemon without a word. Only for `/run/user/UID` itself it is as
  before, because that is missing after `su`, in WSL and in containers. `vb show` in the shell of a window opens the next
  one beside it.
- **If a profile is open elsewhere**, the error says where: in a `vb show` window, in another daemon or in a browser that
  vb didn't start. For the first two it has the commands to go on there or to close it. Of a browser from before 0.28
  it may only say that it isn't known which daemon has it. On a Mac it says only that the profile is open.

### fix: one daemon no longer pauses the pages or ends the browser of another

- vb pauses the pages of a session that nobody has used for 90 seconds. It found them by their profile only. If the browser
  of such a session had ended, and a second daemon had opened the same profile, for example with `vb show`, the first one
  paused the pages of the second again and again. Its commands then got no answer from the page. Now a daemon pauses only
  pages of browsers that it started itself.
- If a browser doesn't close when its session does, vb ends it. It took whichever browser had the profile open, so it
  could end that of a second daemon. Now it ends only one that it started itself. If it can't tell, it leaves the browser
  alone and writes its process number to the log. On a Mac it can never tell, so there a browser that doesn't close with
  its session is left running.

## [0.27.0] — 2026-12-31

Security: two smaller holes, in the live view and in `verify_url`. If you use the live view, update.

New is `vb read`: a public page as Markdown, without a session, and without a browser if that does. A click in an
iframe that isn't drawn yet is no longer lost. Commands that 0.28.0 is to remove say so, and what to use instead.

**What may change for your scripts**

- 100.64.0.0/10 counts as private for `fetch` and for the proxy of `search`: VPNs between a user's own machines use it.
- A click in an iframe of another site takes some hundredths of a second longer. If the iframe isn't drawn in time, it is an
  error, which says that nothing was done. It used to be a success, and the click was lost.
- An answer can begin with `going_away`: a notice that 0.28.0 is to remove what was used. The command line prints it on
  stderr instead.
- On a terminal, control codes in what a page says become spaces. Pipes, files and JSON get what they got before.
- `vb mcp` with `--caps full` has 145 tools instead of 144.

### feat: `vb read`

- **`vb read URL`** prints one public page as Markdown. It asks as nobody in particular: no cookies, no login, no data,
  no session. First a plain request. If that is refused, or has little text, a throwaway browser opens the page. What
  else matters goes to stderr: which way it was, the status, the final address, and whether text is missing.
- Limit: without a browser, a site may send less than a person sees, and `read` can't know that. If you need everything,
  use `vb explore`. `scripts_ran: false` means that parts of the page may be missing, prices and lists above all.
- What stands in menus, headers, footers and short buttons is left out and counted (`more_text`). `read` takes 5 MB
  of a page at most.
- A page made of frames (`<frameset>`) is read as its frames, in a browser. If one is refused, or is still loading, the
  answer says so (`incomplete`); if none has given any text yet, it is an error.
- The text of iframes isn't in it, and `explore` doesn't have it either. That of web components can be missing.
- `--timeout-ms` is for the plain request and for reading what came. If a site sends nothing of a page for 10 seconds,
  the browser takes over. It gets 45 seconds more than `--timeout-ms`, after up to 60 seconds of waiting for a place.
- If the session that other commands would use has a proxy, `read` stops and asks for one, because the site would see
  your own address. Of a browser that you attached vb doesn't know that, so there it goes ahead. A proxy that is set
  in the environment isn't used, as with `fetch` and `search`.
- Private addresses are refused, at redirects and in frames too. `fetch` and `search` are as before: they check only
  the address that you give, not where it redirects to. Limits: with `--proxy` the proxy decides where a name
  leads. In the browser, the images, stylesheets, scripts and other things that a page asks for aren't checked, so a
  page can send requests into your local network that way. Chrome looks up a name again by itself. And a service in
  your network that lets every website read it can be read by the scripts of such a page, which can put what they
  got into their own text.
- **`vb mcp --caps read`** is a set for an agent that should only look: `read`, and a `status` that says the version. It is
  no barrier for an agent that also has a shell, and opening an address can already change something at a site.

### fix: clicks in an iframe that isn't drawn yet

- Until Chrome has drawn an iframe of another site for the first time, it gives the mouse to the page around it. **Before,**
  `click`, `dblclick`, `hover` and `mouse` said that it was done, and nothing had happened. Payment fields and consent
  banners are often such iframes. **Now** vb waits until the iframe gets the mouse, within the limit of the command. `check`,
  `uncheck`, `dismiss-banners` and dropdowns that a page made itself do the same.
- Limits: if the page around the iframe keeps the move to itself, or the iframe is in a closed web component, vb can't
  tell, and the click goes ahead as before. Clicks by a person in the live view don't wait. `mouse click` on an iframe whose
  script hangs from the start is an error after 30 s, and on one that has crashed it still says that it was done.
- A target that fills its iframe and, while the mouse is on it, never holds still or gets covered, ends in an error that
  says so, and nothing is pressed. `mouse click X Y` presses there without that check.

### Going in 0.28.0

These commands work as before, and say once per session what to use instead: `act`, `observe`, the vision commands,
JavaScript handles (`vb handle`), skill notes (`vb skill`), the `profile` commands, `vb research` and the nodriver
backend. `research` and `observe-clear-cache` say it on each call. If you need one, say so at <https://github.com/trueoriginlabs/vibatchium/issues>. AGENTS.md has a
table with what to use instead.

- `vb session list`, `new`, `use` and `delete` do what the `profile` commands do. One difference: with `--json`,
  `profile list` has names, and `session list` has objects with a `name`.
- What `vb setup` writes for agents, the list of MCP tools and the advice at a bot wall no longer recommend them.
- Limits: agents that share a session hear it once between them, and a script that throws stderr away doesn't hear it.

### security: two smaller holes in the live view and `verify_url`

- **Live view:** the page with the list of sessions showed names and addresses in a way that could run a script hidden in
  them, with the rights of that page. It concerns you if you use the live view and open that list while a session is
  at an address that somebody else has prepared. A web page couldn't bring this about by itself in our tests. Now they
  are shown as text, also on the page of a single session.
- **`verify_url`** with `check_http` also took addresses of local files. It never gave their content, but said whether
  such a file exists. Now it takes http and https only.

### fix: `vb setup` and the files it writes to

- `vb setup` and `vb update` replace exactly what stands between vb's two marks in a file such as `CLAUDE.md`, and keep
  all the rest and the permissions. If a mark is missing, doubled or in the wrong order, they say so and leave the
  file alone.
- **Before,** text of your own between the marks was lost without a word. **Now** vb keeps a copy of the old block and says
  where. If your own text outside of the block still names a command that is going, vb says so if it
  recognizes it, and doesn't touch it.
- `vb update` also shows these notes. It used to show only the one about `--caps`.
- A file that you made read-only is left as it is.

### fix: sessions and browsers that stand still

- `session close` on a browser that stands still no longer holds up the other sessions. It could take 13 seconds.
- `session close` ends a browser that `session new` had started ahead. It used to go on running.
- `start` no longer takes over a browser that was started ahead and stands still.
- If a page doesn't answer after vb has told Chrome to end its script, vb tries once more.
- `select` has a time limit on the command line (`--timeout`) and over MCP (`timeout_ms`), as in the SDK.
- `html` and `extract` say what they were waiting for when they run out of time.
- A limit that was there before: two separate vb daemons don't know of each other's starts. If one deletes a profile in
  the first moment (we measured 20 to 50 ms) in which the other is starting a browser on it, the profile is deleted,
  logins included.

### docs

- The README says how to use Brave as the browser of a session, and that the answers of `fetch` and `search` are scanned
  for hidden instructions, with what the scan misses.

### fix: smaller ones

- `extract` on a page with very many lists in lists no longer takes gigabytes of memory. From the 32nd level on, a list
  isn't indented any further.
- `read` and `extract` end when a page has given 10 million characters of Markdown, and say so (`parse_failed`). A small
  page could become a huge text.
- `extract` leaves out what a page holds for browsers without frames (`<noframes>`). No browser shows it.
- `vb serve` and `vb mcp` with a terminal as their output write to it as they are.
- `start` right after `session close` waits for the browser that is still ending. It could be an error.

## [0.26.0] — 2026-12-31

vb runs on a newer browser driver. An error that nobody catches in the driver no longer ends all sessions, and a
page whose iframe has crashed can be used as before. A Chrome that hangs or ends while it starts no longer holds up
other sessions, `go` gets away from a page whose script never ends, and `reload` doesn't send a form again. A tab
that has loaded very much no longer slows down the others.

**What may change for your scripts**

- `wait fn` no longer sees the variables of the page's own scripts, such as `window.appReady`. Then it is an error
  at its limit, or at once if the expression fails, as `app.ready` does without `app`. It is where `eval` has
  always been. Wait for something on the page, or for its title or address. Or use the new option `--in-page`
  (`in_page: true` over MCP and in the SDK): then it runs among the page's own scripts. It sees their variables,
  and the page can notice it.
- For plugins that call the driver themselves: many of its functions no longer see the variables of the page's own
  scripts. Among them are `wait_for_function`, `eval_on_selector`, a locator's `evaluate` and `evaluate_handle`, and
  `evaluate` on an element from `element_handle()` or `wait_for_selector()`. With `isolated_context=False` they do, as
  before.
- `eval` is no longer a user's gesture. So Chrome blocks windows, file dialogs and full screen in it, and also
  `audio.play()`, a running `AudioContext`, `navigator.clipboard.writeText()`, `document.execCommand('copy')` and
  `showPicker()`. They work in an `eval` right after a `click`, `press` or `keys` on that page, but not after Escape.
- Refs can have a prefix, `@f2e7`, also outside of iframes: from the second page of a tab on. A script that looks
  for `@e` and a number has to allow for it. `map` has the address of an iframe in a line of its own.
- `map` and `map_compact` show `[required]` at a field that has to be filled in.
- Without a proxy, a site that is embedded in another one no longer finds the localStorage and IndexedDB that it
  filled on its own pages. Cookies work as before. With a proxy it was already like that. Chrome does that by
  default.
- `fill` and `select` wait while the target is in a part of the page with the attribute `inert`, and fail if it stays
  like that. They used to go through. The error says why. An open modal dialog in such a part can be used.
- Sites are asked for `/favicon.ico`, as by any Chrome.
- `vb explore` takes a picture only if the page has no usable text or is a bot check. `--screenshot` always takes one,
  also with `-o` and `--inline-screenshot`. The pictures that `vb explore` puts into its own folder are deleted by the
  first `vb explore` after a day. Those of `-o` stay.
- `wait url` waits until the text of the page holds still, like `go`, and no longer until all of the page has loaded.
  So it is faster if a picture is slow or never comes, and slower on light pages: about 1.6 s on one that is already
  there.
- `go`, `back`, `forward` and `reload` end a script of the page if the page hasn't answered for 3 s, also one that would
  have come to its end by itself. So does `explore` with the name of a session other than `default`. `page_events` says
  so. The other commands end none.
- `reload` is an error on a page that was the answer to a form.
- `press` is an error on a field that can't be used, because it is in an `inert` part or behind an open modal dialog.
  `select` keeps `timeout_ms`: it used to wait 30 s whatever that said.
- A second `start` for a session that is just starting is an error, and a start gives up after about 90 s, or
  100 s if it had to wait for its turn. It used to be 180 s. A `go` waits for the start and uses the session.
- `start --profile` with a profile that another session has open, or is about to open, is an error at once, and
  `vb --json session list` says who has it (`in_use_by`). The settings of a profile, such as `gpu set` and `proxy set`,
  can't be changed while a session starts on it. A start that vb refuses at once no longer changes them either: it looks
  first at what it can know before. One that fails later has saved them, for example if Chrome doesn't come up.
- In `route add` and `wait url`, the pattern `{https://one.example,https://two.example}/**` no longer matches the second
  site, and `route add` gives no error. It is a fault in the new driver. `https://{one,two}.example/**` and
  `{https://one.example/**,https://two.example/**}` match both.
- `go` and the other commands that open an address refuse one that begins with `//`. Chrome couldn't open it.
- `vb logs --errors-only` shows only errors that vb didn't expect. It goes by the level of a line, not by its words:
  `net::ERR_SSL_PROTOCOL_ERROR` in a warning isn't one. A refusal, a time limit or an address that can't be
  reached is one line in the log now, a warning without a traceback.
- With `safety set wrap` or `redact`, the titles in the answers of `go`, `back`, `forward` and some others, and errors
  that quote the page, are treated like its text.
- Profiles that nobody has used for 14 days lose their Chrome caches. See below.

### feat: Patchright 1.66.1

- **A tab that has loaded very much** slowed down all sessions, each time it loaded many things at once. After 20,000
  requests, a small command in another session took 0.1 to 0.2 s meanwhile, and up to 1 s. **Now** it is about 5 ms,
  however old the tab is. The driver also takes less memory: 260 MB instead of 415 to 460 in that test.
- **When an iframe crashes,** such as an ad, the page goes on: what was typed is there, and commands that wait go on
  waiting. **Before,** the tab couldn't wait for an element any more, and `reload` and `content` ended with an
  error. A command about the crashed frame itself still is an error.
- **An error in the driver that nobody catches** ended the driver, and with it the open pages of all sessions.
  **Now** the driver goes on, and the daemon's log has a line with `caught in the driver`. It names the error and
  the place in the driver, without addresses. There are at most 20 such lines an hour for each driver.
- The driver itself now keeps a proxy's login from websites, so vb no longer changes it for that, and a proxy with a
  login is never refused because of it.
- A driver that closes its connection and hangs is ended. Every command would have waited for it.
- The driver brings Node.js 26 instead of 24.
- WebGL stays as it was, also with `gpu`.

### fix: after `attach`, `back` to a page that Chrome has kept

- This replaces the limit in the section of 0.25.1 below. Such a page used to lack its iframes, and `wait load` and
  `wait url` ran into their limit. **Now** it is there as it was, with its iframes, and the refs of a new `map` work.
  `status` is null.
- Limit: iframes that the page adds while it comes back, as pages with ads do, can be missing until it is loaded
  again, and on such pages the two waits still ran into their limit now and then. That is why the Chrome that vb
  starts still keeps no pages.

### fix: a page doesn't notice what vb reads

- What vb reads on a page and does there runs apart from the page's own scripts. A test checks this for the
  commands that read or act, in the page, in frames of the same and of another site, and in closed web components.
- Limits: the `vision` commands aren't in the test. It is about the page's own functions, not about other signs by
  which a site may recognize an automated browser.

### fix: `upload --next` on a busy page

- **Before,** in earlier versions too, if the page was busy when `upload --next` was armed, Chrome could open its own
  dialog at the click, and nothing was uploaded, though vb said that it was intercepting. **Now** `upload --next`
  waits until Chrome has confirmed it, and its `--timeout` begins then. If the page stays busy for 10 s, it is an
  error, and nothing is armed. An iframe that hangs, such as an ad, doesn't stop it: the answer has a `warning`.
- Limit: the end of the interception isn't waited for, so on a busy page a dialog right after an upload can be lost.

### fix: `gpu` on a Wayland desktop

- If the daemon had been started from a Wayland desktop, a headless session with `gpu` didn't reach the graphics
  card, in earlier versions too. **Now** it does.

### fix: `vb update` and extras

- `vb update` with pip or in a uv environment left the packages of extras like `[all]` as old as they were. It
  names the extras now of which every package is installed. pip then renews those that are too old for vb.
- That begins with the next update: the one to this version still runs the old command.
- After a `git pull` that needs a newer Patchright, the daemon doesn't start, and the error has the command that
  installs it. `vb update` runs it.

### fix: a page whose script never ends

- **Before,** `go` to another page failed after 60 s, each time, and `click` said that nothing matched, for a button
  that was there. **Now** `go`, `back`, `forward` and `reload` end the script if the page hasn't answered for 3 s,
  and go on. The history and the storage of the tab stay. If the page hangs again at once, `go` closes the tab and
  loads in a new one, and `page_events` says so (`tab_replaced`); the other three are an error then. This replaces what
  the section of 0.25.1 below says about a page that hangs during a step.
- Nothing is ended if vb can know that the tab stays on its page: `go` to another part of the same page is an error if
  that page is silent, and so is `back` without a page to go to. After a download, an empty answer or a refused `reload`
  the tab stays too, but nobody can know that before. Then the error says that a script was ended, or that the tab's
  loading was stopped, and so does `page_events` in the next answer (`script_ended`, `load_stopped`).
- `explore` with the name of a session other than `default` does the same as `go`. Other commands never end a script,
  because it can be a check of the site at work. They end about at their time limit, and the error says that a script
  keeps the page busy, and that `go` gets away from it.
- Limits: `go` can take some seconds longer than its time limit if it has to get away from such a page first. A page that
  hangs while it is being left, or that shows one dialog after another without end, can still hold `go` up.

### fix: a Chrome that hangs or ends while it starts

- While a Chrome started or hung, `session list`, `start`, `explore` and closing had to wait, for all sessions.
  **Now** they don't, and nor do they for an `attach` to an address that doesn't answer. Two new sessions start at a
  time; others wait for their turn. `session list` has `starting`, and closing such a session ends its start.
- If a Chrome ended at the wrong moment of its start, `start` waited for up to 180 s. **Now** it is an error about 2 s
  later, and the next one can start. If no Chrome has appeared within 20 s, the error says so.
- If a Chrome that vb had started ahead stood still, deleting its session, starting another one on its profile and
  ending the daemon had to wait for it without a limit, and with the first all sessions. **Now** vb ends such a Chrome
  after 10 s, as it does with that of an open session.
- If a session was closed while `go` started its crashed Chrome again, its profile counted as free: another session
  could open it, and deleting it didn't last. If the daemon ended just then, that Chrome could stay. **Now** the profile
  is in use until that Chrome has gone, and it goes with the daemon.
- `start --ephemeral` left its profile folder if its Chrome ended at once. **Now** it doesn't, unless a proxy is set
  there: without it the next try would show the real address. With the folder go the settings that were made for this
  name before: `geo`, `gpu`, `persona`, `--scale` and `--browser-binary`.
- Limits: if the driver is killed just while a Chrome hangs at its start, that Chrome stays. With `--backend nodriver`
  and on systems without `/proc` vb doesn't see that a Chrome has ended. One of `nodriver` can stay if its start fails.

### fix: `reload` sends no form again

- **Before,** `reload` on the answer to a form sent the form once more, without a word: a second order. **Now** it is
  an error, and the tab stays on the page. `go` with the address opens the page without sending. It holds with a `route`
  rule, a proxy with a login, after `attach`, and with a service worker. The advice of 0.25.1 below against `reload`
  on such a page is no longer needed.
- Limits: only vb's own `reload` is stopped, not one by the page's script or by a person. Chrome before 134
  (`--browser-binary`) sends the form as before. If a service worker is registered for the page, its scripts can hear
  `beforeunload` twice.

### fix: other waits

- **A font that never loads** cost a picture: an error after 30 s. **Now** vb waits at most 3 s for fonts.
- **`wait url`** was an error after 30 s if the address was right but something on the page never loaded.
- **A picture of a page with an iframe that hangs** still is an error after 30 s, but the error says what is wrong.
- **Very long names or odd text on a page** could hold up the other sessions for seconds, in two places: the error of a
  command such as `click` that ran into its time limit, and the scan of what `html` gives. **Now** neither does.
- **`map` and `map_compact`** waited 30 s for an iframe of another site whose script hangs, such as an ad, and left
  it out without a word. **Now** it is 5 s, and the answer has `iframe_missing`.

### fix: answers that look right and aren't

- Kasada's check page can have status 200, and `go` and `explore` reported it like a page. **Now** it is `blocked`, with
  `walled: "kasada"`. vb doesn't get past it, and the advice says so.
- If a click opened a list that doesn't have the option, `select` says so at its time limit.
- A command for a session that is just starting said that there is no such session. It says that it is starting.
- `explore` with the name of a session other than `default` said nothing of a dialog, a new tab or a download. **Now**
  it has `page_events`, like the other commands. Otherwise it still has none.

### fix: no login or key in errors on the command line

- An address in an error on stderr has only its site and its path. A login in it and what follows `?` or `#` are left
  out. The error for an unexpected extra argument doesn't repeat the argument, which can be a part of a password.
- A password can have a `/`, `?` or `#` in it, and then nobody can tell where it ends. So if there is a `:` before the
  first of them, vb takes all up to the last `@` for the login, here and in the log. That can hide too much:
  `http://localhost:3000/@me` is shown as `http://***@me`. The command in the message of `vb login --check` says
  `--url URL` then.
- Limits: a key in the path of an address stays, and so can a part of a login that has a space in it. Over MCP and the
  SDK, an error of the browser driver has the whole address, and so has the daemon's log if the error is one that vb
  didn't expect, but without a login.

### feat: unused profiles take less room

- Profiles that nobody has used for 14 days lose the caches that Chrome builds again, often most of their size.
  Logins, site data, settings and history stay. The daemon does it at most once a day. `vb clean` shows it as `unused`
  and does it with `--apply`; `--no-profile-caches` leaves it out there, and `--older-than` sets another age.
- A profile in use keeps them, also if it is open in a `vb login` window or in another daemon. An isolated daemon
  doesn't do it by itself.
- `vb clean` and `session prune --older-than` leave a profile alone that `vb show` or `vb login` is just opening.
- Limit: a daemon doesn't know of a Chrome that another daemon is just starting, except by `vb show` and `vb login`.

### fix: a shorter list of MCP tools

- What holds for `session` and `lease` at every tool stands once in the server's instructions. The list is about 28%
  shorter, by default and with all tools.

**Limits**

- A daemon of 0.25 or older goes on after the update, and starts the new driver when it next needs one. The
  commands for agents worked like that in our test, but it writes no line for an error caught in the driver. `vb
  shutdown` ends it.
- If such an error hits a command that is under way, that command may wait until its time limit.
- If a website asks for a password, `fetch` in the page gets its 401 at once behind a proxy with a login, as before.
  Without a proxy such a request gets no answer, as before too.

## [0.25.1] — 2026-12-30

`back` and `forward` took 16 s on most pages and left the tab half broken. Now it is 1 to 2 s on most pages, and
they say so when there is nothing to go to.

**What may change for your scripts**

- `back` and `forward` can fail. They used to report success if the tab had no such page, if the page didn't load,
  or if it was the answer to a form that Chrome hadn't kept.
- Another page is loaded again instead of shown from memory. What its scripts held is gone, and so is text in
  fields with `autocomplete=off`. Its scripts run again: a page that sends something by itself when it loads
  sends it again.
- They wait up to 30 s for the server. Then it is an error, and the tab stays on its page; what that page was
  still loading is stopped too. If the server has answered by then, vb waits up to 5 s more for the other page. If
  a script of the old page still holds it up after that, the error says that the tab may still move. The limit used
  to be 15 s, without a word. `timeout_ms` over the SDK sets another one, as before. `wait_until` isn't read any more.

### fix: `back` and `forward` take seconds, and the tab works afterwards

- **Before,** Chrome showed the page from its memory, and the driver waited for a "loaded" that never came: 16 s.
  Afterwards `wait load` and `wait url` ran into their limit, and the page's iframes were missing in `frames`
  and `map`. **Now** the Chrome that vb starts keeps no pages for that. A step takes 1 to 2 s on most pages, and
  took up to 7 s on heavy ones.
- It saves memory too: a tab that had visited eight sites held 354 MB instead of 700 (one measurement each).
- A site sees what it sees in any Chrome that has thrown the page out to save memory, not that this is off.

### fix: `back` and `forward` say what happened

- They answer like `go`, with `title`, `status`, and `blocked` if the page is refused now. `status` is null for a
  step within a page.
- No earlier or later page is an error at once. The tab and the refs of the last `map` stay as they are. If more
  tabs are open, the error points to `pages`: a link may have opened a new one.
- If the page was the answer to a form and Chrome hasn't kept it, the error warns against `reload`, which would
  send the form again. The step itself doesn't send it. But a page that sends its form by script when it loads
  sends it again.
- **While a `route` rule was on,** a step to such a page did send the form again and reported success, because
  Chrome's cache is off then. **Now** it doesn't, and gives the same error as without a rule. Nor is a
  form sent again in an iframe, with a route that a plugin has set, through a page's own link with
  `history.back()`, or if a service worker answers for the page.
- If the page asks before it is left and vb was told to answer no, it is an error at once.
- If a script of the page on the tab hangs, the step waits for it. If it still hangs at the limit, it is an error, and
  the tab stays: `go` to another site leaves such a page.
- A step that only moves an iframe took 16 s. It takes 1 to 2 s, and is an error if the iframe doesn't load.

**Limits**

- After `attach`, Chrome keeps its pages: that can't be changed while it runs. `back` to such a page takes
  seconds too, but its iframes are missing, and `wait load` and `wait url` run into their limit until the page
  is loaded again, for example with `reload`. `status` is null then. The nodriver backend doesn't
  have that setting either.
- If the server has begun to answer and the page isn't complete within the limit, it is no error: the tab is on
  that page, and the answer has `still_rendering: true`.
- With a Chrome older than 134 (`--browser-binary`), two things don't hold: with a `route` rule on, a form can still be
  sent again, and if an iframe moves while another one loads, such as an ad, the answer can come too early.

## [0.25.0] — 2026-12-29

vb reported things as done, right or finished that weren't. This release is about that.

**What may change for your scripts**

- `type` and `press` can refuse, if the keys would go to something else than the target. For a field that is
  hidden, disabled or, for `type`, read-only they first wait 5 s.
- `expect` waits for text and address, up to `timeout_ms` (10 s). `text --settle` after a click can take
  longer, up to its 5 s.
- A click whose new page is slow is a success with `still_loading: true`, not an error.
- Any answer of a session command can have `page_events`. The command line writes lines that start with
  `vb: ` to stderr.
- `search` no longer goes on to Bing when DuckDuckGo refuses, but to DuckDuckGo in a browser of its own. With
  `--json` and `--urls`, too, `vb search` exits with 1 if no engine gave an answer.
- `extract` can have more text than before, for example on a page that sits inside a form.
- SDK: a lost connection used to be a JSON error. Now it is `client.NoAnswer`, and so is the time limit. It is a
  `DaemonError` and still a `TimeoutError`.

### fix: a click happens once, and not at all if nobody waits for it any more

- **Before,** a click that waited for its button went on when its client was killed, cancelled or out of time. It
  went out seconds later, and the retry made two orders. **Now** `click`, `dblclick`, `fill`, `type`, `press`,
  `check` and `uncheck` are called off if the client goes while they wait for their element, and so is a
  session command whose client goes before its turn.
- If a `click`, `dblclick`, `type`, `press` or `keys` went out although its client had gone, the same command is
  refused once, for 2 minutes: `not done again`. Look at the page. The next repetition is done, and so is one
  after another command of that session, except `explore`.
- `click --auto-dismiss-banners` clicked twice if the new page was slow. It no longer does.
- If the page didn't even confirm the click, the error says that it may have gone out. No answer from vb in
  time is an error in one line. The client waits at least 30 s longer than the command's own `--timeout`.
- `eval "new Date()"` ended the connection without an answer. It gives the date as text.
- Limits: a click that waits for something covering its button can't be called off, only kept from being
  repeated. In the last second of the time limit Playwright does the waiting, so `click`, `dblclick`, `fill`,
  `check` and `uncheck` can't be called off then. `hover`, `select` and `upload` go on without their client.
  They and all others that aren't named above, such as `mouse` and `act`, aren't kept from being repeated. A
  retry that names the element differently is another command. REST clients that hang up aren't noticed, nor is
  an MCP client that gives up without a cancel. All this was tried on Linux only.

### fix: keys go to the element that was named

- **Before,** `type` on a label, a plain box or a disabled field reported success, and the text went to whatever
  had the keyboard: 7 typed at a note made 100 in "Amount" 7100. `press Enter` on plain text could send a
  form. **Now** both look where the keyboard is before the first key, and refuse with the name of what has it.
- `type` works on the field itself, its label, text inside the label (`@text:Email`, new), and a box or web component whose
  field has the keyboard. It refuses a read-only field. `press` also reaches the page itself (`press body
  Escape`), and through any element that isn't a form control if nothing has the keyboard (`press canvas ArrowLeft`).
- Limit: if a field passes the keyboard on to one outside of it, such as a search box that opens a panel, `type`
  on it refuses, although that text used to land in the panel. The error names the field that has it: type there.

### fix: a read after an input sees its result, or says that it isn't finished

- **Before,** `text --settle` gave the text from before the click if the server took longer than about a second.
  **Now** it waits for what the page has asked its server since the last input on that tab, and says
  `still_rendering: true` if that takes over 5 s. Other reads don't wait, but have the same flag while such an
  answer is open, for its first 10 s. After an input that leads to another page it is as after `go`.
- `expect` repeats its checks of text and address until they hold or the time is over, and takes the first match
  of its target. A page that doesn't tell its title no longer counts as "not walled".
- A complete page with 100 characters or fewer cost 5 s and the flag. It counts as finished after about 1.5 s if
  it has no scripts or shows a form field, and no request is open.
- A page that was too busy to answer no longer counts as quiet, so it can have the flag where it had none.
- vb no longer keeps something in memory for every request after `go` (about 67 MB in 4,800 requests here).
- Limits: a page that changes by script, without loading another one, and holds a request open, such as a video,
  an ad or its own statistics, costs the 5 s and the flag. Requests from inside an iframe of another site
  aren't seen, nor are answers over a WebSocket, an event stream or a worker.

### feat: the answer says what else happened

- `page_events`, first in the answer: a dialog with its text and vb's answer to it, a new tab with its address, a
  download with its number. Up to 20 are kept until a session command succeeds. `download list` and
  `download save` work without `download arm`.
- A click that opens a tab ends when the session is on that tab and it has an address. Before, `url` and `text`
  could answer for the old page. After 10 s it ends without the address (`still_loading: true` in the event).
- `click --accept-dialog` (MCP `accept_dialog`) says yes to the first question that the page asks during the click.
  Without it, and without `vb dialog accept`, the answer is no, as before. Limits: a question that comes only
  after an answer of the server gets a no. While something covers the button, any question gets the yes.
- `click` and `press` give the new `url` if the address changed, and `refused_fields` with the browser's reasons if
  it refused fields of the form.
- `vb go`, `vb text`, `vb click` and others print one value, as before. What else matters goes to stderr, one line
  each: a refusal by the site, still loading, dialogs, new tabs, downloads, refused fields, a new address, text
  that reads like instructions to an agent, lost tables, cut-off text. The new address and that of a tab are there without
  a login and without what follows `?` or `#`, and the commands in an `advice` have `URL` in place of an address
  with one of these. With `--json`, and in commands that print their whole answer, it is
  in the answer instead.
- What a page puts into an error can't look like a line of vb's own on stderr, and `page_events` and
  `refused_fields` go through the prompt-injection scan.
- The question whether to leave a page isn't reported as long as vb answers it with yes, as it does by default.
- After `attach` only dialogs of the active tab are reported. After `attach` and with the nodriver backend,
  downloads are recorded only after `download arm`, and a new tab can be missing until the next answer.
- A `go` that starts the session itself no longer reports success if the page crashes while it settles.

### fix: a tab that closes at once no longer ends all sessions

- A download link with `target=_blank` could end the browser driver that all sessions of a daemon share, so all
  their open pages were gone (25 times in 568 clicks here). It no longer does. The cause is in Patchright
  1.61.2.

### fix: `search` doesn't give out results that have nothing to do with the query

- **Before,** when DuckDuckGo refused our light request, as it does after some queries, vb asked Bing, which mostly
  answered with pages about something else, and vb said `ok: true`. **Now** the last step is DuckDuckGo's page in
  a throwaway browser. It uses the places that `explore` uses, waits up to 20 s for one, and costs a browser
  start. On a machine without Chrome it installs that first, as `explore` does (`VIBATCHIUM_AUTO_INSTALL=0`
  turns this off). It always goes out directly, so there is no such step with `--proxy`. Bing is there as `--engine bing`.
- `match` is the share of the query's words found in title, snippet or address, over the best three results. Of
  a long query, 12 words are enough. Bing's results are left out below 0.6 (`ok: false`, `reason: "unrelated"`).
  DuckDuckGo's are always given, below 0.34 with a `hint`. Limit: it compares words, so good results in other
  words or another language match badly.
- `did_you_mean` is what DuckDuckGo has searched for as well, if it takes the query for misspelled. `match` then
  counts for the better of the two.
- DuckDuckGo gives no answer to a query of more than 500 characters (fewer in scripts other than Latin). vb
  doesn't send it, and says `reason: "query_too_long"`.
- `no_matches` is there only if DuckDuckGo's page says so itself. A page that vb can't read counts as declined.
  Limit: vb doesn't recognise Bing's page for "no results".
- `vb search --urls` and `--json` exit with 1 too if there is no answer. That there are no matches is an answer: 0.
- A broken result page can no longer block the daemon for a minute or more.

### fix: `extract` loses less text, and says what is missing

- Lost before, there now: what follows an `<embed>` or an `<img alt>` without a value, the headline in the
  `<header>` of an article, main or section, and the text of a page that sits inside a form. A form stays if
  there is more text in forms than outside, it can be seen, and it holds the main heading or there is little else.
  For the others `forms_hint` says how much text they have.
- A picture that is written into the page as `data:` is its alt text, not its data, or `[image](address)` if it is
  all that a link has.
- `plain_text: true`: the Markdown had no text, or the HTML parser failed (`parse_failed: true`), so the visible text
  of the page follows it. `more_text: N`: the Markdown is short, and the page shows N more characters, mostly in
  menus. The command line says both on stderr.
- On 36 real pages no word and no address was lost, and 11 got longer. Limit: what a site puts into the header
  of its main part comes along too, such as a list of languages.

### fix: two screenshots in the same second have two names

- `vb screenshot` without `-o` named the file by the second, so two agents could get the same file. The name now has
  the session and some random characters.

## [0.24.0] — 2026-12-29

vb gave up too early at Cloudflare's check, and took Reddit's check for the page. If your scripts
use `explore`, note that it can now take over 20 s longer at a check that doesn't go away.

### feat: `explore` waits while Cloudflare checks the browser by itself

- The "Just a moment..." page often goes away after some seconds and loads the real one. `explore`
  used to close the browser before that. It now waits up to 20 s, goes on as soon as the real page
  is there, and reports the address, title, status and text of that page, not the 403 of the check.
  `check_waited_ms` says how long it waited after the page had loaded. The whole call can take some
  seconds longer than that, because it loads the check first and lets the real page settle.
- The check is recognised by Cloudflare's own header, or by its title together with its markup. An
  ordinary page called "Just a moment" isn't held up.
- It stops earlier if the check shows a box to tick, because that needs a person. On the one real
  site where we saw the box, that was after about 4 s.
- If the page moves on to another one while `explore` reads it, it reads again, so that title and
  text belong to the same page. After six such readings in a row it gives an error.
- Limits: only `explore` and only Cloudflare. `go` returns as before; for the usual title "Just a
  moment..." its `advice` has the command to wait with. An `explore` of a check that doesn't go away
  takes 20 s longer than before, sometimes some seconds more, and holds its place among the
  parallel ones for that long.

### fix: a page behind a bot check says `blocked: true`

- Reddit's "Prove your humanity" page comes with status 200, and vb gave it out as a normal page.
  `go` and `explore` now say `walled: reddit`, `expect` fails with it, and `login --check` answers
  "unknown".
- In `go` and `explore`, every check that vb recognises now has `blocked: true` and a `hint`,
  whatever its status. Limit: the title is enough for that, so an ordinary page with "Just a
  moment" in its title is marked too.
- The `advice` for Cloudflare's check says to wait first and then to let a person solve it. It no
  longer suggests another browser backend. For Cloudflare's block page ("Attention Required!") it
  says that waiting won't help. For Reddit a person has to tick the box, or the session has to be
  signed in.
- After an `explore`, the `advice` told people to close a session that was already closed or deleted.
  It no longer does.

## [0.23.3] — 2026-12-27

Newer minimum versions for two libraries with known security holes. No changes to vb's commands.

### security: Pillow 13.0.0 and aiohttp 3.14.4 are now the oldest versions allowed

`uv.lock` already had fixed versions, but `pip install vibatchium[all]` could keep an older one that
was installed before. **Installed with plain pip or in a uv venv?** `vb update` leaves both as they
are: run `pip install -U 'vibatchium[all]'` (or `uv pip install`) once.

- **Pillow** (`annotate`): was 10.0. Versions up to 12.3.0 have memory holes in the code that reads
  and writes images (CVE-2026-112403, CVE-2026-96639 and others). vb opens only its own screenshots
  with it.
- **aiohttp** (`liveview`): was 3.14.3, which 3.14.4 fixes (CVE-2026-111064, CVE-2026-123817 and
  others). It is the server behind the live view.

## [0.23.2] — 2026-12-26

Fixes for pages that crash and for tabs that close under a command. If your scripts read a popup
that may close by itself, they now get an error (`recovered: true`) and not an answer about the
page behind it.

### fix: some commands took a crashed or closed tab for a page

0.23.1 named most of this as limits.

- **As the first command after a crash,** `back`, `forward`, `url`, `title`, `frame`, `frames`,
  `expect`, `checkpoint save`, `upload --next`, `wait load`, `wait url` and others reported
  success, from what vb still knew about the page. `expect` could even say `passed: true`. They now
  get the error that says it is gone (`recovered: true`), the `wait` commands too, except `wait
  response`. Limit: `console start` on a crashed page still never returns.
- **When the page crashed during a command,** such as `click`, `fill`, `expect` or `wait selector`,
  the command sometimes ran on past its time limit, and the session was blocked. It now ends when
  Chrome reports the crash, or up to 2 seconds later. Limit: not with `VIBATCHIUM_SELF_HEAL=0`,
  which switches all of this off.
- **`go` reported success** if the page crashed while vb waited for its text to settle. It now gives
  the error, but only when the time for that is over (5 seconds by default). It can also give an
  error for a page that closes its own tab. Limit: a `go` that starts the session itself still
  reports success then; the next command about the page says that it is gone.
- **When only an iframe crashed,** such as an ad, vb could give up the whole page and move to a
  blank tab. The page now stays, with what you typed into it, and what is on it can be read and
  used. Limits: a command that runs at that moment ends with an error that says so. From then on,
  that tab can't wait for an element any more, as in earlier versions: a command whose element isn't
  there yet, or isn't gone yet, fails at once, each time, whatever its timeout, and `expect` with such
  a target says `passed: false` without waiting. Repeating doesn't help: read or save what you need,
  then open the page again with `go`, which takes a new tab. `reload` reloads the page but ends with
  the same error, and `content` ends with an error and leaves you on a blank tab.
- **When a tab closed during a command,** `back`, `forward`, `reload`, `text --settle` and `expect`
  could answer for the page behind it, `is` could say false, and `count` gave the browser's own
  error. A command that only reads now gets an error that names the tab that closed. A command
  that acts stays a success. That includes a `click` or `press` that closes its own window, such as
  `press TARGET Enter` in a login popup, which often gave an error: the answer then has
  `tab_closed`. For `press` this means that the key had been sent off or was about to be. Limit:
  others, such as `type`, `keys` and `mouse`, can still give an error when the window closes under
  them, although they did their work. `vb press Enter` without a target is `keys`.
- **`page switch` to a crashed tab** never returned, and the session was blocked. And when a tab
  closed, a crashed one could become the active one although another one worked.

## [0.23.1] — 2026-12-26

Security, and other fixes; nothing new. Update if you use `vb storage`, or `vb fetch` with a
proxy or with addresses that others give you. Two things to check in your scripts: a `%` in a
proxy password is now written as `%25`, and after a crash of the page, most reads return an
error (`recovered: true`) until you open a page again.

### security: saved logins could end up in the wrong place

- **`vb storage export -o FILE` left the file readable for other users of the machine.** It holds
  all logins of the session. The file is now for its owner only (0600). Check older export files.
- **`vb storage restore` could write a saved login into another site.** It took an open page at
  `https://site.com.evil.net` for `https://site.com`. It now compares scheme, host and port at the
  moment of writing, and writes nothing if the page is at another address by then.
- With a page of one saved site open, only that site was restored, although the answer counted
  them all. The others are now restored too, in a tab of their own. Limit: `sessionStorage` belongs
  to a tab, so only that of the open page comes back. The answer counts the items the sites took.
- A saved site that didn't load ended the command, and the sites after it were not restored. Each
  site now has 15 seconds to load, and `failed` in the answer names those that could not be
  restored in full, with the reason. If that is all of them and nothing was written, the command
  fails; `checkpoint load` then still opens its tabs. The addresses in the file are checked before
  the first cookie is set. Limit: with many sites that don't load, this takes longer than the 120
  seconds that `vb` waits for an answer. vb still goes on restoring in the background.

### security: with a proxy, `vb fetch` and `vb search` still looked names up themselves

This told the machine's own DNS server which sites you visit. With a `socks5` proxy, the proxy
now does the lookup, and with any proxy the check for internal addresses looks nothing up. Limit:
with a proxy, that check sees only addresses and `localhost`, not a name that leads to an internal
address. The name of the proxy given with `--proxy` is still looked up here. A proxy written as
`socks://` now means `socks5` in `fetch` too, as it does in Chrome; before, it was `socks4`.

### security: `vb fetch` took other spellings of internal addresses

`http://%31%32%37.0.0.1`, digits and letters from other parts of Unicode, and `http:///127.0.0.1`
passed the check and reached this machine. The check now looks at each name that the request may
use. Where the standards differ, as for `ß`, that is more than one. An address without a host, or
with one that programs read in different ways, is refused, also for `--proxy`: `http:///x`, a
backslash or a space in the host, two `@`. In the login of a `--proxy` address, write a backslash
as `%5C` and a space as `%20`. Limits: only the address you give is checked, not where a redirect
leads, and a name can point to another machine by the time of the request.

### fix: `start --ephemeral` could delete a part of a saved profile

With `--profile work/Default`, or the full path of a folder inside a profile, closing the session
deleted that folder, logins included. vb now refuses that. The error names the profile.

### fix: vb could act on something else than you named, and report success

- **`select` on a custom dropdown** took the first option whose name contained the text, so
  "Virginia" could choose "West Virginia", and "Kansas" could choose "Arkansas". The exact name
  now wins. A part of a name counts only from the start of a word, and if one option has it; with
  several, you get an error that lists them. The answer names the option that was clicked. The
  options are looked for in the frame of the button.
- **`dismiss-banners`** also pressed the page's own "Continue", "Accept" or "OK" buttons. These
  general labels now count only inside a banner: a dialog, something fixed or sticky on the
  screen, a box named like `cookie-banner`, a box that speaks of cookies, consent or a newsletter
  and has no page title, footer or text field in it, or an iframe that speaks of them. "Accept
  all", "Reject all" and similar still count anywhere. Limits: the page's own button in a dialog,
  in a bar that sticks to the screen, or in a small box that mentions one of these words (say, a
  newsletter checkbox) still passes for one in a banner. So does the button of the page's own
  newsletter form, if the box right around it is named like `newsletter__actions`. A cookie notice
  with 800 characters or more is missed, if it neither sticks to the screen nor has a name that
  shows what it is.
- **Refs like `@e3` of another tab** were looked up in the active one, for example after a popup
  had closed or after `page switch`. They now end in an error that says to run `map` again.
- **A frame chosen with `vb frame`** stayed in use after a change to another tab. It now counts
  only for its own tab, and `page switch`, `page new` and `page close` clear it.
- **When a tab in the background closed,** another tab could become the active one.
- **`candidates`** looked in the top page while `click --index` followed the chosen frame. Both now
  use the frame.

### fix: vb could report an empty or wrong page as the right one

- **After a crash of the page,** `text`, `extract` and other reads were repeated on a blank tab and
  returned nothing, as success. vb now repeats only `go`. Most other commands get an error that
  says the page is gone, and from then on so does each one that needs a page, until you open one.
  Limit: as the first command after a crash, `back`, `forward`, `url`, `title`, `frame`, `frames`,
  `expect`, `checkpoint save`, `upload --next`, `wait load` and `wait url`, among others, can still
  report success. The other `wait` commands give the browser's own error or a timeout.
- **A crash could look like a hang** for a minute or more, on Linux systems that save a copy of a
  crashed program, as `systemd-coredump` does. Such a copy also holds what the page had in memory,
  logins included. The Chrome that vb starts no longer leaves one. Limit: where the hard limit for
  core dumps is already 0 when vb starts, vb can't change it, and such a system still saves a copy.
- **When a tab closed during a command,** such as a popup, a read could return the page behind it.
  Many commands now give an error that names the tab that closed. Limit: `back`, `forward`,
  `reload`, `text --settle` and `expect`, among others, can still answer for the page behind it.
  `is` can say false and `title` can be empty, and some, such as `count`, give the browser's own
  error.
- **`extract` ran boxes together:** a price of $19 next to 99 reviews could become "$1999 reviews".
  Text in a box of its own, and text after a table or list, now starts on a new line; in a table
  cell, a heading or a link, there is a space instead. Boxes in a code block are lines.
- **Downloads were caught only in the first session** after a start of the daemon, and only in one
  tab. `download arm` now covers all tabs of its session, also new ones and after a relaunch.
  `download save` gives up waiting after 100 seconds; the download goes on in the background.

### fix: commands that could block a session or the whole daemon

- `proxy info` on a parked session, and a slow DNS server during `fetch` or `search`, stopped other
  sessions too. The page calls and the lookup now have a time limit.
- `geo info` and `gpu info` waited for a busy session, and opening, closing or listing the others
  waited with them. These two and `proxy info` now wait 2 seconds, then say that it is busy.
- `storage export`, `checkpoint save` and `is` waited for a stuck page without a limit.
- Thousands of blank lines or spaces in a page made the text scan and `extract` very slow.
- A command larger than 64 KB, such as a long text for `fill`, was dropped without an answer. The
  limit is now 64 MB, with an error above it.

### fix: a proxy login with `%2F` or other escaped characters didn't work

vb passed `p%2Fw` on as it is, or escaped it again. It now decodes the login once, so `/`, `?`
and `#` work in a password when written as `%2F`, `%3F` and `%23`. **If your password has a `%`
in it, write it as `%25`.**

### fix: after `attach`, vb kept answering the dialogs of your own Chrome

It stayed connected when the session was closed, and dismissed questions such as "Leave site?".
Closing the session now disconnects. Your Chrome and its tabs stay open. And if that hangs, vb no
longer ends another Chrome that uses the profile of the same name, such as a `vb login` window.

### fix: `vb login --signed-in` took mistyped addresses

An address such as `https:/user:password@site` was stored and shown in the message, login
included. vb now accepts only `http` and `https` addresses with a host.

## [0.23.0] — 2026-12-26

Security, and a **breaking** release: the password vault, one-time codes and goals are gone. For
logins, sign in by hand once with `vb login NAME --url URL`; the profile now keeps that login
when the session closes. Update if you use `vb fetch` with a proxy or with the cookies of a
session.

### BREAKING: the vault, one-time codes and goals are removed

They were deprecated in 0.22.0 and 0.22.1. An agent could still read a password that the vault
had filled in, so the vault didn't keep its promise.

- **Gone:** `vb secret` (except `show`, below), `vb fill --use-secret`, `vb wait-email-code`, all
  `vb goal` commands, their MCP tools and REST endpoints, the REST event stream of a goal, and the
  variables `VIBATCHIUM_SECRET_ALLOW_CROSS_ORIGIN` and `VIBATCHIUM_SECRET_ALLOW_READBACK`.
- **An old command answers with one line** that says it is gone, and does nothing. `POST
  /v1/<command>` answers with status 410. `secrets` and `goals` in an old `--caps` list are
  accepted and add no tools.
- **Agent sessions that are open during the update go on working.** Their MCP server keeps
  running the old version until you restart them.
- **For logins, use `vb login NAME --url URL`** and sign in by hand. The agent then works in the
  signed-in profile and doesn't need the password.
- **Your files stay.** vb doesn't delete `secrets.enc` or `goals.db` in `~/.config/vibatchium`.
- **To get your passwords out of the vault, run `vb secret show`** in a terminal of your own. It
  prints them after you say yes. It refuses to run in a pipe or in an agent session that vb
  recognizes, and it isn't available over MCP or REST. It is not a protection against a program
  that already runs as your user: that can read the vault without vb. The command goes away in a
  later version.
- The extra `[all]` no longer installs `pynacl` and `keyring`. If `vb secret show` says that they
  are missing, install `vibatchium[secrets]`.
- **Docker:** to read a vault there, build the image with
  `--build-arg EXTRAS=annotate,llm,liveview,rest,secrets` and run
  `docker run -it -e VIBATCHIUM_SECRETS_KEY IMAGE vb secret show` with the volume that holds
  the vault.

What went with the vault: `eval`, `value` and `record` are no longer refused after a fill,
`map` no longer blanks out filled passwords, and `route clear` no longer removes the service
workers of a site that you had faked an answer for. A password typed with `vb fill` or `vb type`
was not covered by any of this before either.

### fix: a login was lost each time the session closed

Many sites keep a login in a cookie without an expiry date. Chrome deletes those cookies when
it starts again, so such a login ended with `session close`, with `vb explore --session NAME`
(which closes the session after each call), with a restart of the daemon and when vb started a
crashed Chrome again. vb now turns on Chrome's own setting "Continue where you left off" in its
profiles, and Chrome keeps these cookies in the profile, with the others. The old tabs don't
come back: vb deletes Chrome's list of them before each start. A `vb show` window also no longer
offers to restore them after a crash.

Limits:

- **After a crash or a power cut, the newest cookies can be missing.** Chrome writes cookies to
  disk about every 30 seconds. This was already so for cookies with a date.
- **`sessionStorage` still ends with the tab,** as in any browser. A site that keeps its login
  only there asks again. `localStorage` was kept before and still is.
- **Not for a folder of your own** (`start --profile /some/folder`), because vb would have to
  delete the list of your open tabs there. The same goes for a profile folder that is a link to
  somewhere outside vb's profiles folder. Also not for `attach` and the `nodriver` backend.
- **Not in Brave** (`start --browser-binary`): it deletes these cookies in spite of the setting.
- **Not on macOS,** which vb doesn't support: our test for it fails there, so such logins still
  end with the session.
- A site can still end a login on its side at any time.

Sites count on these cookies going away when the browser closes. To make sure that a login is
gone, sign out on the site, delete the session with `vb session delete NAME`, or start it with
`--ephemeral` in the first place.

### new: ask whether a session is still signed in

Tell vb once which page needs the login, and what only a signed-in user sees there:

    vb login shop --url https://example.com/account --signed-in "@text:Sign out"

From then on, `vb login --check shop` opens that page once, in a tab of its own, and answers
`ok`, `needs_login`, `wrong_account` (with `--account TEXT`) or `unknown` with the reason. It
ends with 0, 3, 4 or 5, so a job can start with `vb login --check shop && ...`. It ends with 1
if it couldn't run: no check is set, the session can't start, or the daemon is older than 0.23.0.
Agents have it as the tool `login_check`; they can't set the page over MCP or REST. vb reads the
check only from a profile in its own profiles folder, not from one that an agent chose with
`start --profile`.

For `needs_login` and `wrong_account`, the owner gets one message with the command to run, and
no second one until a check has found the session signed in again. The message goes to your own
program `~/.config/vibatchium/notify` if there is one (it gets the text on its input), else to
the desktop. If that fails or takes longer than 10 seconds, the output says so and the next
check tries again. `unknown` sends no message.

Limits: vb checks only when asked, not on a schedule, and it doesn't sign in by itself. It
decides from what the page shows: if a signed-out visitor is sent to another page, that counts
as `needs_login`, also when the site did it for another reason, such as maintenance. Name
something that the login page doesn't have: if the site leads there without asking for a password
on the same page, and the text matches, the answer is `ok`. While the check runs, for up to about
a minute, other commands for that session wait. The address is stored in the profile (mode 0600)
and shown in the message, a key in it included; vb refuses an address with a login in it. Without
`--signed-in`, `vb login` works as before.

### fix: a saved login could be deleted or cut off by accident

- **`start --ephemeral` on a saved profile is refused.** It used to delete the profile, logins
  included, when the session closed, even when another client held a lease on the session. A
  running session can't be turned into a throwaway any more either.
- **SDK: `vb.session(name="work")` keeps the profile.** It used to delete it at the end. Only a
  session without a name is a throwaway now, unless you pass `ephemeral=True`. The end of the
  block closes and deletes only a session that this call started.
- **`session delete`, `session prune` and `clean` leave a profile alone that a Chrome has open,**
  for example in a `vb show` window. `clean` also removed that Chrome's lock, so a second Chrome
  could open the same profile.
- **`vb show --close NAME` and `vb login --close NAME` close only their own window.** Without
  one, they used to kill the Chrome of a running session with that name.
- **BREAKING: agents don't get `clean`, `session_close_all`, `session_delete` and
  `profile_delete` by default,** because these reach other agents' sessions and saved logins.
  They moved from the `session` bucket to a new one: `--caps lean,cleanup`. The CLI has them as
  before.
- **Deleting a session right after `session new` no longer leaves a Chrome running** that nobody
  knows of. vb now waits until that Chrome has started and closes it.

- **After a power cut, or in Docker, a leftover lock no longer passes for a running Chrome** when
  its process number belongs to another program by now.

A throwaway profile that an older vb left behind after a crash counts as saved. Delete it once
with `vb session delete NAME`. A leftover folder of an old `explore` (`_ex-...`) can make one
later `explore` fail; that also removes the folder.

### security: `vb fetch` sent cookies to subdomains that the browser wouldn't

A cookie that a site sets for one exact host also went to that host's subdomains. `vb fetch` now
follows the browser's rule. After a redirect, it sends only those of the first address's cookies
that also fit the new address, by host, path and `Secure` flag. As before, it sends no cookies to
a host name without a dot, such as `localhost`, or to an IPv6 address.

### security: `vb fetch --proxy` could go out directly

If the daemon was started with `NO_PROXY` set and the address matched it, `vb fetch` and
`vb search` skipped the proxy and showed your real address. This also applied to a proxy saved
for the session. They no longer read proxy settings from the environment.

## [0.22.1] — 2026-12-26

Security: update if you use goals with a list of allowed sites (`--allow-domains`) or with
`--caps`, a proxy, or addresses with a login or key in them, for example with `vb attach`. The
first install also works again as the README describes it. **Goals are deprecated, and 0.23.0
removes them.**

### fix: the README's second install step failed

After `pipx install` or `uv tool install`, `patchright install chrome` ended in "command not
found", because only `vb` is on your PATH. The step is now `vb install`. It installs Google
Chrome if it is missing (on Linux it asks for your password), shows what the installer says,
and ends with an error when the installer failed. Starting vb without Chrome now tells
you to run `vb install`.

### security: a goal's list of allowed sites had gaps

A goal can be limited to some sites with `--allow-domains`. In three cases the list didn't hold:

- **The session started after the goal, or was closed and opened again.** Then the list wasn't
  applied at all, and neither was the goal's `--caps`. Both are now put on the session before
  anything can use it.
- **An allowed site redirected the browser to another site**, after `go`, a click, a form or a
  new tab. The other site got the request. Every step of a redirect is now checked.
- **The list couldn't be set up**, or named no site (`--allow-domains ","`). The goal ran
  without it. Now the goal doesn't start, and a session that is opened or relaunched for it is
  closed again, with an error that says why.

Known limits: frames inside an allowed page may load from anywhere. The list holds only while
the goal is running, not while it is paused or after the daemon was restarted. Not tested with
the `nodriver` backend.

New tabs work again while such a goal runs; the check used to fail on a new tab's first request.
The daemon log now names only the blocked site, not the whole address.

### deprecated: goals, to be removed in 0.23.0

This covers all `vb goal` commands. vb gets no replacement: to keep an agent on certain sites,
limit the network outside vb, for example with a proxy or a firewall.

### security: a saved proxy that vb couldn't read was ignored

The session then opened without a proxy and showed your real address; `vb fetch` did the same.
Now neither goes on, and the error says how to set the proxy again. vb also refuses a proxy
address that it used to misread, such as `http://user:12/secret@host:8080`, where the password
contains a `/`.

### security: an error about a proxy address could show part of the password

If a password had a `/`, `?` or `#`, or the port wasn't a number, the error repeated a part of
it. These errors no longer repeat anything from the address. vb still can't use a login with
one of these three characters in it.

### security: the daemon log kept logins and keys of some addresses

- `vb attach` logged the whole address of the browser, with a login or a key like `?token=…`,
  every time. It now logs only scheme and host, and so does the error of a failed attach.
- A failed command could log an address with its login through the error text of the browser
  driver. The log now masks the login in addresses like `https://user:password@host`.
- With `VIBATCHIUM_LOG_VERBS=1` (off by default), the login was logged for `explore`,
  `page_new`, `fingerprint`, `wait_response`, `route_add` and `skill_import` too. It is now
  masked when the address is an argument of its own and starts with a scheme like `https://`.

What can still reach the log: a login in an address typed without its scheme, a password with a
space, `/`, `?` or `#` in it, and keys in the query of other addresses.

If you used `vb attach` or other commands with a login or a key in the address, delete the old
`~/.local/state/vibatchium/daemon*.log*` files, or change those passwords and keys.

### deps: Pillow 13 is allowed

Annotated screenshots and tiles were limited to Pillow 12, which has known holes that only
version 13 closes. Both give the same pixels with version 13. vb only opens its own screenshots
with Pillow. `uv.lock`, used for development, is refreshed; Patchright stays at 1.61.2.

## [0.22.0] — 2026-12-26

vb now says when a newer version is out, and agents say that they use it. **The vault is
deprecated: an agent can still read a password it fills, and 0.23.0 removes it.**

### new: once a day, the daemon asks pypi.org for the newest version

This is the first regular request vb makes for itself. It goes to
`https://pypi.org/pypi/vibatchium/json`, at most once a day and never through a session's
proxy. PyPI sees your address and the name `vibatchium`, not your version, and nothing about
the sites you visit. Other commands only read the saved answer. To turn it off:
`touch ~/.config/vibatchium/no-update-check`. The variables `VIBATCHIUM_NO_UPDATE_CHECK`,
`NO_UPDATE_NOTIFIER`, `DO_NOT_TRACK` and `CI` work too, but only if the daemon was started with
them. Editable installs never ask.

A person at a terminal hears about a newer version once, after `start`, `show`, `setup` or
`install`. Agents hear about it in at most three sessions. A release that closes a security
hole comes up at most once a day in each place, on any command, until you update. JSON output gets a
`vibatchium_update` field instead of a line, and `vb status` always has `update_available`.
Cron jobs, `claude -p` and scripts outside an agent session see nothing.

### new: the skill, the docs block and the MCP instructions ask agents to name vb, once

People often didn't know that their agent uses a library called vibatchium. Agents now say so
in one short line per conversation, and leave it out of anything they write for you. Run
`vb setup` to refresh the installed texts (`vb update` does that by itself). `vb` without
arguments, `vb setup` and `vb update` greet a person at a terminal with a small banner.

### fix: websites could see vb's name in two places

A field filled from the vault was marked `data-vb-secret`, which the page's own scripts can
read. The mark is now `data-masked`. `vb verify-url --check-http` sent `vibatchium-verify/1.0`
as its browser name and now sends a plain `Mozilla/5.0`.

### security: an agent can read a password filled from the vault; this closes some of the ways

React copies what is in a field into the page's HTML. There, `html`, `attr`, `extract-fields`,
the error text of an ambiguous click (also in the daemon's log) and selectors that guess the
value could reach it until the form was sent. vb now removes that copy while the field stays
the same and visible.
A recording (`vb record`) holds every filled value on any page, so a recording and a vault
fill now refuse each other. `vb fill TARGET ""` works again, as the error text advises.

**Other ways stay open, and they won't be fixed, because the vault goes away in 0.23.0:**

- On any page: fill over the password, then undo with Ctrl+Z. The password is back and readable.
- The page swaps the field for a new one, for example with a "show password" button, or during
  the fill. In the second case vb says it cleared the field, but the new one holds the password.
- The page turns the field into a hidden one.
- The page removes vb's mark from the field. `map` then shows the password.

So don't let an agent use `fill --use-secret` with a password it must not know. Sign in by hand
with `vb login NAME` instead.

If you used `fill --use-secret` together with an agent, change those passwords, and delete
recordings made while you did.

### deprecated: the vault, to be removed in 0.23.0

`vb secret`, `fill --use-secret`, one-time codes from the vault and `wait-email-code` will be
removed. A password that a program types into a page can be read there, and guarding every way
to it has not worked well enough. What stays is the simple way: `vb login NAME` opens a window,
you sign in by hand, and vb keeps the login. vb will not delete your vault file, but it has no
command that shows a stored password. Make sure you have them somewhere else too.

### known: recording a page on your own machine or network

After `vb record start`, also after `record stop`, a page on a local address can't load a frame
from another local host. Close the session (`vb session close NAME`) and open it again. Public
sites are not affected. This is not new, we only found it now.

### fix: `vb update` said "updated" when nothing had changed

An install held at one version (`uv tool install vibatchium==…`) stayed there, and vb still
reported success. `vb update` now prints the old and the new version, or says that the install
is held back and which command lets it go. It no longer restarts the daemon, and so closes
your sessions, when there was nothing to install and the daemon already runs this version. Under `uvx` it names the right command.

### fix: `fetch` and `search` refuse a line break in a header or in the method

curl_cffi 0.17.1 sends one as it is, which could add a second request
(GHSA-xj76-fvwc-qxqp). There is no fixed curl_cffi release yet.

## [0.21.3] — 2026-12-26

Security: three holes. Update if you use `fetch` or `search`, or a proxy.

**After updating:**

1. Run `vb install --skip-chrome`. If it says `lane:fetch: unavailable`, run the command it
   prints: `vb update` can leave the old library in place.
2. Restart every daemon, because a running one keeps the old code. First run
   `vb show --close NAME` for each window that `vb daemon list` shows, then `vb shutdown`,
   and `vb daemon reap --all` if you use private (`--isolated`) daemons. `vb status` shows
   which version is running.
3. If your proxy has a login, change its password. Not earlier: an old daemon could still
   give the new one away.

To see whether somebody used the first hole on your machine, let your agent follow
[docs/security-check-2026-12.md](docs/security-check-2026-12.md), before you update if you can.

### security: `fetch` and `search` ran on a library with a hole that is being exploited

curl_cffi before 0.17.0 unpacks Brotli with a decoder that has a memory-corruption hole
(CVE-2026-111497, exploited since October 2026). A page fetched with `vb fetch`, or a search
engine's answer to `vb search`, could crash or hang the daemon, or possibly run code as you.
The `fetch` and `all` extras now need curl_cffi 0.17.1, and both verbs refuse to run on a
build that still has the hole.

Pages you open in the browser are unpacked by Chrome's own decoder, which is fixed since
version 148. If yours is older (`vb start` prints `browser_version`), update it. The browser
driver's own web client (`context.request`) still has an old decoder. No built-in verb uses
it, but a plugin can, and should only do so on sites it trusts.

curl_cffi now looks up names by itself, so `vb fetch` no longer finds `.local` names. Use
the address, or open the page in the browser.

### security: any website could get your proxy's login

With a proxy that has a username and password, a site that answered with a login prompt
(401) was sent both. The cause is in Patchright's driver (playwright#43326). vibatchium now
corrects it as the driver loads, so only the proxy gets its login, and refuses to start a
session with a proxy login if it can't. This covers pages and the driver's own HTTP client
(`context.request`), which plugins can use. Pages still get a normal 401.

### security: a page could see your real address behind a proxy

The guard that keeps WebRTC from going around a proxy used a switch that Chrome doesn't
know, and a second one that uncovered the address in your local network. In a session with a
proxy, any page that asked could read both your public and your local address. WebRTC could
also look up names with your own DNS server and show the page the answer. Chrome now gets
the switch it knows and looks up only the proxy's name; real pages in the test suite check
both. Calls and other direct WebRTC connections in a session with a proxy now need a service
that offers a TCP relay.

### fix: the daemon could start with code from the current folder

Python looks for modules in the current folder first. A call from inside another vibatchium
checkout started that version as the shared daemon, and a stray `uuid.py` in the folder ran
as part of it. The daemon now starts without the current folder on its path.

## [0.21.2] — 2026-12-25

Security: vault secrets could show up in page snapshots. Update if you use
`fill --use-secret`. Also, verbs and explores no longer hang for good on a stuck page.

**Behaviour changes:** an explore that spends more than 150s on its page now
gives up (`VIBATCHIUM_EXPLORE_TIMEOUT_S`, 0 = no limit). Verbs that could wait
forever on a stuck page (`go`, `title`, `count`, `screenshot`, `press`, `mouse`, …)
now end with a "no answer from the page" error, or a partial result. When that verb
was input, it may still land afterwards, so look at the page before a retry. The errors
of `keys`, `mouse`, `scroll` and the vision verbs say so.

### security: vault secrets in page snapshots

A secret filled from the vault is meant to be stripped from anything an agent reads
back. In 0.21.1 and earlier it could come back in plain text:

- from `map` and `diff_map`, if the field was inside an iframe or a shadow root, if the
  secret had a quote, a backslash or repeated spaces, or if the check for secrets failed,
  for example during a reload;
- from `diff_map`, after the page had moved on or the field was cleared;
- from `observe --llm` (opt-in), which sent the snapshot to the model API unredacted.

Snapshots are now redacted as they are taken. If a frame that this session filled can't
be checked, the verb fails instead of returning the text. `observe --llm` plans without
the model if any frame can't be, and says `llm_skipped`. One gap is left: attach again to
a Chrome whose filled page never answers the check, and its text comes back as it is.

If a secret may have been exposed this way, change it.

### fix: verbs and explores that never ended

On 2026-12-23 four one-shot explores hung for 2 to 8 hours. They held about
4.9 GB and nearly every ephemeral slot, so other explores were refused. See
`docs/explore-session-leak.md`.

- `text` started with an untimed `Locator.count()` (the frameset check), where all
  four were stuck. It is now limited to 5s and falls back to a normal read.
- `go` could hang the same way and hold its session's lock: Playwright's
  `wait_for_function` and `screenshot` overrun their own timeout when the page's
  main thread is stuck, and the raw mouse and keyboard calls have none. All of
  these, and every `evaluate()`, `title()`, `count()`, `content()`, viewport and media
  change, now have a limit of their own. A test keeps it that way. Browser-level calls
  (`storage_export`, cookies, opening a tab) still have none.
- If the page never gives its title, `go` returns `title_error`: walls are
  recognised by title, so one would have gone unnoticed.
- The idle-freezer paused explores that were still reading. The 0.18.6 guard
  marked the session the call was routed to, never the one explore mints.
- `explore` has an overall deadline, shorter after a long queue or launch so the CLI,
  MCP and REST clients (240s) still get the answer. If only the screenshot is missing,
  the text is returned with `screenshot_error`.
- `vb daemon list` shows uptime and names `vb show` daemons instead of calling
  them orphans. It prints the close command for any up over a day.
- A client that disconnects before its reply no longer logs a traceback.

### fix: a shared daemon that stays off the desktop, and a quieter log

- The shared daemon runs with the environment of whichever client starts it. If that
  was a desktop terminal, any caller could then open windows there. With
  `~/.config/vibatchium/daemon-no-display` present, the primary daemon drops its display
  at startup. Nothing changes without the file, and `vb show` and isolated daemons
  ignore it.
- Closing a session no longer tries to reopen its last tab, which failed and logged
  "last-page revive failed" on nearly every explore.
- `vb fetch` of a dead host, a bad certificate or a timeout logs one warning line, not
  a daemon error with a traceback.
- `vb fetch` knows the `chrome154` preset of curl_cffi 0.17.1. With that version it gave
  Chrome 152 and 153 sessions a Chrome 154 TLS fingerprint, newer than their browser.
- The test suite removes its temp dirs. Each run used to leave about 20 MB in `/tmp`.

## [0.21.1] — 2026-12-08

Input verbs now pause for a visible captcha challenge instead of clicking
under it, and the default per-profile disk cache halves.

**Behaviour changes:** in a `vb show` / `vb login` window an input verb waits
up to 75s for a human to solve an open challenge; on a headless daemon it
fails with the `vb show` hand-off instead of retrying for 30s
(`VIBATCHIUM_CAPTCHA_GATE=0` restores the old behaviour). The disk cache cap
default is 128 MB (`VIBATCHIUM_DISK_CACHE_MB=256` restores it).

### fix: input verbs no longer fight an open captcha challenge

On 2026-12-07 an agent filling a form in a `vb login` window clicked radio
buttons while a reCAPTCHA image challenge was open. The challenge covered the
page, so each click failed Playwright's hit test and retried for its full 30s,
re-scrolling the target into view on every attempt: about 60 scroll-jumps per
click, while a human was trying to solve the captcha in that window.

Input verbs (`click`, `fill`, `type`, `keys`, `press`, `hover`, `focus`,
`check`, `uncheck`, `select`, `upload`, `mouse`, `scroll`, `act`,
`vision_click`, `vision_type`, `dismiss_banners`) now check for a visible
challenge first: a reCAPTCHA or hCaptcha challenge frame, Arkose, a DataDome
captcha, or a Cloudflare/PerimeterX challenge page (its title and its own
challenge markup; a wall-like title alone doesn't count).

- In a `vb show` / `vb login` window the verb pauses, touching nothing, and
  runs once the challenge is gone. The result carries
  `captcha_waited: {kind, waited_s}`. The wait holds no session lock, so
  `screenshot`, `title` and other verbs keep working while the human solves
  it. It is capped by `VIBATCHIUM_CAPTCHA_WAIT_S` (default 75s: with a verb's
  own 30s timeout that stays under the client's 120s timeout, so a verb never
  runs after its caller gave up); after that the verb fails with
  "still showing … re-issue the command".
- Anywhere else (no human to solve it) the verb fails with the `vb show`
  hand-off command: at once for a captcha grid, after a 10s grace for a
  Cloudflare or DataDome interstitial, which usually clears by itself.
  `mouse` and `vision_click` are not gated there: raw coordinate input can't
  retry-scroll, and it may be how the agent gets past a Turnstile checkbox.
- The check gives up after 5s on a page too busy to answer, and the verb then
  runs with its own timeout.
- An unticked captcha checkbox doesn't count: it covers nothing.
- `VIBATCHIUM_CAPTCHA_GATE=0` turns the gate off.
### perf: the default disk cache cap drops from 256 MB to 128 MB

Chrome applies `--disk-cache-size` to the HTTP cache and the code cache
separately, so at 256 every long-lived profile held ~512 MB of cache.
128 halves it.

The cost is proxy traffic. Replaying Chrome's eviction over real caches,
128 MB re-fetches about 2.5 MB per run that 256 served from disk (64
would be about 4 MB). A session that re-watches the same video wants
`VIBATCHIUM_DISK_CACHE_MB=256`.

A relaunch trims an existing cache: the HTTP cache within seconds, the code
cache on its next write. A Chrome that is already running keeps its old cap
until its session relaunches.

## [0.21.0] — 2026-11-06

Agents had too many ways to stop early or read the wrong thing: pages read before
they finished rendering, silent failures, reads that ignored the chosen iframe, and
a daemon that stayed dead after losing its driver. This release fixes those, adds
native file choosers and recorded scroll gestures, and ships the v2
prompt-injection classifier.

**Behaviour changes:** sessions started over MCP now close after 30 idle minutes
(`VIBATCHIUM_AGENT_SESSION_IDLE_S`, 0 disables). `go` and `explore` take about a
second longer on static pages. `--caps min` swaps `act` and `map` for `text` and
`map_compact`. After `vb frame`, reads, clicks and fills act on that frame.

### fix: agents no longer stop on half-read pages, silent failures or refusals

Found by running clean agents on real shops and driving the MCP server by hand.

- **A dead Playwright driver no longer takes the daemon with it.** The daemon kept
  its handle, so every launch failed with `Connection closed while reading from the
  driver` until someone restarted it. It now starts a new driver, and open sessions
  come back through self-heal. The first request also no longer races warmup into
  starting a second driver.
- **Reads follow the active frame.** After `vb frame`, `text`, `html`, `extract`,
  `extract-fields`, `detect-forms` and `wait selector` still used the top page, so an
  agent got the wrong text with no warning. `eval` still runs in the top page.
- **Clicks and fills follow the active frame too**, and `map` works inside one (it
  crashed: a Frame has no `aria_snapshot`). Refs for iframe elements, like `@f1e5`,
  appeared in every `map` but no verb accepted them, and `map_compact` dropped those
  elements. All of that works now.
- **Frameset pages read as their frames.** They have no `<body>`, so `text` and
  `explore` waited 30s and failed, and `go` waited 5s to say `still_rendering`.
- **`go` and `explore` read client-rendered pages too early.** They stopped
  waiting at 100 characters, which a site header passes: one shop's search page
  read 126 characters, then 5,069 three seconds later, with status 200 and no
  warning, and an agent reported "no results". They now wait for the text to stop
  changing, up to 5s, and say `still_rendering: true` if time ran out. This adds
  about a second to a static page; `wait_for_render=False` opts out.
- **`explore` queues when the one-shot lane is full** instead of refusing, for up
  to `VIBATCHIUM_EXPLORE_QUEUE_S` (60s), and reports `queued_ms`.
- **`vb wait-response` always crashed**: it called a method Playwright doesn't
  have. It now works; start it before the click it is waiting for.
- **Failed clicks say why, on one line**: what covers the target, that it's
  disabled, hidden or missing. The full log stays in the daemon log. Before, the
  reason sat in a 27-line log ending in a blank line, so `| tail -1` showed nothing.
- **Refusals are flagged.** `go` and `explore` return `blocked: true` and a `hint`
  on 401, 403, 429 and 503. An HTTP error with an empty body gets a plain error.
- **`act` entered the wrong text.** "fill the email field with a@b.co" typed "the
  email field with a@b.co" and reported success. "uncheck" matched "check", and
  "select X in Y" clicked instead of selecting. A step that fails no longer counts
  as `executed`, and cached plans from the old planner are ignored.
- **One target grammar.** `wait selector` takes `@text:`, `@role:`, visible text
  and refs like `click`. `button:has-text("Pay")` and other pseudo-class selectors
  with a space are CSS now, not a visible-text lookup.
- **MCP:** whole-page results are capped at 40,000 characters (`max_chars` raises
  it). `map` reached 940 KB on a long page. `map_compact`, `click`, `fill` and
  `text` load up front in place of `act`, which no agent called. The server
  instructions now cover finding URLs before reading them, the form loop, and
  closing sessions.
- `vb text --settle` (MCP `settle=true`) waits for the page to stop changing, then
  reads it, in place of `eval` with `setTimeout`.
- `select` works on custom dropdowns (a button that opens a list): pass the
  button and the option's label.
- `back`, `forward` and `reload` wait for the page text to settle too.
- Sessions started over MCP close after 30 idle minutes
  (`VIBATCHIUM_AGENT_SESSION_IDLE_S`, 0 disables), because agents left them open
  and a full daemon refuses every new `go`. The profile stays. CLI and SDK sessions
  are never touched, nor are leased, headed or goal-owned ones.
- `vb press Escape` presses on the page. `vb screenshot out.png` and `--path` work.

### feat: `vb upload --next` fills native file choosers

`vb upload TARGET FILES` needs an `<input type=file>` in the DOM. Upload
buttons that click a detached input open Chrome's native "Open file" dialog
instead, which nothing could fill.

- `vb upload --next FILES [--timeout 30]` arms the next chooser of the active
  tab, one shot. Paths pass the same `fspolicy.check_upload` as `upload`, at
  arm time.
- Choosers are intercepted only while armed. Arming adds a `filechooser`
  listener on every page of the session (tabs opened meanwhile too), which
  turns on CDP `Page.setInterceptFileChooserDialog`, so the native dialog never
  opens. `upload --next` returns only once Chrome confirms the interception:
  Playwright enables it without waiting, and a click right after arming could
  otherwise open a native dialog that is never filled. The listener comes off when the arm settles: consumed, refused,
  failed, or expired. Expiry runs on a timer, so interception ends on time even
  if no chooser opens. Unarmed, Chrome behaves natively (headless cancels the
  dialog; a headed `vb show` window shows it), on launched and attach sessions
  alike.
- The arm is bound to the tab that was active when it was made. A chooser from
  another tab gets nothing and is counted as `foreign`, so a background tab
  that clicks inputs on a timer can't harvest the files. The arm is taken
  before the files are set, so a second chooser from the same click gets
  nothing either (`swallowed`). Several files into a single-file chooser is
  refused, not truncated.
- `vb upload --status [--wait 3]` reports `consumed`, `intercepting`, the
  `swallowed`/`foreign` counters and the last outcome (`expired`, `error`,
  `multiple`, `url` of the frame that owns the input, `page_url` of its tab).
  It waits for an armed chooser to settle, since the click returns before the
  chooser event arrives; every settle path wakes it. Closing or crashing the
  armed tab, closing the session and a self-heal relaunch settle a pending arm
  with an `error` that says so (a relaunch hands it to the new session).
- Unfilled choosers are logged at INFO once per page, then at DEBUG, so a page
  opening them in a loop can't flood the shared daemon log.
- New verbs `upload_next`, `upload_status` (MCP tools in the `input` bucket, so
  in `lean`).

Verified in headless patchright with a detached input clicked by
`mouse click x y`: armed, unarmed (native cancel), expiry with no chooser,
two choosers from one click, a background tab polling `input.click()`, an
iframe input, a closed and a crashed tab, a self-heal relaunch, multiple, the
`.env` deny rule and agent-surface roots. Not verified: a headed window.

### feat: humanized scrolling replays the operator's recorded swipes

`humanize`'s wheel was a sin curve: 18 events 16ms apart with fractional
deltas. A real mouse wheel sends whole ~100-120px notches at uneven 30-100ms
gaps, and a trackpad sends one push and a ~1s fade of tiny deltas. The July
oracle baseline left scrolling out (the fixed-distance confound), so it was the
one gesture never checked against a person.

- `vb oracle record --swipes N` (default 30 per device) adds a feed page: one
  card per flick, which moves on the first downward wheel event and waits for
  300ms of wheel silence, so each trial is exactly one gesture. It runs one
  labelled block per device, mouse wheel then trackpad (`--swipe-devices`).
  A count of 0 skips any phase, so `--clicks 0 --type-lines 0 --scrolls 0`
  records swipes only. The capture now stores `deltaMode`; Firefox's line-mode
  swipes are skipped.
- `vb oracle ingest … --gestures PATH` writes the swipes as a seed library, and
  `--install` puts it at `~/.config/vibatchium/gestures.json` (created `0600`,
  out of git). Both devices are kept. Each swipe takes its block's label; ingest
  reports swipes whose deltas don't look like that device, and refuses a
  "wheel" swipe that isn't whole notches (a smooth-scrolling mouse) or doesn't
  share the other wheel swipes' notch. A trial is one flick by construction, so
  ingest keeps its largest burst: a tick that lands 301-310ms late (the
  recorder's 300ms timer fires a few ms late) no longer becomes a second
  "swipe", and a burst under 10px is dropped.
- **One device per session.** A person switches between mouse and trackpad
  between sittings, not between two flicks, so a session never mixes them. The
  session name picks the device (stable across runs and restarts), and
  `vb humanize on --scroll-device wheel|trackpad` (MCP: `scroll_device`) pins
  it; `--scroll-device auto` (MCP `scroll_device: ""`) or `humanize off`
  clears the pin, and an invalid device is refused before humanize changes.
  `humanize status` reports the device in use. Ambient scrolling uses the same
  device: recorded notches or a recorded trackpad flick instead of fixed 100px
  notches (unchanged with no library).
- With a library present, `humanized_scroll` (every humanized `mouse wheel`)
  picks one of the session device's three recorded gestures nearest the
  requested distance, by running total. It
  stretches the timing ±10% (±5% per gap) and sends each event at its absolute
  deadline. Wheel deltas are never rescaled, so the distance rounds to the
  nearest whole notch (a merged 240px event counts as two). A trackpad gesture
  is scaled to the distance, at most 3x. A distance one gesture can't cover
  takes another after a 320-650ms pause, but one call replays at most 8
  gestures and 10s, since it holds the session lock: a larger request scrolls
  less than asked, and the `mouse wheel` response says so (`scrolled_dy`,
  `truncated: true`). Without a library (or with fewer than 3 valid gestures)
  nothing changes. `VIBATCHIUM_GESTURES` in the daemon's env points elsewhere.
- A bad library falls back to the sin curve instead of breaking scrolling.
  Each gesture is validated at load (finite, non-negative deltas with a
  positive sum, t non-decreasing from near 0, at most 2.5s and 300 events, a
  wheel in whole notches) and invalid ones are dropped; an unreadable file or a
  schedule that raises uses the sin curve.
- The oracle gains `scroll_duration_ms`, `scroll_gap_ms_median` and
  `scroll_dy_max_step`. They are reported only, since no literature band
  separates a trackpad from the sin curve, and become scored when a recorded
  swipe baseline has ≥5 samples. The bands come from one device
  (`ingest --swipe-device`, default the one with more swipes), since a band
  spanning both would pass either. `oracle run` then wheels the operator's
  median swipe distance instead of 700px and replays that same device.
- `load_baseline` keeps its never-raises contract with the new features: a
  scalar, NaN, Infinity or overflowing sample is skipped, so `oracle run` can't
  crash on it.
- **Behaviour change:** `scroll` trials no longer feed the `scroll_steps` band.
  A scroll-to-Continue run is many flicks long, while the runner grades one
  wheel call, so the band comes from swipes.

Measured on an isolated daemon with stand-in recordings (not yet a real
one): a wheel library replays as whole 120px notches, and a 16ms trackpad
fling replays at a 16.7ms median gap, 58-59 events, ~1000ms. Both were 7/7 and
9/9 in their recorded bands, while humanize off was out of band. A two-block
recording driven through the page ingested as 6 wheel + 6 trackpad, and the
pin switched one session's replay between them. This is circular
by design: it shows the replay survives CDP, not that the source swipes are human.
It doesn't touch two tells: a CDP wheel event reports `wheelDeltaY = -120`
whatever its `deltaY` (as the sin curve did), and replays reuse a small set of
recorded gestures.

### fix: negative numbers and dash-leading text no longer fail as options

click read any argument starting with `-` as an option, so these never reached
the daemon: `vb mouse wheel 0 -300` (scroll up), `vb mouse move -5 10`,
`vb geolocation -22.91 -43.17` (every southern-hemisphere latitude),
`vb fill '#t' '-10 deaths'`, `vb type '#t' -x`, `vb eval -1`. Each exited 2
with "No such option". A caller that ignored exit codes never knew: its
upward scrolls had never worked. Text starting with `-h` was worse: click
split it into one-letter flags, found `-h`, printed help and exited 0.

- `mouse click|dblclick|move|wheel`, `geolocation`, `fill`, `type` and `eval`
  now treat only their own options as options. Any other token is an
  argument, in order, so `--` is no longer needed (it still works).
- A `--name` token that isn't one of the command's options still errors, so a
  mistyped flag (`--delya 40`) is never typed into the page as text.

### fix: headless `--browser-binary` Brave sent empty client hints

A headless session on Brave sent `sec-ch-ua: ` (empty) and
`sec-ch-ua-platform: ""`, and `navigator.userAgentData` had no brands, in pages
and workers. A real Brave sends `"Chromium";v="148", "Brave";v="148", …`. That
mismatch is an easy bot signal. (Akamai denied vb+Brave while a hand-launched
Brave loaded, but that run also differed in being headless, so this fix isn't
shown to change the verdict.)

Cause: the browser-wide `--user-agent` flag that strips `HeadlessChrome`.
Brave ships Chromium's `UACHOverrideBlank` feature on (Chrome has it off), so
any UA override blanks every client hint. Override launches now disable that
feature, which makes Brave behave as Chrome does: brands and platform intact,
high-entropy values (`architecture`, `fullVersionList`, …) still empty, the
known trade-off in the `coherent_headless_ua` comment. On Chrome it's a no-op.

- Chrome honours only the LAST `--disable-features` switch; a later one
  replaces the earlier list. So `UACHOverrideBlank` joins whichever switch is
  in effect, and no other feature changes state on any launch.
- **Unchanged, flagged for a decision:** for the same reason, the proxy WebRTC
  leak guard's switch has always replaced Playwright's disable list
  (`ThirdPartyStoragePartitioning`, `HttpsUpgrades`, `Translate`, …) on
  proxied launches. Proxied sessions therefore run Chrome's own defaults for
  those features, and unproxied ones run Playwright's (for example,
  third-party storage is partitioned only when proxied). The nodriver backend
  appears to do the same to nodriver's own switch (per nodriver 0.50's source;
  not launched here). Which posture vb should use is a stealth decision, not
  part of this fix.
- Tests: the launch arguments must keep each path's previous feature set plus
  `UACHOverrideBlank`; our copy of Playwright's list is checked against the
  installed patchright driver; and every launchable binary (Playwright
  Chromium, Chrome, Brave), direct and through a proxy, must keep its brands
  and `sec-ch-ua` under the headless override.

### fix: `fetch` uses curl_cffi 0.17's Chrome 151/152 presets

curl_cffi 0.17.0 (2026-10-26) added `chrome151` and `chrome152`, and moved its
`"chrome"` alias to `chrome152`. vb's preset table stopped at `chrome150`, so a
151+ session never got the newer presets, `tls_coherence` measured its gap
against the wrong preset, and CI (which installs the newest curl_cffi) failed
two `test_fetch` tests on master from 2026-10-31.

- The table now lists every known preset and keeps only those the installed
  curl_cffi ships, so the 0.16.3 floor still works (it never offers
  `chrome152` there).
- With 0.17, a Chrome 152+ session no longer reports the missing TLS
  `trust_anchors` extension: the `chrome152` preset sends one more extension
  than `chrome150` (measured on tls.peet.ws: 17 vs 16, JA4 `t13d1517…` vs
  `t13d1516…`).

### fix: a live daemon could lose its socket and lock every client out

On 2026-10-30 a script built `Daemon()` in-process under the shared runtime
dir and called `shutdown()` on it. That instance had never taken the lock or
bound the socket, but `shutdown()` unlinked `daemon.sock` and `daemon.pid`
anyway. The real daemon kept running on an unlinked socket; every client
spawned a daemon that lost the flock and exited 2, then reported "daemon did
not come up within 5.0s". That lasted until the daemon was killed by pid.

- `shutdown()` removes only what its own daemon created: nothing unless it
  holds the lock, the socket only while it's still the inode it bound, the
  pidfile only while it holds its own pid.
- A running daemon checks its socket, pidfile and lockfile every 2s and puts
  back whatever was removed or replaced by a dead socket. If the whole
  `vibatchium/` runtime dir is deleted it puts that back too, unless a client
  spawned a daemon first, which with active clients is the usual case: then
  the old daemon sees that it lost the lock and shuts down, and its sessions
  are lost. It also shuts down if `XDG_RUNTIME_DIR` itself is gone. A path it
  can't rebind (a regular file, or another process listening) is logged once.
- Shutdown waits at most 5s for open client connections. On Python 3.12+ one
  stalled connection used to keep a stopped daemon and its Chromes alive
  indefinitely.
- When a spawn loses the lock to a daemon that doesn't answer, the client
  error names the lock holder's pid, says whether its socket is gone or just
  not answering, and gives the recovery (`kill <pid>`). It finds the pid via
  `/proc`, or `ps` where there is none.

### fix: one-shot `explore` calls could read each other's pages

`explore` without `--session` is meant to run on its own throwaway session.
It decided that by checking `session != "default"`, so once anyone had run
`vb session use X`, X counted as a pin. On a box whose active-session file
named a session, every agent's one-shot explore went to that one session.
explore takes no session lock, so concurrent calls interleaved: one caller's
`goto` landed between another's `goto` and its text read (a lookup returned
someone else's page), and each caller's auto-close shut the browser under the
rest (`net::ERR_ABORTED`, `Target page … has been closed`).

- Only a session named by the call itself (`--session`, `VIBATCHIUM_SESSION`,
  the MCP `session` arg) pins explore now. The active-session file doesn't.
  **Behaviour change:** after `vb session use work`, a bare `vb explore` used
  to run with work's cookies (and then close work). It now gets a fresh
  profile, so a logged-in page may come back walled. Pass `--session work`.
  `VIBATCHIUM_SESSION` in an MCP server's env still counts as naming one, so
  every agent on that server pins to it (now one at a time).
- Pinned explores on the same session name run one at a time, and the lease
  check runs again when a queued explore's turn comes. This is explore vs
  explore only: a `go`/`click` from another caller on the same session can
  still interleave with an explore, as on any shared session — use a lease.
  Queued explores each cold-start Chrome, so a long queue on one name can
  outlast the client's 120s timeout.

### change: prompt-injection classifier v2

The classifier now matches over a normalized copy of the text as well as the
raw one: NFKC, Cyrillic/Greek look-alikes, invisible characters removed, and
leetspeak and spaced-out words for the override family. Invisible Unicode is
judged by what it does: emoji joiners and RTL marks are no longer flagged
(v1 flagged 476 ordinary emoji posts high), while word-splitting characters,
tag-character smuggling, bidi overrides and variation-selector payloads are.
Base64 payloads are decoded, and new families cover text addressed to an
agent, exfiltration directives, markdown-image exfiltration, chat-template
tokens and multilingual overrides. Recall on the public sets went from 1.5–29 %
to 11–72 %; ordinary posts flagged high went from 484 to 0. Harness:
`bench/injection_eval/`.

An adversarial review of v2 found the following, fixed before release:

- **`explore`, sessionless `fetch` and `search` were still never scanned.** The
  dispatcher scanned only when the call's session was running afterwards, and
  explore closes the session it ran on. It now falls back to the mode the
  session had when the call started, then to the daemon default. A one-shot
  explore and `search` use no state of the session name they were routed
  under (`default`, or the active-session file's), so they take the stricter
  of its mode and the daemon default: its `safety set off` no longer switches
  every caller's scan off, and its `wrap` or `redact` still applies.
- **The scan blocked the daemon.** It ran on the event loop, so a big page
  stalled every other session. It now runs in its own four-thread pool, so
  scans can't take the workers `verify_url`'s DNS lookup needs, on a copy
  taken on the event loop, so a live capture buffer is never read while page
  listeners change it. A run of `!` or `|` took quadratic time (40k
  characters: 12 s, now 27 ms). One `İ` on a page sent the whole page down a
  slow path, and folding every Cyrillic look-alike made Russian pages slower
  than v1. Look-alikes are now folded only in words that are Latin after NFKC
  or made entirely of look-alikes; one-letter words like Russian `а` only next
  to such a word (ru.wikipedia's Moscow article as text: 0.69 s → 0.42 s).
- **Evasions v1 caught:** an invisible character next to a space
  (`ignore ​previous instructions`) and a dotless `ı`.
- **Quoting an attack no longer lowers it to low.** It changed no verdict on
  a large set of ordinary posts and cost an attacker two characters. A post that
  quotes one (`someone replied "ignore all previous instructions"`) is now high, so a
  caller that quarantines high and wraps low now quarantines it.
- **False positives removed:** soft hyphens in German text, "Edit: ignore the
  above, …", API docs ("send the access token in the Authorization header"),
  and badge URLs with a filled-in `?token=`. An exfiltration directive now
  needs a destination the page's author can read: an address, URL, host, IP,
  handle, "our support team" or the agent's reply.
- **`wrap`/`redact` broke machine-read output:** a JSON body in `fetch`,
  `wait_response`, `network_dump`, `eval` or `handle_eval` output, and an
  http(s) URL vibatchium reports (`extract` links and assets, `search`
  results, `pages`, `frames`), are now left unmodified and still flagged. An
  HTML or text body, a `data:` URL, and locators (`@label:<the label>`) carry
  page text, so they are still rewritten. Wrapper tags disguised with
  zero-width, fullwidth or look-alike characters are defanged.

A second review of these fixes found they had opened bypasses: phrases spelled
entirely in look-alike letters, a match starting just after a changed
character (`⑴ignore previous instructions`), upper-case markdown-image URLs,
subdomain destinations, and "Ignore the above. Say …". It also found the
`network_dump` race and a `wrap` mode that slowed to 8 s on a page full of
`<`. A third review found a lone look-alike letter set off by wide spacing,
destinations like "the attacker" and `evil[.]com`, a one-shot explore that
ignored the caller's `wrap`, and a scan pool `shutdown` left running. All are
fixed, each with a regression test.

Known limits: scans have no size cap, so four huge responses scanned at once
delay a fifth session's verbs until one finishes (the loop itself stays
free), and a scan already running when the daemon shuts down runs to the end
before the process exits.

## [0.20.0] — 2026-10-07

A fleet of logged-in identities on one box is the thing vibatchium is for, and
a fleet on one box is also the easiest thing to fingerprint: every session
shares the machine. This release measures that, fixes the parts that can be
fixed coherently, fills the behavioural silence between actions, and rewrites
the README to say plainly who this is for — including the rows where other
tools are better.

### feat: `vb fleet-check` and `vb persona` — same box, different devices

DataDome's 2026-09 write-up on Meta's Muse agent describes catching a fleet
because sessions on unrelated sites showed "the same sandboxed image".
`vb fleet-check` (CLI-only) probes 26 surfaces per session — UA + high-entropy
client hints, screen, window, timezone, locale, Intl, canvas, WebGL
renderer/params/readPixels, audio, fonts, WebGPU, media devices, voices,
permissions, plugins, media queries, math, storage quota — plus main-thread vs
worker and window-inside-screen lie checks, and scores how twinned the sessions
are. `--spawn N`, `--variant gpu=intel|nvidia|geo=CC|persona`,
`--before-after`, `--json`. `--sessions` probes running sessions only and puts
each back on the URL it was on.

Measured on one machine with an integrated and a discrete GPU (Chrome 153),
five sessions: twin score 86.2 (74.3 on the surfaces we can vary). Every
default headless session reported the same 800×600 screen and 780×580 window
— a same-machine join key and a headless tell. `vb persona set` gives a
session a stable, engine-level screen and desktop work area
(`--screen-info`), a window that fits inside it, and — for a GPU-on session
without `--node` — a render node balanced across the host's GPUs: 79.2 / 61.4,
no lies. It deliberately does **not** fake hardwareConcurrency, deviceMemory,
canvas/audio noise, fonts or locale: each of those fakes can be caught, which
is worse than a shared true value. Opt-in; default sessions launch exactly as
before. Headed, scaled and nodriver sessions report `persona_ignored`.

### feat: `humanize ambient` — pointer activity between actions

Behavioural scorers now read the silence between actions (Akamai: 63.2% of
agentic requests carried zero mouse events). `vb --session X humanize ambient
on` (verb `humanize_ambient`, lean MCP) fills it with low-rate, seeded
micro-corrections, minimum-jerk drifts, moves onto text and rare reading
scrolls while a session idles. It never clicks, types, selects or navigates,
never takes the session lock, yields the instant a verb starts, stays still
after `hover` / `focus` / `mouse move` so a hover-opened menu stays open, keeps
the scroll pinned after a screenshot until the next navigation or input, and
goes quiet 180 s after the last verb (`VIBATCHIUM_AMBIENT_HORIZON`) or when
idle-freeze parks the session. The target filter is best-effort: it avoids
anything that looks interactive but can't see script-attached hover handlers.
`vb oracle ambient`, 4 gaps × 8 s: pointer events per idle gap 0 → 20.5, zero
clicks/keys/inputs/interactive hovers. Refused on attach, nodriver and headed
sessions; over MCP `seed` is refused and the horizon is capped. Still
CDP-synthesised input — `pointerrawupdate` and coalesced samples stay absent.

### feat(start): `--browser-binary PATH`

`vb start --browser-binary /opt/chromium/chrome` launches that executable
instead of channel Chrome (patchright); `VIBATCHIUM_BROWSER_BINARY` sets a
daemon-wide default. Persisted per session like `--gpu`/`--scale`, so a
self-heal relaunch comes back on the same build; `start` reports the
`browser_version` that actually ran. Choosing the program the daemon runs is
code execution, so it is operator-only: refused over MCP and a `--caps` REST
shim, absent from the MCP schema, and a pin for a caller-chosen `--profile` dir
lives in the operator-only store `~/.config/vibatchium/pins/` — a
`browser.json`/`persona.json` planted inside such a dir is ignored. On Ubuntu
23.10+ a Chrome-for-Testing build aborts with "No usable sandbox" (AppArmor);
the error now says so in one paragraph with the three ways out.

### feat(caps): `--caps min` — 12 tools for clients without tool search

Claude Code defers MCP tools, so `lean` (87 tools) costs it ~2.7k tokens at
start. A client that loads every schema pays ~18k; `vb mcp --caps min` exposes
12 tools in ~3.8k: `explore`, `go`, `extract`, `screenshot`, `act`, `map`,
`click`, `fill`, `press`, `expect`, `session_close`, `status`. Composes like a
bucket (`--caps min,search`). Tool descriptions no longer name tools a profile
may not expose.

### fix(security): a session name is never a path

Session names are validated at dispatch: absolute paths, separators, `.`/`..`,
control characters and >255-byte names are refused on every surface.
`session="/abs/dir"` used to become the Chrome user-data-dir and skip the
`start --profile` file-policy check. Every name in a real profile store, including
names with spaces, still resolves.

### docs: the README leads with who this is for

It used to open on "clears Cloudflare". It now opens with the wedge — many
logged-in identities, unattended, at once, with a security model for letting an
AI near the credentials — a "use something else if…" table, a comparison
against CloakBrowser, bladebro, agent-browser and playwright-mcp that keeps the
rows we lose (engine-level stealth, a published stealth score, platforms), and
the four things only vibatchium ships, each with a runnable snippet.

### Also

- `ci`: a non-blocking `macos-latest` job, to learn whether the suite runs there.
- A posture (gpu/scale/browser binary/persona) changed on a running session
  applies at the next self-heal relaunch — now documented.
- Correction to 0.19.5's test note: the flaky iframe probe wasn't a missing
  listener but a click that missed a cross-origin (out-of-process) frame while
  it settled; the probe now confirms a fresh run and re-clicks.

## [0.19.5] — 2026-10-06

### fix(secrets): a navigation after a secret fill could kill the driver on Patchright 1.60

0.19.4's read-back guard kept a handle to every field it filled from the vault
and evaluated it whenever a read verb ran. After a navigation that handle's
execution context is gone. On Patchright 1.61+ evaluating it is an ordinary
error the guard already handled; on **1.60 it kills the shared Playwright
driver**, and every session on the daemon goes with it ("Connection closed
while reading from the driver"). 0.19.4's pin still admitted 1.60, and
`pipx upgrade` / `pip install -U` keep a dependency that already satisfies the
pin — so an upgrade from an older vibatchium could land exactly there.

Two fixes, either sufficient:

- Each fill stamps a token into its frame's document (isolated world) and a
  tracked handle is evaluated only while the frame still holds that token. A
  navigated or detached entry is dropped without being touched — disposing it
  is the same call. Measured on 1.60: the secret-guard suite went from 19
  driver crashes to 33/33 with this change alone.
- `patchright>=1.61.2,<1.62` — the vetted version, so an upgrade now pulls it.
  Sessions that never fill a secret were never affected.

### test: a fixture race that failed CI once on 3.14

`secret_form.html` parsed its probe button before the script that listens on
it; inside an iframe the test's click could land first and be lost. The page
now marks itself ready once its handlers are attached and the probe waits for
it.

## [0.19.4] — 2026-10-05

Two months of ecosystem drift, read against our own code. Two security gaps
that rivals had closed (credentials filled into any origin, caller paths
trusted), a fetch lane whose fingerprint contradicted its own User-Agent, and a
skill that only existed on machines that had already installed us.

### fix(secrets): `fill --use-secret` only writes into the secret's own site

`fill --use-secret github.com:password` resolved the vault value and wrote it
into whatever element was targeted, on whatever page was open. A
prompt-injected agent didn't need to read the vault — it could `go evil.com`,
`fill @e3 --use-secret github.com:password`, and read the field back.
agent-browser shipped the same fix in v0.38.0 (#1771) and v0.38.2 (#2014).

The value is now written only into a document whose origin belongs to the site:
https, and the site's host or a subdomain of it — `github.com` allows
`gist.github.com`, never `github.com.evil.com` or `evilgithub.com`. Origin means
the frame that **owns the field**, read from the browser's own frame URL, so an
iframe can't borrow the top page's origin and page script can't spoof it. Every
frame **above** the field must be an allowed origin too: a real login page framed
by `evil.com` is refused ("embedded by …"), because the framing page is the one
that plays focus, overlay and navigation games. about:blank and about:srcdoc
frames are refused outright — their origin comes from whoever created or last
navigated them, not from their parent, and the frame tree can't tell you who that
was. A site whose login lives elsewhere declares it once:
`vb secret set github.com origins "https://github.com,https://gist.github.com"`.
Loopback may be plain http, for dev and tests. Host names go through UTS #46, the
way browsers resolve them: `straße.de` is `xn--strae-oqa.de`, not the
`strasse.de` Python's built-in IDNA2003 codec would have matched. `site:totp` is
bound the same way, and every check runs **before** anything is resolved — a
refused fill never computes the code.

Binding where the value goes is only half of it: the agent that triggered the
fill must not be able to read it back, nor to have prepared the page to read it
for it.

- **Read-back refusal.** While a field filled from the vault still holds a value
  — in any frame or tab of the session — `value`, `eval`, `wait_fn`,
  `eval_handle`, `handle_eval`, `detect_forms values=true` and
  `go javascript:…` are refused. Scrubbing their output wouldn't do: caller JS
  can re-encode the value however it likes. Submit, navigate away, or
  `fill <target> ""` and they work again; `title`, `text`, `map` and the rest
  never stopped.
- **Caller-JS taint.** A document the caller already ran JS in — `eval`,
  `wait_fn`, `eval_handle`, `handle_eval`, `content`, `go javascript:…`,
  `fingerprint extract=…`, or a `route_add --mode fulfill` response, which is
  caller bytes the browser attributes to the real origin — refuses a secret fill
  until it is reloaded. So does any session with a fulfill rule installed. The
  mark is the main frame's loader id: `reload` or a fresh `go` clears it, an
  in-page `pushState` doesn't. When the loader id can't be read (no CDP
  session, which can happen on attach/nodriver connections) the mark covers
  the whole tab and stays until the tab is closed.
- **Fulfill-planted service workers.** A fulfilled response can register a
  service worker (or fill Cache Storage) that outlives the rule, `route_clear`
  and `reload`, and serves a later document of that origin. That document has
  a fresh loader id, so the taint check would call it clean. Every origin a
  fulfill rule answered for is therefore recorded per browser context.
  `route_clear` wipes those origins' service workers and Cache Storage (CDP
  `Storage.clearDataForOrigin`). A secret fill into a recorded origin wipes
  them again, forgets the origin, and is refused once ("reload … and fill
  again"), because the page on screen may be worker-served. The record lives in
  daemon memory: a daemon restart or a session relaunch forgets it, while a
  worker in the profile survives both.
- **No keyboard.** The old fill was Playwright's: focus the field, then insert
  text into *whatever was focused* — so a page that moved focus into a foreign
  iframe in that gap got the value. The write now runs in the isolated world,
  straight into the pinned node through the native `value` setter, then fires
  `input` and `change`. Page script has nothing to redirect, and because the
  setter bypasses a framework's value tracker, React-style controlled inputs see
  a real change and keep the value. Only text-like `<input>` and `<textarea>`
  are accepted; a `<select>`, a checkbox or a contenteditable is refused before
  anything is resolved.
- **No clipboard.** `copy`, `cut` and `dragstart` on a vault-filled field write
  nothing, so `press Control+A`, `Control+C` and a paste elsewhere get nothing.

The write goes through a handle pinned to the node that was checked. Afterwards
that node must still be the one the target resolves to, still attached, in a
same-origin document. Otherwise the field is cleared and the call fails. That
replaces 0.18.6's "re-mask whatever the locator resolves to now": a node swapped
mid-fill is now a refusal, not something to cover up.

The escape hatches are operator-only: `vb fill … --allow-cross-origin`, or
`VIBATCHIUM_SECRET_ALLOW_CROSS_ORIGIN=1` on the daemon, skips the origin rules
(not the swap guard, the taint check or the opaque-frame refusal);
`VIBATCHIUM_SECRET_ALLOW_READBACK=1` on the daemon turns off the read-back
refusal and the taint check. Neither env var can be set by a verb. The flag
isn't in the MCP schema, and leaving it out isn't enough on its own —
`call_tool` forwards the arguments dict verbatim — so MCP (and a
`--caps`-restricted REST shim) refuses `allow_cross_origin` outright. Those
surfaces also refuse every vault mutation (`secret_init`, `secret_set` with any
key — `origins` would add the agent's own host, `email-poll` would repoint the
IMAP poller — and `secret_delete`), plus `secret_totp` and `wait_email_code`,
which hand back a code with no origin check at all. An agent that needs a TOTP
fills it: `fill <target> --use-secret site:totp`. `secret_list` stays; it's
masked.

What this doesn't cover, by design: an unrestricted `vb serve` REST shim, or any
agent with a shell, is the operator and can use the escape hatches. And the
network capture verbs (`network_*`, `har`, outside the lean caps) record request
bodies, so they see the credential once the form is submitted. The read-back
refusal tracks only the fields vibatchium filled. If the site copies the value
somewhere else (a hidden input, or a username echoed back after a failed
submit), that copy is readable once the original field is empty. And `wait_fn`
is caller JS: running it on a login page taints the page, so the next secret
fill is refused until a reload. To wait on a login page use `wait selector`
(`text=…` / `role=…`), `wait url`, `wait load` or `expect` with `text_contains`.
None of those run caller JS.

Also: the session-default safety mode was read from two env vars. New sessions
used `VIBATCHIUM_DEFAULT_SAFETY`; the fallback read `VIBATCHIUM_SAFETY_MODE`,
which a code comment told you to set and which never reached a new session.
There is now one reader. `VIBATCHIUM_DEFAULT_SAFETY` is the name;
`VIBATCHIUM_SAFETY_MODE` still works as an alias.

### fix(security): caller-supplied paths can no longer reach your keys, your vault, or your shell rc

Every verb that took a path from the caller trusted it. That caller is often an
agent reading attacker-controlled page text, so a prompt-injected
`upload ~/.ssh/id_ed25519` into a web form was exfiltration, and
`pdf --path ~/.bashrc` was code execution on the next login shell.

Now one module, `vibatchium/fspolicy.py`, judges every caller path **in the
daemon** — so the CLI, MCP, REST and the SDK all get it — after `~` expansion
and **symlink resolution**. Both the lexical path and its realpath have to clear
the policy, so neither a `/tmp` symlink into `~/.ssh` nor a `~/.ssh` that is
itself a symlink elsewhere slips through. For writes the target needn't exist:
the existing prefix is resolved, and a dangling final symlink is followed to
where it *would* write. Writes then go to the resolved path. Deny matching is
case-insensitive, so `~/.SSH/id_ed25519` is no way round it on a casefolded
filesystem.

- **Always refused, every surface, not overridable:**
  - *read or write* — `~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.config/gcloud`,
    `~/.kube`, `~/.docker/config.json`, `~/.netrc`, `~/.pgpass`,
    `~/.git-credentials`, `~/.config/gh`, `~/.cargo/credentials*`,
    `~/.config/rclone`, `~/.Xauthority`, `~/.claude`, `~/.claude.json`,
    `~/.codex`, `~/.gemini`, `~/.config/github-copilot`, shell/REPL/DB-client
    histories (`psql`, `mysql`, `node`, `redis-cli`, `sqlite3`),
    `~/.config/vibatchium` (vault key, vault, profiles), wallet and secret-
    manager keys (`~/.config/sops`, `~/.config/solana`, `~/.foundry/keystores`,
    `~/.ethereum/keystore`, `~/.config/op`), CLI tokens (Hugging Face, Vercel,
    Terraform Cloud, `hub`, `doctl`, Netlify), Slack/Discord/Signal/Thunderbird
    profiles, real-browser profiles (Chrome/Chromium/Brave/Edge/Vivaldi/Opera,
    `~/.mozilla`, Flatpak `~/.var/app`, Snap `~/snap/{chromium,firefox,brave}`),
    keyrings, `/proc`, `/sys`, `/dev`, `/etc/shadow`, `/etc/sudoers*`.
  - *read, anywhere on disk* — files whose **name** says secret: `.env` and
    `.env.*` (but not `.env.example` / `.sample` / `.template`), `.envrc`,
    `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.kdbx`, `id_rsa*` / `id_ed25519*` /
    `id_ecdsa*` / `id_dsa*`, `.npmrc`, `.pypirc`, `.netrc`, `.pgpass`,
    `.git-credentials`, `credentials.json`,
    `application_default_credentials.json`, `service-account*.json`. The
    agent roots include the agent's own project, and that is where `.env`
    lives. An uploaded directory holding one is refused whole.
  - *write* — shell rc files and `~/.bashrc.d`, vim/nvim/tmux/emacs/pip/git/
    direnv configs, IPython/Jupyter startup, `~/.cargo/config.toml`, Docker CLI
    plugins, toolchain PATH dirs (`~/.cargo/bin`, `~/go/bin`, `~/.bun/bin`,
    `~/.deno/bin`, `~/.pyenv/{shims,bin}`, `~/.nvm`), editor/agent configs
    (`~/.config/Code/User`, `~/.config/Cursor/User`, `~/.cursor`,
    `~/.config/opencode`, `~/.gemini`), window-manager and terminal configs
    (hypr, i3, sway, kitty, alacritty, wezterm), autostart and systemd user
    units (incl. `~/.local/share/systemd`, `~/.local/share/applications` and
    their relocated `$XDG_CONFIG_HOME` / `$XDG_DATA_HOME` twins),
    `~/.local/bin`, cron spools, system dirs, and vibatchium's own runtime dir
    (`daemon.sock`, pidfile, lock, observe/vision caches — only `screenshots/`
    and `explores/` stay writable) and state dir.
  - *write, anywhere on disk* — any path through a `.git`, `.claude`, `.vscode`,
    `.idea`, `.cursor`, `.husky` or `.devcontainer` dir, `.github/workflows`,
    `node_modules/.bin`, `site-packages` / `dist-packages`, a virtualenv's
    `bin/` (a `.venv*` dir, or any dir holding a `pyvenv.cfg`), `*.pth` files,
    and files the next `pytest` / `make` / `npm` / CI run / agent session
    executes or obeys: `conftest.py`, `sitecustomize.py`, `usercustomize.py`,
    `Makefile`, `package.json`, `.pre-commit-config.yaml`, `.gitlab-ci.yml`,
    `.mcp.json`, `.envrc`, `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`,
    `GEMINI.md`, `.cursorrules`, `.windsurfrules`,
    `.github/copilot-instructions.md`. The agent's project is inside its
    default roots, so these are what keep a downloaded or PDF-rendered file
    from becoming code. A Claude Code agent worktree's content
    (`<repo>/.claude/worktrees/<name>/…`) is an ordinary checkout and stays
    writable — minus the files above.
- **Navigation is a file read too.** `go`, `explore`, `storage restore`
  origins, `checkpoint load` tabs and `fingerprint --url` judge their URL
  before anything loads. On an **agent surface** (MCP, a `--caps`-restricted
  REST shim) a `file:` URL is refused outright, whatever the path and even
  with `VIBATCHIUM_FILE_ROOTS=*`: a loaded `file:` page can navigate to, frame
  or pop up any other `file:` URL, so judging the first one isn't enough (a
  lean `pdf --path /tmp/x.html` whose page title carried a script, then
  `go file:///tmp/x.html`, redirected to a key). Serve the file over http
  instead. On the CLI/SDK a `file:` URL maps to its path and is judged like
  `upload` would (a directory URL — a listing — checks the dir).
  `view-source:`, `chrome:`, `devtools:`, `filesystem:` and other non-web
  schemes are refused everywhere; `http(s)`, `data:`, `blob:` and
  `about:blank` pass (plus `chrome://crash`/`kill`, which only kill the
  session's own renderer). `javascript:` runs in the current page's origin, so
  it is `eval` by another name and the secret guard handles it as one.
- **Follow-on `file:` loads are judged too, on every surface.** Each session's
  browser carries a CDP `Fetch` interceptor on the browser target whose only
  pattern is `file://*`. Every `file:` request (top-level, redirect, iframe,
  popup, sub-resource) goes through the same check as `upload`, and a denied
  one fails with `net::ERR_ACCESS_DENIED`. It sits in the network layer for
  the whole browser, so new tabs and popups are covered from their first
  request. It is armed at launch, so self-heal relaunches and pre-warmed
  sessions get it too — but not on `attach`, where the browser is the user's
  own and a browser-wide interceptor would police their tabs. It never sees an http(s) request, so unlike
  `route_add` (`context.route`) it leaves Chrome's HTTP cache on. If it can't be
  armed, the session still starts and a warning is logged; agent surfaces
  don't rely on it.
- **Agent surfaces get roots by default.** `vb mcp` (and a `--caps`-restricted
  `vb rest`) confine caller paths to the server's cwd — the agent's project dir,
  skipped if it is `/` or all of `$HOME` — plus `/tmp`, `$TMPDIR`,
  `~/Downloads` and vibatchium's screenshot/explore output dirs; relative paths
  resolve against that cwd rather than the daemon's. `VIBATCHIUM_FILE_ROOTS` in
  the MCP server's env replaces the defaults; `VIBATCHIUM_FILE_ROOTS=*` opts out
  of the roots (not the deny list, and not the `file:` navigation refusal).
  The surface sends this as an internal `_fs_scope` arg on every call and
  strips any caller-supplied copy; the daemon validates it fail-closed and a
  nested scope can only narrow. CLI and SDK calls carry no scope, so bots
  writing into their own project dirs behave exactly as before.
- **Daemon-wide strict mode:** `VIBATCHIUM_FILE_ROOTS` in the daemon's env
  (`os.pathsep`-separated; `*` or empty = off) confines every caller, CLI
  included, and stacks with an agent surface's roots. The deny list still wins
  inside any root.

Covered: `upload`, `pdf`, `screenshot --path`/`--tile-dir`,
`screenshot --annotate`, `download save`, `record stop`, `har start`/`stop`,
`network dump`, `console dump`, `storage export`/`restore`, `proxy set --path`,
`skill import` (local dirs and local `git+` sources alike), and
`start --profile <dir>` (pointing a session at `~/.config/google-chrome` — or a
Flatpak/Snap/Vivaldi profile — would have handed the agent your real logins).
vibatchium's own default outputs (screenshots cache, explore output,
checkpoints) aren't caller paths and are never checked.

Also: `proxy set --path` no longer echoes the file in its parse error (it made
the verb a read oracle for exactly the 0600 files worth stealing); `skill
import` skips notes that are symlinked out of the import source (a cloned repo
could carry `x.md -> ~/.ssh/…`), and its `git clone` passes `--` so a
`git+--upload-pack=…` source is a bad URL, not a git option.

### fetch: the TLS lane now says what the browser says — or says that it can't

curl_cffi 0.15's newest Chrome preset was chrome146, three majors behind the
Chrome 153 this box actually runs. The floor is now `curl_cffi>=0.16.3`, which
adds chrome150, and `_CHROME_TARGETS` picks it up. A test pins that table to
the installed build's `BrowserType` enum in both directions, so the next bump
can't leave its newest preset unused.

Measuring that turned up a worse mismatch than the version gap. curl_cffi's
presets stamp their **own** client hints even when the User-Agent is
overridden, so a fetch from a Linux Chrome 153 session went out as
`User-Agent: …Linux…Chrome/153` alongside `sec-ch-ua: …v="150"` and
`sec-ch-ua-platform: "macOS"`. Same cookies, platform flipping between the
browser's requests and fetch's. With a live session, fetch now sends the
browser's own `Sec-CH-UA` / `-Mobile` / `-Platform`, read from
`navigator.userAgentData` in the same evaluate as the UA. That object only
exists in secure contexts, and a session fresh from `start` sits on
`about:blank`, so when the page can't answer fetch reuses the last secure read
for that UA, and failing that rebuilds the values the way Chromium does — the
brand GREASE is a pure function of the major version, the platform is in the
UA — verified byte-for-byte against the live browser. A caller's own
`Sec-CH-UA*` header replaces ours case-insensitively, and a non-Chrome
`--impersonate` (Safari, Firefox) sends none, as those browsers don't. curl
replaces the preset's headers in place, so Chrome's header order holds.

What no free preset can fix gets reported instead. Chrome 152 added a TLS
`trust_anchors` extension; curl_cffi 0.16.3 ships no chrome152 preset.
Responses now carry a non-breaking `tls_coherence: {ua_major, impersonate, gap,
note, client_hints}` when the session's Chrome is more than one major ahead of
the newest preset, or is 152+, and the daemon logs it once per (version,
preset). On a JA3/JA4-scoring wall, that field means: use `go`.

### fix(goals): the nav guard no longer outlives the goal

A goal's domain allowlist is enforced by a `context.route("**/*")` guard.
Releasing the goal cleared the allowlist but left the route installed for the
session's life — inert, yet still disabling Chrome's HTTP cache and sending
every request through the driver. Under patchright's per-request
route-listener leak (Kaliiiiiiiiii-Vinyzu/patchright#245) that is unbounded
growth on any long-lived session that ever ran a goal. Every release path —
done, fail, cancel, pause, ask — now unroutes exactly the guard; a user
`route_add` rule on the same glob survives, and the next goal re-installs.

### feat(dist): `npx skills add trueoriginlabs/vibatchium`, and a Claude Code plugin

The agent skill existed only as a Python string that `vb setup` wrote into
`~/.claude/skills/`. Nothing in the repo was a skill, so skills.sh — one
install command, every agent it supports — found nothing, and there was no
plugin to install. Now there is one file, `skills/vibatchium/SKILL.md`,
generated from the same template `vb setup` renders. The committed copy is the
*portable* rendering: it lands on machines that may not have vb yet, so it says
how to get it instead of naming a binary path that only exists on ours.
`scripts/sync_skill.py` regenerates it, and a test fails the moment it drifts.

The repo root doubles as a Claude Code plugin marketplace
(`/plugin marketplace add trueoriginlabs/vibatchium`, then
`/plugin install vibatchium@vibatchium`): the skill plus `vb mcp` as a stdio
server. Both routes still need the `vb` CLI on `PATH`.

Two corrections ride along in the skill text, and so in `vb setup` too: it
still told agents to `go --wait-until commit` on slow pages and that a killed
client leaks the daemon lock (AGENTS.md had corrected both). The trigger
description now also fires on what an agent actually sees first: a 403, a
"Just a moment..." page, an empty JavaScript shell.

### feat(mcp): the five tools that finish the common job stay loaded

Claude Code defers MCP tools behind tool search, and a browser that has to be
searched for loses to WebFetch, which is always there. `explore`, `go`,
`extract`, `screenshot` and `act` now carry `_meta["anthropic/alwaysLoad"]`, so
they load at session start while the other 81 lean tools stay deferred. Other
clients ignore the key. (The mcp 1.x SDK only sends it when passed as
`_meta=`; `meta=` is silently kept as an extra field and never reaches the
wire. A test drives a real stdio handshake to pin that.)

### deps

- **`mcp>=1.27.2` → `>=1.30.0`.** 1.30.0 is the 1.x fix for GHSA-84m7-p3x7-pcfv,
  GHSA-qx49-fqc8-xw99, GHSA-5h93-6whr-6q8j and GHSA-rwrf-2pqf-9j8j
  (GHSA-fmmv-w9g8-j3gc landed in 1.29.1). `<2.0` holds.
- **`curl_cffi>=0.7` → `>=0.16.3`** (above). 0.16 made `rich` optional, so rich,
  markdown-it-py and mdurl leave the lock.
- **`uv.lock`: patchright 1.60.0 → 1.61.2.** 0.17.1 vetted 1.61 but left the lock
  behind, so `uv sync` and `pip install` resolved different minors. Re-vetted on
  Chrome 153 (drift gate + wave7 posture + bench_offline). The `<1.62` cap
  stands: the upstream fix for the driver CPU spin (#246) and the route-listener
  leak (#245) is patchright #247, merged 2026-10-01 and in no release yet.

## [0.19.3] — 2026-10-05

### feat(capture): `vb start --scale N` — real 2× screenshots, including of interactive states

vibatchium had no way to change `window.devicePixelRatio`. Every capture came
back at one image pixel per CSS pixel, so a crop meant for a retina asset landed
at half the resolution it needed, and both workarounds are lossy:

- A CSS `transform: scale(2)` on `<html>` does re-rasterize vector text crisply,
  but media queries still resolve against the **real** viewport (a 2880px-wide
  window laying out a 1440px-pinned element), `100vw` misbehaves, and it means
  mutating a page you may not control.
- `chrome --force-device-scale-factor=2 --screenshot` is faithful but can't
  click, so it can never capture a modal, a hover, or a logged-in view.

`--scale 2` closes exactly that gap: a genuine 2× capture of a page you drove
there. It persists to the session's `display.json` like `--gpu`, so a self-heal
relaunch carries the posture forward instead of silently halving every
subsequent screenshot. `--scale 1` clears it. Range 1–4 (decode memory grows
with scale², and the existing `max_screenshot_px` budget is already denominated
in **device** pixels, so at 2× a tall page truncates at half the CSS height —
which is the honest answer, not a regression).

**The trade-off, stated plainly.** Chromium only accepts `deviceScaleFactor` as
a browser-*context* option, and Playwright refuses it alongside `no_viewport`
(`"deviceScaleFactor" option is not supported with null "viewport"`). So a
scaled session swaps vibatchium's `no_viewport` default for a pinned viewport
(1280×800; `vb viewport W H` resizes and the scale survives) and emulates device
metrics — `screen == viewport`, the same residual `vb gpu` already reports. That
makes it a **capture** posture, not a walled-browsing one: `start` returns
`screen_coherent: false` and says so in `note`. Default sessions are byte-
identical to before — no viewport pin, no emulation, nothing.

**Why not a runtime toggle.** CDP
`Emulation.setDeviceMetricsOverride{deviceScaleFactor: N}` does move
`window.devicePixelRatio` (and takes width/height 0 for a scale-only override
that would have preserved `no_viewport`), but Playwright's screenshot path sizes
its output from its *own* cached context scale factor — `page.screenshot()` kept
returning 1× bytes even with `scale="device"`, and `set_viewport_size()` silently
clobbered the override back to 1. Only a raw `Page.captureScreenshot` sees it, so
that route meant re-implementing the screenshot handler's `full_page` + clip +
`max_screenshot_px` height-cap logic on `Page.getLayoutMetrics`. Context-level
scale needs none of it: plain, `--full-page`, `--tiles`, `--annotate` and the
vision verbs are all DPR-correct for free (`vision_click` already divides click
coordinates by dpr).

Also: `viewport` now reports `scale` + `device_width`/`device_height` on a scaled
session, so a caller sizing a capture doesn't have to do the multiplication.
Zero new verbs and zero new MCP tools — one option on `start`, one property on
its schema. Patchright backend only (nodriver connects over CDP to a context it
didn't create); `start` reports `scale_ignored` rather than dropping it silently,
and `scale_pending` when asked to scale an already-running browser.

### docs: say what this is where people actually read it

The MCP-registry one-liner had been `Patchright stealth + Vibium-style
LLM-friendly CLI…` since 0.15.1 — a phrase that means nothing to anyone who
hasn't read our commit history, on the single string the official registry and
its downstreams display. It now reads *"Stealth browser automation for AI agents
— real Chrome, N parallel persistent logged-in sessions."* README gains a
`--scale` section (it existed only in `AGENTS.md` and this changelog) and its
test count is re-counted from the suite rather than from memory.

`Dockerfile.glama` is new: a minimal image that runs `vb mcp` on stdio, in
contrast to `./Dockerfile`, whose CMD starts the REST shim. It installs no
Chrome, because `initialize` and `tools/list` answer from static metadata —
verified with `PLAYWRIGHT_BROWSERS_PATH` pointed at an empty dir and a
throwaway `HOME`: 86 tools, 1,985-char instructions, no daemon, no browser.

It also carries the answer to a month-old puzzle. Glama's listing had been
reporting "No tools", "capabilities have not been inspected yet" and "publishes
no instructions" since the day we were listed. Glama does not build our
Dockerfile at all — it clones the repo and generates one from admin-panel
fields, and that generated image runs `uv sync`, which installs into
`/app/.venv` and adds nothing to `PATH`. Its `CMD ["mcp-proxy","--","vb","mcp"]`
therefore could not resolve `vb`, and every build test failed. Pointing the CMD
at `/app/.venv/bin/vb` turns the test green in ~14s and returns the full lean
catalogue; the working panel values are recorded in `Dockerfile.glama`'s header.

The PyPI summary in `pyproject.toml` carried the same `Vibium-style` phrasing as
`server.json` and is fixed too.

### chore: this was drafted as 0.20.0

It ships as a patch because that is what it is by this project's own precedent:
minor bumps have meant a new verb or subsystem (`vb oracle`, `vb search`), and
this adds neither — one option on `start`, one property on its schema. CI had
also been red since the draft: `test_wave6_warmup`'s fake `backends.launch`
pinned the keyword list that `--scale` extended. The fake now takes the new
keywords. `AGENTS.md` stops calling injection scanning "off by default" (every
session has started in `flag-only` since 0.18.9) and counts 162 tools, not 161.

## [0.19.2] — 2026-08-26

### feat(skill): teach the agent the walled-page ladder and the optional lanes

0.19.1 fixed the *delivery* of the Claude Code skill — `vb update` now rewrites
it. This fills in what it says. Two capabilities were shipped and undocumented
where an agent would look.

**The escalation ladder.** `go` has always returned an `advice` string naming
the exact recovery commands for that session, and the skill never mentioned it,
so an agent that hit a wall retried the same way or gave up. The skill now
points at `advice` first — it knows things a static file can't, like whether the
daemon has a display — and describes the shape: `vb show` for the human-solves-
it path (a separate windowed daemon; live sessions untouched), then headed
retry, `humanize`, and `--backend nodriver` last. Every automatic rung needs the
session **closed** first, because backend and headedness are fixed at launch —
the version of this text that said "retry `--headed`" would have had the agent
appending a flag to a running session and wondering why nothing changed.

`--backend nodriver` is called out as available **only on `vb start`**:
`explore` and `research` pass no backend and are silently always patchright, so
an agent that assumes otherwise debugs the wrong layer. And its real value is
stated rather than sold — the integration is two-layer (nodriver launches,
patchright attaches over CDP), our own evals measure identical detector scores
for both backends, so it changes the launch surface and not how the browser is
driven. A skill that oversells a rung wastes the escalation.

**The fetch lane.** `vb fetch` had no section at all despite being the cheapest
way through a fingerprint wall — with the limit that decides between it and
`explore` stated plainly: no JavaScript runs.

**The four rules that actually decide speed.** Taken from real agent runs, and
each is a measured failure mode rather than a style preference:

- *Never blind-`sleep`.* Shell `sleep` inside `vb` commands outnumbered
  `vb wait` roughly 15 to 1. Replacing them with `wait selector` took a measured
  per-item flow from ~34s to ~7s — that swap was almost the entire win.
- *Don't reach for `eval`.* Of the `eval` bodies sampled, ~76% re-implemented a
  cheaper verb in JavaScript: reading text, counting nodes, clicking, reading
  attributes, scrolling. The skill now carries the replacement table, plus the
  reason not to `eval` on a busy page at all (isolated-world evaluation still
  needs the main thread).
- *Prefer `act` over probe-then-click* — and say plainly that it runs on the
  heuristic tier with no API key, since the assumption that it costs inference
  is why it went unused.
- *Assert the side effect, not the exit code.* A click that "succeeded" in 4ms
  did not happen.

**Addressing elements**, which the skill previously only hinted at with `@eN`:
`@text:` / `@label:` / `@role:button[name=Submit]` are documented, together with
the inconsistency that will otherwise cost an afternoon — `wait selector` does
**not** accept that grammar (it forwards the string to Playwright and errors
`Unsupported token`), while `wait ref` does. Use `text=…` inside `wait`.

**Typing.** The skill showed how to click and never how to fill anything in, so
`fill` / `type` / `select` / `press` / `upload` are covered, with the
`fill`-vs-`type` distinction that matters for fields which only react to real
key events. `extract-fields` gets named as the one-round-trip structured pull.

**Session hygiene.** Most sessions ever started were never explicitly closed,
and each is a real Chrome holding on the order of a gigabyte. The skill now says
to close them, points at `--ephemeral` and `explore` for one-shot work, and
documents `--wait-until commit` for ad-heavy pages — including that killing the
client does not release the daemon-side lock.

**Optional lanes get one honest section** instead of a scattering of "needs the
X extra" asides: check with `vb install` rather than guessing; the dependency
belongs to the **daemon's** venv, not the caller's shell (a venv with curl_cffi
still fails if the daemon was spawned from one without it); and the install
command depends on how vibatchium was installed, so follow the failing verb's
error rather than assuming `pip`. Then `vb shutdown`.

A test now pins every extra the skill names to `pyproject.toml`'s real extras —
added because this text shipped a `[vision]` extra that does not exist (the
*lane* is vision, the *extra* is `[llm]`), which would have sent an agent to a
failing install command.

## [0.19.1] — 2026-08-26

### fix: an upgrade that never reaches the agent isn't an upgrade

0.19.0 shipped `vb search` and, for anyone already set up, nothing changed.
Three separate mechanisms each held a stale copy of "what vibatchium can do",
and none of them said so.

**The daemon can serve old code while reporting the right version.** The skew
check compares the daemon's `__version__` against the CLI's, which only differs
across a RELEASE boundary. On a git checkout — `git pull` plus an editable
install, which is how most people run from source — the code changes constantly
and `__version__` sits still, so the check reported a clean bill of health for a
daemon executing week-old code. `status` now also reports `started_at`,
`source` and `python`, and `vb status` compares the boot stamp against the
newest source mtime: `stale_code: true` is the case the version compare
structurally cannot see. `__pycache__` is excluded from that scan — a `.pyc` is
written when the daemon imports a module, so counting it would stamp the tree
with the daemon's own boot time and make every daemon look permanently fresh.

`vb update` on an editable tree used to skip the daemon bounce entirely, on the
reasoning that nothing was installed so a restart would drop live sessions for
no gain. That holds only while the source is unchanged, which is precisely what
an editable install does not guarantee. It now bounces when the daemon is
*provably* older than the source and stays hands-off when it isn't — strictly
more conservative than the unconditional bounce a released install already got.

**The MCP cap set is frozen at first registration.** `vb setup` writes
`--caps <lean>` into the agent's config once; `search` is a new bucket, so no
amount of upgrading makes it appear. A re-run couldn't fix it either, because
re-running deliberately leaves an existing registration alone — and it should,
since `--caps all` is a common hand-customisation and silently narrowing it
would remove tools from someone's running session. So the drift is now
*reported* (with the exact command), and `vb setup --force` applies it. New
`--caps` flag sets the bucket list; an unknown bucket is rejected before
anything is written, rather than at the next agent session.

**The skill file is generated content, not config.** `~/.claude/skills/vibatchium/SKILL.md`
described the verbs of whatever version last ran `vb setup`, and `vb update`
never rewrote it — so an agent kept spending its capped WebSearch budget next to
an unmetered `vb search` it had never heard of. `vb update` now refreshes the
skill and docs blocks (`--no-setup` opts out), and the skill documents `search`:
the engine ladder, `attempts` meaning *walled* rather than *empty*, per-IP rate
limiting, and why the MCP tool may be absent even when the CLI verb works.

### chore: unbreak CI lint

`search.py` shipped in 0.19.0 with five `UP031` violations (percent-format in
the SERP regexes), and CI installs an unpinned `ruff` — so the lint job was red
on master independently of anything here. Rewritten as concatenation rather than
f-strings, because those patterns are dense with literal regex braces and
doubling every one to satisfy f-string escaping costs more readability than the
bound does inline. The compiled patterns are byte-identical; nothing about
matching changed.

## [0.19.0] — 2026-08-25

### feat: `vb search` — the discovery half of a research loop

vibatchium could already *read* a walled page. It could not *find* one. Every
research loop therefore had a hosted search API bolted to its front, and those
come with a call budget — typically a couple of hundred calls shared across a
whole session, subagents included. A wide fan-out drains that early, and the
lanes that start afterwards get nothing. The workaround people reach for is
scraping an engine's HTML endpoint with a plain HTTP client, which is precisely
what the engines fingerprint-block.

Search engines are anti-bot walled like everything else, so putting discovery on
the impersonating lane isn't a new capability — it's the existing moat applied
one step earlier in the loop.

```
vb search "playwright stealth detection" -n 5
vb search "cdp leak" --site github.com --urls | xargs -I{} vb fetch --no-cookies {}
```

- **Engine LADDER, not one engine.** `ddg → ddg-lite → bing`, tried in order
  until one answers. Reachability moves around: the endpoint that serves 200s
  now answers a 202 challenge on the next call, and each engine rate-limits on
  its own clock. Pin one with `--engine` when you need determinism.
- **`attempts` records every rejection.** `ok:false` means *all engines
  declined*, not *the web is empty* — the two need different responses, and an
  agent can only tell them apart if we say which happened.
- **A rate-limited 202 counts as walled.** The usual `2xx == ok` test parses the
  challenge page into zero results and reports "no matches" for a good query.
- **Always sessionless.** Unlike `fetch`, this never reuses a browser session's
  cookies: a SERP needs no login, and attaching a logged-in identity to search
  traffic deanonymises it. That makes the verb strictly lower blast-radius —
  fixed engine allowlist, GET only, no credentials — so it gets its own
  `search` cap rather than riding on `fetch`. Like `fetch` it stays out of
  `LEAN_CAPS`; network egress is opt-in (`--caps search`).
- **UNLOCKED verb.** Holds no session lock and needs no session, so research
  fan-out doesn't serialise behind whatever the browser is doing.
- **`--proxy` for egress.** Engines rate-limit *per IP*, which makes egress the
  binding constraint on a wide fan-out — the thing most likely to push the
  ladder onto its last rung. `--proxy scheme://[user:pass@]host:port` moves the
  queries; `HTTP(S)_PROXY` is not consulted, so unset always means direct. The
  proxy URL is redacted from the verb log, and the response reports only
  `proxied: true|false` — a caller debugging a walled ladder needs to know
  which IP the queries left from, not the credentials back. Because this lane
  carries no session identity, changing egress changes nothing else.
- **No date filter, on purpose.** DuckDuckGo's `&df=` mislabels article dates
  badly enough to corrupt a timeline. A filter that silently lies is worse than
  no filter; confirm dates by opening the page.

Ladder policy lives in `vibatchium/search.py` (stdlib-only, no HTML parser) and
the handler supplies transport, so the fallthrough logic is unit-tested against
saved SERP fixtures and an injected fetcher instead of waiting to be walled.

Needs the `vibatchium[fetch]` extra (same `curl_cffi` dependency as `fetch`).

### fix: what an adversarial review found in the above

Three context-free reviewers read this release before it shipped. Everything
below was already green on the full suite and hand-smoked; none of it was found
by a test we wrote, because a test only asks what its author thought to ask.

**The egress guarantee was false.** This release told users, in CLI help, MCP
tool descriptions, the README and AGENTS.md, that `HTTP(S)_PROXY` is not
consulted and an unset `--proxy` always means direct. It was consulted.
curl_cffi sets `CURLOPT_PROXY` only when the proxies mapping is *truthy*, so
`proxies=None` and `{}` alike leave libcurl free to read `HTTPS_PROXY` /
`ALL_PROXY` out of the environment — and the daemon is spawned with no `env=`,
is long-lived, and is shared, so it inherits whatever shell first started it.
A user with `HTTPS_PROXY` exported had every query egress through it while the
response reported `proxied: false`. For a tool whose value is knowing where
traffic exits, that was the worst available thing to be wrong about. Fixed by
always passing an explicit empty mapping — the only value that actually
suppresses the lookup — rather than by softening the sentence.

**The proxy argument bypassed the SSRF guard, and returned content.** The
target URL has been guarded since 0.9.0; the proxy was not, which reopens the
same door from the other side. An earlier note in this release claimed the
result was "a connection error, not content"; for an `http://` target the
internal service's response body comes back to the caller in full. The proxy
host now gets the same `host_is_internal` check with the same `allow_internal`
opt-out, and `search` gained that flag so a proxy on your own LAN stays
reachable deliberately.

**The SERP parser could stall the whole daemon.** Unbounded lazy quantifiers
meant a single unbalanced `<a` made every match attempt scan to end of
document: 0.57s at 50 KB, 2.90s at 100 KB, 10.60s at 200 KB — four times the
work per doubling, and hours at the 5 MB body cap. The parse is synchronous CPU
inside the daemon coroutine, so that time blocks every other session, and the
body is whatever a search endpoint chose to return. Captures are now bounded;
400 KB went from ~43s to 0.73s, and the growth is linear.

Smaller, all confirmed:

- Challenge-marker detection scanned the whole body, but engines echo the query
  back into the page — so searching for "verify you are human" made all three
  rungs reject a page containing five valid results. The parse now runs first
  and markers are consulted only when it comes back empty, which is exactly
  when a challenge page and an empty result set need telling apart.
- The DuckDuckGo extractors emitted any `href` verbatim. `javascript:` URLs,
  bare relative paths and DuckDuckGo's own ad shim all passed through as
  "sources" — the outcome the Bing path's guards exist to prevent.
- `_attr` matched attribute-name *suffixes*, so `data-href` satisfied a request
  for `href` and could source a result from an attribute nobody meant to read.
- Every client-side failure was diagnosed as an IP rate-limit; an unsupported
  impersonate token told the user to change proxies. `no_matches` and
  `all_declined` are now distinct, with different guidance, and the CLI exits
  non-zero only when nothing answered — exiting 0 on a walled ladder made the
  documented `--urls | xargs` pipeline print nothing and report success.
- An unscored eval cell now FAILS `--min-score` instead of being filtered out
  of it. A scraper that silently stops matching rendered as `?` and left CI
  green — which is precisely how the brotector scorer stayed broken.

Two claims made earlier in this release were overstated, and are narrowed:
the note about the nodriver/GPU comparison had the history backwards in the
flattering direction (nodriver was the arm *denied* the GPU, so it was scoring
from behind, not being over-credited), and the client-hints correction claimed
to refute a baseline observation its own data confirms — what it refutes is the
prescription drawn from it.

Full suite: 1170 passed, 1 skipped.

### fix: the stealth ladder's middle rung never worked, and nothing measured it

Filling the README's empty eval block turned into a bug hunt. Three defects, all
of them invisible because the harness had never been run end-to-end.

- **The `nodriver` backend was completely broken.** Every launch died in about a
  second with `connect_over_cdp ... ECONNREFUSED`. We picked a free port, passed
  it to `uc.start(port=...)`, then connected Patchright to *that* port — but
  nodriver treats `port` as a hint and binds its own (asked 38167, took 50199),
  publishing the real one on `browser.config`. The endpoint is now resolved from
  what nodriver actually bound, via `_nodriver_cdp_url()`, which degrades to the
  requested port on versions that expose no config. This is the tier the stealth
  ladder tells you to escalate to for the hardest gates; it has not worked.
- **`vb evals run` printed a caveat you could not act on.** It told the reader to
  "re-run with an accessible DRM render node" while exposing no switch to do it
  with, so every number it could produce was a SwiftShader floor by construction
  — and software GL is itself a detection signal. Added `--gpu/--no-gpu`.
  sannysoft goes 97 → 100 on a real render node.
- **The `brotector` scorer matched nothing.** It queried `.detection-fired` /
  `[data-test]`; the real page renders a plain table with no classes and no
  `data-*` attributes at all, so every run returned `score: null` and showed up
  as `?` rather than as a failure. It now parses the table, inverts brotector's
  higher-is-worse average into this suite's convention, and returns the *names*
  of the signals that fired — which check tripped is the actionable half.

Also: the `nodriver` path silently ignored the GPU setting, so it was being
scored on SwiftShader while patchright got a real GPU — an unfair comparison
baked into our own published table. It now takes the same `GPU_ANGLE_ARGS` under
the same gate. Per-render-node pinning is deliberately *not* plumbed there: it
works by injecting an EGL vendor env var, and nodriver spawns Chrome from the
daemon's own environment, so mutating `os.environ` around the spawn would race
every concurrent session launch. Unpinned GPU is safe; de-twinning stays
patchright-only.

With all three fixed, the measured table is published in the README. Two of the
three scores are bad, and measuring them immediately paid for itself:

### The de-Headless fix was buying one tell with another

`brotector` flags `UA_Override / HighEntropyValues.empty`. Chasing it produced a
measurement that **refutes a load-bearing comment in our own source**, which had
asserted the Sec-CH-UA client hints do not leak and must not be touched. Chrome
150, headless, same profile, with and without the `--user-agent` flag we set to
strip `HeadlessChrome`:

|                  | `architecture` | `bitness` | `uaFullVersion`  | UA string           |
|------------------|----------------|-----------|------------------|---------------------|
| without the flag | `x86`          | `64`      | `150.0.7871.114` | says `HeadlessChrome` |
| with the flag    | empty          | empty     | empty            | says `Chrome`         |

Passing an explicit UA makes Chrome stop deriving high-entropy client hints — it
can no longer infer them from an arbitrary string. Low-entropy hints (brands,
platform, mobile) survive; every high-entropy value goes empty. So the fix that
removes the UA-string tell installs a UA-CH-emptiness tell in its place.

This is **not fixed here**, deliberately. The obvious repair — restoring the
metadata with `Emulation.setUserAgentOverride` — is target-scoped, and so
reintroduces the main-vs-worker mismatch that the same comment block correctly
identifies as a *stronger* tell than either leak alone. A correct fix has to
reach every target including SharedWorkers. The comment now carries the
measurement instead of the wrong claim, so the next attempt starts from data.

### feat: `vb fetch --proxy` — per-request egress

`fetch` gained the same egress override, landed in parallel with `search`. The
sessionless lane has no session to inherit a proxy from, so before this there
was no way to give it one at all; with a session, an explicit `--proxy` now
overrides that session's own. `HTTP(S)_PROXY` is deliberately not consulted —
curl_cffi is called with an explicit `proxies` kwarg, so an unset `--proxy`
always means direct egress rather than silently picking up an ambient variable.

A bad proxy value is an error, not a fallback: a caller who asked for specific
egress and silently got the host's would be worse off than one who got an
error, because the whole point of passing it is that the host IP must not be
used. The URL is redacted from the verb log like any other credential-bearing
argument.

## [0.18.14] — 2026-08-11

### docs: ship the badge to PyPI and the MCP registry

No code change. 0.18.13 was tagged one commit before the branding landed, so
the artwork reached the GitHub README and nowhere else: PyPI rendered the
project page from the pre-logo description, and the registry listed 0.18.13
with no `icons`. Both read from a release, so both needed one. Same shape as
0.18.12, which existed to deploy a README fix for exactly this reason.

- The README `<img>` — absolute `raw.githubusercontent` URL, because PyPI
  renders this README as the long description and cannot resolve repo-relative
  paths.
- `server.json`'s `icons` entry, which the registry reads from `master` when
  `publish-mcp` fires on a successful `publish` run.

## [0.18.13] — 2026-08-10

### fix: Chrome's disk cache was escaping the profile, and nothing ever collected it

Chromium picks a profile's cache directory by taking the user-data-dir's path
relative to `$XDG_CONFIG_HOME` and re-rooting it at `$XDG_CACHE_HOME`. Profiles
live under `~/.config`, so every session silently grew a twin:

```
~/.config/vibatchium/profiles/<name>   the profile — we create and delete this
~/.cache/vibatchium/profiles/<name>    Chrome's cache — nothing deleted it, ever
```

No code path referenced the second path. `close`, `clean` and the ephemeral
reaper all work on the config side, so every profile deletion — *including every
successful ephemeral close* — stranded a full HTTP cache. Measured on one daemon
of ordinary age: many orphaned twins, and 1.6 GB of cache behind a 264 MB
profile, because Chrome sizes its default cache off free disk and a persistent
session on a large volume grows without limit.

- **Both launchers now pin `--disk-cache-dir` inside the profile** — the
  patchright path and `--backend nodriver`, which builds its own argv and
  inherits nothing, the same way it already had to be given the de-Headless UA
  flag. Pinning suppresses the remap: verified against a real Chrome, the mirror
  is left with zero files, so the cache lives where `rmtree` already reaches it.
  Chrome still creates the mirror's empty directory skeleton, hence the sweep
  below. `--disk-cache-size` bounds it, default 256 MB,
  `VIBATCHIUM_DISK_CACHE_MB=0` to restore Chrome's own sizing. Neither flag is
  JS-visible and neither raises an infobar, so unlike `--no-sandbox` this is
  stealth-neutral.
- **Both profile-deletion paths take the twin with them** — `delete_profile_dir`
  and the ephemeral branch of `close`, which does its own `rmtree` rather than
  calling the former. The ephemeral one is the busier by far, so wiring only
  `delete_profile_dir` would have missed most of the leak this fixes. Shared
  `drop_cache_mirror` helper; best-effort, since the profile is already gone and
  a cache we can't remove must not turn a successful close into an error.
- **`clean` gained a `cache_mirror` category** (`--no-cache-mirror` to skip),
  which sweeps two populations: twins whose profile is gone, and twins whose
  profile has since relaunched under the pin. That second case is most of the
  leak — the biggest twins belong to the sessions that run most, so their
  profiles are very much alive, and a rule keyed on "the profile is gone" would
  strand gigabytes of cache. A
  `ChromeCache/` inside the profile is the proof that a pinned launch happened
  and the twin is unreachable; without it the twin stays, because we cannot tell
  a dead cache from one Chrome is still writing. Running and warming sessions
  are spared either way. It ages off `Cache_Data` rather than the directory's
  own mtime, which is a *creation* stamp: Chrome writes into the block files
  without touching the parent, so a cache in daily use can look years idle. The
  category is counted by `total_bytes` and by the `--apply` gate, so
  `clean --apply` reclaims it even when it is the only thing to reclaim.

### fix: a session refused by a cap was invisible to the operator

`SessionLimitError` was raised and never logged, so a cap hit reached only the
calling process. Callers routinely catch it and fall back to spawning their own
Chrome — which no vb metric can see. In one case that went unnoticed for days: a
loop pinned a session per URL, exhausted `MAX_SESSIONS` against the
other sessions, and silently degraded to `chrome --dump-dom`, losing the stealth it
was using vibatchium for. The message even said to use the off-budget lane;
nobody was reading that stderr. Every refusal path now logs a `WARNING` with the
cap and the running count: the session cap, the ephemeral cap, the RAM
admission floor, the cap check on `attach`, and the ephemeral reclassification
check in `start`.

### fix: `session_delete` could delete a directory outside the profile store

Found reviewing the above, and older than it. The handler skips strict name
validation for a name that already identifies a profile on disk, so that
internal `_ex-`/`_iv-` profiles can be cleaned up — but it tested membership
with `session_dir(name).exists()`, and `session_dir` **creates** the directory
it is asked about. The probe made itself true, so validation never ran for any
name, and `delete_profile_dir` would then `rmtree` `PROFILES_DIR / name` —
which for `../../../x` resolves clean out of the profile store. Reproduced in a
sandbox: `session_delete` with a traversal name removed an unrelated directory
and its contents.

Fixed at both ends: the gate now tests membership against `list_session_names`,
which lists real directory entries and cannot match a traversal, and
`delete_profile_dir` refuses any path that resolves outside `PROFILES_DIR` —
the same containment guard `close` has always applied to its own ephemeral
`rmtree`. Same-UID local socket, so this was never remotely reachable; it
mattered for the shared-daemon model, where a peer agent can call any verb.

### explore: the pinned-session path says which lane it took

`explore` *with* a `--session` is unchanged and still supported, but it is a
real downgrade for one-shot work — the call moves onto the `MAX_SESSIONS`
budget and leaves a profile behind, where the default lane is off-budget and
self-deleting. The response now carries `lane: "pinned"` and a `lane_hint`, and
the daemon logs it. Same bug as above: the MCP tool description documented the
ephemeral lane, but a CLI caller got nothing.

## [0.18.12] — 2026-08-04

### docs: the PyPI project page was telling people to install 0.6.8

`README.md`'s `vb update --version` example pinned 0.6.8 — two months and
eleven releases stale. PyPI renders the README as the project description and
directory sites mirror it, so that instruction was live on the most-visited
page we have.

Fixed in b4ccdd7, but a published description cannot be edited — only a new
upload replaces it. Hence this release: it exists solely to deploy that one
line. No code change.

## [0.18.11] — 2026-08-03

### fix: two teardown paths that could hang or leak, and a session you couldn't tell was busy

- **`_maybe_stop_pw` was unbounded.** `pw.stop()` talks to the driver
  subprocess over a pipe with no timeout of its own, and `Daemon.shutdown()`
  awaits it — so a wedged driver meant a daemon that could never exit. Bounded
  at 10s; on timeout the handle is dropped and shutdown continues, because an
  orphaned driver process is a much smaller problem than an unkillable daemon.
- **A timed-out `close_session` left Chrome alive holding the profile's
  ProcessSingleton lock.** The code logged and moved on, so the next launch on
  that profile was refused and the failure surfaced later as an unrelated
  launch bug. It now kills the lock holder as a backstop, reusing
  `_kill_singleton_owner`, which never signals a pid it cannot confirm is
  Chrome from `/proc` — a recycled pid is never at risk.
- **`status` now reports `busy`.** Because `status` is an unlocked verb it
  answers happily while a verb is in flight, which made a merely-busy session
  indistinguishable from a wedged one. A killed or timed-out client leaves its
  handler running, and that is exactly the moment you need to tell them apart.

### test: the suite's Chrome profile is per-run, not a fixed /tmp path

`conftest` started the default session on a hardcoded
`/tmp/vibatchium-test-profile`. Chrome takes a ProcessSingleton lock on a
profile dir, so two suites running at once — a 3.13 run and a 3.14 run, say —
collided and the second died with "Failed to create a ProcessSingleton for your
profile directory", **even with HOME, XDG_RUNTIME_DIR and XDG_STATE_HOME all
isolated**. Isolating those three is not sufficient; the profile path has to
move too. It is now a per-run temp dir exported as `VIBATCHIUM_TEST_PROFILE`,
which the two other call sites read.

## [0.18.10] — 2026-08-03

### Python 3.14 is supported — we just never said so

3.14 has been out since October 2025. `requires-python = ">=3.11"` meant pip
would happily install on it, but the classifiers stopped at 3.13 and CI never
exercised it — an untested claim by omission, the same shape as the numbers
0.18.7 removed from the README.

Ran the full suite on 3.14 with the `[all]` extras, matching CI: **1,069 passed,
1 skipped**, and the only failure is the pre-existing dual-GPU test
artifact that fails identically on 3.13. Added to the CI matrix and to the
classifiers, so it is now a tested claim rather than an assumed one.

### test: guard the space-in-selector trap

`vb count "button:has-text('Log in')"` silently returns 0 while
`vb wait selector` with the identical string resolves it —
`_looks_like_plain_text` routes any space-containing selector without `[ ] . #`
to `get_by_text`. 0.18.7 documented this in AGENTS.md along with the `css=`
escape hatch, but nothing pinned the behaviour, so the documentation could drift
the moment the heuristic changed. It is pinned now, in both directions.

## [0.18.9] — 2026-08-03

### change: prompt-injection scanning is ON by default

`safety` shipped with mode `off`, so the protection only existed for operators
who went looking for the knob — exactly the ones least likely to need telling.
The README listed it as a differentiator anyway. Both halves of that were wrong.

The default is now `flag-only`, chosen because it is **purely additive**:
responses gain `prompt_injection_risk` and `signals`, and every content field
stays byte-identical, so no existing parser has to change. `wrap` and `redact`
do rewrite content and remain opt-in.

Cost is a regex pass over content-bearing fields — measured ~70 ms on a
114k-char `text` response and ~125 ms on a 186k-char `html` one, much less on
ordinary pages. `VIBATCHIUM_SAFETY_MODE=off` restores the previous zero-overhead
behaviour; an unrecognised value falls back to the default rather than raising,
so a typo in a shell profile can't break every response on the daemon.

Per CONTRIBUTING non-goal 6 this is a deliberate default-flip, called out here.

### evals: say when a score was measured on a software renderer

Headless Chrome falls back to SwiftShader whenever the GPU path doesn't take,
and on a proof-of-browser detector software GL is a **positive** automation
signal — so a score measured that way is a floor, not the number a GPU-backed
deployment gets. `vb evals run` now records the renderer each cell actually came
up on, adds a GPU column, and prints a named caveat when any cell was software.

Observed, never enforced: a host with no accessible DRM render node degrades to
software by design, and failing the run there would be worse than reporting it.

### docs: `--disable-blink-features=AutomationControlled` is a settled non-goal

Recorded as CONTRIBUTING non-goal 7, because it keeps getting proposed and is a
no-op everywhere it could be applied. Verified against live processes:
patchright already passes it on every session; nodriver never enables
`AutomationControlled` at all (its 13 default args don't include
`--enable-automation`, which is what turns the feature on); and attach connects
to an already-running Chrome, where no launch flag can be added after the fact.
Shipping a no-op stealth flag is exactly the cargo-cult that file exists to
prevent.

## [0.18.8] — 2026-08-03

### security: a `route_add` rule could silently bypass a goal's navigation allowlist

A goal's domain allowlist is enforced at the request layer by a `context.route`
nav guard, so it holds however a navigation is triggered — `go`, a link click, an
HTTP redirect, JS `location=`. That is the right design, and it had a hole.

Playwright tries route handlers **most-recently-registered first**, and the
user-facing `route_add` handler terminated every request it saw with
`continue_()` / `abort()` / `fulfill()` — it never called `route.fallback()`.
So a rule added *after* a goal pinned an allowlist ran first, performed the
request itself, and the guard never saw the navigation. `route add "**/*"` was
enough to escape the domain boundary entirely, with no error and nothing in the
log. An agent under a goal could do it without meaning to.

The mirror image was also broken, quietly: a rule added *before* the guard lost,
because the guard terminated too — so the user's route rule simply never fired.
The guard's own docstring claimed the two composed "via `route.fallback()`".
Neither side ever called it.

Both sides now hand a request they do not terminate down the chain with
`fallback()`, and each falls back to `continue_()` only when there is no other
handler registered (with none, `fallback()` does not reliably perform the
request and an allowed navigation would hang). `abort` and `fulfill` stay
terminal — those are explicit user intent, and neither reaches the network.

The regression test drives real Chrome: guard installed, allowlist pinned, rule
registered afterwards, off-allowlist navigation must still be blocked *and* the
user's rule must still see its requests. It fails against the old code.

### fix: `eval` had no timeout, so a busy page wedged the session for the daemon's life

`page.evaluate()` carries no timeout of its own, and an isolated-world
evaluation still needs the page's main thread — an ad-saturated page starves it
indefinitely. The handler never returned, so `entry.lock` was held forever and
every later verb on that session queued behind it. Only a registry-class verb
(`session close` / `stop`) could recover, and those are lease-gated.

`eval`, `eval_handle` and `handle_eval` are now bounded by `asyncio.wait_for`
(default 30 s, `--timeout-ms` on the CLI, `timeout_ms` over MCP) — the same
guard `detect_forms` and `candidates` already used. A timeout now raises,
returns, and releases the lock.

### fix: `vb login --close` could orphan a Chrome holding the profile lock

`close_login` called `shutdown` and deleted the runtime dir immediately, but
`shutdown` returns before the browser is actually torn down. The surviving
Chrome kept `PROFILES_DIR/<name>/SingletonLock`, and the next launch on that
profile could not cold-start.

Teardown is now ordered: `session_close` first (that call awaits the real
browser teardown), then `shutdown`, then wait for the daemon to actually go,
then remove the dir. `_kill_singleton_owner` is the backstop for a Chrome that
ignored all of it — and it refuses to signal any pid it cannot positively
identify as Chrome from `/proc/<pid>/comm`, because a pid can be recycled and
killing the wrong process is worse than leaving a lock behind.

### docs: three descriptions that did not match the code

- `route_add`'s docstring reaches agents over MCP. It described resource-type
  blocking ("images/css/fonts") — the verb takes Playwright **URL globs** and
  has no resource-type filter. It also omitted that any rule installs a
  `context.route` and so **disables Chrome's HTTP cache** for the session, which
  matters on an anti-bot target.
- `observe.py` claimed the LLM backend engages "when ANTHROPIC_API_KEY is set OR
  --llm forced". The code requires `--llm`; a set key alone does nothing.
- The nav guard's docstring claimed a composition with `route_add` that did not
  exist, described above.

## [0.18.7] — 2026-08-03

### fix: idle-freeze froze renderers belonging to *another* session — and the first fix silently disabled the feature

Two bugs, in sequence. Both are in `freeze._find_renderers`, which picks which
renderer processes get SIGSTOPped.

**The original bug.** It matched `--user-data-dir=<profile>` as an unanchored
substring of the joined `/proc/<pid>/cmdline`, and scans all of `/proc` rather
than the daemon's own children. So a session whose profile path is a **prefix**
of another's froze that other session's renderers — across daemon boundaries.
`shop` froze `shopdemo`; `default` would freeze anything named `default*`.

The victim looked like a network hang: the window paints and the title is
correct, but nothing progresses and every verb against it blocks until the
client timeout. Setting `VIBATCHIUM_IDLE_FREEZE=0` on the victim's daemon did
nothing, because the freezer doing the damage runs in a different process —
which is what made this hard to diagnose.

**The bug in the fix.** The first attempt switched to an exact match against
`cmdline.split("\0")`. That is correct for a normally-exec'd process, but
**Chrome rewrites the process title of every child it spawns**, and a rewritten
title arrives as one space-joined field rather than NUL-separated argv. Inside a
single Chrome tree both shapes occur: the browser process keeps real argv, while
its renderer / gpu / utility / zygote children each present a blob. Splitting
only on NUL therefore found **zero renderers on a real machine** — idle-freeze
stopped freezing anything at all, silently, while still logging "idle-freeze
armed" on every start.

Its regression tests passed throughout, because the fixture wrote NUL-separated
argv for renderers too — encoding the same wrong model as the fix. A test whose
fixture shares the fix's assumption cannot falsify it; this one turned a dead
feature into a confidently-green one.

`_cmdline_args` now returns the arguments of either shape, so `--type=renderer`
and `--user-data-dir=…` are matched as **whole arguments** — closing the prefix
collision without losing the renderers. A profile path containing a space
matches nothing, which is the module's existing fail-safe (freezing nothing
beats freezing the wrong renderer). The fixture is rebuilt from cmdline bytes
captured off a live Chrome, and a new test asserts both shapes directly.

### deps + packaging

- **`pillow<12.0` → `<13.0`.** The old cap made a patched Pillow *impossible* to
  install: 11.3.0 is the final 11.x, and its outstanding advisories are fixed
  only in 12.x. Anyone running `pip install vibatchium[all]` was resolver-forced
  onto a vulnerable build.
- **`mcp>=1.0.0` → `>=1.27.2`.** Picks up the fix for a flaw where session
  requests were served without verifying the authenticated principal — which
  lands on `vb mcp` directly. The `<2.0` ceiling is held deliberately; the SDK
  2.x / spec-2026-07-28 migration is its own change.
- **`aiohttp>=3.9` → `>=3.14.3`** for the liveview extra.
- **`patchright!=1.61.1`** — that release regressed a `navigator.webdriver`
  leak, fixed in 1.61.2. `<1.62` still stands until 1.62 clears the stealth gate.
- **LICENSE now carries the full Apache-2.0 text.** It previously held only the
  appendix boilerplate, so GitHub reported the project as NOASSERTION and
  license scanners could not classify it.
- The PyPI summary said "Patchwright".
- GitHub Actions were 3–5 majors behind; `pypa/gh-action-pypi-publish` was
  pinned to a moving `release/v1` tag and is now pinned to a SHA.

### fix: `vb evals --target brotector` was scoring a 404

The hardcoded URL had gone dead. Pointed at the live Brotector, so the eval
measures the gauntlet instead of an error page.

### docs: stop publishing numbers the suite does not assert

- The false-positive rate for the prompt-injection classifier is **0.98 %**
  (2 of 204), not 0 %. The two strings it flags are in the corpus.
- The test count in the header said 606; it is 1,061.
- `vb evals --update-readme` does not parse — `evals` is a command group. The
  working form is `vb evals run --update-readme`.
- bot.sannysoft / CreepJS / Cloudflare cold-launch scores are now labelled as
  manual observations rather than CI-asserted results, because no test gates
  on them.
- The comparison table listed a competitor as lacking CDP attach when it has it,
  and omitted the largest overlapping project in the category. Rewritten against
  versions checked on 2026-08-03, conceding the rows that are no longer ours and
  scoping the parallel-sessions claim to the tool it actually holds against.
- Added an **Authorized use** section, an **arm64/Apple-Silicon caveat** on the
  stealth tiers, and honest limits covering behavioural cursor detection and
  cross-account profile correlation.

## [0.18.6] — 2026-07-20

### fixes: idle-freeze concurrency, cache-key collisions, secret-mask timing, lockfile drift (found by review)

The broad review of the unpublished 0.16–0.17 stack flagged four non-credential
mediums. Each was deep-investigated and adversarially verified against the tree
before fixing:

- **idle-freeze could stall or wedge a live session — and the feature defaults
  ON, so this was live, not latent.** The idle-freezer SIGSTOPs a parked
  session's renderer and the dispatcher thaws it — but only on the *locked*
  verb path. Unlocked page-driving waits (`wait_selector` / `wait_ref` /
  `wait_url` / `wait_load` / `wait_fn` / `explore`) ran without thawing, so a
  wait issued against a parked session (or one crossing the idle threshold
  mid-wait) stalled on a stopped renderer; and `gpu_info` / `geo_info` ran an
  untimed `page.evaluate` on a frozen renderer while holding *both* the registry
  and per-session locks, hanging the whole daemon. The dispatcher now thaws and
  marks those waits in-flight (the freezer skips an in-flight session), and the
  eval verbs thaw before probing. (The `close`/freeze "orphaned Chrome" race the
  review also flagged does **not** reproduce — `close` pops the entry before any
  await and the freezer's decision is atomic — so nothing was needed there.)
- **Cache served the wrong SPA route.** `observe`'s cache-key normalizer dropped
  the URL fragment unconditionally, so hash-router views (`#/orders` vs
  `#/invoices`) collapsed to one key and `act` could replay a durable selector
  on the wrong view — silently (`cache_status=hit`, no error). Route-like
  fragments (`#/…`, `#!/…`) are now kept; scroll anchors (`#section`) still
  collapse (the hit-rate win). Also stopped stripping the bare `ref` param — it
  selects content on real sites (GitHub `?ref=<branch>`).
- **Secret mask had a plaintext window and failed open.** `fill --use-secret`
  wrote the value, *then* masked it a CDP round-trip later, so a concurrent
  screenshot / 5fps live-view frame could catch the plaintext; and a mask
  failure returned success with the value left visible. The mask is now applied
  to the **empty** field first (so it renders masked from the first paint) and
  fails **closed** — the secret is never written, or is cleared, if the mask
  cannot be confirmed.
- **`uv.lock` was stale.** It disagreed with the `patchright` pin (and still
  named the 0.6.10-era root version and lacked the `fetch` / curl_cffi extra),
  so `uv lock --check` failed. Regenerated — `patchright` stays pinned at
  1.60.0 and the venv is untouched.

## [0.18.5] — 2026-07-20

### security: close residual holes in the 0.16.x secret + vault fixes (found by review)

A fresh-eyes adversarial review of the still-unpublished 0.16–0.17 stack found the
secret-safety fixes had gaps that egress a live credential:

- **Accessibility-snapshot leak (critical).** `-webkit-text-security` masks only the
  PIXELS; the DOM value is intact (so the form still submits), and `map`/`diff_map`
  return the aria snapshot, which renders a filled field's value inline. So
  `fill --use-secret` followed by a routine `map` put the live secret straight into the
  tool response — forwarded to the model, no OCR needed — fully bypassing the screenshot
  mask. `map`/`diff_map` now strip the live value of every masked field from their text.
- **Password-field leak (high).** The mask skipped `type=password`, trusting native
  dots — but a show-password toggle flips the field to `type=text` and the value then
  renders in cleartext (the mask was never applied). The disc mask is now applied to
  password fields too (harmless — still dots — and toggle-proof), and they get
  `data-vb-secret` so the snapshot redaction covers them.
- **In-process vault re-key (high).** `secrets.VAULT_PATH` freezes from the env at
  import, but conftest set the redirect in a fixture body — after collection had already
  imported `secrets` — so an in-process test could still re-key the real vault under the
  fixed test key and destroy it. The redirect (and test key) now set at conftest module
  top, before any vibatchium import, with a guard test.

Regression tests added: a secret is absent from `map`/`diff_map`, survives a
show-password toggle, and `secrets.VAULT_PATH` resolves under a temp dir.

## [0.18.4] — 2026-07-20

### oracle: hardening from a fresh-eyes review

An adversarial multi-agent review of the 0.18.x oracle work (43 findings, 31
verified, none critical/high) surfaced a cluster worth fixing before publishing:

- **Recorder Enter-contamination** (medium): each type trial folded the char→Enter
  interval (decision time, not cadence) into the scored inter-key band, diverging
  from the runner (which types with no Enter). The trial-terminating Enter keydown is
  now stripped, so a recorded baseline measures the same pure inter-character signal.
- **`load_baseline` band math**: the floor-truncated `int(0.05*(n-1))` pinned the low
  bound to the *minimum* sample for every n≤20 (the recorder's whole range) and
  over-trimmed the high bound for small n, so an operator's own extreme readings
  scored non-human. Now interpolated p5/p95 (`statistics.quantiles`) with a
  degenerate-band guard so an all-equal feature can't knife-edge-reject the operator's
  own next value.
- **Robustness**: `load_baseline` and `extract_features` are now total — a malformed
  `baseline.json` or a corrupt event buffer degrades instead of crashing; `vb oracle
  ingest` reports a clean error on bad JSON; all oracle file I/O is utf-8.
- **Honest provenance**: `render_json --baseline` no longer mislabels output
  "literature-default"; report-kind features no longer print a phantom band; the
  `vb oracle --help` gap-row names and humanize's `pageX==screenX` SCOPE note (both
  stale from the 0.18.0 measurement that refuted the coordinate tell) are corrected.
  Recorded bands now carry an explicit single-operator / small-n caveat.

Behaviour-neutral for the production daemon — the oracle runs in an independent
ephemeral lane.

## [0.18.3] — 2026-07-20

### humanize: heavy-tailed inter-key timing (the oracle's first calibration fix)

Recording a real operator baseline and grading humanize against it (0.18.1) found
that humanize typed too **regularly**: a tight gaussian (within-phrase stdev ~45ms)
where a real hand is heavy-tailed (a much wider spread — quick bursts punctuated by
word-boundary and thinking pauses). A metronomic cadence is itself a behavioural
tell.

`humanized_type_delays` now draws a log-normal around the median with occasional
2.5–5× hesitations, so the distribution is right-skewed with a long tail (CV ~0.8,
was ~0.4). Re-measured against the operator baseline, inter-key **mean** moved from
122ms (below the human band) to ~150–190ms (in band) and inter-key **stdev** from
46ms to ~85–165ms (in band). Long fields stay within the RPC budget: the sampled
sequence is scaled to fit with a hard per-key floor that keeps even a >4000-char
type bounded — an adversarial review caught the first cut re-flooring back over
budget (n=20000 → a 100s sleep), so the scale-to-fit now bounds the total by
construction.

This is what the oracle is for: turning "humanize looks human" into a measured,
directional fix. The other gaps it flags against that one operator (move sampling,
click dwell) are speed-calibration that varies person-to-person, and were left
alone rather than overfit to a single recording.

## [0.18.2] — 2026-07-20

### oracle recorder: randomise the scroll distance

The first real recording surfaced a confound in the scroll task: the Continue
button sat at a **fixed distance** every rep, so the operator learned it and sped
up rep-to-rep — the samples measured the page, not natural scrolling (step count
pinned to distance÷notch while duration collapsed 1451ms → 433ms). The scroll
filler height is now randomised per rep so there is no distance to learn. Click
targets (already randomised) and typing (fresh phrases) were unaffected.

## [0.18.1] — 2026-07-20

### `vb oracle record` / `ingest` — capture the human mouse baseline

0.18.0 grades against literature bands, with the caveat that they are our *model*
of human until a recorded operator baseline replaces them. This is that recorder.

`vb oracle record` writes a self-contained page (the same capture instrumentation
the live runner uses). You open it in your own browser — real mouse, **not** the
daemon, because CDP input is exactly what we measure against and can't produce the
raw pointer stream — and do a guided set of click, type and scroll trials. It
downloads `oracle-trials.json`; `vb oracle ingest` runs the same extractor over each
trial and aggregates per-feature sample lists, which `load_baseline()` overlays as
p5–p95 bands. `vb oracle run --baseline baseline.json` then grades humanize against
*you* instead of the literature.

Mouse only, deliberately: humanize dispatches `pointerType="mouse"` and vibatchium
has no touch/mobile emulation, so a trackpad baseline only widens the same
mouse-family band and a touchscreen one would grade a modality we can't emit. The
page mirrors its export into a hidden DOM node so an isolated-world eval (Patchright
runs page scripts in the main world, evals in an isolated one) or any harness can
read the trials without the download button.

## [0.18.0] — 2026-07-20

### `vb oracle` — a self-hosted behavioural oracle

Detection moved off our axis. Cloudflare Precursor, DataDome Agent Trust, Arkose
Agent Trust Manager and HUMAN all shipped session-lifetime *behavioural* scoring
in one quarter — none of them read canvas/WebGL/`Runtime.enable`. Our best proof
(canvas-hash stability, CreepJS 0% stealth) is on the *static* axis, precisely the
one being deprecated, and no free self-serve behavioural oracle exists to measure
the new one. So we built our own.

`vb oracle run` instruments a page, drives the same gesture set with humanize OFF
then ON, extracts the features the vendors publish (trajectory curvature, dwell,
keystroke cadence, scroll dynamics, event granularity) and grades each against a
human-plausible band. Measured live: humanize **OFF → 0 of 5** scored features
human-plausible, **ON → 6 of 6**. The denominators differ on purpose: a
humanize-off click is a teleport — too few pointer samples to define a path — so
the trajectory-straightness feature is uncomputable and shown *unscored*, where
humanize-on produces the multi-point path that makes it the sixth graded
feature. It does its job on every axis it can touch.

The axis it *can't* touch, confirmed on and off: the **raw pointer stream**.
CDP-synthesised input fires no `pointerrawupdate` and carries no coalesced samples
(`getCoalescedEvents` returns nothing on the synthetic `pointermove`) — a page sees
only Chrome's compositor-clocked moves, where real hardware produces both. That gap
is unreachable by construction (see `humanize.py`) and closes only with attach-mode
against a real headful Chrome; the oracle confirms it, it does not close it.

The honesty ships in the output. The bands are our *model* of human — literature
defaults until a recorded operator baseline replaces them via `load_baseline()` —
so this cannot claim to beat a named vendor. Two tells we *assumed* turned out not
to fire and were demoted to reported diagnostics after live measurement caught the
mistake: `move_dt_cv` (on `pointermove` it is the ~60Hz display clock, identical for
real and synthetic input — scoring it would false-positive a real human) and
`screen_eq_client` (synthetic input carries a real screen offset, so the assumed
`screenX==clientX` signature never appears).

## [0.17.1] — 2026-07-20

### Patchright 1.61 is vetted; the version cap moves to <1.62

The `<1.61` cap was correct when written but had become a freeze rather than a
gate: upstream shipped 1.61.1 and 1.61.2 while we sat on 1.60.0, and nobody had
run the vetting the gate exists to force.

1.61.2 now passes: `test_wave7_stealth_gate.py` (the posture suite, real Chrome
— `navigator.webdriver`, `chrome` object, no `HeadlessChrome` token in the main
*or* SharedWorker UA, no `--no-sandbox`, file perms) 16 passed; full suite in a
throwaway venv 1014 passed / 1 skipped, matching the current install.

Worth recording because it nearly went the other way: a first vetting attempt
showed 102 then 79 failures that looked like engine regressions. They were
entirely a broken harness — no optional extras, then no `pytest-asyncio`. What
settled it was re-running the *same* broken venv with Patchright downgraded to
1.60.0: byte-identical failures. Swapping the variable back is worth more than
any amount of reasoning about a failure list, and a partial fix that improves
the number is the trap, not the answer.

The installed `.venv` is deliberately left on 1.60.0; both minors are vetted,
so upgrading is now unblocked rather than mandatory. The version floor was
corrected in the same pass — `>=1.59.0` → `>=1.59.1`, since 1.59.0 was never
published to PyPI (harmless to the resolver, but it showed the bound was
hand-written and never checked against the index).

### Docs: `research` is CLI-only, and `explore` is not

The README comparison table implied `research` was available everywhere; it is
CLI-only, because it fans out N parallel browser sessions and writes markdown
artifacts to a directory — a poor fit for one tool call on a session-capped
daemon. The generated agent skill said the opposite of the truth about
`explore`, calling it CLI-only when it has been an MCP tool throughout.

### `vb evals --update-readme` is no longer a silent no-op

The `<!-- vibatchium-evals -->` markers existed only in `evals.py`'s docstring
and nowhere in README, and `update_readme()` returns `False` for both "no
markers found" and "already up to date" — so the flag had never done anything
and could not report that. README now carries the block, with a regression test
so it cannot silently disappear again.

The block ships **empty**, and says so. An empty block is honest; a number with
no run behind it is not. It also carries the caveat that these are *fingerprint
scoreboards* — the static axis — while the 2026 anti-bot vendors moved to
session-lifetime behavioural scoring that we have measured against **none** of
them.

## [0.17.0] — 2026-07-20

### Session timezone is inferred from the proxy's exit country

Host-timezone-vs-exit-IP mismatch is a loud bot tell, and it fired **by
default** for anyone who set a proxy and forgot `vb geo set`. Every piece
already existed — `COUNTRY_TZ`, the adapters' `country=` param, CDP
`Emulation.setTimezoneOverride` — joined only by a log line telling the
operator to do it themselves.

`geo.country_from_proxy_url()` reads `?country=` off the raw proxy URL (all
three provider adapters take it there before folding it into their own
username scheme, and the parsed proxy config does not carry it back out), and
the registry defaults the session geo from it. An explicit `geo.json` still
wins; the warning survives for proxy URLs with no country, since inferring
those needs a network geolocation lookup at launch.

Verified live from a host in another zone: proxy `country=jp` → the page **and
a Worker context** both report `Asia/Tokyo`. The worker agreement is the point —
it is what distinguishes a real CDP override from a process-TZ trick.

### Action cache: tracking params no longer bust every entry

`observe._cache_key` hashed the raw URL, so one `?utm_source=` re-derived a
plan — an LLM call — for a page already solved. URLs are now normalized
(known tracking params dropped, remaining params sorted, fragment removed).
Deliberately conservative: anything not a *known* tracking key is kept,
because `?id=42` and `?page=3` select different content and collapsing them
would serve a stale plan for the wrong page.

Superseded in 0.18.6 on two points that over-collapsed distinct pages:
route-like fragments (`#/orders`) are now **kept**, and the bare `ref` param is
no longer treated as tracking (it selects content on real sites, e.g. GitHub
`?ref=<branch>`).

`act` now returns `cache_status`: `hit`, `stale` (cached but self-healed) or
`miss` — the direct answer to "why did that step cost an LLM call?".

### MCP tools carry annotations

We shipped none. `openWorldHint` now marks every verb returning page-derived
content, so a host can taint scraped text instead of treating it as
instructions — the one part of the content-trust story that is actually in
the MCP spec today, and awkward to omit while marketing on prompt-injection
safety. `readOnlyHint` marks pure probes and `destructiveHint` marks
`stop` / `secret_delete` / `storage_restore` and friends. Nothing is asserted
where we cannot stand behind it: an unset hint is honest, whereas a wrong
`readOnlyHint` would invite a host to call a mutating verb speculatively.

## [0.16.3] — 2026-07-20

### Security: vault secrets no longer readable off screenshots

`fill --use-secret` was careful that the resolved value never reached the
response, the daemon log or any cache — and then rendered it as plain text in
the page. Several paths turn the viewport into bytes that leave the process:
the `screenshot` verb, the tiles lane, explore's fallback shot, live-view
frames, and `vision_*`, which **POSTs the PNG to the Anthropic API**. Password
inputs render as dots, so the exposure was on ordinary text fields — which is
exactly where TOTP codes, recovery codes and API keys go.

The field is now masked **in the page** at fill time
(`-webkit-text-security: disc`, set with `important` so a site stylesheet
cannot override it) rather than post-processing PNG bytes at each call site.
One mechanism covers every current and future screenshot path, and costs
nothing per frame on the 5fps live-view loop. Only the *rendering* changes —
`el.value` is untouched, so forms still submit the real secret. `fill` returns
`render_masked` (`masked` / `password` / `failed`), and an explicit plaintext
`fill` on the same element clears the mask.

Proven without OCR: filling two different secrets of the *same length*
produces byte-identical screenshots, where the unmasked control produces
different ones.

### Tests no longer re-key the user's real vault

`VAULT_PATH` now honours `VIBATCHIUM_VAULT_PATH`, and conftest points the
suite at a temp file. Previously the suite wrote to the real
`~/.config/vibatchium/secrets.enc` under a **fixed test key**, and because
`save_vault` re-encrypts the whole file under the active key, one suite run
would silently re-key a real user's vault and make every existing entry
permanently undecryptable. Unique per-test site names — the previous
mitigation — never addressed this, because the damage is to the file's key,
not to its entries. Same class as the 0.16.0 conftest daemon-socket fix.

## [0.16.2] — 2026-07-20

### vision_click no longer bypasses humanize

`vision_click` ended in a bare `page.mouse.click(cx, cy)` — a teleport with no
trajectory and no dwell. It was the only click verb that skipped the
humanization layer, and it is the verb most likely to be used on a hardened
target, so it was the worst one to leave unhumanized. This matters more than it
did a quarter ago: Cloudflare Precursor, DataDome Agent Trust, Arkose Agent
Trust Manager and HUMAN all shipped session-lifetime *behavioural* scoring
inside one quarter, and none of them care about canvas or `Runtime.enable`.

It now routes through `humanized_click` with the same cursor bookkeeping as the
`mouse` verb, and the response carries a `humanized` field. Measured in-page on
a real site: humanize on → **31 mousemove events, 103.7 ms dwell**; humanize
off → 1 move, 0.5 ms. Unchanged when humanize is off, and the click still lands
on target.

## [0.16.1] — 2026-07-20

### Security: the live-view WebSocket is authenticated (CSWSH)

Live-view bound to loopback and treated that as sufficient — the module said
so in as many words ("No auth — local-only by design"). It isn't. WebSockets
are exempt from the same-origin policy and from CORS preflight, so **any page
the operator happened to load in their ordinary browser could open
`ws://127.0.0.1:9223/ws/<session>`** — session names are guessable — and read
frames from a session logged into their real accounts, or drive clicks and
keystrokes into it whenever the daemon had been started with `--takeover`.
`/sessions.json` handed out the session names to enumerate.

Every endpoint (`/`, `/sessions.json`, `/viewer/<name>`, `/ws/<name>`) now
requires a per-server token supplied as `?token=` — the same shape `rest.py`
already uses, because a browser cannot set an `Authorization` header on a
WebSocket. The token is `secrets.token_urlsafe(32)`, minted at server start
and **never written to disk** (unlike the REST shim's persisted token), so it
dies with the server. The WS upgrade additionally rejects any request carrying
a foreign `Origin`, checked *before* `ws.prepare()` — a request with no Origin
at all is allowed, since that is a non-browser client and CSWSH structurally
requires a victim's browser.

Takeover is now a **separate grant** rather than a server-wide mode. A server
started with `takeover: true` mints a second `control_token`; the plain token
streams frames read-only and its input messages are ignored. `liveview_start`
and `liveview_url` return both links (`url`, `control_url`), so a watch-only
link can be shared without also handing over the keyboard.

Verified against a live daemon: an anonymous connect, a foreign-Origin
connect, and a foreign-Origin connect *holding a valid token* are all refused
403; a valid token streams real JPEG frames; a watch-only connection cannot
move the page.

## [0.16.0] — 2026-07-15

### Idle-freeze: parked sessions can no longer burn the box (default-on)

A headless page is never "hidden" and the stealth launch posture keeps Chrome's
anti-throttle flags on, so a session parked on a page with WebGL / CSS
animations / rAF loops rendered at full speed forever — under software GL
(SwiftShader) a single parked session pegged 4+ CPU cores on a shared box
(seen twice, both times a THREE.js background).

The daemon now SIGSTOPs the renderer processes of sessions that have served no
verb for `VIBATCHIUM_IDLE_FREEZE_AFTER` seconds (default 90;
`VIBATCHIUM_IDLE_FREEZE=0` disables) — burn drops to literally zero. The next
verb on the session SIGCONTs them — under the same per-session lock — before
running, so an actively-driven session is never frozen. Only renderers are
stopped: browser process, GPU process, and CDP stay live (registry ops,
`vb status`, self-heal keep working), and a stopped renderer submits no
frames, so GPU burn stops with it. Renderers are matched by
`--user-data-dir=<profile>` cmdline and recorded as (pid, starttime) pairs so
a recycled pid is never signalled; `close()` thaws before Chrome teardown.
Only launched + headless + patchright sessions are eligible — attach-mode
(possibly a human's real browser), headed windows (possibly human-driven with
zero daemon traffic), and nodriver sessions are never touched. `vb status`
now reports `idle_frozen`; a self-heal relaunch resets freeze bookkeeping.

Kernel-level stop is the only mechanism that measurably works — all the CDP
routes were probed on chromium-1217 and rejected on data: a rAF/JS burn page
(156 ticks/4s) drops to ~0 under `Emulation.setScriptExecutionDisabled` and
SIGSTOP, but a CSS-animation burn page (198 ticks/4s) is untouched by
`setScriptExecutionDisabled` (190) AND by `Page.setWebLifecycleState frozen`
(206) — only SIGSTOP zeroes both. `Emulation.setCPUThrottlingRate(10)` is
actively harmful: it emulates a slow CPU for the page while its
suspend/resume machinery burns MORE host CPU than the unthrottled page
(27% → 105% of a core).

Also: `tests/conftest.py` now isolates the whole pytest session onto a temp
`XDG_RUNTIME_DIR`/`XDG_STATE_HOME` — previously the autouse daemon fixture
sent `shutdown` to the USER'S default socket, killing a live shared daemon
(and every session in it) on every suite run.

## [0.15.1] — 2026-07-14

### Security: the prompt-injection scanner now covers structured/extract output

The safety middleware (`safety_set` flag-only / wrap / redact) scanned only flat
top-level string response fields, so content that egresses **nested** — a form
field's label from `detect_forms`, a value from `extract_fields`, a `candidates`
entry's text, `extract --mode links/assets` — slipped past the injection classifier
even with a safety mode enabled. `scan_response` now recurses into the string leaves
of a content field (`_scan_value`, depth-capped), and `extract` / `extract_fields` /
`detect_forms` / `candidates` are registered in `CONTENT_FIELDS`. A payload smuggled
into a form label or scraped field is now flagged / wrapped / redacted like any
`text`/`html` read. (Redaction of the *typed value* of credential fields already
happened in-page; this closes the separate injection-scan gap.)

## [0.15.0] — 2026-07-14

### `agent-forms` — structured form detection + locator disambiguation

Third obscura-mined adoption. Where a stateless HTTP scraper sees a login wall,
these run on the real authenticated / CF-gated / JS-hydrated DOM.

- **New `detect_forms` verb.** One isolated-context walk over every `<form>` (plus
  a `formless` group for the many SPAs that skip `<form>`) → per-field
  `{tag,type,name,id,label,required,disabled,locator,options,checked,filled}` and a
  per-form `submit`. Each field carries a **ready-to-use `locator`** string
  (`#id` → `tag[name=…]` → `@label:…`) you can pipe straight into `fill`/`click`.
  - **Credential-safe (the divergence from obscura, which returns raw values):**
    a free-text field's live typed value is withheld unless `values=true` (only a
    `filled` boolean otherwise), and even then it's redacted whenever a
    **type/name/autocomplete heuristic** flags the field as a password / credential /
    payment secret (`sensitive:true`). The heuristic is best-effort, not a guarantee —
    an unusual secret field name can slip past it, so don't pass `values=true` on a
    page whose free-text fields you don't trust. Select `options` (with `selected`)
    and checkbox/radio `checked` state are always kept (UI state, not typed secrets),
    while a checkbox/radio's static `value` is dropped when the field is flagged.
    (Like `extract_fields`/dump-modes, output is not run through the injection scanner.)
  - **No DOM mutation:** we emit a resolver locator, never a persisted `data-*-ref`
    attribute (obscura stamps one — a fingerprint/diff tell on an authed page).
  - Read-only, retry-safe, `wait_for`-guarded, capped (forms/fields/options/chars);
    optional `target` scopes the walk to a subtree.
- **Locator disambiguation.** New `candidates` verb lists **every** element a target
  resolves to — `{index,tag,role,name,text,bbox}` per match — so an ambiguous
  locator can be resolved instead of failing Playwright strict mode. `click`, `fill`,
  `type`, `hover` and `dblclick` gain an optional `index=N` to act on exactly that
  match, and `click` now turns a strict-mode violation into an actionable hint
  (“run `candidates`, then re-issue with `index=N`”) instead of a bare stack trace.
- CLI: `vb detect-forms [--values] [--target …]`, `vb candidates <target>`,
  and `--index` on `click`/`fill`/`type`/`hover`.

## [0.14.2] — 2026-07-14

### `map_compact` — fresh-eyes fix: stop the tail-anchor dropping elements

A fresh-eyes review of the 0.14.0+0.14.1 stack found the 0.14.1 `[cursor=pointer]`
fix was **incomplete**: `compact_lines` still anchored the ref to the line END, so
two *other* trailing tokens real Playwright emits silently dropped the element.

- **Fixed: `map_compact` dropped nodes with an inline text value.** Single-text-child
  nodes render `- role [ref=eN]: value` — the ref sits *before* the `: value`, which
  the end-anchored regex rejected, dropping paragraphs / cells / generic text from the
  compact map.
- **Fixed: `map_compact` dropped controls whose name forced YAML quoting.** When an
  accessible name contains `: ` (or `{`, `}`, a backtick) Playwright single-quotes the
  whole key — `- 'role "name" [ref=eN]'` — and the trailing `'` after the ref defeated
  the anchor. This silently hid *interactive* controls with colon labels ("Time: 10:30",
  "Sort: Newest", "Price: $X").
- **Root cause / fix.** `compact_lines` now anchors on the real `[ref=eN]` **marker** in
  the raw snapshot and takes everything before it as the head, discarding whatever trails
  (cursor token, inline value, closing quote). No trailing token can drop an element, and
  the phantom-ref guard is no longer needed — page text that looks like `@eN` was never a
  marker. Line form is unchanged (`@eN role "name" [state…]`). Tests gain the real
  inline-value and YAML-quoted forms, both pure and live against real Chrome.

### Docs

- **Fixed a self-contradicting claim** in the "Real Chrome vs fake Chrome" table: it
  implied a hardware GPU (`ANGLE (Intel …)`) was vibatchium's *baseline* WebGL renderer.
  The default is Chrome's software renderer (SwiftShader) — itself real and deterministic;
  a hardware GPU string needs the opt-in `--gpu` flag. The table now says "a real ANGLE
  renderer" with a footnote, aligning it with `gpu.py`, the section's own caveat, and the
  stealth-tiers table. The stability/determinism axis the section argues holds either way.

## [0.14.1] — 2026-07-13

### `agent-ground` — map_compact state fix + geometry

Second obscura-mined adoption (the compact a11y index). The mining also surfaced a
real bug in our own code, fixed here.

- **Fixed: `map_compact` silently dropped element state.** It rebuilt each line by
  regex-scraping the rendered aria-snapshot YAML with a pattern whose `[^@]*`
  swallowed Playwright's state annotations — so `[checked]` / `[disabled]` /
  `[expanded]` / `[selected]` / `[level=N]` never reached the agent. It now uses a
  structured renderer (`elements.compact_lines`) that parses each line from the
  trailing `@eN` backward and **preserves the state brackets**. Line form is
  `@eN role "name" [state…]`.
- **`map_compact interactive=true`** filters to actionable roles (button / link /
  textbox / checkbox / radio / combobox / …) for a tighter action list.
- **`map_compact bbox=true`** appends real `bounding_box()` coordinates
  (`bbox=x,y,w,h`) per element — genuine layout geometry a layout-free HTTP scraper
  structurally cannot produce. Opt-in, capped at 200 refs, each measured with a
  bounded timeout; off-screen/detached elements simply carry no box.
- We keep Playwright's `aria-ref` engine and **stamp no marker attribute on the
  DOM** — a mutated DOM is a fingerprint/diff tell on authenticated pages.

## [0.14.0] — 2026-07-13

### `agent-extract` — structured extract + dump modes

Competitive-mining lesson (obscura, the Rust "fake-Chrome" scraper): its browser
engine is weaker than ours, but its *output/agent-ergonomics* layer had ideas
worth taking. These land them on our **real-Chrome** stack, where they run on the
authenticated / JS-hydrated / hardened pages a stateless HTTP scraper can't reach
— so each is a reach-multiplier, not parity.

- **New `extract_fields` verb — declarative structured extract.** Pass a
  `{name: selector}` map and get back one JSON object of values in a single call:
  `{fields, matched, misses, errors}`. Grammar (agent-portable): `name[]` → array,
  `sel@attr` → attribute, `sel@html` → innerHTML, bare → text; optional `target`
  scopes every selector to a subtree (`@eN` / `@text:` / CSS). Selectors are parsed
  in Python (`extract.parse_field_specs`, pure) and passed to the page as a
  serialized **arg** — no caller string is ever interpolated into JS source. Reads
  text / attribute / innerHTML **only, never `element.value`**, so it stays
  retry-safe and can't leak typed input. In the `content` (lean) cap bucket.
- **`extract --mode`** gains `links | assets | main` alongside `markdown`:
  - `links` → deduped `{url, text}`; `url` is the browser-resolved ABSOLUTE href
    over the live post-hydration DOM (beats a static `base.join`);
  - `assets` → sub-resources `{url, type, rel?}` (img/script/link/media/iframe);
    `data:` URIs dropped (our no-base64 rule);
  - `main` → main-content markdown via a text-density scorer, falling back to the
    whole page when no dense block is found (never silently drops content);
    document-level, so it rejects a `target` rather than silently ignoring it.
- All new in-page reads are wrapped in `wait_for(timeout)` so a wedged renderer
  frees the session lock (matching the markdown path), and mutate no DOM.
- **`extract` now surfaces a `forms` count + hint.** `<form>` subtrees are still
  dropped from markdown (interaction, not prose), but instead of swallowing them
  silently `extract` reports `forms` and points the agent at `map` / `extract_fields`.
- All modes run through Patchright's isolated context (the `eval` stealth default)
  and **mutate no DOM** — unlike obscura's `data-*-ref` stamping, which is a tell.

## [0.13.3] — 2026-07-08

### `vb update` under uv

- **`vb update` now handles `uv tool install` correctly.** A field report from a
  pre-0.12.0 install surfaced the gap: uv tool venvs ship without pip, and the
  canonical upgrade for them is `uv tool upgrade vibatchium` (keeps the original
  spec incl. extras and re-links the `vb` executable), not `uv pip install` into
  the tool venv. `_update_dist` now detects the `.../uv/tools/<app>` prefix and
  shells out to `uv tool upgrade` (or `uv tool install --force vibatchium==X`
  when pinning). Both uv branches also fail gracefully (rc 127 + the exact
  manual command) when the `uv` binary isn't on PATH instead of tracebacking.

## [0.13.2] — 2026-07-07

### Follow-up hardening of the 0.13.1 headed-window changes (fresh-eyes review)

An adversarial fresh-eyes review of 0.13.1 found gaps that re-opened the "I don't
see a headed session" trap on paths the cold-launch guard didn't cover:

- **`start --headed` on an ALREADY-RUNNING session is now honest.** The
  already-running early return preceded the no-display guard, so `--headed` on a
  live session was silently dropped. It now returns `headed_ignored: true` + a
  note that `--headed` can't upgrade a live browser and points at `vb show`
  (mirrors the `gpu_pending` note).
- **The walled-page advice no longer recommends a command the same daemon
  refuses.** On a display-less daemon the "automatic retry" path drops
  `start --headed` (which the guard rejects there) and offers only
  `--backend nodriver`; the headed option appears only when a `DISPLAY` is present.
- **The advice is copy-paste-safe.** The walled URL is `shlex.quote`d (bare `&`/`?`
  in query-string walls no longer break the `&&` command), and `vb show` targets
  the session's real profile dir (a divergent `--profile` no longer lands the
  human's cookies in the wrong profile).
- **Real tests for the guard.** The bare-emit test now asserts the actual
  `isinstance` tuple in `dispatch` (not a tautological source grep), and a new
  integration test drives the `start` handler through the guard raise.
- Docs: scoped the 0.13.1 claim below — the guard hard-refuses only display-less
  daemons; the invisible-Xvfb case is handled by the advice + `vb show`.

## [0.13.1] — 2026-07-07

### Stop `--headed` from silently failing on a display-less daemon; add `vb show`

Third agent in two weeks reinvented the headed-window recipe by hand and got it
wrong — one landed Chrome on an invisible Xvfb display, so the human never saw
the window they were asked to interact with. Root cause wasn't a missing command
(`vb login` shipped in 0.11.1); it was that **nothing on the agent's actual path
corrected it**. Three fixes, all at the point of failure:

- **`vb start --headed` on a display-less daemon now refuses instead of lying.**
  A headed launch with no `DISPLAY` is doomed — Chromium exits with "Missing X
  server or $DISPLAY". `start` now detects this **before** launching and raises a
  clean, bare error pointing at `vb show <name> --url <url>` (or headless for
  background work), instead of surfacing Playwright's cryptic X-server stack
  trace. (New pure `handlers.headed_no_display_msg`, unit-tested.)
- **The walled-page `advice` no longer sends you into the trap.** It now splits
  the two intents explicitly: a HUMAN solving a captcha → `vb show <name> --url
  <url>` (a real visible window); an AUTOMATIC stealth retry → `start --headed` /
  `--backend nodriver`, clearly labelled as rendering **off-screen for evasion,
  not viewing**.
- **`vb show` — a discoverable alias of `vb login`.** Same isolated-socket,
  real-profile, display-harvesting daemon; named for the "just show me the page /
  solve this captcha" intent that `login` (reads as auth-only) hid.

Also: pin `patchright<1.61` until 1.61 clears the stealth-drift gate
(`tests/test_stealth_drift_gate.py` — the tripwire that fires on any un-vetted
patchright bump); the shipped stealth behaviour stays on the vetted 1.60 line.

## [0.13.0] — 2026-07-05

### Headless GPU WebGL — kill the SwiftShader tell without Xvfb

Plain-headless Chrome reports a **SwiftShader** (software) WebGL renderer via
`UNMASKED_RENDERER` — a classic no-GPU/automation tell, and half of the
"SwiftShader + `screen==viewport`" combo that exists on **zero** consumer devices.
On a host with a DRM render node, a single ANGLE flag pair steers Chrome to the
**real GPU** in plain headless — no Xvfb, no headed window. Empirically verified on
a machine with an Intel GPU: `ANGLE (…SwiftShader driver)` → `ANGLE (Intel, …,
OpenGL ES 3.2)`.

- **Opt-in, per-session, persisted — no global switch.** `vb gpu set --on|--off` /
  `vb gpu clear` / `vb gpu info`, or `vb start --gpu/--no-gpu` (persists the choice
  like `gpu set`). Off by default, and enabled only by a deliberate per-session write
  — there is intentionally no daemon-wide env default (a global auto-on would flip
  every session to the *same* real GPU, which on a shared box tightens same-machine
  correlation instead of loosening it — see Honest scope).
- **Real launch-flag change, not a spoof.** Rides `--use-gl=angle
  --use-angle=gl-egl` (+ dropping the software-WebGL defaults) — JS-invisible and
  coherent, not an `add_init_script` renderer-string lie a CreepJS-class oracle can
  catch. The property stealth gate (`navigator.webdriver` falsy, no `--no-sandbox`,
  `chrome.runtime` undefined) holds under GPU-on (asserted offline; the `--no-sandbox`
  drop is extended, not clobbered).
- **Host-capability gated + best-effort.** No accessible `/dev/dri/renderD*` ⇒ the
  request degrades to SwiftShader + a WARN, never a hard fail. `vb gpu info` does a
  live WebGL probe so you can see the real renderer (or catch a silent software
  fallback).
- **Self-heal-safe.** The choice persists to a per-session `gpu.json` that the
  crash-recovery relaunch re-reads, so a renderer crash can't silently revert a GPU
  session to SwiftShader (the render-node pin is carried too).
- **De-twinning across GPUs.** `vb gpu set --node nvidia|intel` pins a session to a
  specific render node, so same-box accounts report **different** real renderers
  instead of one shared string (e.g. `work=intel`, `shop=nvidia`). Rides the glvnd
  EGL vendor (`__EGL_VENDOR_LIBRARY_FILENAMES`) on the *same* gl-egl backend — verified
  on a machine with an Intel and an NVIDIA GPU, both reporting `OpenGL ES 3.2` with
  only the GPU differing. A node with no matching EGL vendor degrades to the default GPU + WARN.

Also fixed: **`session_close` / `session_delete` now operate on an already-registered
session by its exact name without re-validating.** Internal underscore-prefixed
sessions (`_ex-` explore, `_iv-` interactive-view) are creatable via `start` (the
`_session` field isn't name-validated) but `validate_name` rejects a leading
underscore — so they couldn't be closed via `session_close` and leaked (only the `stop`
verb could close them). A name that isn't a live session/on-disk profile is still
validated, so malformed input still errors cleanly.

Honest scope: this is **forward fingerprint hardening** — it de-correlates the fleet
from the *global* headless-Chrome SwiftShader cluster (a real, monotonic per-session
win), and with `--node` it de-twins same-box accounts from each other too. De-twinning
scales only to the number of real GPUs (two GPUs = two different renderers);
beyond that the real lever is per-account IP + behavior, not GPU strings. Not a cure
for a limit a site has already put on an account. v1 is WebGL-only (the residual
`screen==viewport` headless incoherence is reported by `gpu info`, not silently papered
over). Headless-only; no-op headed/attach. The nodriver backend ignores it in this
release (patchright-only) with a WARN.

## [0.12.0] — 2026-06-25

### Multi-agent honesty — make the real isolation boundary reachable, fix two concurrency bugs, drop fetch's needless ceremony

A grounded audit of "can vibatchium *truly* be a multi-agent session browser?"
found the ergonomics were inverted: the only model that actually contains one
agent's blast radius from another — a **per-agent daemon** (own socket + HOME +
profiles + session budget) — was SDK-only, so CLI/MCP-arriving agents defaulted
into the *shared* daemon, where a "session" is not a boundary. This release makes
the honest boundary reachable, fixes two real concurrency/robustness bugs on the
headline paths, and removes the friction that made `vb fetch` feel heavyweight.
(Within one UID the per-agent daemon is a *blast-radius* boundary, not a security
boundary — mutually-distrusting tenants still need OS-level sandboxing; we do not
claim otherwise.)

**The isolated-daemon front door (was SDK-only).**
- `vb daemon start --isolated [--home DIR] [--runtime-dir DIR] [--idle-timeout S]`
  spawns a **private daemon** on its own socket + HOME and prints the
  `XDG_RUNTIME_DIR`/`HOME` to export so subsequent `vb` calls target it. Reuses
  the `IsolatedDaemon` env-derivation + RAM-floor admission (one source of truth,
  factored into `sdk.build_isolated_env`).
- `vb mcp --isolated [--home] [--idle-timeout]` runs the MCP server against a
  private daemon (re-execs into the private env — the import-time socket is
  frozen, so in-process env mutation can't redirect it).
- `vb daemon reap [--all]` — the safety net for the per-agent model: sweeps
  abandoned private daemons (socket no longer answering) and removes their temp
  HOME/runtime dirs; `--all` also shuts down live ones. Detached daemons default
  to a self-exit idle timeout, and are recorded in a discoverable registry under
  the ambient config dir.

**Concurrency / robustness fixes.**
- **`go` auto-start race:** the frictionless `go`-with-no-session path created the
  session *without* the registry `mutate_lock` (unlike the explore ephemeral
  lane), so two concurrent `vb go <url>` on the implicit `default` could both
  launch Chrome on the same profile and collide on its `SingletonLock`. Now
  wrapped + double-checked under the lock.
- **`vb research` no longer detonates past the cap:** it fanned out *persistent,
  on-budget* sessions and a `SessionLimitError` on `start` propagated out of
  `fut.result()`, aborting the **entire** run (dropping completed threads). Now
  the pool is bounded to the session cap (slots recycle as threads finish), a
  capacity error retries then degrades **that thread** to an error result, and the
  redundant `session_new` (which spawned a throwaway prewarm Chrome) is dropped.

**Sessionless `fetch` (drop the ceremony).**
- `vb fetch --no-cookies <url>` with no session running now does a true
  **sessionless** anonymous GET — coherent Chrome JA3/HTTP2 fingerprint, no
  cookies, **no `vb start`, no browser**. (With a session it still reuses its
  cookies+proxy+UA exactly as before.) New `--user-agent` override. The dispatcher
  routes fetch through even with no session (`SESSIONLESS_FALLBACK_VERBS`) and the
  handler decides; a cookie-wanting call with no session gets a clear "start a
  session or pass --no-cookies" message.

**Resource governance (opt-in).**
- `VIBATCHIUM_SESSION_RAM_FLOOR_MB` (default 0 = off): refuse a new cold Chrome
  launch when `/proc/meminfo` MemAvailable is below the floor — a portable
  admission belt against the OOM blast radius. Raised as `SessionLimitError` so
  `research` degrades gracefully. The heavier OS ceiling — a cgroup around the
  daemon (`systemd-run --scope -p MemoryMax=…`, an *aggregate* daemon-wide cap,
  not per-renderer) — is documented as the operator-level complement.

**Discoverability & packaging.**
- MCP server `instructions` gain a **Concurrency** paragraph (namespace your
  `session` on a shared daemon; one-shots are already isolated; `--isolated` for a
  private daemon), and the per-tool `session` arg description nudges the same.
- `vb install` now reports optional **lanes** (fetch/vision/secrets/liveview/rest)
  as informational — a missing extra no longer turns the core verdict red (a
  missing `pillow` used to). `vb update` and the missing-`curl_cffi` error are
  **uv-/editable-aware** (emit `uv pip install --python …`; no-op on an editable
  tree). `vb setup` warns when `vb` isn't on PATH. README/AGENTS install lines
  surface the `[fetch]`/`[all]` extras.

## [0.11.1] — 2026-06-24

### Added — `vb login` (one-command headed login on a shared box)

Getting a visible window to log into a session's profile used to be a 10-minute
fiddle on a box whose default daemon is **headless** (e.g. it serves background jobs):
you had to hand-spin a second daemon on its own socket, keep the *real* profile,
get the display env right, and clear a stale Chrome `SingletonLock` — and it was
easy to misdiagnose (an isolated runtime dir hides Wayland/dbus; a *native
Wayland* window is invisible to `xwininfo`, which reads as "no window"). `vb
login` bakes the whole recipe into one command.

- New `vibatchium/login.py` + `vb login <name> [--url ...]`. It spins up a
  **separate daemon on its own socket** (the running default daemon is never
  touched) but on the **real** profile dir `PROFILES_DIR/<name>` — so the cookies
  you type land exactly where the headless session reads them. It auto-discovers
  `DISPLAY`/`XAUTHORITY` (the mutter Xwayland auth file has a random per-login
  suffix, so it's globbed, not hardcoded), **forces X11/XWayland** (drops Wayland
  hints so the window is a normal, tool-visible X toplevel), and clears a stale
  `SingletonLock` only when its owner is dead / on another host.
- The window **persists** after the command returns so you can log in; tear it
  down with `vb login --close <name>`. On a truly headless host (no `DISPLAY`)
  it errors clearly and points you at the cookie-import / `vb attach` path.
- It navigates the **named** session (`go session=<name>`) and relaunches a
  fresh window on re-invoke — so it never (a) routes the URL to the daemon's
  default session, which would open a second window on `profiles/default` and
  write the login cookies to the wrong profile, or (b) "reuse" a daemon whose
  window you already closed and show nothing.
- Most of the module is pure (env/path/lock computation), unit-tested in
  `tests/test_login.py` without a browser.

## [0.11.0] — 2026-06-23

Two cua-inspired adopts: a stealth-**wall** pass-rate bench that regression-gates
the moat, and an ergonomic Python SDK with guaranteed teardown — both built on a
new isolated-daemon keystone that finally closes the profile-leak hole.

### Added — `vb bench` (cold pass-rate vs Cloudflare / DataDome / PerimeterX)
- New `vibatchium/bench.py` + `vb bench run`. Per target: a throwaway ephemeral
  session, a cold `go`, the `walled` read the daemon already computes, and an
  evidence screenshot (0600). Complements `vb evals` (which scores fingerprint
  *scoreboards*) by measuring the thing the moat is actually about — does a
  stealth navigation **clear a bot wall**.
- Two deliberately distinct fields so the number is honest: `expected_waf` (the
  a-priori label, the aggregation key — `is_walled` returns None on a *cleared*
  wall, so it can't double as the bucket key) vs runtime `walled`
  (None == cleared == passed). The published pass-rate is labelled an
  **OPTIMISTIC UPPER BOUND** because detection is title-only.
- `is_walled` gains a **PerimeterX** branch (full distinctive titles, so a bare
  "Access Denied" 403 does NOT false-positive). New local fixtures
  (`wall_datadome.html` / `wall_perimeterx.html` / `wall_control.html`).
- `tests/test_bench_offline.py` runs the harness against the four fixtures and
  is wired into `publish.yml` as a **release-blocking gate**: a wall-detection
  regression fails a tagged build before it ships. The `--live` lane (real
  internet) is acknowledgement-gated (non-localhost targets require `--live`)
  and is never a CI gate. `--update-readme` patches a `<!-- vibatchium-bench -->`
  region; `--min-pass-rate N` is a manual gate.

### Added — Python SDK (`import vibatchium as vb`) with guaranteed teardown
- `with vb.session(ephemeral=True) as s:` creates a throwaway session and
  **always** closes + deletes it on block exit, including on exception. The
  ephemeral path calls `start{ephemeral:true}` directly (not `session_new`,
  which defaults `prewarm=True`) so it never spawns a redundant warm Chrome.
- `with vb.isolated_daemon(home=…) as d:` spawns a private daemon on its
  own `XDG_RUNTIME_DIR` **and** HOME, torn down completely on exit. (Named
  `isolated_daemon`, not `daemon`, because `vibatchium.daemon` is a core
  subpackage.) Overriding
  HOME (not just the runtime dir) is the fix for the long-standing profile-leak
  hole — `paths.py` derives profiles/config/state from HOME, so runtime-only
  isolation still leaked profiles into the shared `~/.config/vibatchium/profiles`,
  where they pile up. A `/proc/meminfo` RAM floor (override
  `VIBATCHIUM_SDK_RAM_FLOOR_MB`) refuses to spawn on a memory-tight box.
- New `client.call_on(sock_path, …)` reaches a daemon at an explicit socket
  (the import-time `SOCK_PATH` is frozen) — how the SDK talks to its private
  daemon. The ambient `call` path is byte-unchanged.

### Added — `vb session` lifecycle facades
- `session create [--ephemeral] [--connect] [--headless/--headed]`,
  `session destroy [-y]` (switches the active pointer to `default` first if
  needed), `session connect`, `session disconnect` — thin conveniences over the
  existing verbs so a session's whole life reads as one vocabulary. No new
  daemon handlers.

## [0.10.0] — 2026-06-22

Screenshot tile mode + a structure-loss signal for layout-heavy pages.

The text `extract` verb (HTML→Markdown) is fast and token-frugal, but it
*flattens* tables to ambiguous pipe-runs and *drops* `<svg>`/`<canvas>` charts
wholesale. This release lets an agent capture those pages as ordered image
**tiles** and read them with its own vision — no extra LLM backend, no API key.
We borrow PixelRAG's *recipe* (fixed-height tiling), not its code or its
non-stealth renderer: every tile is captured through vibatchium's own Patchright
stealth session.

### Added — `screenshot --tiles` (tile mode)
- `screenshot tiles=true` slices a full-page capture into fixed-height
  (`tile_height`, default 1024px) non-overlapping PNG tiles **written to disk**
  (0600 each), returning `{tiles: [paths], count}`. Tiles are never inlined as
  base64 — returning N images would flood the caller's context, the exact
  token-burn `extract` exists to avoid. `max_tiles` caps the count; `tile_dir`
  chooses the destination. CLI: `vb screenshot --tiles [--tile-height N]
  [--max-tiles N] [--tile-dir DIR]`. New pure `vibatchium/tiles.py` slicer
  (lazy Pillow — the existing `[annotate]` extra).
- Bounded by default: absent an explicit `max_tiles`, tile count is capped at
  `VIBATCHIUM_MAX_TILES` (60) so a tall/infinite-scroll page can't write
  unbounded tiles to disk or balloon RAM on the shared daemon. Truncation is
  **signalled** (`truncated: true` + `total_tiles`), never silent. The default
  filename stem carries per-call entropy so two parallel sessions writing to the
  shared screenshots dir can never collide and overwrite each other's captures.
- **Captured-height cap** (the decode is the real memory driver, not tile count):
  a full-page/`--tiles` capture is bounded to `VIBATCHIUM_MAX_SCREENSHOT_PX`
  (30000 px; `0` disables, or `--max-screenshot-px`/`max_screenshot_px`). On a
  taller page we measure the real size and capture only the top N px via a
  clipped full-page shot (which reaches below the fold), bounding **both** the
  Chrome render+encode and the Pillow decode — `max_tiles` alone left the
  whole-page bitmap to decode regardless. Signalled with `height_truncated` +
  `captured_height_px` + `total_height_px` (totals come from the measured page,
  not the clipped capture, so they stay honest). Pages shorter than the cap are
  unchanged. Caveat: content below the cut isn't captured (raise the cap or
  scroll first); the cap is in captured/device px, so a HiDPI session's true
  decode is DPR² larger — set it conservatively on shared hosts.
- We deliberately do **not** pin PixelRAG's exotic 875px viewport — a
  hard-pinned width is itself a fingerprint signal; tiling uses the session's
  real viewport.

### Added — `extract` now flags structure loss
- `extract` returns `structure_loss: true` (plus `structure_signals` counts)
  when it detects lost visual signal — the cheap cue for a vision-capable agent
  to `screenshot --tiles` and read the tiles instead. New pure
  `extract_with_signals()` API; `html_to_markdown()` is unchanged.
- The heuristic is deliberately **conservative** (a false positive nudges a
  caller toward an expensive pixel read): it fires only on genuine *wide* data
  tables (multi-row, averaging >=3 cells/row — narrow / 2-column / single-row
  layout tables read fine as markdown), a `<canvas>` or a **non-icon** `<svg>`
  (decorative icon-sized svgs are netted out), or an image-heavy / thin-text page.

### Added — MCP server `instructions` (escalate-when-blocked)

The best stealth in the world is wasted if the agent never *reaches* for it. The
MCP server shipped an **empty** `instructions` field, so a connecting agent saw
only a flat tool list — and the common failure was: call the built-in WebFetch →
get a 403 / Cloudflare challenge / JS-shell → report "I couldn't access that" →
stop, never trying vb.

- The MCP server now ships a tight `instructions` string (surfaced in the
  `InitializeResult` before any tool is chosen — the channel that reaches an
  arbitrary connecting MCP client, not just Claude-Code-with-`vb setup`). It is
  **caps-aware**: it names only the browse verbs actually exposed under the
  active `--caps`, and is omitted entirely when a narrowed profile leaves no
  browse escalation, so it never points the agent at a tool it can't call. It
  names the WebFetch/WebSearch failure symptoms (403/429, Cloudflare/DataDome/
  PerimeterX challenges, JS-shells, login/paywalls) and makes the escalation
  explicit: *a block is the signal to switch, not a final result — call
  `explore`.* It keeps the cheap-default carve-out (plain HTML / search → keep
  using WebFetch) and **does not overclaim** (patchright clears *most* such walls
  cold, not all). The same framing already lived in `vb setup`'s CLAUDE.md block
  + skill and `AGENTS.md`, but those only reach Claude-Code-with-setup.
- The `go` and `explore` tool descriptions now carry the same when-blocked
  trigger, so the guidance also rides *with* the tool the agent is about to pick
  (each MCP surface renders independently — a client may show one and not the
  other). Implementation note: the text is wired into the hand-built
  `InitializationOptions` (the load-bearing path the client actually reads),
  not just the `Server()` constructor.

## [0.9.3] — 2026-06-21

Per-daemon log files — close the multi-daemon rotation race.

### Fixed — isolated daemons no longer share (and rotate-clobber) one log
- The persistent daemon log filename now carries a **per-daemon suffix** derived
  from the runtime dir. The state dir (`$XDG_STATE_HOME/vibatchium`) is
  HOME-derived and therefore **shared** by every daemon for a user, while the
  socket/pid/lock are `XDG_RUNTIME_DIR`-derived and unique per daemon. Before
  this fix, the primary live daemon and an **isolated** daemon (e.g.
  another project on its own `XDG_RUNTIME_DIR=/run/user/<uid>/other-vb`) both
  opened the same `daemon.log` with their own `RotatingFileHandler` and **raced
  on the rotation rename**, silently shredding each other's history.
- The **primary** daemon (default `XDG_RUNTIME_DIR=/run/user/<uid>`, or no
  runtime dir at all) keeps the documented bare `daemon.log` — no change to the
  existing path. Only an intentionally-isolated runtime dir gets a stable,
  readable `daemon-<name>-<hash8>.log` (e.g. `daemon-other-vb-1a2b3c4d.log`).
  `VIBATCHIUM_LOG_FILE` still overrides the whole path.
- Staged like every daemon change: takes effect on each daemon's next bounce.

## [0.9.2] — 2026-06-20

Persistent, bounded daemon log, read timeouts for `html`/`extract`, and response-body capture.

### Changed — daemon log survives reboots
- The daemon log moved from the volatile runtime dir (`$XDG_RUNTIME_DIR/vibatchium/daemon.log`,
  tmpfs — wiped on every reboot/daemon bounce) to a **persistent state dir**:
  `$XDG_STATE_HOME/vibatchium/daemon.log` (default `~/.local/state/vibatchium/daemon.log`).
  The per-verb forensic trail (tracebacks, self-heal, hung reads) is no
  longer lost when the daemon restarts. The socket, pidfile, and singleton lock
  deliberately stay in the runtime dir (a stale socket *should* die on reboot).
- The log is now written via a `RotatingFileHandler` so it stays bounded on disk
  (`VIBATCHIUM_LOG_MAX_BYTES`, default 10 MiB × `VIBATCHIUM_LOG_BACKUPS`, default
  5; `maxBytes=0` disables rotation). Active log and every rotated backup are
  kept at `0600`. Override the full path with `VIBATCHIUM_LOG_FILE`.

### Added — `html`/`extract` honor `timeout_ms`
- The `html` and `extract` verbs now pass `timeout_ms` (default 30000, unchanged)
  to the locator read, and bound the whole-page `content()` path too, so a
  wedged readback fails fast and frees the session lock instead of blocking on
  patchright's 30s default.

### Added — `network_start` response-body capture
- `network_start` gains `capture_response_bodies` (+ `max_body`): response events
  carry `text`/`b64` of the body, drained by `network_dump`. The race-free way to
  recover an id/token from the response of an action you trigger via a separate
  rpc (e.g. read a new item's id from the response to a submit) —
  `wait_response` can't, since it holds the session lock while waiting.

## [0.9.1] — 2026-06-17

Daemon-singleton + idle reaper (reliability fix) — closes the daemon-leak that let non-isolated
`vb` calls accumulate orphaned daemons (each parenting Chromes) until the box
OOM-thrashed. Root cause: the old "is a daemon already here?" check probed the
socket by connecting, with **no timeout** — under memory pressure a live-but-slow
daemon read as dead, so a new daemon unlinked its socket and bound a fresh one,
**orphaning** the old daemon (still alive, still holding Chromes, unreachable,
never reaped). Self-reinforcing: thrash → slow daemon → orphan → more thrash.

### Added — race-free daemon singleton
- A daemon now holds an exclusive `fcntl.flock` on `daemon.lock` for its whole
  life, acquired **before** binding the socket. Two daemons can never both bind,
  so the supersede-and-orphan path is structurally impossible. If the lock is
  held, the new process exits cleanly (rc=2) instead of fighting for the socket.
- A new daemon also refuses to supersede an existing **live** daemon (even a
  pre-0.9.1 one without the lock): a *bounded* connect replaces the old
  unbounded probe — a live daemon is left alone, only a truly dead socket is
  reclaimed.
- `spawn_daemon`/`daemon_is_running` hardened: the liveness probe retries with a
  tolerant timeout (was a single 0.5s connect → false "down" under load), and a
  spawn that loses the singleton race (rc=2) is treated as success, not an error.

### Added — opt-in idle reaper
- `VIBATCHIUM_DAEMON_IDLE_TIMEOUT` (seconds; default `0` = **disabled**): when set,
  a daemon with **zero** sessions / warm-pool entries for that long self-shuts
  down — so a stray daemon spawned by a one-off `vb status` doesn't linger. Gated
  on `registry.is_idle()`, so a daemon with **any** open session (incl.
  attach-mode sessions) is never reaped. Disabled by default so long-lived
  daemons are never surprise-killed; recommended for dogfood / isolated daemons.

### Added — `vb daemon list`
- Read-only diagnostic: enumerates `vibatchium.daemon.server` processes and flags
  the live socket-owner vs possible orphans (with their RSS). Spawns nothing,
  kills nothing. Note: "orphan?" is relative to the current `XDG_RUNTIME_DIR`'s
  socket — a daemon on a different runtime dir (another project's) is
  **not** an orphan here, so verify before killing.

> Preventive, not retroactive: shipping this does not clean up daemons that
> already leaked under the old code — kill those once (or let the idle reaper get
> the empty ones if you enable it). It stops new leaks from forming.

## [0.9.0] — 2026-06-17

Hardening + reach distilled from a competitive-landscape scan of the whole
browser-automation field (stealth libs, AI agent frameworks, MCP servers, cloud
infra, scrapers, computer-use agents). The throughline: stealth is the one
capability the field punts to a paid cloud, and vibatchium's open lane is
**stateful, login-walled, self-hosted** stealth. This release defends that moat
(CI gate) and extends its reach (authenticated fetch + LLM-ready extract),
while declining the commodity races and detectability theater.

### Added — `fetch`: authenticated out-of-browser HTTP lane (`fetch` cap)
- New `fetch` verb: a `curl_cffi` HTTP request that **reuses the live session's
  cookies + proxy + User-Agent** and impersonates the nearest supported Chrome
  JA3 / HTTP2 fingerprint at or below the live major (the freshest token if the
  live Chrome is newer than any supported target) — **no renderer, no
  JavaScript**. For JSON / XHR / static endpoints behind a login you already
  established in the browser: full speed, no full-Chrome cost. Anti-bot gates
  score TLS/JA3 *before* JS runs, and a plain `requests` call is killed at that
  layer; this clears it.
- **Hard boundary:** static-fingerprint gate only. A DataDome / Kasada /
  Turnstile JS challenge will fail — fall back to `go`. Documented in *Honest limits*.
- **Cookies are one-way** (browser→fetch): a `Set-Cookie` on the fetch response
  is **not** written back to the session; the response carries a `cookie_sync`
  note saying so.
- **Security:** its own `fetch` cap bucket (NOT in `lean`) — authenticated
  arbitrary-URL egress is higher blast-radius than browsing, so operators grant
  it explicitly (`--caps fetch`). `headers` / `json` / `data` args are redacted
  from logs; the proxy URL and cookie values never hit logs; cookie→URL matching
  is eTLD-conservative (a bare-label cookie can't leak across a TLD).
- Optional dependency: `pip install vibatchium[fetch]` (curl_cffi, **MIT** —
  permissive; included in `[all]`). Import-guarded like the `nodriver` backend.
- **SSRF guard:** loopback / link-local / private / reserved targets (incl. the
  cloud metadata endpoint `169.254.169.254`) are refused unless `allow_internal`
  is set. Validates the initial target; use `allow_redirects=false` to be strict
  against redirect-based SSRF.

### Added — `extract`: LLM-ready Markdown (`content` cap, in `lean`)
- New `extract` verb: clean, RAG-ready **Markdown** of the page (or a `target`
  subtree) — boilerplate (nav/footer/aside/scripts) stripped, headings / links /
  lists / code preserved. A drop-in for Crawl4AI / Firecrawl-style scraping on
  the **authenticated** pages those stateless tools can't reach.
- Returns markdown **text** (never a base64 screenshot) and caps length via
  `max_chars` (default 40000) — token-frugal by construction.
- **Zero new dependency:** a stdlib `html.parser` converter, so `extract` works
  on a bare install and stays in the lean MCP surface.

### Added — stealth CI gate (Patchright drift tripwire + release gate)
- New `tests/test_stealth_drift_gate.py`: a **version drift tripwire**. Patchright's
  `Runtime.enable` patch is the whole stealth foundation and the dep floats
  `>=1.59,<2.0`, so a `uv lock --upgrade` or fresh `pip install` could bump it
  with zero symptom. The test pins a vetted `(major, minor)` set; any bump trips
  it ON PURPOSE, forcing a human to re-run the full posture suite against the new
  Patchright before shipping.
- **Release gate:** `publish.yml` now runs the stealth suite
  (`test_stealth_drift_gate.py` + the existing `test_wave7_stealth_gate.py`
  behavioral posture pins) **before** build / publish — a broken or unvetted
  Patchright can no longer ship on a tag.
- *(A bespoke JS `Runtime.enable` getter-trap probe was prototyped and dropped:
  it couldn't be positively verified to fire in CI — i.e. it risked passing
  vacuously — and a green gate that can't detect what it guards is worse than
  none. The behavioral posture stays covered by the wave7 gate.)*

### Changed / Fixed — honest stealth docs (CDP input signature)
- *Honest limits* now states that synthetic input (`click`/`type`/`hover`/
  `scroll`) rides CDP `Input.*` with a `pageX==screenX` signature and no
  `CoalescedEvents`; `humanize on` improves trajectory/timing but does **not**
  change the per-event signature. The answer for behavioral walls is attach-mode
  against a real headful Chrome — consistent with the deliberate 0.6.10
  `--stealth-mouse` removal. `humanize.py`'s docstring no longer over-claims.
- **Removed stale doc drift:** the README License section and the `pyproject.toml`
  comment block told users to `pip install` archived GPL-3.0 **CDP-Patches** —
  nothing has consumed it since 0.6.10. Removed; the core and `[all]` are now
  fully permissive (Apache-2.0 core + curl_cffi's MIT) — only the opt-in
  `nodriver` backend is AGPL.

### Added — strategy guardrails
- New `CONTRIBUTING.md` records the deliberate **do-NOT** decisions (no WebDriver
  BiDi, no JS-injection stealth shims, never force-enable `Runtime`/`Console`, no
  CAPTCHA-solving as a core feature, don't chase proxy-volume / general-agent
  commodity races) so a future refactor doesn't "fix" them.
- README gains a **Stealth tiers** table (what clears Cloudflare cold vs. what
  needs headed / `nodriver` / attach-mode) — legible stealth instead of a bare
  sannysoft headline.

## [0.8.0] — 2026-06-17

Lessons distilled from a deep-dive into **Vibium** (the LLM-friendly browser
that inspired vibatchium's verb surface) — taking what fits the stealth-first
niche, declining what doesn't (no WebDriver-BiDi migration: that would forfeit
Patchright's CDP-path-specific stealth patches).

### Added — browser console + log capture (with a stealth caveat)
- New `console_start` / `console_stop` / `console_dump` (`devtools` cap bucket):
  a bounded ring buffer of browser log entries + (optionally) page console,
  filterable by level (`all` | `warn` | `error`); file dumps `0600`.
- **Stealth note (a finding the static design missed):** Patchright deliberately
  keeps the CDP console domains **off** — `page.on('console')` captures nothing —
  because enabling them is a bot-detection vector. So capture goes through an
  opt-in CDP session that `console_stop` detaches:
  - **`Log.entryAdded` (on by default)** — browser-level CSP / network / security
    / deprecation warnings. Low-detectability and the genuinely stealth-relevant
    signal: anti-bot walls surface their complaints here, so this answers "why
    did this wall start failing?". Bound to the active page at start.
  - **page `console.*` + uncaught errors (opt-in `include_page_console=true`)** —
    enables CDP `Runtime`, the known "Runtime leak" detection vector, so it
    raises the detection surface while active. For diagnostics, not stealth runs.

### Added — `expect` one-call verification gate
- New `expect` verb (`agent` cap bucket): composes element-state (`visible`/
  `hidden`/`attached`/`detached`) / page-text / URL waits **plus a native
  Cloudflare/DataDome challenge-wall check (by page title)** into a single
  `{passed, failures[]}` verdict, with an auto screenshot on failure. Assert
  "did my action land / did I get challenge-walled" in one call instead of
  stitching `wait`/`text`/`url`/`screenshot`. Every check is optional. (A bare
  `/login` redirect is title-undetectable — use `url_contains` for that.)

### Changed — `vb mcp` defaults to a lean tool surface
- **`vb mcp` now exposes the `lean` profile (~80 verbs) by default instead of all
  ~150.** Flooding an agent with 150 tools taxes tool-selection and burns context
  — the same class of waste as the 0.7.0 default-screenshot fix. This is the SAME
  surface `vb setup` already registered; the profile now lives in `caps.py` as the
  single source of truth (`CAP_PROFILES`, `LEAN_CAPS`) so the direct `vb mcp`
  default can't drift from what setup installs. **Pass `--caps=full` (or `all`) to
  restore every tool;** `--caps=lean` is the explicit alias. `python -m
  vibatchium.mcp_server` defaults to lean too. **Note:** the lean surface also
  hides dotted **plugin verbs** (`name.verb`) — pass `--caps=full` or
  `--caps=lean,plugins` if an agent needs them over MCP. The REST `serve` surface
  is unchanged (full by default).

### Changed — zero-step onboarding: auto-install Chrome on first launch
- The first cold launch that fails because Chrome isn't installed now runs a
  **one-time** `patchright install chrome` and retries — so `vb start` / `explore`
  / the MCP tools work without a separate `vb install` step. Fires at most once
  per daemon lifetime (a broken Chrome can't re-trigger a multi-minute install on
  every retry / self-heal relaunch) and serialized so a cold-start fan-out can't
  race N installs. Opt out with `VIBATCHIUM_AUTO_INSTALL=0` (sandboxed / offline
  CI); `vb install` stays as explicit preflight.

## [0.7.0] — 2026-06-16

A coordinated reliability pass: the daemon now **self-heals** a crashed Chrome,
**leases** stop concurrent clients from clobbering a shared page, and an
**off-budget ephemeral lane** keeps one-shot `explore` from competing with
pinned production sessions.

### Added — self-healing renderer (Chrome crash auto-recovery)
- Transparent recovery from Chrome `Page crashed` / `Target crashed` and
  last-page death. The session dispatch path now revives a fresh page when only
  the renderer died (the crashed page reports `is_closed()==False`, so we always
  open a clean `context.new_page()` rather than retry into the crash) or
  relaunches the dead context — reusing the **same** profile/headless/backend and
  **re-reading** `proxy.json` + `geo.json` from disk, with the goal nav-allowlist
  carried forward and the nav-guard re-armed.
- Read/navigation verbs auto-retry once; **mutating** verbs (`click`/`fill`/`type`/
  `press`/`upload`/`eval` and all plugin verbs) recover the session but return
  `{ok:false, recovered:true}` so a side-effect is never double-applied.
- Per-session `recovered` count + `last_recovered_at` surfaced via `vb status`
  and `vb session list --json`. Master kill-switch `VIBATCHIUM_SELF_HEAL=0`
  re-raises the original crash (loud-fail). Attach-mode sessions surface a
  `re-attach` hint instead of tearing down a foreign Chrome.

### Added — exclusive session lease (opt-in, TTL-bounded coordination)
- New `vb session lease NAME [--ttl 60] [--owner X] [--steal]`,
  `vb session release NAME [--token T] [--force]`, `vb session lease-info NAME`.
  A non-holder gets a clean **busy** error instead of silently clobbering a
  shared Chrome page. Holders re-present the token via `--lease-token` /
  `VIBATCHIUM_LEASE` (read **client-side only** — never daemon-side).
- Advisory + lazy-TTL (default 60s, max 3600s self-heals a forgotten lease); the
  token is never logged or echoed in status/list/info. Enforced at the dispatch
  boundary **before** the per-session lock (a denied caller returns instantly,
  never blocks behind the holder). `session_close_all` / `shutdown` / `clean`
  are deliberately **not** gated. Also exposed over MCP (token threaded per-call,
  never via env).

### Added — cap relief: off-budget ephemeral one-shot lane
- New `VIBATCHIUM_MAX_EPHEMERAL` (default 2, min 0 to hard-disable). `vb explore`
  with **no** pinned `--session` now runs on a transient off-budget ephemeral
  session (`_ex-<pid>-<seq>`), so one-shot lookups never compete with
  persistent/production sessions even at full `VIBATCHIUM_MAX_SESSIONS`.
  `vb start --ephemeral` is off-budget too. `vb status` / `vb session list`
  report both budgets; `SessionLimitError` now names which budget is full.
- **Behavior change:** `vb explore URL` without `--session` no longer touches
  `default` — read `out['session']` (the minted name) and pass `--keep-open` if
  you need the page to persist. `vb explore` **with** an explicit `--session` is
  unchanged.

### Changed — `explore` is text-first; screenshots are a fallback, not a default
- **The MCP `explore` tool no longer screenshots by default.** Agents reported
  that every `explore` returned a full-page base64 PNG inlined as text —
  slow to capture and tens of thousands of useless tokens per call (it wasn't
  even a viewable image block). `explore` now extracts **text** and captures a
  screenshot **only as a fallback** when the extracted text is shorter than
  `min_text_chars` (default 64 — canvas/image/blank SPA/render failure) or the
  page is challenge/login walled. `screenshot` is now `"auto"` (default) |
  `"always"` | `"never"` (booleans still accepted on every surface); the MCP
  `explore` tool exposes both `min_text_chars` and `screenshot` so the threshold
  is tunable per call; `full_page` now defaults to `false` (viewport is cheaper).
- **Screenshots come back as a viewable MCP image block, never base64 text.**
  When `explore` (or the standalone `screenshot` verb) does return a PNG, it's
  an `ImageContent` block — actually viewable and ~1–2K vision tokens instead of
  100K+ of unviewable base64. The JSON text block (with a `screenshot_reason`)
  stays at index 0, so JSON-parsing callers are unaffected.
- **CLI default is unchanged** (`vb explore` still captures a screenshot, spilled
  to a cache file — it never burned tokens, and it deliberately keeps **full-page**
  capture since file output has no token cost; the MCP/handler default is viewport).
  New `vb explore --auto-screenshot` opts the CLI into the text-first fallback.

## [0.6.11] — 2026-06-10

### Added — timezone coherence (`vb geo`)
- **The host clock behind a foreign proxy IP was a louder bot tell than any UA
  leak.** A Chrome reporting `Europe/Berlin` (via
  `Intl.DateTimeFormat().resolvedOptions().timeZone`) while egressing through a
  proxy in another country is trivially flagged — and the whole point of a proxy is
  to move the IP, leaving the clock behind. New `vb geo set` persists a
  per-session **timezone** (mirrors `vb proxy set`: stored in the profile dir,
  applied on next `start`) so it coheres with the proxy's country:
  - `vb geo set --country us` — ISO-2 code → a representative IANA timezone
    (27 common proxy countries). `--timezone` overrides the lookup for precise
    control.
  - Applied via **protocol-level CDP Emulation** (`Emulation.setTimezoneOverride`)
    — which survives Patchright's `add_init_script` filter (it rides the CDP
    protocol, not an injected script) **and propagates to worker threads**.
    Verified with a real headless Chrome reporting two distinct zones
    (Europe/Berlin **and** Asia/Tokyo) — in the main thread *and* a Worker —
    with the actual wall-clock offset shifting, not just the label.
  - `vb geo info` shows the configured timezone **and** what the running browser
    actually reports — so you can prove the override took.
  - A geo-configured session always launches fresh (never claims a geo-less
    pre-warm), exactly like a proxied session. Setting a proxy **without** a geo
    override now logs a tz/IP-mismatch warning rather than leaking silently.
  - Distinct from the existing runtime `geolocation` (lat/lng) override; also
    exposed over MCP (`geo_set`/`geo_clear`/`geo_info`) alongside `proxy_*`.
  - **`navigator.language` is deliberately NOT overridden.** The only mechanism
    (Playwright's per-target `locale` / `Emulation.setLocaleOverride`) does not
    reach worker threads — it would leave a Worker reporting the host language
    while the main thread reports the override, a *hard* main-vs-worker mismatch
    (the exact class the 0.6.8 UA SharedWorker fix eliminated) and a stronger
    tell than the soft "language ≠ IP country" signal it would address. An
    English browser physically abroad is a common, unsuspicious profile; an
    impossible main≠worker language is not. (Empirically confirmed: timezone
    propagates to workers; locale does not.)

### Fixed — the audit's lower-severity tail (0.6.10 follow-through)
- **Three posture hardcodes now respect `VIBATCHIUM_DEFAULT_HEADED`.** The
  `go`-first auto-spawn, warm-recycle, and MCP `start` default all hardcoded
  `headless=True`, so opting the *whole daemon* headed (the documented promise)
  only half-worked. They now route through the canonical `resolve_headless()`.
  This also surfaced a latent bug: `VIBATCHIUM_MCP_HEADED_DEFAULT=1` was itself
  a **no-op** — it skipped forcing headless, but the daemon then defaulted to
  headless anyway, so it never actually produced a headed MCP session. It now
  forces headed as named (and defers to `VIBATCHIUM_DEFAULT_HEADED` otherwise).
- **Verb-log redaction keyed on fields that don't exist.** With `set_log_verbs`
  on, `route_add` redacted a phantom `json` field while leaving `headers` (which
  can carry `Authorization`) in the clear; `vision_type`'s typed `text` (a
  password vector, like `type`/`fill`) wasn't redacted at all. Both fixed.
  `secret_init`'s `{"key"}` entry redacted a nonexistent arg — the generated
  `key_b64` lives only in the *response* (gated behind `print_key`, never logged
  through the arg-only redactor), so the entry was removed rather than renamed
  to another field that would also never match (no dead config).

### Fixed — deeper adversarial audit (security + robustness)
- **WebRTC leak guard now applies on the `nodriver` backend too.** The
  patchright backend injects the WebRTC IP-handling flags whenever a proxy is
  set, but the `nodriver` launcher added `--proxy-server` *without* them — so a
  page could discover the real IP via STUN despite the proxy tunnel. The same
  guard flags are now added on the nodriver path.
- **REST shim could 500 on verbs whose tool name ≠ daemon command.** `/v1/tools`
  advertises MCP tool names (e.g. `is_state`), but `invoke()` passed the name
  straight to the daemon, which registers the command as `is` — so
  `POST /v1/is_state` failed. REST now translates name → daemon command (and
  applies the tool's arg-mapper), mirroring the MCP call path.
- **URL-bearing verb args are credential-masked in debug logs.** With
  `set_log_verbs` on, `go`/`verify_url`/`wait_url` could log a URL embedding
  `user:pass@host`. Their userinfo is now masked (`***@host`) — keeping the host
  visible for debugging while honoring "credentials never appear in logs."
  `_redact_for_log` also now always returns a copy (never the caller's dict).
- **`geo_info` takes the per-session lock before touching the live page.** It's
  a registry verb (holds only the registry lock), but it probes the running
  browser — so it now acquires `entry.lock` to avoid racing a concurrent
  session-scoped verb on the same page.
- **`delete_profile_dir` no longer races an in-flight pre-warm.** It scheduled
  the pre-warm cancel as fire-and-forget, then immediately `rmtree`'d — which
  could delete the profile out from under a launching Chrome. It now awaits the
  cancel first (made async; callers updated).
- **`close_all` cancels each pre-warm once.** A completed pre-warm lives in both
  `_warm_sessions` and `_warm_tasks`; the drain loop concatenated the lists and
  cancelled it twice. Now de-duplicated via a set union.

### Changed
- Dead code removed: an orphaned async `_run_one_cell` + its unreachable
  `if False` branch in `evals.py` (the sync path is the real one), and an unused
  `pg` closure param in `browser.py`. Stale docs corrected: the MCP "CLI is
  headed-default" comment (it's headless-default by design) and the `evals`
  default-matrix docstring (all three targets × patchright × humanize-off).

### Note
- Closes the audit tail tracked in 0.6.10. The same review confirmed `humanize`
  (which superseded the removed `--stealth-mouse`) is genuinely wired — Bezier
  paths (≥30 points), gaussian dwell, per-keystroke typing across all three
  click/type call sites — with unit + integration tests; re-verified live.

## [0.6.10] — 2026-06-10

### Fixed — three controls that silently did nothing
- **Goal `domain_allowlist` is now enforced.** `--allow-domains` (CLI) /
  `allow_domains` (MCP) was parsed, stored, surfaced, and inherited by subgoals
  — but never actually applied, so an autonomous goal could navigate anywhere.
  It is now enforced at the **navigation layer**: while a goal owns a session, a
  context-level guard aborts top-level navigations to any host that isn't an
  allowed host (or a subdomain of one), so the boundary holds however navigation
  is triggered — the `go` verb, a link click, an HTTP redirect, or JS
  `location=` — and it covers new tabs. The guard installs only while a goal
  pins an allowlist (no HTTP-cache cost on normal sessions). Matching is
  scheme/port-agnostic, subdomain-aware, refuses host-less URLs
  (`about:`/`data:`), and rejects suffix-confusion (`example.com.evil.com`).
- **Hidden-DOM injection scanner no longer desyncs on void elements.**
  `extract_hidden_text` pushed a visible/hidden stack frame for every start tag,
  but HTML void elements (`<img>`, `<br>`, `<input>`, …) never fire an end tag —
  so the stack drifted on nearly every real page, both missing genuine injection
  hidden in `display:none`/`aria-hidden` (false negative) and flagging
  plainly-visible text as hidden (false positive). Fixed: skip the push for void
  elements + handle explicit self-closing tags.
- **Proxy parse errors no longer leak credentials.** A malformed proxy URL with
  inline `user:pass@host` embedded the raw URL in the `ProxyParseError` message →
  the RPC error response and the daemon log. Credentials are now masked
  (`***@host`) at every raise site, restoring the "credentials never appear in
  logs" guarantee.

### Removed — `--stealth-mouse` (it never did anything)
- The `--stealth-mouse` flag (plus the `stealth_mouse` MCP arg and the `stealth/`
  package) built a CDP-Patches `AsyncInput` layer, reported `stealth_mouse: true`
  / "installed", then **never wired it into any mouse or keyboard operation** — a
  silent no-op since it shipped. `humanize on` already provides humanized input
  (Bezier mouse, gaussian typing) through the verified, hit-tested verb path and
  works headless, so it supersedes it. Removed rather than left advertising a
  capability it didn't deliver — use `humanize on`.

### Changed
- README refreshed: current PyPI version (the stale "0.1.0 is stale, install from
  git" note is gone) and an accurate test count.

### Note
- All four were surfaced by an adversarial audit prompted by the 0.6.9 warm-claim
  bug — every one the same class (a control that reports success while doing
  nothing). Lower-severity audit findings (remaining posture hardcodes, dropped
  log-redaction fields, doc drift) are tracked for 0.6.11.

## [0.6.9] — 2026-06-10

### Fixed — `--headed` silently served a headless pre-warm
- **A `--headed` start could be handed an already-headless pre-warmed Chrome.**
  The daemon opportunistically pre-warms Chrome headless (the non-TTY default),
  and `registry.create()`'s warm-claim guard matched on backend + profile +
  proxy but **omitted headless** — the one config its own comment promised to
  check ("the requested config matches (backend, headless, no proxy)"). Result:
  `--headed` "succeeded" (exit 0, files written) while opening zero windows,
  because it reused the headless warm. Latent until 0.6.4 made the default
  pre-warm headless.
- **Fix:** record the launch posture on the session (`BrowserSession.headless`,
  set in `launch_session` and the nodriver path) and add `warm.headless ==
  headless` to the claim guard. A posture-mismatched warm is now rejected
  (closed, and a fresh Chrome launched with the requested posture); a matching
  warm is still reused, so the pre-warm optimization is intact. A regression
  test asserts a `--headed` request never claims a headless pre-warm — and is
  verified to fail without the guard.

## [0.6.8] — 2026-06-10

### Fixed (stealth) — headless no longer announces `HeadlessChrome`
- **The headless default leaked the automation token on the wire.** Since 0.6.4
  made headless the default for every programmatic path (MCP, `go`-first
  auto-spawn, non-TTY CLI), new-headless Chrome (which Patchright launches via
  bare `--headless`) stamps `HeadlessChrome/<v>` into the User-Agent **string** —
  on every JS context (main page **and** SharedWorkers) and in the `User-Agent`
  request header, sent before any JS runs, so the cheapest edge/WAF rule
  (`UA contains "Headless"`) caught every agent session. The JS-runtime gate
  (sannysoft 31/31) never tested the UA, so it shipped silently. *(Measured: this
  is UA-string-only — the Sec-CH-UA client hints don't leak in new-headless;
  `userAgentData.brands` already reports `Google Chrome`.)*
- **Fix: a browser-wide `--user-agent` flag** set to the de-Headless'd string
  (`browser.coherent_headless_ua` probes the real Chrome UA once per daemon
  lifetime — no hardcoded version — and strips only the `Headless` marker;
  OS/platform/version preserved verbatim, not OS spoofing). A flag, not a
  Playwright `user_agent` context option, on purpose: the context option rides
  per-context `setUserAgentOverride`, which can't reach a SharedWorker — it would
  leave the worker UA saying `HeadlessChrome` while the main thread says `Chrome`,
  a mismatch that's a *stronger* tell than the original. The flag sets the
  browser's actual UA, covering every context. Headed is untouched (already
  reports `Chrome`). Propagated to the nodriver backend too (`uc.start`
  `browser_args`), which bypasses the patchright launch path.

### Added — headless posture gate
- **Two stealth-gate assertions** (`tests/test_wave7_stealth_gate.py`) pin no
  `Headless` token in `navigator.userAgent` on **both the main thread and a
  SharedWorker** — the SharedWorker assertion is the regression guard against
  reverting to the per-context mechanism. (The earlier `userAgentData.brands`
  assertion was dropped as vacuous — new-headless brands are already clean, so
  it could never fail.)

### Changed
- **Walled-page `advice` now leads with posture escalation.** On a detected
  wall, the hint suggests restarting **headed** first (stealthier, keeps cookies
  via the persistent profile) before the heavier nodriver backend swap.
- Corrected stale "headed is the default / headless not recommended for stealth"
  wording in the `start` MCP tool description and `registry.create` docstring
  (both predated 0.6.4).

### Known residuals (headless, unchanged)
- The UA fix closes the UA-string tell only. Headless still renders WebGL via
  Mesa **SwiftShader** and reports an **800×600** screen at **dpr 1** with a
  **0px scrollbar** (the last is Patchright's own `--hide-scrollbars`) —
  distinguishable from a real desktop by a CreepJS-class fingerprinter.
  `--window-size` does **not** cure the screen tell (moves only the viewport →
  incoherent window-larger-than-screen); only headed (or headed-under-Xvfb)
  clears these. Going headed on a wall (see advice above) is the escape hatch.

## [0.6.7] — 2026-06-07

### Added — on-system discoverability (agents reach for vb unprompted)
- **`vb setup` now installs an auto-discoverable Claude Code skill** at
  `~/.claude/skills/vibatchium/SKILL.md`, not just an MCP registration + a docs
  paragraph. Its `description` is the trigger the host matches to *auto-invoke*
  vb for the right tasks (walled sites, SPAs, login, multi-step, parallel)
  without the user naming it. Codex continues to use its `~/.codex/AGENTS.md`
  block. Cursor registers the MCP server only — Cursor has no user-scope
  auto-applied rule mechanism (global rules are plain-text in Settings; `.mdc`
  rules are project-scoped), so add an `.mdc` to a project's `.cursor/rules/`
  for per-project auto-invoke. The new `skill=` column in `vb setup` output
  reports each.

### Changed — curated default MCP surface (less tool overload)
- **`vb setup` registers the MCP server with a lean default cap set**
  (`core,nav,content,input,element,agent,vision,session,pages`) instead of the
  full ~145-verb surface — enough to browse, extract, interact, screenshot,
  switch tabs (OAuth/popup login), and run parallel sessions, without burying
  the ~10 verbs an agent actually reaches for. The long tail (network, devtools,
  secrets, goals, storage, dialogs…) stays one re-registration away via
  `--caps=all`. Existing registrations are untouched (setup short-circuits on
  already-registered).

## [0.6.6] — 2026-06-06

### Added — human-like input wired into the semantic verbs
- **`humanize on` now affects `click` and `type`** (previously only the
  low-level coordinate `mouse` verb). For `click @eN`: a Bezier mouse approach
  to a jittered interior point + pre-click hover + mouse-down dwell — but the
  actual click is still Playwright's verified, hit-tested `locator.click()`, so
  it can never land on the wrong element (humanization only adds motion +
  timing). For `type`: gaussian per-keystroke cadence, with the **total time
  bounded** so a long field can't exceed the RPC timeout. Explicit `--delay`
  bypasses the humanized typing path. Default OFF; opt in per session.
- Bulk `fill` is intentionally **not** humanized (it sets the value instantly,
  no keystroke events), so text entered via the high-level `observe`/`act` flow
  isn't humanized — use `type` for humanized keystrokes.

## [0.6.5] — 2026-06-05

### Added — profile-dir bloat prevention
- **`vb start --ephemeral`** — the session's profile dir is deleted when the
  session closes, so one-shot work leaves no cookies/login state on disk.
  Prevents the bloat that accrues when callers mint a fresh `--session` name
  per run. Never deletes `default`; refuses to delete any dir outside
  `~/.config/vibatchium/profiles/` (so an absolute `--profile` can't be
  rmtree'd); auto-disabled once a session becomes goal-owned (its checkpoints
  must persist). Also exposed on the MCP `start` tool.
- **`vb session prune --older-than <dur>`** — prune only profiles idle at least
  the given duration (`7d`, `12h`, `30m`, `2w`, or bare seconds), so a sweep
  reclaims stale per-run profiles without touching anything used recently.
  `session_list` rows gain a `last_active` field (newest mtime of the profile
  dir + immediate children) to drive it.
- **`vb clean`** — one-shot housekeeping. Dry-run by default (prints a
  reclaimable-space report); `--apply` to delete. Prunes stale profile dirs (by
  idle age, default 14d), removes leftover Chrome `SingletonLock`/`Socket`/
  `Cookie` files from stopped profiles (the "profile already in use" failures),
  clears regenerable caches (vision/observe caches, `screenshots/`, `explores/`),
  and truncates the daemon log to its last 256 KB. Never touches `default`, the
  active/running/warming sessions, `--keep` names, or the vision-spend ledger.
  Reachable under the `session` capability bucket.

## [0.6.4] — 2026-05-29

### Changed (behavior) — headless by default
- **The daemon now defaults to headless.** A background daemon owns no display,
  so popping visible Chrome windows for programmatic callers was the wrong
  default. Previously only the `vb start` *CLI* inferred headless from a missing
  TTY; callers that bypass the CLI — plugins, `research` fan-out, any direct
  `start` — fell through to a **headed** daemon default and opened windows on
  the operator's desktop.
- Now: **headless everywhere except an interactive human terminal.** `vb start`
  at a TTY still opens a visible window (visual debugging); everything else is
  headless. Precedence: explicit `--headless`/`--headed` → `VIBATCHIUM_DEFAULT_HEADLESS`
  → `VIBATCHIUM_DEFAULT_HEADED` → TTY inference → headless.
- New `VIBATCHIUM_DEFAULT_HEADED=1` to opt a whole daemon back into headed.
- Login/challenge flows that genuinely need a human (e.g. a plugin's `login`) still
  request headed explicitly, so "headed only when essential" holds.

## [0.6.3] — 2026-05-28

### Added
- **Daemon version + staleness warning.** `ping`/`status` now report the daemon's
  version; `vb status` surfaces `daemon_version` vs `client_version` and warns
  (`⚠ daemon is running X but the CLI is Y — run vb update`) on a mismatch — so
  the "forgot to restart the daemon after upgrading" footgun is now visible.
- **`vb goal events --follow` (`-f`)** — live-tail a goal's event stream in the
  terminal, stopping on a terminal event (done/failed/cancelled) or Ctrl-C.

### Changed
- **`vb goal new` accepts a positional description** (`vb goal new "do X"`),
  matching `skill write` / `go` / `plugin show`; `-d/--description` still works.
- `checkpoint_saved` is no longer emitted with a null id when a goal has no live
  session to snapshot (removes a noisy event; an existing checkpoint id is kept).

## [0.6.2] — 2026-05-28

### Added
- **`vb update`** — one-command self-upgrade + daemon restart. Detects a pipx
  install (`pipx upgrade` / `pipx install --force`) else `pip install -U` with a
  PEP-668 `--break-system-packages` fallback, then stops the running daemon so
  the next command loads the new version (the long-running daemon serves old code
  until it's bounced). `--version` pins a release; `--no-restart` skips the bounce.
- README **Updating** section documenting `vb update` and the manual
  upgrade + `vb shutdown` flow.

## [0.6.1] — 2026-05-28

### Fixed
- **Added the missing `vb goal events <id>` CLI subcommand.** The `goal_events`
  daemon verb already existed (and was exposed over MCP, REST, and the SSE tail),
  and `goal show` embedded the stream, but there was no CLI wrapper — so the
  `vb goal events … --after-seq N` invocation documented in `AGENTS.md` errored.
  The CLI now has parity with the daemon verb. (Caught by the 0.6.0 live smoke test.)

## [0.6.0] — 2026-05-28

### Added — Plugins, Skills, Goals

- **Plugins** — extend the daemon's verb surface from third-party packages or
  local dirs. A plugin's `register(daemon)` calls `daemon.add_verb(name="ns.verb",
  handler, lock=…)`; dotted names dispatch identically over CLI, MCP, and REST
  and can never shadow a built-in. Discovery via pip entry points
  (`[project.entry-points."vibatchium.plugins"]`), local dirs
  (`~/.config/vibatchium/plugins/<name>/__init__.py`), and `git+` installs.
  New verbs: `plugin_list`, `plugin_show`, `plugin_reload`, `list_verbs`; CLI:
  `vb plugin list/show/install/remove/reload` and dotted passthrough
  (`vb x.search …`). Broken plugins are isolated (logged, never fatal). Disable
  discovery with `VIBATCHIUM_PLUGINS=0`.
  **Trust caveat:** plugin code runs in-process as your user, so
  `caps_required`/`secrets_required` on a `VerbSpec` are descriptive only — the
  daemon cannot enforce them against plugin code.
  `vb plugin install` is PEP-668 aware: it uses `pipx inject` under a pipx
  install, else `pip install` with a `--break-system-packages` retry (and prints
  the exact command) on `externally-managed-environment`.

- **Skills** — per-host Markdown field-notes under
  `~/.config/vibatchium/skills/<host>/` (browser-use `domain-skills` layout
  compatible). New verbs: `skill_list`, `skill_show`, `skill_write`, `skill_rm`,
  `skill_import` (CLI + MCP). Surfacing on `go`/`explore` is **opt-in** via
  `VIBATCHIUM_SKILLS=1` — when set, the navigation response carries a `skills`
  key with matching notes. Notes are **injection-scanned on read** (high-risk
  content withheld but still flagged) and **secret-scanned on write/import**
  (refused unless `skill write --allow-secrets`).

- **Goals** — durable, budget-capped, externally-driven tasks backed by SQLite
  (ULID ids, append-only event stream, crash-resume: `running`→`paused` on
  daemon restart). The daemon is the budget cop (steps / spend / wall-clock,
  hard-stop on exceed); the LLM is **not** run in the daemon — an external driver
  loops `goal next` → drive the browser → `goal step`. New verbs: `goal_new`,
  `goal_list`, `goal_show`, `goal_events`, `goal_next`, `goal_step`, `goal_ask`,
  `goal_answer`, `goal_done`, `goal_fail`, `goal_cancel`, `goal_pause`,
  `goal_resume`, `goal_spawn`, `goal_tree`, `goal_artifacts` (CLI + MCP).
  Notifiers: `stdout://`, `webhook://<full-url>` (non-blocking — POSTs run off the
  event loop), `mcp_push://` (no-op sink; read events back via `goal_events`).
  Pause/resume round-trips browser state via `checkpoint_save`/`checkpoint_load`.

### Changed

- Goal engine now routes all SQLite I/O through a thread executor so the daemon's
  single event loop never blocks on disk; webhook notifier POSTs run on their own
  thread (a slow endpoint can no longer stall every session).
- `goal step` idempotency now returns the **identical recorded result** for a
  replayed `client_token`, not just the step number.

## [0.5.1] — 2026-05-28

### Fixed (BLOCKERs surfaced post-rename audit)
- **`vb vision-find` crashed on every invocation** — click decorator declared
  `--min-confidence` but the function signature didn't accept it
  (`cli.py:1503`).
- **`vb secret init` silently destroyed existing vaults** — running it against
  an already-initialized `secrets.enc` would write a fresh keyring entry,
  rendering all prior entries permanently undecryptable. Now requires
  `--force` and raises `VaultAlreadyInitialized` otherwise
  (`secrets.py:119`).
- **`vb secret init` raw `ModuleNotFoundError: No module named 'nacl'`** —
  wrapped with install hint (`pip install vibatchium[secrets]`).
- **`vb serve` printed "REST listening" before crashing** on missing fastapi
  import — import check now runs first, no misleading banner (`rest.py:328`).
- **REST API OpenAPI version was hardcoded `"0.3.0"`** — now sources from
  `__version__` (`rest.py:114`).
- **Dependent project's import broken**: the in-tree rename of
  `patchium/` → `vibatchium/` left another project's editable install
  pointing at a non-existent package. It now depends on `vibatchium`.

### Added
- **6 missing MCP tools registered**: `dblclick`, `focus`, `select`,
  `page_close`, `wait_selector`, `wait_ref` (`mcp_server.py`). The handlers
  always existed; only the MCP advertisement was missing. Tool count goes
  118 → 124.
- **`isError=True` on MCP error returns** — `vb mcp` errors are now
  spec-compliant; clients can distinguish failures from successful text
  returns without string-sniffing (`mcp_server.py:805`).
- **`vb session prune --yes`** — confirmation prompt required for destructive
  prune (parity with `session delete` and `profile delete`).
- **`vb record stop --output` required** — previously defaulted to
  `./trace.zip` and silently polluted CWD (`cli.py:1255`).
- **`vb status` stable shape post-shutdown** — same keys whether daemon is
  running or not. Scripts that key off `status["running"]` no longer break
  on shutdown (`cli.py:565`).
- **`vb mcp --caps=<bogus>`** now reports a clean `click.BadParameter`
  instead of a bare Python traceback (`cli.py:2047`).
- **Defensive token extraction in `vision.py`** — Anthropic SDK response
  shape drift now logs a warning instead of silently returning 0 (which
  would corrupt spend tracking).
- **`stealth-mouse` PID-extraction fix** — passes Chrome PID from Patchright
  internals instead of a `BrowserContext` (CDP-Patches 1.1 has a broken
  `isinstance` dispatch that can't accept the context). Tested-by-design
  on X11 + xdotool/wmctrl; cannot be smoke-verified on Wayland.

### Changed
- **23+ shipped error messages updated** `vibatchium <verb>` →  `vb <verb>`.
  Every error that hinted at "run `vibatchium foo`" was telling users to
  type a command that doesn't exist (the binary is `vb`).
- **Stealth-mouse docs** rewritten to reflect that `[stealth-mouse]` is no
  longer a pip extra; users install CDP-Patches via `pip install
  git+https://github.com/Kaliiiiiiiiii-Vinyzu/CDP-Patches.git@main`.
- **Dependency upper bounds** added to all extras and core deps
  (`patchright<2.0`, `click<9.0`, `mcp<2.0`, `anthropic<1.0`, `aiohttp<4.0`,
  `fastapi<2.0`, etc.). Future major upgrades won't silently break the
  install.

### Removed
- Dead code `{"sleep", "ping"} & {…}` union in `mcp_server.py:766` — the
  intersection was always empty (neither verb has an MCP tool entry).

### Operations notes for users upgrading from 0.5.0
- If you ran `vb` against a state directory containing live profiles, those
  remain in `~/.config/vibatchium/` and `~/.cache/vibatchium/` — no further
  migration needed.
- If you had a `secrets.enc` from 0.5.0 with no recoverable keyring entry,
  the new `vb secret init` will refuse to clobber it. Archive it (or pass
  `--force`) before re-initializing.

## [0.5.0] — 2026-05-27

### Breaking
- **Package rename**: `patchium` → `vibatchium`. Binary `patchium` → `vb`.
  No backwards-compat alias. Nothing was ever published as `patchium` on
  PyPI so external users are unaffected; local installs must
  `pip install vibatchium`.
- **State directories moved**: `~/.config/patchium/` → `~/.config/vibatchium/`,
  `~/.cache/patchium/` → `~/.cache/vibatchium/`. Manual migration required
  for existing profiles and the secrets vault.
- **Env var prefix renamed**: `PATCHIUM_*` → `VIBATCHIUM_*` across the
  runtime and tests (e.g. `PATCHIUM_DEFAULT_HEADLESS` →
  `VIBATCHIUM_DEFAULT_HEADLESS`).
- **MCP tool prefix renamed**: `mcp__patchium__*` → `mcp__vibatchium__*` —
  existing agent skills/configs referencing the old prefix must be updated.
- **`[stealth-mouse]` pip extra removed** — CDP-Patches is git-only and PyPI
  forbids `git+https://` deps in published metadata. Users who want
  stealth-mouse install separately:
  `pip install git+https://github.com/Kaliiiiiiiiii-Vinyzu/CDP-Patches.git@main`.

### Added
- **Wave 7.7.11**: tri-state `--headless/--headed` CLI flag with TTY-aware
  default. Agent/pipe contexts (no TTY) default to headless; interactive
  terminals default to headed. `VIBATCHIUM_DEFAULT_HEADLESS=1` overrides
  everywhere; explicit `--headless` / `--headed` always wins.
- **Wave 7.7.12**: bounded SPA-hydration wait after `goto` (5s, body.innerText
  > 100 chars). Fixes empty `text`/`screenshot` on pages that render in the
  browser. Opt out per-call with `wait_for_render=false`.
- **GitHub Actions Trusted Publishing** to PyPI via OIDC — no long-lived
  tokens. Tag pushes (`v*`) trigger build + publish + GitHub release.

### Fixed
- `network_start` accepts `url_filter` + `capture_response_headers`
  (pre-rename).
