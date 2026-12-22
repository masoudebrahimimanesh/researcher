#!/usr/bin/env python3
"""Scheduled metadata sync and deduplication index."""
import base64
import hashlib
import html
import json
import os
import re
import time
import datetime
import urllib.parse
import urllib.request

INDEX_PATH = os.path.join("data", "index.json")
CACHE_PATH = os.path.join("data", "cache.json")
MAX_ENTRIES = 5000
TIMEOUT = 20
USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)


def load_config():
    raw = (os.environ.get("SYNC_CONFIG") or "").strip()
    if not raw:
        return None
    try:
        cfg = json.loads(raw)
    except ValueError:
        return None
    return cfg if isinstance(cfg, dict) else None


def load_index():
    entries = []
    if os.path.exists(INDEX_PATH):
        try:
            with open(INDEX_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            for h in data.get("entries", []) or []:
                if isinstance(h, str) and h not in entries:
                    entries.append(h)
        except Exception:
            entries = []
    return entries


def save_index(entries):
    os.makedirs(os.path.dirname(INDEX_PATH), exist_ok=True)
    out = {
        "updated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "total_indexed": len(entries),
        "entries": entries,
    }
    with open(INDEX_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
        f.write("\n")


def fetch(url):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, errors="replace")
    except Exception:
        return None


def unescape_stable(text):
    for _ in range(5):
        new = html.unescape(text)
        if new == text:
            break
        text = new
    return text


def build_link_re(prefixes):
    parts = []
    for p in prefixes:
        p = str(p)
        if p.endswith("?"):
            parts.append(re.escape(p[:-1]) + r"/?\?")
        else:
            parts.append(re.escape(p))
    if not parts:
        return None
    return re.compile("(?:" + "|".join(parts) + r")([^\s\"'<>]+)", re.IGNORECASE)


def parse_items(page, link_re):
    text = unescape_stable(page)
    items = []
    for m in link_re.finditer(text):
        query = m.group(1).rstrip(").,;]}")
        try:
            params = urllib.parse.parse_qs(query, keep_blank_values=False)
        except Exception:
            continue
        server = (params.get("server") or [""])[0].strip()
        port_s = (params.get("port") or [""])[0].strip()
        secret = (params.get("secret") or [""])[0].strip()
        if not server or not secret or not port_s:
            continue
        if any(c.isspace() for c in server):
            continue
        try:
            port = int(port_s)
        except ValueError:
            continue
        if not (1 <= port <= 65535):
            continue
        items.append((server, port, secret))
    return items


def item_hash(server, port):
    return hashlib.sha256(
        ("%s:%d" % (server.lower().strip(), port)).encode("utf-8")
    ).hexdigest()


def canonical_url(cfg, server, port, secret):
    base = str(cfg.get("canonical_base", "")).rstrip("?")
    return base + "?" + urllib.parse.urlencode(
        [("server", server), ("port", str(port)), ("secret", secret)]
    )


def dispatch(cfg, item):
    url = cfg.get("webhook_url") or ""
    target = cfg.get("target_id") or ""
    if not url or not target:
        return False
    server, port, secret, source = item
    link = canonical_url(cfg, server, port, secret)
    parse_mode = str(cfg.get("parse_mode") or "").strip()
    f_server, f_port, f_source = server, str(port), source
    if parse_mode.upper() == "HTML":
        f_server = html.escape(server, quote=False)
        f_port = html.escape(str(port), quote=False)
        f_source = html.escape(source, quote=False)
    try:
        text = str(cfg.get("msg_template", "{server} {port} {source}")).format(
            server=f_server, port=f_port, source=f_source
        )
    except Exception:
        text = "%s %s %s" % (server, port, source)
    share_base = str(cfg.get("share_base", "")).rstrip("?")
    share = share_base + "?url=" + urllib.parse.quote(link, safe="")
    payload = {
        "chat_id": target,
        "text": text,
        "disable_web_page_preview": True,
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode
    payload.update({
        "reply_markup": {
            "inline_keyboard": [
                [{"text": str(cfg.get("btn_primary", "Open")), "url": link}],
                [{"text": str(cfg.get("btn_secondary", "Share")), "url": share}],
            ]
        },
    })
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
            if body.get("ok"):
                return True
            print("Dispatch error (status %s)" % resp.status)
            return False
    except urllib.error.HTTPError as e:
        print("Dispatch error (status %s)" % e.code)
        return False
    except Exception:
        print("Dispatch error (status unknown)")
        return False


def save_cache(cfg, collected):
    key = str(cfg.get("cache_key") or "").encode("utf-8")
    if not key:
        return
    if not collected and os.path.exists(CACHE_PATH):
        return
    items = []
    for server, port, secret, _source in collected:
        items.append(
            {
                "server": server,
                "port": port,
                "secret": secret,
                "url": canonical_url(cfg, server, port, secret),
            }
        )
    raw = json.dumps(items, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    xored = bytes(b ^ key[i % len(key)] for i, b in enumerate(raw))
    out = {
        "updated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "count": len(items),
        "payload": base64.b64encode(xored).decode("ascii"),
    }
    os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
    with open(CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
        f.write("\n")


def main():
    cfg = load_config()
    if cfg is None:
        print("No configuration provided; skipping sync.")
        return

    previous = load_index()
    previous_set = set(previous)

    sources = cfg.get("sources") or []
    source_base = str(cfg.get("source_base", ""))
    link_re = build_link_re(cfg.get("scheme_prefixes") or [])

    seen = set()
    collected = []
    scanned = 0
    duplicates = 0

    if link_re is not None:
        for src in sources:
            page = fetch(source_base + urllib.parse.quote(str(src)))
            if not page or not page.strip():
                continue
            for server, port, secret in parse_items(page, link_re):
                scanned += 1
                key = (server.lower().strip(), port)
                if key in seen:
                    duplicates += 1
                    continue
                seen.add(key)
                collected.append((server, port, secret, str(src)))

    new_items = []
    for item in collected:
        h = item_hash(item[0], item[1])
        if h not in previous_set:
            new_items.append(item)

    try:
        max_dispatch = int(cfg.get("max_dispatch", 10))
    except (TypeError, ValueError):
        max_dispatch = 10

    sent = 0
    batch = new_items[:max_dispatch] if max_dispatch > 0 else []
    for i, item in enumerate(batch):
        if dispatch(cfg, item):
            sent += 1
        if i < len(batch) - 1:
            time.sleep(1)

    merged = list(previous)
    merged_set = set(previous)
    for item in collected:
        h = item_hash(item[0], item[1])
        if h not in merged_set:
            merged.append(h)
            merged_set.add(h)
    if len(merged) > MAX_ENTRIES:
        merged = merged[-MAX_ENTRIES:]

    save_index(merged)
    save_cache(cfg, collected)
    print(
        "Sync complete: scanned %d items (%d duplicates skipped), %d new, %d dispatched."
        % (scanned, duplicates, len(new_items), sent)
    )


if __name__ == "__main__":
    main()
