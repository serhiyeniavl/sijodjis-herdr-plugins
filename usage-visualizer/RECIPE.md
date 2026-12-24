# usage-visualizer

A Herdr mod that keeps every agent's context fill and every provider's account
quota in view: a 44px band along the bottom of the window follows the focused
pane, and a full panel (palette: "Usage visualizer") lists all agents with
context bars, session token totals, shared quota bars with reset countdowns,
dynamic advice and a foldable context best-practices playbook.
![usage-visualizer](preview.png)

**What you see:** bottom band, left to right: status dot, agent name (pane name,
else terminal title), harness word; separator; `ctx` label, 120px bar,
`used / window · %`; separator; provider word (+ plan), then up to two quota
groups of label, 70px bar, percent, reset countdown; right edge: refresh age or
`probing…` / `probe err`. Full panel: header with refresh button, "Account
quota · shared per provider" cards (one per provider, one bar per window),
per-agent cards (status dot, name, harness, model · provider, session tokens,
context bar), an Advice card with live tips, and a "Context playbook" toggle
revealing seven static practice notes. Bars: accent under 60%, ansi3 60–84%,
blocked 85%+; track is theme background, 6px tall, rounded 3.

**How it behaves:** band re-renders on focus change (live `focused()`); data
refreshes every 15s via one `exec` of `probe.py`, paused while
`window()?.visible` is false; clicking an agent card runs `agent.focus`.
Palette "Usage: jump to advice" (`usage-visualizer.advice`): in the full panel
it expands the playbook and scrolls to Advice; in the band it opens the full
panel as a kept-size window overlay (`openOverlay`, key `usage-full`).
`usage-visualizer.top` scrolls the panel to top. Quota is per account: the
Advice card warns when several agents share one provider, when context passes
60/85%, or when a quota window passes 80%.

**Built from:** personal layout block `usage-band` (`content.mod`
usage-visualizer, `props {band:true}`, size px 44) appended to the `work`
column; `mod.json` place "none" plus two palette entries. `main.js` (View,
gpui-kit div/h_flex/v_flex, ScrollHandle, theme colors) and `probe.py`
(python3 -I). herdr functions: agents, panes, focused, props, theme, exec,
appHome, window, checking, nextCommand, openOverlay, run. Programs run by the
probe: `hc get` (codex terminals only), `ps`, `lsof`, and `security
find-generic-password -s "Claude Code-credentials"` (Anthropic path only).
Files read: `~/.claude/projects/<slug>/*.jsonl` transcripts,
`~/.claude/settings.json` (global env only, for the quota key/base URL),
`~/.codex/sessions/**/rollout-*.jsonl`, and — for display only (provider
label, context window), never for credentials — the repo-local
`<cwd>/.claude/settings.json` and `<cwd>/.claude/settings.local.json`, plus
any `--settings <file>` named in the agent's own argv (highest precedence,
e.g. `~/.claude/qwen.json`). Network: `https://api.z.ai` or
`https://open.bigmodel.cn` `/api/monitor/usage/quota/limit` (Bearer key from
global settings, only to the host that global base URL names), and
`https://api.anthropic.com/api/oauth/usage` (Keychain OAuth token). Cache:
`<appHome>/data/usage-visualizer-cache.json`, mode 0600, atomic replace.

**Watch out:** gpui elements are single-use — separators/bars must be factory
calls. Symlinked mod folders pass check but never hot-reload; install copies.
Shipped layouts accept no structure: the band block needs a personal layout.
Some transcripts are root-owned: skip unreadable files, tolerate OSError.
Claude terminals map to transcripts by matching `agents().since` against the
last user (working) / assistant (idle) record timestamp per cwd; codex maps
exactly via the rollout its process holds open (`lsof`). Claude session-token
totals are incremental: cache keeps total + byte offset of the first unparsed
(partial) line. qwen token-plan has no quota API (tokens only); the Anthropic
OAuth path is implemented but untested on machines without a subscription.
Provider labels come from the transcript model first, base URL second.

**Done when:** `herdr-app check` passes; `herdr-app shot` shows the band with
ctx + quota for a focused Z.ai or Codex agent and the full panel with quota
cards, advice and playbook; `python3 -I probe.py '{"agents":[...],"quota":false}'`
returns one entry per live agent with distinct session files.
