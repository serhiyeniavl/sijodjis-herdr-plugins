#!/usr/bin/env python3
"""Usage probe for the usage-visualizer Herdr mod.

Reads local harness logs (Claude Code transcripts, Codex rollouts) and
provider quota endpoints. Prints one JSON object to stdout.

Input (argv[1]): {"agents": [{"id", "app", "cwd"}], "quota": bool}
"""
import calendar
import glob
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlsplit

HOME = os.path.expanduser("~")
NOW = time.time()
APP_HOME = os.environ.get("HERDR_APP_HOME") or os.path.join(HOME, ".config", "herdr-app")
CACHE_PATH = os.path.join(APP_HOME, "data", "usage-visualizer-cache.json")
QUOTA_TTL = 60


def load_cache():
    try:
        with open(CACHE_PATH) as f:
            d = json.load(f)
        # Discard legacy totals, raw provider responses and error strings.
        return d if isinstance(d, dict) and d.get("version") == 2 else {}
    except Exception:
        return {}


def save_cache(cache):
    try:
        os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
        tmp = f"{CACHE_PATH}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(dict(cache, version=2), f)
        os.replace(tmp, CACHE_PATH)
    except Exception:
        pass


def tail_lines(path, nbytes):
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, size - nbytes))
            data = f.read()
    except OSError:
        return []
    if size > nbytes:
        data = data.split(b"\n", 1)[-1]
    return data.decode("utf-8", "replace").splitlines()


def claude_settings_env(cwd, flag_path=None):
    env = {}
    paths = [os.path.join(HOME, ".claude", "settings.json")]
    if cwd:
        paths += [
            os.path.join(cwd, ".claude", "settings.json"),
            os.path.join(cwd, ".claude", "settings.local.json"),
        ]
    if flag_path:
        paths.append(flag_path)
    for p in paths:
        try:
            with open(p) as f:
                env.update(json.load(f).get("env") or {})
        except Exception:
            pass
    return env


def provider_of(model, base_url):
    # Compatibility paths such as /anthropic do not identify the provider.
    try:
        host = (urlsplit(base_url or "").hostname or "").rstrip(".")
    except (ValueError, AttributeError):
        host = ""

    def belongs_to(domain):
        return host == domain or host.endswith("." + domain)

    m = (model or "").lower()
    if m.startswith("glm"):
        return "bigmodel" if belongs_to("bigmodel.cn") else "zai"
    if m.startswith("qwen"):
        return "qwen"
    if m.startswith(("gpt", "o1", "o3", "o4")):
        return "openai"
    for domain, provider in (
        ("z.ai", "zai"), ("bigmodel.cn", "bigmodel"), ("anthropic.com", "anthropic"),
        ("qwencloudapi.com", "qwen"), ("aliyun.com", "qwen"), ("aliyuncs.com", "qwen"),
        ("openai.com", "openai"),
    ):
        if belongs_to(domain):
            return provider
    return "custom"


def slug(cwd):
    return re.sub(r"[^a-zA-Z0-9]", "-", cwd)


def records(lines):
    for line in lines:
        try:
            rec = json.loads(line)
        except (ValueError, UnicodeError, RecursionError):
            continue
        if isinstance(rec, dict):
            yield rec


def assistant_usage(rec):
    message = rec.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return None
    usage = message.get("usage")
    if not isinstance(usage, dict) or not usage:
        return None
    counts = [usage.get(k, 0) for k in (
        "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"
    )]
    if not all(isinstance(n, int) and n >= 0 for n in counts):
        return None
    return message, sum(counts[:3]), sum(counts)


def claude_session_tokens(path, cache):
    try:
        with open(path, "rb") as f:
            st = os.fstat(f.fileno())
            if st.st_size > 64 * 1024 * 1024:
                return None
            key = "tok:" + path
            hit = cache.get(key)
            if not isinstance(hit, dict):
                hit = {}
            if hit.get("inode") != st.st_ino or hit.get("size", 0) > st.st_size:
                hit = {}
            start = hit.get("line_start", 0)
            total = hit.get("total", 0)
            # One assistant message can span multiple content blocks, even across polls.
            by_id = hit.get("by_id", {})
            f.seek(start)
            data = f.read(st.st_size - start)
        complete = data.rfind(b"\n") + 1
        for rec in records(data[:complete].split(b"\n")):
            item = assistant_usage(rec)
            if not item:
                continue
            message, _, tokens = item
            mid = message.get("id")
            if isinstance(mid, str) and mid:
                total -= by_id.get(mid, 0)
                by_id[mid] = tokens
            total += tokens
        cache[key] = {
            "size": st.st_size, "inode": st.st_ino, "total": total,
            "line_start": start + complete, "by_id": by_id,
        }
        return total
    except Exception:
        return None


def agent_meta(entries):
    """Read Claude settings flags and Codex process IDs from hc."""
    meta = {}
    for a in entries:
        meta[a["id"]] = {"status_ms": a.get("since"), "state": a.get("status")}

    def fg_of(aid):
        try:
            r = subprocess.run(["hc", "get", aid, "--json"], capture_output=True, text=True, timeout=5)
            return json.loads(r.stdout).get("foreground") or {}
        except Exception:
            return {}

    with ThreadPoolExecutor(max_workers=8) as ex:
        fgs = list(ex.map(fg_of, [a["id"] for a in entries]))
    pids = {}
    for a, fg in zip(entries, fgs):
        meta[a["id"]]["argv"] = fg.get("argv") or []
        meta[a["id"]]["fg_cwd"] = fg.get("cwd")
        if "codex" in (a.get("app") or "").lower() and fg.get("pid"):
            pids[a["id"]] = fg["pid"]
    if not pids:
        return meta
    try:
        r = subprocess.run(["ps", "-ax", "-o", "pid=,ppid=,comm="], capture_output=True, text=True, timeout=10)
        kids, comm = {}, {}
        for line in r.stdout.splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3:
                continue
            pid, ppid, cmd = int(parts[0]), int(parts[1]), parts[2]
            kids.setdefault(ppid, []).append(pid)
            comm[pid] = os.path.basename(cmd)
    except Exception:
        return meta
    wanted = {}
    for aid, pid in pids.items():
        queue, seen = [pid], set()
        while queue:
            cur = queue.pop(0)
            if cur in seen:
                continue
            seen.add(cur)
            if comm.get(cur) == "codex":
                wanted[aid] = cur
                break
            queue += kids.get(cur, [])
    if not wanted:
        return meta
    try:
        r = subprocess.run(
            ["lsof", "-p", ",".join(str(p) for p in sorted(set(wanted.values()))), "-Fn"],
            capture_output=True, text=True, timeout=15,
        )
    except Exception:
        return meta
    found, pid = {}, None
    for line in r.stdout.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n"):
            path = line[1:]
            if path.endswith(".jsonl") and ("/.claude/projects/" in path or "/.codex/sessions/" in path):
                found.setdefault(pid, path)
    for aid, pid in wanted.items():
        if pid in found:
            meta.setdefault(aid, {})["path"] = found[pid]
    return meta


def mtime(f):
    try:
        return os.path.getmtime(f)
    except OSError:
        return 0


def readable_transcripts(d):
    files = glob.glob(os.path.join(d, "*.jsonl"))
    return sorted((f for f in files if os.access(f, os.R_OK)), key=mtime, reverse=True)


def last_turn_ts(path):
    lu = la = None
    for rec in records(reversed(tail_lines(path, 256 * 1024))):
        message = rec.get("message")
        if not isinstance(message, dict):
            continue
        ts, role = rec.get("timestamp"), message.get("role")
        if not ts:
            continue
        try:
            at = calendar.timegm(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S"))
        except Exception:
            continue
        if role == "user" and not lu:
            lu = at
        if role == "assistant" and not la:
            la = at
        if lu and la:
            break
    return lu, la


def probe_claude(cwd, cache, path, flag_path=None):
    if not path:
        return None
    for rec in records(reversed(tail_lines(path, 512 * 1024))):
        item = assistant_usage(rec)
        if item:
            message, used, _ = item
            model, ts = message.get("model"), rec.get("timestamp")
            break
    else:
        return None
    env = claude_settings_env(cwd, flag_path)
    base = env.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
    window = 0
    try:
        window = int(env.get("CLAUDE_CODE_MAX_CONTEXT_TOKENS") or 0)
    except ValueError:
        pass
    if model and "[1m]" in model.lower():
        window = max(window, 1_000_000)
    if not window:
        window = 200_000
    return {
        "harness": "claude-code",
        "provider": provider_of(model, base),
        "model": model,
        "context": {"used": used, "window": window},
        "session_tokens": claude_session_tokens(path, cache),
        "last_activity": ts,
        "session_file": path,
    }


def probe_codex(cwd, forced=None, reserved=()):
    if forced:
        cands = [forced]
    else:
        root = os.path.join(HOME, ".codex", "sessions")
        cands = []
        for day in range(4):
            t = time.localtime(NOW - day * 86400)
            d = os.path.join(root, f"{t.tm_year:04d}", f"{t.tm_mon:02d}", f"{t.tm_mday:02d}")
            cands += glob.glob(os.path.join(d, "rollout-*.jsonl"))
        cands = sorted((f for f in cands if f not in reserved), key=mtime, reverse=True)
    for path in cands[:40]:
        meta = None
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for rec in records(f.readline() for _ in range(5)):
                    payload = rec.get("payload")
                    if not isinstance(payload, dict):
                        continue
                    meta = payload if payload.get("cwd") else payload.get("payload")
                    if isinstance(meta, dict) and meta.get("cwd"):
                        break
                    meta = None
        except Exception:
            continue
        if not meta or (not forced and meta.get("cwd") != cwd):
            continue
        # Background reviews can write a newer rollout in the same directory.
        source = meta.get("source")
        if not forced and isinstance(source, dict) and "subagent" in source:
            continue
        info = rl = model = None
        quota_ts = 0
        for rec in records(reversed(tail_lines(path, 256 * 1024))):
            p = rec.get("payload")
            if not isinstance(p, dict):
                continue
            rtype = p.get("type") or rec.get("type")
            if rtype == "turn_context" and not model:
                model = p.get("model")
            if rtype == "token_count":
                candidate = p.get("info")
                if not info and isinstance(candidate, dict) and isinstance(candidate.get("last_token_usage"), dict):
                    info = candidate
                limits = p.get("rate_limits")
                if not rl and isinstance(limits, dict):
                    quota = quota_from_rate_limits(limits)
                    if not quota["windows"]:
                        continue
                    rl = quota
                    try:
                        quota_ts = datetime.fromisoformat(rec["timestamp"].replace("Z", "+00:00")).timestamp()
                    except (KeyError, AttributeError, ValueError, OverflowError, OSError):
                        pass
            if info and model and rl:
                break
        if not info:
            continue
        last = info.get("last_token_usage") or {}
        total = info.get("total_token_usage")
        if not isinstance(total, dict):
            total = {}
        out = {
            "harness": "codex",
            "provider": "openai",
            "model": model or meta.get("model"),
            "context": {
                "used": last.get("input_tokens", 0),
                "window": info.get("model_context_window") or 272_000,
            },
            "session_tokens": total.get("total_tokens"),
            "session_file": path,
        }
        if rl:
            out["rate_limits"] = rl
            out["quota_ts"] = quota_ts
        return out
    return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def http_json(url, headers, timeout=8):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def window_label(minutes):
    if not isinstance(minutes, (float, int)) or not minutes:
        return "window"
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 1440:
        return f"{round(minutes / 60)}h"
    return f"{round(minutes / 1440)}d"


def quota_from_rate_limits(rl):
    windows = []
    for key in ("primary", "secondary"):
        w = rl.get(key)
        if not isinstance(w, dict) or not isinstance(w.get("used_percent"), (int, float)):
            continue
        reset = w.get("resets_at")
        if reset is None and isinstance(w.get("resets_in_seconds"), (int, float)):
            reset = NOW + w["resets_in_seconds"]
        windows.append({
            "label": window_label(w.get("window_minutes")),
            "used_percent": w.get("used_percent"),
            "resets_at": reset,
        })
    return {
        "plan": rl.get("plan_type"),
        "windows": windows,
    }


QUOTA_HOSTS = {"api.z.ai": "zai", "open.bigmodel.cn": "bigmodel"}


def quota_host(base_url):
    """Only https, no userinfo, and only hosts we know serve a quota API."""
    try:
        u = urlsplit(base_url or "")
    except Exception:
        return None
    if u.scheme != "https" or u.username or u.password:
        return None
    return u.hostname if u.hostname in QUOTA_HOSTS else None


def cache_hit(cache, ck):
    hit = cache.get(ck)
    if (
        isinstance(hit, dict)
        and isinstance(hit.get("data"), dict)
        and isinstance(hit.get("at"), (int, float))
        and NOW - hit["at"] < QUOTA_TTL
    ):
        return hit["data"]
    return None


def fetch_zai_quota(host, key, cache):
    ck = f"quota:zai:{host}"
    hit = cache_hit(cache, ck)
    if hit:
        return hit
    result = {"provider": QUOTA_HOSTS[host], "windows": []}
    try:
        raw = http_json(
            f"https://{host}/api/monitor/usage/quota/limit",
            {"Authorization": "Bearer " + key, "Accept-Language": "en-US,en"},
        )
        data = raw.get("data") or {}
        limits = data.get("limits") or []
        for lim in limits:
            reset = lim.get("nextResetTime")
            reset = reset / 1000 if reset else None
            unit = {3: "h", 6: "w"}.get(lim.get("unit"))
            count = lim.get("number")
            label = lim.get("type") or "limit"
            if unit and isinstance(count, int) and count > 0:
                label = "weekly" if unit == "w" and count == 1 else f"{count}{unit}"
            result["windows"].append({
                "label": label,
                "used_percent": lim.get("percentage"),
                "resets_at": reset,
            })
        if not result["windows"]:
            result["error"] = "No quota data returned"
    except Exception:
        result["error"] = "Unable to retrieve account quota"
    cache[ck] = {"at": NOW, "data": result}
    return result


def fetch_anthropic_quota(cache):
    ck = "quota:anthropic"
    hit = cache_hit(cache, ck)
    if hit:
        return hit
    result = {"provider": "anthropic", "windows": []}
    try:
        creds = subprocess.run(
            ["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
            capture_output=True, text=True, timeout=5,
        )
        token = json.loads(creds.stdout)["claudeAiOauth"]["accessToken"]
        raw = http_json(
            "https://api.anthropic.com/api/oauth/usage",
            {"Authorization": "Bearer " + token, "anthropic-beta": "oauth-2025-04-20"},
        )
        for key, label in (("five_hour", "5h"), ("seven_day", "7d"), ("seven_day_opus", "7d opus")):
            w = raw.get(key)
            if not w:
                continue
            reset = w.get("resets_at")
            try:
                reset = calendar.timegm(time.strptime(reset[:19], "%Y-%m-%dT%H:%M:%S")) if reset else None
            except Exception:
                reset = None
            result["windows"].append({
                "label": label,
                "used_percent": w.get("utilization"),
                "resets_at": reset,
            })
    except Exception:
        result["error"] = "Unable to retrieve account quota"
    cache[ck] = {"at": NOW, "data": result}
    return result


def main():
    payload = json.loads(sys.argv[1])
    want_quota = payload.get("quota", True)
    cache = load_cache()
    agents = {}
    providers = {}
    entries = [a for a in payload.get("agents", []) if a.get("cwd")]
    meta = agent_meta(entries)

    claude_path = {}
    by_cwd = {}
    for a in entries:
        if "claude" in (a.get("app") or "").lower():
            by_cwd.setdefault(a["cwd"], []).append(a["id"])
    used_f = set()
    for cwd, ids in by_cwd.items():
        try:
            d = os.path.join(HOME, ".claude", "projects", slug(cwd))
            files = readable_transcripts(d)
            stamps = {f: last_turn_ts(f) for f in files}
            pairs = []
            for aid in ids:
                m = meta.get(aid) or {}
                if not m.get("status_ms"):
                    continue
                at = m["status_ms"] / 1000
                for f in files:
                    lu, la = stamps[f]
                    ref = lu if m.get("state") == "working" else la
                    if ref:
                        pairs.append((abs(ref - at), aid, f))
            used_a = set()
            for _, aid, f in sorted(pairs):
                if aid in used_a or f in used_f:
                    continue
                used_a.add(aid)
                used_f.add(f)
                claude_path[aid] = f
            for aid in ids:
                if aid in claude_path:
                    continue
                avail = [f for f in files if f not in used_f]
                if not avail:
                    break
                pick = avail[0]
                used_f.add(pick)
                claude_path[aid] = pick
        except Exception:
            continue

    # Reserve open rollouts before matching any process by working directory.
    reserved = {m["path"] for m in meta.values() if m.get("path")}
    assigned = set()
    latest_quota = -1
    for a in entries:
        aid, app, cwd = a.get("id"), (a.get("app") or "").lower(), a.get("cwd")
        m = meta.get(aid) or {}
        try:
            if "codex" in app:
                exact = m.get("path")
                if exact and exact in assigned:
                    continue
                info = probe_codex(cwd, exact, reserved)
                if info:
                    assigned.add(info["session_file"])
                    reserved.add(info["session_file"])
                    limits = info.pop("rate_limits", None)
                    ts = info.pop("quota_ts", 0)
                    if limits and ts > latest_quota:
                        providers["openai"] = limits
                        providers["openai"]["provider"] = "openai"
                        latest_quota = ts
            elif "claude" in app:
                argv = m.get("argv") or []
                flag = None
                for i, x in enumerate(argv):
                    if x == "--settings" and i + 1 < len(argv):
                        flag = argv[i + 1]
                    elif x.startswith("--settings="):
                        flag = x.split("=", 1)[1]
                    if flag:
                        if not os.path.isabs(flag):
                            flag = os.path.join(m.get("fg_cwd") or cwd, flag)
                        break
                info = probe_claude(cwd, cache, claude_path.get(aid), flag)
            else:
                info = None
        except Exception:
            info = {"error": "Unable to read session usage"}
        if info:
            agents[aid] = info
            if info.get("provider"):
                providers.setdefault(info["provider"], None)

    if want_quota:
        # Credentials come only from the global settings, and only go to the
        # host that global base URL names — never to a repo-supplied URL.
        env = claude_settings_env(None)
        key = env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY")
        host = quota_host(env.get("ANTHROPIC_BASE_URL"))
        if key and host and QUOTA_HOSTS[host] in providers:
            providers[QUOTA_HOSTS[host]] = fetch_zai_quota(host, key, cache)
        if "anthropic" in providers:
            providers["anthropic"] = fetch_anthropic_quota(cache)
        for p in list(providers):
            if providers[p] is None:
                providers[p] = {"provider": p, "windows": [], "note": "no quota API known for this provider"}

    save_cache(cache)
    json.dump({"agents": agents, "providers": providers, "ts": NOW}, sys.stdout)


if __name__ == "__main__":
    main()
