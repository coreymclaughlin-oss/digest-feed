#!/usr/bin/env python3
"""
Touch up Digest articles after JournoPortfolio's Article Feed importer adds them.

JournoPortfolio's importer reads the Stansberry page itself, so it ignores the feed's
image and tags and keeps " | Stansberry Research" in the title. This script logs in
to JournoPortfolio's own API (the same calls its editor makes) and, for each new
Digest article:
  * sets the clean title and the Digest subtitle as the excerpt
  * adds "Investing" + topic tags (keeps any tags already there)
  * uploads the generated thumbnail and sets it as the Article Image

It also cleans up any other Stansberry Digest entry in the 50 most recent articles
whose title still ends in " | Stansberry Research" or that is missing the Investing tag.

Needs repo secrets JP_EMAIL and JP_PASSWORD. Without them it does nothing.
"""
import http.cookiejar
import json
import mimetypes
import os
import re
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text())
STATE_FILE = ROOT / "data" / "articles.json"
IMAGES = ROOT / "docs" / "images"
API = "https://api.journoportfolio.com"
SUFFIX = re.compile(r"\s*\|\s*Stansberry Research\s*$")

jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
BASE_HEADERS = {
    "Accept": "application/json",
    "Origin": "https://app.journoportfolio.com",
    "Referer": "https://app.journoportfolio.com/",
    "User-Agent": "Mozilla/5.0 (digest-feed bot)",
}


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def csrf_header():
    for c in jar:
        if c.name.lower() in ("csrftoken", "xsrf-token"):
            return {"X-CSRFToken": c.value}
    return {}


def call(method, path, body=None, raw=None, ctype=None):
    url = path if path.startswith("http") else API + path
    headers = dict(BASE_HEADERS, **csrf_header())
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    elif raw is not None:
        data = raw
        headers["Content-Type"] = ctype
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with opener.open(req, timeout=60) as r:
            txt = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(txt) if txt.strip().startswith(("{", "[")) else txt)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:500]


def login(email, password):
    call("GET", "/auth/")  # picks up any CSRF cookie
    status, res = call("POST", "/auth/", {"email": email, "password": password})
    if status >= 400:
        raise SystemExit(f"JournoPortfolio login failed ({status}): {res}")
    status, _ = call("GET", "/articles/?page=1")
    if status != 200:
        raise SystemExit(f"Logged in but cannot read articles ({status}).")
    log("JournoPortfolio: logged in")


def upload_image(path):
    boundary = uuid.uuid4().hex
    ctype = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{path.name}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n").encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    status, res = call("POST", "/images/", raw=body, ctype=f"multipart/form-data; boundary={boundary}")
    if status >= 400:
        log("image upload failed", status, res)
        return None
    if isinstance(res, dict) and res.get("id"):
        return res
    # fall back to newest image in the library
    status, lib = call("GET", "/images/")
    lib = lib.get("results", lib) if isinstance(lib, dict) else lib
    return lib[0] if lib else None


def norm(u):
    return (u or "").split("?")[0].rstrip("/").replace("http://", "https://")


def main():
    email, password = os.environ.get("JP_EMAIL", "").strip(), os.environ.get("JP_PASSWORD", "")
    if not (email and password):
        log("JournoPortfolio: no JP_EMAIL/JP_PASSWORD secrets; skipping")
        return
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    by_url = {norm(a["url"]): (slug, a) for slug, a in state.items()}

    login(email, password)
    status, recent = call("GET", "/articles/?page=1")
    recent = recent.get("results", recent) if isinstance(recent, dict) else recent
    changed_state = False

    for item in recent:
        url = norm(item.get("url"))
        if "stansberryresearch.com/stansberry-digest/" not in url:
            continue
        slug, ours = by_url.get(url, (None, None))
        if ours and ours.get("jp_fixed"):
            continue

        status, art = call("GET", f"/articles/{item['id']}/")
        if status != 200:
            log("cannot read article", item["id"], status)
            continue
        before = json.dumps(art, sort_keys=True)

        art["title"] = ours["title"] if ours else SUFFIX.sub("", art.get("title", ""))
        if ours and ours.get("excerpt"):
            art["extract"] = ours["excerpt"]
        tags = list(art.get("tags") or [])
        for t in (ours["tags"] if ours else []) + CONFIG["always_tags"]:
            if t not in tags:
                tags.append(t)
        art["tags"] = tags
        if ours and not art.get("image"):
            img_path = IMAGES / ours["image"]
            if img_path.exists():
                img = upload_image(img_path)
                if img:
                    art["image"] = img

        if json.dumps(art, sort_keys=True) != before:
            status, res = call("PUT", f"/articles/{item['id']}/", art)
            if status >= 400:
                log("update failed", item["id"], status, res)
                continue
            log(f"JournoPortfolio: fixed {art['title']} (id {item['id']})")
        if ours:
            ours["jp_fixed"] = item["id"]
            changed_state = True

    if changed_state:
        STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
