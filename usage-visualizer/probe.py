#!/usr/bin/env python3
"""Usage probe for the usage-visualizer Herdr mod.

Reads local harness logs (Claude Code transcripts, Codex rollouts) and
provider quota endpoints. Prints one JSON object to stdout.

Input (argv[1]): {"agents": [{"id", "app", "cwd"}], "quota": bool}
"""
import calendar
import glob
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
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_cache(cache):
    try:
        os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
        tmp = f"{CACHE_PATH}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(cache, f)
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


def sum_usage(lines):
    total = 0
    for line in lines:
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
        if not isinstance(hit, dict):
            hit = {}
        start = base = 0
        if hit.get("size", 0) <= st.st_size and hit.get("line_start", 0) <= st.st_size:
            start, base = hit.get("line_start", 0), hit.get("total", 0)
        with open(path, "rb") as f:
            f.seek(start)
            data = f.read()
        lines = data.split(b"\n")
        partial = b""
        if data and not data.endswith(b"\n"):
            partial = lines.pop()
        elif lines:
            lines.pop()
        total = base + sum_usage(l.decode("utf-8", "replace") for l in lines)
        cache[key] = {
            "size": st.st_size,
            "total": total,
            "line_start": st.st_size - len(partial),
        }
        return total
    except Exception:
        return None


def agent_meta(entries):
    """Status comes live from the mod; only codex needs hc get (open rollout)."""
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


def probe_claude(cwd, cache, path=None, flag_path=None):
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
        cands.sort(key=mtime, reverse=True)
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
        reset = w.get("resets_at")
        if reset is None and w.get("resets_in_seconds") is not None:
            reset = NOW + w["resets_in_seconds"]
        windows.append({
            "label": window_label(w.get("window_minutes")),
            "used_percent": w.get("used_percent"),
            "resets_at": reset,
        })
    return {
        "plan": rl.get("plan_type"),
        "windows": windows,
        "credits": (rl.get("credits") or {}).get("balance"),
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
    meta = agent_meta(entries)

    claude_path = {}
    by_cwd = {}
    for a in entries:
        if "claude" in (a.get("app") or "").lower():
            by_cwd.setdefault(a["cwd"], []).append(a["id"])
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
        except Exception:
            continue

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
        except Exception as e:
            info = {"error": str(e)[:200]}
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
