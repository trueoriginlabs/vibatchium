# Explore sessions that never close (2026-12-23)

Status: fixed after 0.21.1, not released yet.

## What happened

The box hit 25 of 29 GiB used with swap full. Four one-shot `explore` sessions
(`_ex-1782-477/481/482/494`) had been alive for 2 to 8 hours, holding about
4.9 GB. From 17:03 all four ephemeral slots were taken (three leaked ones plus one that
was stuck until 17:13, then the fourth leak), and the daemon log shows new explores
refused until 18:01.

Two other things held memory at the time and are not caused by this bug: the
daemon's patchright node driver (3.0 GB after 6 d 19 h, see below) and four
`vb show` windows left open for 2 to 5 days (3.5 GB).

## Root causes

1. **An untimed page call.** `text` first ran `frame.locator("frameset").count()`,
   and Playwright's `count()` has no timeout. All four leaked explores were parked
   on that line: the stack trace appeared once their Chrome was killed. Resuming
   the frozen renderers (SIGCONT) did not release the one it was tried on. The
   two whose walls were logged were Cloudflare challenges, which reload the page.
   That this reload is what loses the call is the likely mechanism, not a
   proven one.
2. **The idle-freezer paused running explores.** The 0.18.6 guard marks the
   session a call was routed to. For an explore without `--session` that is
   `default`, not the `_ex-` session it creates. Eleven explores that day
   were frozen mid-read.
3. **Nothing ended a stuck explore.** It had no deadline, and the reaper skips
   ephemeral sessions.

## What changed

| | Change | Where |
|-|-|-|
| 1 | Frameset check limited to 5 s, then a normal read | `handlers.py` `_frameset_children` |
| 2 | Explore marks its own session in flight, in both lanes | `handlers.py` `_run_body` |
| 3 | Explore deadline, `VIBATCHIUM_EXPLORE_TIMEOUT_S`, 150 s. It starts after Chrome is up, because cancelling a launch orphans the process, and shrinks after a slow launch to fit the clients' 240 s. Text already read is returned | `handlers.py` `_run_body` |
| 4 | Reaper closes `_ex-` sessions older than twice the deadline. It only helps if a cancellation gets lost: it can't see a hung launch or a hung close | `server.py` `_close_if_stuck_explore` |
| 5 | Nothing: `vb session close _ex-…` already worked. The plan was wrong to say it didn't | `tests/test_wave5_sessions.py` covers it |
| 6 | Every page call found to overrun has a limit, and a test checks for new ones | `settle.py` `bounded` |
| 7 | `vb daemon list` shows uptime and `vb show` daemons, with the close command after a day | `cli.py` `daemon_list` |
| 8 | Driver growth: see below | |
| 9 | A client that left early no longer logs a traceback | `server.py` `handle_conn` |

A review of the first version found that `go` still hung for good. Playwright's
`timeout=` can't be trusted on a page whose main thread is stuck. Measured with
patchright and a 3 s timeout: `inner_text`, `inner_html`, `click`, `hover`,
`wait_for_selector`, `aria_snapshot`, `element_handle` and `reload` end on time.
`wait_for_function` (if the page jams after the call starts) and `screenshot` were
still pending at 9 s, as were `keyboard.press` and `mouse.click`, which take no
timeout.

Not covered by 6: browser-level calls such as `new_page()`, `storage_state()` and
`cookies()` are still untimed. None of them was involved here.

## Checked with real Chrome

- A local page that blocks its own main thread hangs an explore on 0.21.1 for good
  (slot held, renderers frozen). With the fix and a 12 s deadline, six such
  explores each failed with "explore gave up on …", the slots went back to 0 and
  nothing was frozen.
- Five parallel explores of a Cloudflare-walled page that was explored that day: all closed in 12 to 16 s and no slot was held. The site is still walled
  (403). The hang itself did not recur there, so this shows no regression rather
  than proving the cure.

## Driver growth (item 8, open)

Cause unknown. After a restart the driver held 270 MB at 1 h 48 m uptime. On a
later night it sat near 600 MB, rose to 850-970 MB while a long-lived session was
in use, then dropped back. If it climbs steadily, restart the daemon when no
session is open.
