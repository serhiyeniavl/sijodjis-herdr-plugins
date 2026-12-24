#!/usr/bin/env python3
"""Usage probe for the usage-visualizer Herdr mod.

Reads local harness logs (Claude Code transcripts, Codex rollouts) and
provider quota endpoints. Prints one JSON object to stdout.

Input (argv[1]): {"agents": [{"id", "app", "cwd"}], "quota": bool}
"""
import calendar
import glob
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

HOME = os.path.expanduser("~")
NOW = time.time()
APP_HOME = os.environ.get("HERDR_APP_HOME") or os.path.join(HOME, ".config", "herdr-app")
CACHE_PATH = os.path.join(APP_HOME, "data", "usage-visualizer-cache.json")
QUOTA_TTL = 60


def load_cache():
    try:
        with open(CACHE_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def save_cache(cache):
    try:
        os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
        with open(CACHE_PATH, "w") as f:
            json.dump(cache, f)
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


def claude_settings_env(cwd):
    env = {}
    paths = [os.path.join(HOME, ".claude", "settings.json")]
    if cwd:
        paths += [
            os.path.join(cwd, ".claude", "settings.json"),
            os.path.join(cwd, ".claude", "settings.local.json"),
        ]
    for p in paths:
        try:
            with open(p) as f:
                env.update(json.load(f).get("env") or {})
        except Exception:
            pass
    return env


def provider_of(model, base_url):
    host = (base_url or "").lower()

    def by_host():
        if "z.ai" in host:
            return "zai"
        if "bigmodel" in host:
            return "bigmodel"
        if "anthropic" in host:
            return "anthropic"
        if "qwencloudapi" in host or "maas" in host or "aliyun" in host:
            return "qwen"
        if "openai" in host:
            return "openai"
        return "custom"

    m = (model or "").lower()
    if m.startswith("glm"):
        return "bigmodel" if "bigmodel" in host else "zai"
    if m.startswith("qwen"):
        return "qwen"
    if m.startswith(("gpt", "o1", "o3", "o4")):
        return "openai"
    if m.startswith("claude") and "anthropic" in host:
        return "anthropic"
    return by_host()


def slug(cwd):
    return re.sub(r"[^a-zA-Z0-9]", "-", cwd)


def sum_usage(fh):
    total = 0
    for line in fh:
        if '"usage"' not in line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        u = (rec.get("message") or {}).get("usage") or {}
        total += (
            u.get("input_tokens", 0)
            + u.get("cache_creation_input_tokens", 0)
            + u.get("cache_read_input_tokens", 0)
            + u.get("output_tokens", 0)
        )
    return total


def claude_session_tokens(path, cache):
    try:
        st = os.stat(path)
        if st.st_size > 64 * 1024 * 1024:
            return None
        key = "tok:" + path
        hit = cache.get(key)
        with open(path, "rb") as f:
            if hit and hit["size"] <= st.st_size:
                f.seek(hit["size"])
                if not hit.get("nl"):
                    f.readline()
                total = hit["total"] + sum_usage(f)
            else:
                total = sum_usage(f)
            nl = True
            if st.st_size:
                f.seek(st.st_size - 1)
                nl = f.read(1) == b"\n"
        cache[key] = {"size": st.st_size, "total": total, "nl": nl}
        return total
    except Exception:
        return None


def agent_meta(ids):
    """Per terminal: open transcript (codex holds it), last status change, state."""
    meta, pids = {}, {}
    for aid in ids:
        try:
            r = subprocess.run(["hc", "get", aid, "--json"], capture_output=True, text=True, timeout=10)
            d = json.loads(r.stdout)
            fg = d.get("foreground") or {}
            meta[aid] = {
                "status_ms": d.get("status_ms"),
                "state": (d.get("status") or {}).get("state"),
            }
            if fg.get("pid"):
                pids[aid] = fg["pid"]
        except Exception:
            continue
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


def readable_transcripts(d):
    files = glob.glob(os.path.join(d, "*.jsonl"))
    return sorted((f for f in files if os.access(f, os.R_OK)), key=os.path.getmtime, reverse=True)


def last_turn_ts(path):
    lu = la = None
    for line in reversed(tail_lines(path, 256 * 1024)):
        try:
            rec = json.loads(line)
        except Exception:
            continue
        ts, role = rec.get("timestamp"), (rec.get("message") or {}).get("role")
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


def probe_claude(cwd, cache, path=None):
    if not path:
        d = os.path.join(HOME, ".claude", "projects", slug(cwd))
        files = readable_transcripts(d)
        if not files:
            return None
        path = files[0]
    model = usage = ts = None
    for line in reversed(tail_lines(path, 512 * 1024)):
        try:
            rec = json.loads(line)
        except Exception:
            continue
        m = rec.get("message") or {}
        if m.get("role") == "assistant" and m.get("usage"):
            usage, model, ts = m["usage"], m.get("model"), rec.get("timestamp")
            break
    if not usage:
        return None
    used = (
        usage.get("input_tokens", 0)
        + usage.get("cache_read_input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0)
    )
    env = claude_settings_env(cwd)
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
        "base_url": base,
        "context": {"used": used, "window": window},
        "session_tokens": claude_session_tokens(path, cache),
        "last_activity": ts,
        "session_file": path,
    }


def probe_codex(cwd, forced=None):
    if forced:
        cands = [forced]
    else:
        root = os.path.join(HOME, ".codex", "sessions")
        cands = []
        for day in range(4):
            t = time.localtime(NOW - day * 86400)
            d = os.path.join(root, f"{t.tm_year:04d}", f"{t.tm_mon:02d}", f"{t.tm_mday:02d}")
            cands += glob.glob(os.path.join(d, "rollout-*.jsonl"))
        cands.sort(key=os.path.getmtime, reverse=True)
    for path in cands[:40]:
        meta = None
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for _ in range(5):
                    line = f.readline()
                    if not line:
                        break
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    p = rec.get("payload") or {}
                    if p.get("cwd") or (p.get("payload") or {}).get("cwd"):
                        meta = p if p.get("cwd") else p["payload"]
                        break
        except Exception:
            continue
        if not meta or (not forced and meta.get("cwd") != cwd):
            continue
        info = rl = model = None
        for line in reversed(tail_lines(path, 256 * 1024)):
            try:
                rec = json.loads(line)
            except Exception:
                continue
            p = rec.get("payload") or {}
            rtype = p.get("type") or rec.get("type")
            if rtype == "turn_context" and not model:
                model = p.get("model")
            if rtype == "token_count" and not info:
                info, rl = p.get("info") or {}, p.get("rate_limits")
            if info and model:
                break
        if not info:
            continue
        last = info.get("last_token_usage") or {}
        total = info.get("total_token_usage") or {}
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
        return out
    return None


def http_json(url, headers, timeout=8):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def window_label(minutes):
    if not minutes:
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
        if not w:
            continue
        windows.append({
            "label": window_label(w.get("window_minutes")),
            "used_percent": w.get("used_percent"),
            "resets_at": w.get("resets_at"),
        })
    return {
        "plan": rl.get("plan_type"),
        "windows": windows,
        "credits": (rl.get("credits") or {}).get("balance"),
    }


def fetch_zai_quota(base_url, key, cache):
    ck = f"quota:zai:{base_url}"
    hit = cache.get(ck)
    if hit and NOW - hit["at"] < QUOTA_TTL:
        return hit["data"]
    m = re.match(r"(https?://[^/]+)", base_url or "https://api.z.ai")
    host = m.group(1) if m else "https://api.z.ai"
    result = {"provider": "zai", "windows": []}
    try:
        raw = http_json(
            host + "/api/monitor/usage/quota/limit",
            {"Authorization": "Bearer " + key, "Accept-Language": "en-US,en"},
        )
        data = raw.get("data") or {}
        limits = data.get("limits") or []
        for lim in limits:
            reset = lim.get("nextResetTime")
            reset = reset / 1000 if reset else None
            label = lim.get("type") or "limit"
            if reset:
                hours = (reset - NOW) / 3600
                if hours <= 6:
                    label = "5h"
                elif hours <= 24 * 8:
                    label = "weekly"
            result["windows"].append({
                "label": label,
                "used_percent": lim.get("percentage"),
                "resets_at": reset,
            })
        result["raw"] = json.dumps(raw)[:1200]
    except Exception as e:
        result["error"] = str(e)[:200]
    cache[ck] = {"at": NOW, "data": result}
    return result


def fetch_anthropic_quota(cache):
    ck = "quota:anthropic"
    hit = cache.get(ck)
    if hit and NOW - hit["at"] < QUOTA_TTL:
        return hit["data"]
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
                reset = time.mktime(time.strptime(reset[:19], "%Y-%m-%dT%H:%M:%S")) if reset else None
            except Exception:
                reset = None
            result["windows"].append({
                "label": label,
                "used_percent": w.get("utilization"),
                "resets_at": reset,
            })
    except Exception as e:
        result["error"] = str(e)[:200]
    cache[ck] = {"at": NOW, "data": result}
    return result


def main():
    payload = json.loads(sys.argv[1])
    want_quota = payload.get("quota", True)
    cache = load_cache()
    agents = {}
    providers = {}
    entries = [a for a in payload.get("agents", []) if a.get("cwd")]
    meta = agent_meta([a["id"] for a in entries])

    claude_path = {}
    by_cwd = {}
    for a in entries:
        if "claude" in (a.get("app") or "").lower():
            by_cwd.setdefault(a["cwd"], []).append(a["id"])
    for cwd, ids in by_cwd.items():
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
        used_a, used_f = set(), set()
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

    for a in entries:
        aid, app, cwd = a.get("id"), (a.get("app") or "").lower(), a.get("cwd")
        m = meta.get(aid) or {}
        try:
            if "codex" in app:
                info = probe_codex(cwd, m.get("path"))
                if info and info.get("rate_limits"):
                    providers["openai"] = quota_from_rate_limits(info["rate_limits"])
                    providers["openai"]["provider"] = "openai"
            elif "claude" in app:
                info = probe_claude(cwd, cache, claude_path.get(aid))
            else:
                info = None
        except Exception as e:
            info = {"error": str(e)[:200]}
        if info:
            agents[aid] = info
            if info.get("provider"):
                providers.setdefault(info["provider"], None)

    if want_quota:
        env = claude_settings_env(None)
        key = env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY")
        base = env.get("ANTHROPIC_BASE_URL", "")
        if "zai" in providers and key and ("z.ai" in base or "bigmodel" in base):
            providers["zai"] = fetch_zai_quota(base, key, cache)
        if "bigmodel" in providers and key:
            providers["bigmodel"] = fetch_zai_quota("https://open.bigmodel.cn", key, cache)
        if "anthropic" in providers:
            providers["anthropic"] = fetch_anthropic_quota(cache)
        for p in list(providers):
            if providers[p] is None:
                providers[p] = {"provider": p, "windows": [], "note": "no quota API known for this provider"}

    save_cache(cache)
    json.dump({"agents": agents, "providers": providers, "ts": NOW}, sys.stdout)


if __name__ == "__main__":
    main()
