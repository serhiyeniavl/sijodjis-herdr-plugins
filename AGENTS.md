# sijodjis-herdr-plugins

A monorepo of mods for Herdr (`herdr-app`). Every top-level folder containing a
`mod.json` is one mod. `install.sh` copies them into Herdr's mods directory.

## Folder rules

- **One mod = one self-contained folder. This is essential.** `mod.json`,
  `main.js`, optional `link.js`, helper scripts and assets live together; a mod
  must work when its folder alone is copied to `~/.config/herdr-app/mods/`.
  No imports, no asset references, no shared code across sibling folders.
- Assets are referenced app-home-relative: `image("mods/<name>/logo.svg")`,
  `svg("mods/<name>/icon.svg")`.
- Folder names are mod names: layouts and `mod.open` reference them. Renaming
  a folder means updating every layout block and palette entry that names it.

## Install and dev loop

- `./install.sh` copies each mod folder into `${HERDR_APP_HOME:-~/.config/herdr-app}/mods/`
  and runs `herdr-app check` on it. **Copies, not symlinks:** a symlinked mod
  folder passes check but never hot-reloads in the live window.
- After every change: `herdr-app check <mod folder>`, then confirm visually
  with `herdr-app shot /tmp/x.png` and look at the picture. A passing check is
  not a working UI; never claim done without both.
- API docs live in `~/.config/herdr-app/`: `AGENTS.md`, `herdr.d.ts`,
  `gpui-kit.d.ts`. Generated files — read them, never edit them.
- Shipped layouts and mods are Herdr's and read-only: duplicate with
  `layout.clone` / `mod.clone` before editing. Personal layouts accept
  structural changes; shipped ones accept only click/look fields.

## Mod code rules (gpui-kit)

- **Elements are single-use.** Never add the same `div()`/`h_flex()` instance
  to two parents — the render crashes and Herdr keeps the last good tree,
  which looks like stale or missing UI. Use factory functions for repeated
  pieces (separators, bars).
- No `setTimeout`/`setInterval`; poll data with `cx.timer`, and pause when
  `window()?.visible` is false. Animate natively (`.frames`, `.loop`,
  `.transition`), never with redraw timers.
- Never keep a `cx` for later; every callback receives its own. No top-level
  `await`; slow work goes through `exec`/`fetch` inside `cx.spawn`.
- Module scope is shared by all copies of a mod; keep state on the instance.
  Guard process side effects in `init` with `checking()`.
- Use `theme()` colors so light/dark both work. Surface errors in the UI —
  a silent catch reads as "no data" and hides failures for minutes.
- `mod.json` `place` docks one copy once, on first sight, into the shown
  layout — and only personal layouts accept it. `"place": "none"` means the
  mod appears only where placed: a layout block, `pane.split {mod}`,
  `tab.new {mod}`, or the palette (`mod.open`). A band/panel block lives in
  the personal layout JSON; another layout needs the block added again.

## Helper scripts and trust

- External probes run via `exec("python3", ["-I", script, ...])` and live
  inside the mod folder. Tolerate missing and unreadable files (some Claude
  transcripts are root-owned); one bad file must not kill the whole probe.
- Mods are trusted JavaScript with command, network and file access. Never
  print secrets (API keys, tokens) into UI or logs; send credentials only to
  the provider they belong to. Disclose network/exec/file reads in RECIPE.md.

## Sharing

- Per mod: `RECIPE.md` (build brief) and `preview.png`; repo topic `herdr-mod`
  (`herdr-layout` for layout bundles) gets it indexed at herdr.dev/mods.
- `gpui-kit.d.ts` is gitignored (Herdr regenerates it per installed copy);
  `jsconfig.json` is committed — once written it is yours.
