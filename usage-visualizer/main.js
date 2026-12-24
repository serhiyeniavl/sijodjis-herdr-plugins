import { View, div, svg } from "gpui-kit";
import { v_flex, h_flex, ScrollHandle } from "gpui-base";
import { agents, panes, theme, exec, run, appHome, window, checking, nextCommand, focused, props, openOverlay } from "herdr";

const MOD = "usage-visualizer";
const REFRESH_MS = 15000;

const PLAYBOOK = [
  "One task per session. New topic → new session; old context is dead weight.",
  "Compact with intent: /compact keep the API contract and failing test names — before a long refactor, not after the window is full.",
  "Delegate noisy work (searches, log digging, big reads) to subagents; only their summary lands in your context.",
  "Durable facts belong in CLAUDE.md, not re-pasted every session.",
  "Never paste whole logs or files. Point the agent at the path and a line range.",
  "Quality fades near the limit: past ~70% plan a checkpoint, past ~85% compact or restart.",
  "Quota is per account, not per agent: parallel agents on one provider burn the same 5h/weekly pool.",
];

function fmtTokens(n) {
  if (n == null) return "–";
  if (n >= 1e6) return (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + "M";
  if (n >= 1e3) return (n / 1e3).toFixed(n >= 1e5 ? 0 : 1) + "k";
  return String(n);
}

function fmtReset(epochSec) {
  if (!epochSec) return "";
  const s = Math.max(0, epochSec - Date.now() / 1000);
  if (s <= 0) return "0m";
  const mins = Math.ceil(s / 60);
  if (mins < 60) return mins + "m";
  if (mins < 1440) {
    const h = Math.floor(mins / 60);
    const m = mins % 60;
    return h + "h" + (m ? " " + m + "m" : "");
  }
  const hours = Math.ceil(mins / 60);
  const d = Math.floor(hours / 24);
  const h = hours % 24;
  return d + "d" + (h ? " " + h + "h" : "");
}

function pct(used, window) {
  if (!used || !window) return 0;
  return Math.min(100, Math.round((used / window) * 100));
}

function clampPct(v) {
  const n = Number(v);
  return Number.isFinite(n) ? Math.max(0, Math.min(100, Math.round(n))) : 0;
}

function barColor(p, t) {
  if (p >= 85) return t.blocked;
  if (p >= 60) return t.ansi3;
  return t.accent;
}

export default class UsageVisualizer extends View {
  init(_props, cx) {
    this.data = null;
    this.err = null;
    this.busy = false;
    this.showPlaybook = false;
    this.lastRefresh = 0;
    this.scroll = ScrollHandle.new();
    this.adviceIndex = null;
    if (checking()) return;
    cx.timer.every(REFRESH_MS, (cx) => {
      if (window()?.visible) this.refresh(cx);
    });
    cx.spawn(async (cx) => {
      for (;;) {
        const c = await nextCommand();
        if (c === "advice") {
          if (props()?.band) {
            openOverlay({ mod: MOD, kind: "window", key: "usage-full", width: 420, height: 760 });
          } else {
            this.showPlaybook = true;
            if (this.adviceIndex != null) this.scroll.scroll_to_item(this.adviceIndex);
          }
        }
        if (c === "top") this.scroll.scroll_to_item(0);
        cx.notify();
      }
    });
    this.refresh(cx);
  }

  refresh(cx) {
    if (this.busy) return;
    this.busy = true;
    cx.spawn(async (cx) => {
      try {
        const paneList = panes();
        const list = agents()
          .filter((a) => !a.address.includes("/"))
          .map((a) => {
            const p = paneList.find((p) => p.terminal === a.address);
            return { id: a.address, app: a.app || a.program?.key || "", cwd: p?.cwd ?? null, since: a.since, status: a.status };
          })
          .filter((a) => a.cwd);
        const probe = appHome() + "/mods/" + MOD + "/probe.py";
        const r = await exec("python3", ["-I", probe, JSON.stringify({ agents: list, quota: true })], { timeout: 60000 });
        if (r.code !== 0) throw new Error("exec");
        let parsed;
        try {
          parsed = JSON.parse(r.stdout);
        } catch {
          throw new Error("invalid");
        }
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("invalid");
        this.data = parsed;
        this.err = null;
        this.lastRefresh = Date.now();
      } catch (e) {
        this.err = e && e.message === "invalid" ? "invalid response" : "exec failed";
      }
      this.busy = false;
      cx.notify();
    });
  }

  bar(p, t, w = "100%") {
    return div().w(w).h(6).bg(t.background).rounded(3).child(
      div().h(6).rounded(3).bg(barColor(p, t)).w(Math.max(p, 1) + "%")
    );
  }

  renderBand(cx) {
    const t = theme();
    const f = focused();
    const addr = f?.terminal;
    const a = agents().find((x) => x.address === addr);
    const info = addr ? this.data?.agents[addr] : null;
    const q = info?.provider ? this.data?.providers?.[info.provider] : null;
    const sep = () => div().w(1).h(16).bg(t.border);
    const kids = [];
    if (!a) {
      kids.push(div().text_color(t.dim).child("No agent in focus"));
    } else {
      const name = a.pane_name || a.title || a.tab_name || a.address;
      const statusColor = { working: t.working, blocked: t.blocked, done: t.done, idle: t.idle }[a.status] || t.dim;
      kids.push(
        h_flex().gap(6).items_center().children([
          div().w(7).h(7).rounded_full().bg(statusColor),
          div().max_w(180).truncate().font_semibold().text_color(t.foreground).child(name),
          div().text_color(t.dim).text_size(10).child(info?.harness || a.app || ""),
        ])
      );
      if (info?.context) {
        const p = pct(info.context.used, info.context.window);
        kids.push(
          sep(),
          h_flex().gap(6).items_center().children([
            div().text_color(t.muted).child("ctx"),
            this.bar(p, t, 120),
            div().text_color(t.dim).text_size(10).child(
              fmtTokens(info.context.used) + " / " + fmtTokens(info.context.window) + " · " + p + "%"
            ),
          ])
        );
      }
      if (info?.error) {
        kids.push(sep(), div().text_color(t.blocked).text_size(10).child("usage error"));
      }
      if (q?.windows?.length) {
        kids.push(sep(), div().text_color(t.muted).child(info.provider + (q.plan ? " " + q.plan : "")));
        for (const w of q.windows.slice(0, 2)) {
          const p = clampPct(w.used_percent);
          kids.push(
            h_flex().gap(5).items_center().children([
              div().text_color(t.dim).text_size(10).child(w.label),
              this.bar(p, t, 70),
              div().text_color(p >= 85 ? t.blocked : p >= 60 ? t.ansi3 : t.muted).text_size(10).child(p + "%"),
              w.resets_at ? div().text_color(t.dim).text_size(10).child(fmtReset(w.resets_at)) : div(),
            ])
          );
        }
      } else if (info && !info.context && !info.error && !q?.error) {
        kids.push(div().text_color(t.dim).child("no usage data yet"));
      }
      if (q?.error) {
        kids.push(sep(), div().text_color(t.blocked).text_size(10).child("quota error"));
      }
    }
    kids.push(
      div().flex_1(),
      div()
        .max_w(260)
        .truncate()
        .text_color(this.err ? t.blocked : t.dim)
        .text_size(10)
        .child(
          this.err
            ? "probe err: " + this.err
            : this.busy ? "probing…" : this.lastRefresh ? Math.round((Date.now() - this.lastRefresh) / 1000) + "s" : ""
        )
    );
    return h_flex()
      .size_full()
      .items_center()
      .gap(10)
      .px(12)
      .bg(t.chrome)
      .border_t(1)
      .border_color(t.border)
      .text_size(11)
      .children(kids);
  }

  quotaRow(name, q, t) {
    const rows = [];
    for (const w of q.windows || []) {
      const p = clampPct(w.used_percent);
      rows.push(
        v_flex().gap(2).children([
          h_flex().justify_between().children([
            div().text_color(t.muted).child(w.label),
            div().text_color(t.dim).child(
              p + "%" + (w.resets_at ? " · resets " + fmtReset(w.resets_at) : "")
            ),
          ]),
          this.bar(p, t),
        ])
      );
    }
    return v_flex().gap(5).p(8).bg(t.raised).rounded(8).children([
      h_flex().justify_between().children([
        div().font_semibold().text_color(t.foreground).child(name + (q.plan ? " · " + q.plan : "")),
        q.error ? div().text_color(t.blocked).text_size(10).child("quota error") : div(),
      ]),
      ...(rows.length
        ? rows
        : q.error
          ? []
          : [div().text_color(t.dim).text_size(11).child(q.note || "no quota windows reported")]),
    ]);
  }

  agentCard(a, info, t) {
    const statusColor = { working: t.working, blocked: t.blocked, done: t.done, idle: t.idle }[a.status] || t.dim;
    const name = a.pane_name || a.title || a.tab_name || a.address;
    const ctx = info && info.context;
    const p = ctx ? pct(ctx.used, ctx.window) : 0;
    return v_flex()
      .id("agent-" + a.address)
      .gap(5)
      .p(8)
      .bg(t.raised)
      .rounded(8)
      .hover((s) => s.bg(t.hover))
      .on_click(() => run("agent.focus", { terminal: a.address }))
      .children([
        h_flex().gap(6).items_center().children([
          div().w(7).h(7).rounded_full().bg(statusColor),
          div().flex_1().truncate().font_semibold().text_color(t.foreground).child(name),
          div().text_color(t.dim).text_size(10).child(info?.harness || a.app || "?"),
        ]),
        h_flex().justify_between().children([
          div().text_color(t.dim).text_size(10).truncate().child(
            (info?.model || "") + (info?.provider ? " · " + info.provider : "")
          ),
          info?.session_tokens != null
            ? div().text_color(t.dim).text_size(10).child("session " + fmtTokens(info.session_tokens))
            : div(),
        ]),
        ctx
          ? v_flex().gap(2).children([
              h_flex().justify_between().children([
                div().text_color(t.muted).text_size(11).child("Context"),
                div().text_color(t.dim).text_size(10).child(
                  fmtTokens(ctx.used) + " / " + fmtTokens(ctx.window) + " · " + p + "%"
                ),
              ]),
              this.bar(p, t),
            ])
          : div()
              .text_color(info?.error ? t.blocked : t.dim)
              .text_size(11)
              .child(info?.error ? "usage error" : "no usage data yet"),
      ]);
  }

  tips() {
    const out = [];
    const d = this.data;
    if (!d) return out;
    const live = agents();
    const perProvider = {};
    for (const a of live) {
      const info = d.agents[a.address];
      if (!info) continue;
      const name = a.pane_name || a.tab_name || a.address;
      if (info.context) {
        const p = pct(info.context.used, info.context.window);
        if (p >= 85) out.push(name + ": context " + p + "% — compact now or start a fresh session.");
        else if (p >= 60) out.push(name + ": context " + p + "% — plan a /compact checkpoint before the next big task.");
      }
      if (info.provider) perProvider[info.provider] = (perProvider[info.provider] || 0) + 1;
    }
    for (const [prov, q] of Object.entries(d.providers || {})) {
      if (!q) continue;
      for (const w of q.windows || []) {
        const p = clampPct(w.used_percent);
        if (p >= 80)
          out.push(prov + " " + w.label + " quota at " + p + "%" + (w.resets_at ? " (resets in " + fmtReset(w.resets_at) + ")" : "") + " — pace heavy work.");
      }
    }
    for (const [prov, n] of Object.entries(perProvider)) {
      if (n > 1) out.push(n + " agents share one " + prov + " quota — parallel runs burn it together.");
    }
    return out.slice(0, 5);
  }

  render(cx) {
    if (props()?.band) return this.renderBand(cx);
    const t = theme();
    const d = this.data;
    const live = agents().filter((a) => !a.address.includes("/"));
    const tips = this.tips();
    const cards = live.map((a) => this.agentCard(a, d?.agents[a.address], t));
    const quotaRows = Object.entries(d?.providers || {})
      .filter(([, q]) => q)
      .map(([name, q]) => this.quotaRow(name, q, t));

    return v_flex().size_full().bg(t.surface).text_size(12).children([
      h_flex().px(10).py(8).justify_between().items_center().children([
        div().font_semibold().text_size(14).text_color(t.foreground).child("Usage"),
        h_flex().gap(8).items_center().children([
          this.err
            ? div().text_color(t.blocked).text_size(10).child("probe error")
            : div().text_color(t.dim).text_size(10).child(
                this.busy ? "probing…" : this.lastRefresh ? "updated " + Math.round((Date.now() - this.lastRefresh) / 1000) + "s ago" : ""
              ),
          div()
            .id("refresh")
            .px(6).py(2).rounded(5).bg(t.raised)
            .text_color(t.muted)
            .hover((s) => s.bg(t.hover))
            .on_click((_e, cx) => this.refresh(cx))
            .child(svg("mods/usage-visualizer/refresh.svg").size(14)),
        ]),
      ]),
      v_flex().flex_1().overflow_y_scrollbar().track_scroll(this.scroll).px(10).gap(8).pb(10).children(this.sections(t, cards, quotaRows, tips)),
    ]);
  }

  sections(t, cards, quotaRows, tips) {
    const out = [];
    if (quotaRows.length)
      out.push(
        v_flex().gap(6).children([
          div().font_semibold().text_color(t.muted).child("Account quota · shared per provider"),
          ...quotaRows,
        ])
      );
    out.push(...(cards.length ? cards : [div().text_color(t.dim).child("No local agents running.")]));
    this.adviceIndex = out.length;
    if (tips.length)
      out.push(
        v_flex().gap(4).p(8).bg(t.raised).rounded(8).children([
          div().font_semibold().text_color(t.ansi3).child("Advice"),
          ...tips.map((tip, i) => div().id("tip-" + i).text_color(t.muted).text_size(11).child("• " + tip)),
        ])
      );
    out.push(
      v_flex().gap(4).children([
          div()
            .id("playbook-toggle")
            .py(4)
            .text_color(t.muted)
            .font_semibold()
            .hover((s) => s.text_color(t.foreground))
            .on_click((_e, cx) => {
              this.showPlaybook = !this.showPlaybook;
              cx.notify();
            })
            .child((this.showPlaybook ? "▾" : "▸") + " Context playbook"),
          ...(this.showPlaybook
            ? PLAYBOOK.map((line, i) =>
                div().id("pb-" + i).text_color(t.muted).text_size(11).child("• " + line)
              )
            : []),
      ])
    );
    if (this.err) out.push(div().text_color(t.blocked).text_size(10).child(this.err));
    return out;
  }
}
