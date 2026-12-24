# Spaces Behalfed

Show each space once, with its agents directly underneath. Start a thin line at the bottom centre of the space mark and branch it into each row. Leave spaces with no agents selectable and free of placeholders.

![Grouped sidebar](preview.png)

## Install

Copy this folder into Herdr’s mods directory or run `./install.sh` from the repository root. In a personal copy of the main layout, replace the entire `sidebar-lists` column with this block. Keep the existing top and footer blocks.

```json
{
  "id": "sidebar-lists",
  "type": "block",
  "content": { "mod": "spaces-behalfed" }
}
```

The mod uses the width of `sidebar` to switch to a compact icon rail below 160 px. It has no automatic placement. To restore the original lists, copy the `sidebar-lists` column from the matching shipped layout.

## Behaviour

- Select a space, drag to reorder it, or right-click for its menu. The space list retains Herdr’s machine and Git worktree grouping.
- Click an agent to focus its pane. A custom pane name takes priority over the tab or terminal title. Hover to pin an agent within its space.
- The timer measures time in the current state. Older cores without a timestamp use the first local observation. A spinning ring means working and a hollow dot means idle. Badges show **Needs you** and **Done**.
- Click the helper chevron to fold or expand helpers. A helper needing attention stays visible.

## Access and storage

Adapted from Herdr’s `sheet-side` 0.1.21. Reads Herdr’s space, pane, terminal, agent and machine data. Uses program icons supplied by Herdr and bundles its own interface assets. Uses Herdr’s built-in worktree and machine dialogs.

Runs Git via `exec` on each space’s machine to inspect repository paths, branches and upstream counts. Watches local Git directories for changes. Uses `hc machine ls` for machine state and `hc label` for pins. Choosing to reconnect a replaced core removes and re-adds that machine with `hc`. Remote operations use Herdr’s configured connections. There are no direct HTTP requests.

Stores fold choices, status times, pending pins and reconnect state in mod-local storage. Shares space colours and publishes the agent navigation order to Herdr.

## Verification

Run `herdr-app check spaces-behalfed` and inspect a live `herdr-app shot`. Check alignment with colour, letter and worktree marks. Verify that same-named spaces keep separate agents and that long labels leave room for time and status.
