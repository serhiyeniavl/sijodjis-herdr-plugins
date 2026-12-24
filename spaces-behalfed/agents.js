import { div, image, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { agents, terminals, panes, focused, spaces, hc, run, setAgentOrder, window, layoutOptions } from "herdr";

const rank = { blocked: 4, done: 3, working: 2, idle: 1 };
const urgency = status => rank[status] ?? 0;

// Keep the same title rules as the shipped Agents list, with a pane's own name first.
const clean = s => (s ?? "").replace(/^(?:\[ [!.] \] |[✋⏳]\uFE0F?(?=\s)|(?!(?:\p{Emoji}\uFE0F|[#*]\u20E3))[^\p{L}\p{N}\p{Ps}\p{Pi}\p{Emoji_Presentation}])+/u, "").trim();

function labelsFor(list) {
  const leads = new Map();
  for (const pane of panes()) {
    if (!pane.terminal) continue;
    const lead = leads.get(pane.tab);
    if (!lead || (!lead.program?.agent && (pane.program?.agent || (!lead.focused && pane.focused)))) leads.set(pane.tab, pane);
  }
  const tabs = new Map(spaces().flatMap(s => s.tabs).map(tab => [tab.id, tab]));
  const counts = new Map();
  for (const a of list) counts.set(a.tab, (counts.get(a.tab) ?? 0) + 1);
  const labels = new Map();
  const seen = new Map();
  for (const a of list) {
    const tab = tabs.get(a.tab);
    const many = counts.get(a.tab) > 1;
    const lead = many ? a : leads.get(a.tab);
    const program = lead?.program?.name;
    const live = clean(lead?.title);
    const path = /^[~/]|^[A-Za-z]:\\/.test((lead?.title ?? "").replace(/^[^\p{L}\p{N}~/]+/u, ""));
    const telling = live && live !== (lead?.terminal ?? lead?.address) && live !== program && !path && !live.includes("@") && live.toLowerCase() !== lead?.program?.key;
    const native = tab ? ((tab.name === program || !tab.named || many) && telling ? live : tab.name)
      : a.tab_name || a.title || a.program?.name || "";
    const label = a.pane_name || native;
    const detail = /^\d+$/.test(label) ? null : label;
    const key = JSON.stringify([a.space_name, detail]);
    seen.set(key, (seen.get(key) ?? 0) + 1);
    labels.set(a.address, { label, detail, key });
  }
  for (const entry of labels.values()) {
    if (entry.detail === null && seen.get(entry.key) > 1) entry.detail = entry.label;
  }
  return labels;
}

function age(ms) {
  const minutes = Math.floor(ms / 60000);
  if (minutes < 1) return "<1m";
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  return hours < 24 ? `${hours}h` : `${Math.floor(hours / 24)}d`;
}

function appIcon(program, size, t) {
  if (!program?.icon) return null;
  return program.tint
    ? svg(program.icon).size(size).flex_none().text_color(t.foreground)
    : image(program.icon).size(size).flex_none();
}

function mark(t, status, compact = false) {
  if (status === "blocked") return h_flex().h(18).px(compact ? 4 : 6).flex_none().items_center().justify_center().rounded(5)
    .bg(t.blocked + "26").text_color(t.blocked).text_size(10.5).font_semibold().child(compact ? "!" : "Needs you");
  if (status === "done" && !compact) return h_flex().h(18).px(6).flex_none().items_center().justify_center().rounded(5)
    .bg(t.done + "26").text_color(t.done).text_size(10.5).font_semibold().child("Done");
  const slot = h_flex().w(14).flex_none().items_center().justify_center();
  if (status === "working") return slot.child(svg("mods/spaces-behalfed/spinner.svg").size(12).text_color(t.working).spin(900));
  const dot = div().size(7).rounded_full();
  if (status === "idle") return slot.child(dot.border(1.5).border_color(t.idle ?? t.dim));
  return status === "done" ? slot.child(dot.bg(t.done)) : slot;
}

// Agent address -> helpers folded (true) or shown (false), as the person last chose. Read fresh
// each time: several copies of this mod share the store, and none may write over another's click.
function helperChoices() {
  try {
    const value = JSON.parse(localStorage.getItem("helpers.folded") ?? "{}");
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
  } catch { return {}; }
}
const saveHelperChoices = choices => localStorage.setItem("helpers.folded", JSON.stringify(choices));
const pinnedFirst = items => [...items.filter(a => a.pinned), ...items.filter(a => !a.pinned)];

export class AgentList {
  constructor(cx, persist) {
    this.persist = persist;
    this.pendingPins = new Map();
    this.writingPins = new Set();
    this.restoringPins = new Set();
    this.hovered = null;
    try { this.changed = JSON.parse(localStorage.getItem("agents.changed") ?? "{}"); }
    catch { this.changed = {}; }
    if (!this.changed || typeof this.changed !== "object" || Array.isArray(this.changed)) this.changed = {};

    if (persist) cx.timer.every(30000, cx => { if (window()?.visible && agents().length) cx.notify(); });
  }

  restorePins(all) {
    const stored = localStorage.getItem("agents.pendingPins");
    if (!stored) return;
    let pins;
    try { pins = JSON.parse(stored); } catch { return; }
    if (!Array.isArray(pins) || !pins.length) return;

    const live = new Map(all.filter(terminal => terminal.state === "live").map(terminal => [terminal.address, terminal]));
    // The core's label is the confirmation, even if the write was sent earlier.
    const pending = pins.filter(address => {
      if (typeof address !== "string" || !address) return false;
      const terminal = live.get(address);
      if (!terminal || terminal.labels?.["herdr.pinned"]) {
        this.restoringPins.delete(address);
        return !terminal;
      }
      if (!this.restoringPins.has(address)) {
        this.restoringPins.add(address);
        run("terminal.pin", { terminal: address, pinned: true });
      }
      return true;
    });
    if (pending.length !== pins.length) localStorage.setItem("agents.pendingPins", JSON.stringify(pending));
  }

  togglePin(agent, cx) {
    const request = this.pendingPins.get(agent.address);
    this.writePin(agent.address, !(request?.visible ? request.pinned : agent.pinned), cx);
  }

  writePin(address, pinned, cx) {
    const request = { pinned, accepted: false, visible: true };
    this.pendingPins.set(address, request);
    this.hovered = null;
    cx.notify();
    // The feedback can expire while an older request still holds up this one.
    cx.timer.after(4000, cx => {
      if (this.pendingPins.get(address) !== request) return;
      request.visible = false;
      if (request.accepted) this.pendingPins.delete(address);
      cx.notify();
    });

    // Use the same core label as terminal.pin, with a result we can check.
    // Serialize clicks on one row so a slow pin cannot overwrite a newer unpin.
    if (this.writingPins.has(address)) return;
    this.writingPins.add(address);
    cx.spawn(async cx => {
      try {
        for (let next = this.pendingPins.get(address); next; next = this.pendingPins.get(address)) {
          let accepted = false;
          try {
            const result = await hc(["label", address, `herdr.pinned=${next.pinned ? "1" : ""}`]);
            accepted = result.code === 0;
          } catch {}
          if (this.pendingPins.get(address) !== next) continue;
          if (accepted && next.visible) next.accepted = true;
          else this.pendingPins.delete(address);
          cx.notify();
          break;
        }
      } finally {
        this.writingPins.delete(address);
      }
    });
  }

  track(list, now) {
    let dirty = false;
    for (const a of list) {
      const status = a.status === "done" ? "idle" : a.status;
      const since = Number.isFinite(a.since) ? a.since : null;
      const previous = this.changed[a.address];
      if ((previous?.s ?? previous?.status) === status) {
        if (since !== null && previous.at !== since) {
          this.changed[a.address] = { s: status, at: since };
          dirty = true;
        }
        continue;
      }
      this.changed[a.address] = { s: status, at: since ?? now };
      dirty = true;
    }
    if (!dirty) return;
    const addresses = new Set(list.map(a => a.address));
    for (const [address, entry] of Object.entries(this.changed)) {
      if (!addresses.has(address) && now - entry.at > 30 * 86400000) {
        delete this.changed[address];
      }
    }
    // A fold outlives its agent only as long as the agent's age record does.
    if (this.persist) {
      const choices = helperChoices();
      const stale = Object.keys(choices).filter(a => !addresses.has(a) && !(a in this.changed));
      if (stale.length) { for (const a of stale) delete choices[a]; saveHelperChoices(choices); }
    }
    if (this.persist) localStorage.setItem("agents.changed", JSON.stringify(this.changed));
  }

  // Read live data once per render: agent rows, helper trees and status ages are
  // shared by every space's nested list.
  prepare(t) {
    const all = terminals();
    if (this.persist) this.restorePins(all);
    const list = agents().map(agent => {
      const request = this.pendingPins.get(agent.address);
      if (!request?.visible) return agent;
      if (request.accepted && agent.pinned === request.pinned) {
        this.pendingPins.delete(agent.address);
        return agent;
      }
      return { ...agent, pinned: request.pinned };
    });
    const listed = new Map(list.map(a => [a.address, a.status]));
    const families = new Map();
    for (const k of all) {
      if (!k.parent || k.state !== "live") continue;
      // A listed agent is its own top row, even if it started as a helper and was kept or pinned.
      if (listed.has(k.address)) continue;
      if (!families.has(k.parent)) families.set(k.parent, []);
      families.get(k.parent).push(k);
    }
    const tree = (parent, lead = []) => {
      const members = families.get(parent) ?? [];
      return members.flatMap((k, i) => {
        const last = i === members.length - 1;
        const status = listed.get(k.address) ?? (k.status === "error" ? "blocked" : k.status === "done" ? "idle" : k.status);
        return [{ terminal: k, status, lines: [...lead, last ? "└" : "├"] }, ...tree(k.address, [...lead, last ? "" : "│"])];
      });
    };
    const helpers = new Map(list.map(a => [a.address, tree(a.address)]));
    const now = Date.now();
    this.track(list, now);
    const topList = list;
    const titles = labelsFor(topList);
    const shown = focused()?.agent ?? focused()?.terminal ?? null;
    const known = new Set(spaces().map(s => s.id));
    const bySpace = new Map();
    const unmatched = [];
    const resolve = a => known.has(a.space) ? a.space : null;
    for (const a of topList) {
      const key = resolve(a);
      if (!key) { unmatched.push(a); continue; }
      if (!bySpace.has(key)) bySpace.set(key, []);
      bySpace.get(key).push(a);
    }
    // Pinned agents stay under their space, ahead of the rest, keeping model order.
    for (const [id, items] of bySpace) bySpace.set(id, pinnedFirst(items));
    const sortedUnmatched = pinnedFirst(unmatched);
    return { list, topList, listed, families, helpers, titles, shown, now, bySpace, unmatched: sortedUnmatched };
  }

  order(spaceIds, ctx) {
    if (!ctx) return;
    const seen = new Set();
    const addresses = [];
    const push = a => {
      if (!a || seen.has(a.address)) return;
      seen.add(a.address);
      addresses.push(a.address);
    };
    for (const id of spaceIds ?? []) for (const a of ctx.bySpace.get(id) ?? []) push(a);
    for (const a of ctx.unmatched) push(a);
    for (const a of ctx.topList) push(a);
    ctx.order = addresses;
    ctx.indexByAddress = new Map(addresses.map((address, i) => [address, i + 1]));
    setAgentOrder(addresses);
  }

  spaceContent(t, spaceId, ctx, trunk, plain = false) {
    const list = ctx.bySpace.get(spaceId) ?? [];
    if (!list.length) return { rows: [], lastCenter: 0, height: 0 };
    const rows = [];
    let height = 0;
    let lastCenter = 0;
    const helperPl = plain ? 35 : trunk + 35;
    const choices = helperChoices();
    for (const a of list) {
      const kids = ctx.helpers.get(a.address) ?? [];
      const forced = kids.some(k => k.status === "blocked");
      // Until the person chooses, the layout's option decides; a helper that needs you always shows.
      const folded = (choices[a.address] ?? layoutOptions().helpers === "folded") && !forced;
      rows.push(this.row(t, a, ctx, { trunk, kids, folded, forced, plain }));
      lastCenter = height + 15;
      height += 30;
      if (!folded) {
        for (const k of kids) {
          rows.push(this.subRow(t, a.address, k, ctx.shown, ctx.listed, helperPl));
          height += 26;
        }
      }
    }
    return { rows, lastCenter, height };
  }

  unmatchedGroup(t, ctx, rail = false) {
    if (!ctx.unmatched.length) return null;
    if (rail) return v_flex().flex_none().children(ctx.unmatched.map(a => this.railCell(t, a, ctx)));
    const content = this.spaceContent(t, "__unmatched__", { ...ctx, bySpace: new Map([["__unmatched__", ctx.unmatched]]) }, 0, true);
    return v_flex().flex_none().children(content.rows);
  }

  railForSpace(t, spaceId, ctx) {
    return (ctx.bySpace.get(spaceId) ?? []).map(a => this.railCell(t, a, ctx));
  }

  railCell(t, a, ctx) {
    const selected = a.focused || a.address === ctx.shown;
    const position = ctx.indexByAddress?.get(a.address) ?? ctx.topList.indexOf(a) + 1;
    return h_flex().flex_none().justify_center().child(
      h_flex().id(`agent-${a.address}`).w(36).h(26).px(1).gap(3).rounded(6).flex_none().items_center()
        .when(selected, el => el.bg(t.selected)).hover(s => s.bg(t.hover))
        .tooltip(`${a.space_name} · ${a.pane_name || a.tab_name}`)
        .on_click(() => run("pane.focus", { pane: a.pane }))
        .child(h_flex().flex_1().min_w(0).justify_end().child(appIcon(a.program, 15, t)
          ?? div().text_color(selected ? t.foreground : t.muted).child(String(position))))
        .child(mark(t, a.status, true)));
  }

  row(t, a, ctx, { trunk, kids, folded, forced, plain }) {
    const titles = ctx.titles.get(a.address) ?? { label: a.pane_name || a.tab_name || a.title || a.program?.name || "", detail: null };
    const { label, detail } = titles;
    const numeric = /^\d+$/.test(label);
    const title = detail ?? (numeric && !a.pane_name ? a.program?.name || label : label);
    const toggle = (_e, cx) => {
      cx.stop_propagation();
      saveHelperChoices({ ...helperChoices(), [a.address]: !folded });
      cx.notify();
    };
    const stamp = Number.isFinite(a.since) ? a.since : (this.changed[a.address]?.at ?? ctx.now);
    const duration = age(Math.max(0, ctx.now - stamp));
    const machine = a.address.includes("/") ? a.address.split("/")[0] : null;
    const pic = appIcon(a.program, 15, t);
    const selected = a.focused || a.address === ctx.shown;
    const helperStatus = kids.reduce((top, kid) => urgency(kid.status) > urgency(top) ? kid.status : top, null);
    return h_flex().id(`agent-${a.address}`).h(30).flex_none().items_center().gap(7).pr(8).rounded(7)
      .pl(plain ? 16 : trunk)
      .when(selected, el => el.bg(t.selected))
      .hover(s => s.bg(t.hover)).cursor_pointer()
      .tooltip([a.space_name, detail ?? label, machine].filter(Boolean).join(" · "))
      .on_hover((over, cx) => {
        if (over) this.hovered = a.address;
        else if (this.hovered === a.address) this.hovered = null;
        cx.notify();
      })
      .on_click(() => run("pane.focus", { pane: a.pane }))
      .when(!plain, el => el.child(div().w(8).h(1.5).flex_none().rounded_full().bg(t.input)))
      .when(Boolean(pic), el => el.child(div().id(`agent-icon-${a.address}`).flex_none().child(pic)
        .when(kids.length > 0 && !forced, icon => icon.on_click(toggle))))
      .child(h_flex().flex_1().min_w(0).items_center().gap(5)
        .child(div().flex_1().min_w(0).truncate().text_color(a.status === "idle" && !selected ? t.muted : t.foreground).child(title)))
      .when(Boolean(machine), el => el.child(div().text_size(10).text_color(t.dim).child(machine)))
      .when(kids.length > 0, el => el.child(h_flex().id(`helper-fold-${a.address}`).gap(2).flex_none().items_center()
        .text_size(11.5).text_color(folded ? t[helperStatus] ?? t.dim : t.dim)
        .when(!forced, btn => btn.h(18).px(3).rounded(4).cursor_pointer()
          .hover(s => s.bg(t.hover).text_color(t.foreground))
          .on_click(toggle).tooltip(folded ? "Show helpers" : "Hide helpers"))
        .child(svg(`mods/spaces-behalfed/chevron-${folded ? "right" : "down"}.svg`).size(11))
        .when(folded, btn => btn.child(String(kids.length)))))
      .when(this.hovered === a.address, el => el.child(
        div().id(`pin-${a.address}`).p(2).rounded(4).flex_none().text_color(t.dim).cursor_pointer()
          .hover(s => s.bg(t.hover).text_color(t.foreground))
          .tooltip(a.pinned ? "Unpin" : "Pin to the top")
          .on_click((_e, cx) => {
            cx.stop_propagation();
            this.togglePin(a, cx);
          })
          .child(svg(`mods/spaces-behalfed/${a.pinned ? "pin-off" : "pin"}.svg`).size(13))))
      .when(this.hovered !== a.address, el => el.child(div().flex_none().text_size(11.5).text_color(t.dim).child(duration)))
      .child(mark(t, a.status, false));
  }

  subRow(t, parent, { terminal: k, status, lines }, shown, listed, helperPl) {
    const pic = appIcon(k.program, 14, t);
    return h_flex().id(`helper-${parent}-${k.address}`).h(26).pl(helperPl).pr(8).rounded(7).flex_none().items_center()
      .when(k.address === shown, el => el.bg(t.selected)).hover(s => s.bg(t.hover)).cursor_pointer()
      .on_click(() => run(listed.has(k.address) ? "pane.focus" : "terminal.peek", { terminal: k.address }))
      .children(lines.map(line => div().self_start().mt(-4).w(9).h(17).mr(4).flex_none()
        .when(Boolean(line), el => el.border_l(1.5).border_color(t.input))
        .when(line === "└" || line === "├", el => el.border_b(1.5).rounded_bl(6))))
      .when(Boolean(pic), el => el.child(div().mr(8).child(pic)))
      .child(div().flex_1().min_w(0).truncate().text_color(k.address === shown ? t.foreground : t.muted).child(k.name || k.template || k.program?.name || k.address))
      .child(mark(t, status, false));
  }
}
