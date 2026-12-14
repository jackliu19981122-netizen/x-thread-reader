#!/usr/bin/env python3
"""x_thread.py: fetch an X (Twitter) post and its author thread without a browser.

Port of nyanshiba's OpenCode plugin `x-thread`
(harness-bonsai, .config/opencode/plugins/x-thread/index.ts, MIT) to a
standalone Muse helper. The engine is plain HTTPS only:

  - cdn.syndication.twimg.com/tweet-result for post bodies (no auth)
  - x.com status pages (unauthenticated HTML) only as an ID index and as
    the source for note-tweet full text. Raw HTML never leaves this script.

Features (same numbering as the original):
  1. Whole tree: walk up via in_reply_to_status_id_str to the root, then
     extend down along the author's self-reply chain.
  2. Replies by others, separated from the thread body.
  3. Quoted posts, followed until no new quote appears.
  4. Note tweets: full text recovered from the page HTML, t.co expanded.

Addition in this port: with --media, photo attachments are downloaded
(small variant) from pbs.twimg.com to ./x-thread-media/<post id>/ (override with X_THREAD_MEDIA_DIR)
and their paths are listed in the output. Videos and GIFs are not
supported.

Usage:
  x_thread.py <status-url | post-id> [--json] [--mode thread|post] [--media]
  x_thread.py https://x.com/eris_create_lab/status/1985660000000000000

Exit codes: 0 ok, 2 bad target, 3 start post unavailable, 4 fetch failed.
Debug: X_THREAD_DEBUG=1 appends diagnostics to $X_THREAD_LOG
(default /tmp/x-thread.log) and the rendered digest to $X_THREAD_RENDER
(default /tmp/x-thread-render.txt).
"""

import argparse
import base64
import html as htmlmod
import http.client
import json
import os
import re
import sys
import time
import urllib.request
import urllib.error
from urllib.parse import urlparse, parse_qs

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
CDN_HOST = "cdn.syndication.twimg.com"
MAX_HOPS = 12
PAGE_ATTEMPTS = 4
SYND_TIMEOUT = 10
PAGE_TIMEOUT = 20

STATUS_URL = re.compile(
    r"https?://(?:www\.|mobile\.|m\.)?(?:x|twitter)\.com/([^/]+)/status(?:es)?/(\d+)"
)
MIRROR_HOST = re.compile(r"^(?:api\.)?(?:fxtwitter|vxtwitter)\.com$")
REST_ID_RE = re.compile(r'\\?"rest_id\\?":\\?"(\d{19})\\?"')
CONVERSATION_RE = re.compile(r"conversationthread-(\d{19})")
FALLBACK_ID_RE = re.compile(r"\b2\d{18}\b")
TEXT_RE = re.compile(r'"text":"((?:[^"\\]|\\.)*)"')
EXPANDED_RE = re.compile(r'"expanded_url":"((?:[^"\\]|\\.)*)"[^{}]{0,240}?"url":"((?:[^"\\]|\\.)*)"')


def dlog(line: str) -> None:
    if os.environ.get("X_THREAD_DEBUG") != "1":
        return
    path = os.environ.get("X_THREAD_LOG", "/tmp/x-thread.log")
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {line}\n")
    except OSError:
        pass


def id_cmp_key(post_id: str):
    # Snowflake IDs exceed float/int53 safety in some languages. Python ints
    # are exact, but keep the original length-then-lexicographic rule so the
    # ordering matches the reference implementation bit for bit.
    return (len(post_id), post_id)


def status_target(url: str):
    """Return (author, start_id) for direct, mirror and oembed URLs."""
    m = STATUS_URL.search(url)
    if m:
        return m.group(1), m.group(2)
    try:
        u = urlparse(url)
    except ValueError:
        return None
    if u.hostname and MIRROR_HOST.match(u.hostname):
        m = re.match(r"^/([^/]+)/status(?:es)?/(\d+)", u.path)
        if m:
            return m.group(1), m.group(2)
        return None
    if u.hostname == "publish.twitter.com":
        inner = parse_qs(u.query).get("url", [None])[0]
        if inner:
            m = STATUS_URL.search(inner)
            if m:
                return m.group(1), m.group(2)
    if re.fullmatch(r"\d{5,25}", url.strip()):
        return None, url.strip()
    return None

# --- transport ---------------------------------------------------------------
# The original chains its syndication calls over a single keep-alive
# connection, and the pages arrive over the host fetch, so a whole thread
# costs about two TCP connections (NAT-friendly by design). urllib has no
# connection pool (every urlopen is a fresh TCP+TLS session), so this port
# keeps one http.client connection per host instead: one persistent
# connection for the syndication host, one for x.com. Calls stay
# serialized, one at a time, in order, as in the original.
#
# The environment's HTTPS proxy is honored with an explicit CONNECT
# tunnel. A plain direct TLS connection from some sandboxes fails, so
# the tunnel setup is deliberate; with no proxy configured the same code
# connects directly.
#
# With --direct-network, the transport swaps to the directnet module
# instead: names are resolved from a local zone file or DNS-over-HTTPS
# and connections go straight to the origin, ignoring the proxy
# environment entirely. That mode is fail-closed. A direct failure is
# reported (exit code 4) and nothing falls back to the proxy.

DIRECT_NETWORK = False
_dn = None


def _directnet():
    global _dn
    if _dn is None:
        import importlib
        import importlib.util

        try:
            _dn = importlib.import_module("directnet")
        except ImportError:
            spec = importlib.util.spec_from_file_location(
                "directnet",
                os.path.join(
                    os.path.dirname(os.path.abspath(__file__)), "directnet.py"
                ),
            )
            _dn = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(_dn)
    return _dn


class KeepAliveHTTPS:
    """One reusable HTTPS connection to a single host, proxy-aware."""

    def __init__(self, host: str, timeout: float):
        self.host = host
        self.timeout = timeout
        self.conn = None

    def _open(self):
        if DIRECT_NETWORK:
            conn = http.client.HTTPConnection(self.host, timeout=self.timeout)
            conn.sock = _directnet().open_tls(self.host, 443, self.timeout)
            dlog(f"connect {self.host} (direct)")
            self.conn = conn
            return
        proxy = None
        if not urllib.request.proxy_bypass(self.host):
            proxies = urllib.request.getproxies()
            proxy = proxies.get("https") or proxies.get("http")
        if proxy:
            pu = urlparse(proxy if "://" in proxy else f"http://{proxy}")
            conn = http.client.HTTPSConnection(
                pu.hostname, pu.port or 80, timeout=self.timeout
            )
            headers = {}
            if pu.username:
                raw = f"{pu.username}:{pu.password or ''}".encode()
                headers["Proxy-Authorization"] = (
                    "Basic " + base64.b64encode(raw).decode()
                )
            conn.set_tunnel(self.host, 443, headers=headers)
        else:
            conn = http.client.HTTPSConnection(
                self.host, 443, timeout=self.timeout
            )
        conn.connect()
        dlog(f"connect {self.host}")
        self.conn = conn

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None

    def get(self, path: str, headers: dict):
        """GET path on this host. Return (status, headers, body bytes).

        Same-host redirects are followed (up to 5), matching the old
        urllib behaviour. Raises on transport failure after one retry
        on a fresh connection, which also covers stale keep-alive
        connections dropped by the server.
        """
        for _hop in range(6):
            status, resp_headers, body = self._get_once(path, headers)
            location = resp_headers.get("location") if resp_headers else None
            if status not in (301, 302, 303, 307, 308) or not location:
                return status, resp_headers, body
            lu = urlparse(location)
            if lu.hostname and lu.hostname != self.host:
                return status, resp_headers, body
            path = lu.path or "/"
            if lu.query:
                path += "?" + lu.query
        return status, resp_headers, body
    def _get_once(self, path: str, headers: dict):
        for attempt in range(2):
            try:
                if self.conn is None:
                    self._open()
                self.conn.request("GET", path, headers=headers)
                res = self.conn.getresponse()
                body = res.read()
                out = (res.status, res.headers, body)
                if res.will_close:
                    self.close()
                return out
            except Exception:
                self.close()
                if attempt == 1:
                    raise
        raise RuntimeError("unreachable")


SYND_CLIENT = KeepAliveHTTPS(CDN_HOST, SYND_TIMEOUT)
PAGE_CLIENT = KeepAliveHTTPS("x.com", PAGE_TIMEOUT)
MEDIA_CLIENT = KeepAliveHTTPS("pbs.twimg.com", 60)

MEDIA_ENABLED = False
MEDIA_DIR = os.environ.get("X_THREAD_MEDIA_DIR") or os.path.join(os.getcwd(), "x-thread-media")
MEDIA_VARIANT = "small"
MEDIA_MAX_FILES = 20
MEDIA_MAX_BYTES = 20 * 1024 * 1024


class Syndication:
    def fetch(self, post_id: str):
        """Return the tweet JSON dict, {'__status': ...} for HTTP errors,
        or None for transport/parse failures."""
        path = f"/tweet-result?id={post_id}&lang=en&token=0"
        try:
            status, _headers, body = SYND_CLIENT.get(
                path,
                headers={"user-agent": USER_AGENT, "accept": "application/json"},
            )
        except Exception as e:
            if DIRECT_NETWORK:
                raise _directnet().DirectError(
                    f"direct: syndication fetch failed for {post_id}: {e}"
                )
            return None
        if status != 200:
            return {"__status": status}
        text = body.decode("utf-8", "replace")
        if len(text) <= 2:
            return {"__status": "empty"}
        try:
            data = json.loads(text)
        except Exception:
            return None
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("id_str"), str)
            or not data["id_str"].isdigit()
        ):
            return None
        return data


SYND = Syndication()


def fetch_page(post_id: str, author: str) -> str:
    """Fetch the unauthenticated x.com status page HTML, or '' on failure."""
    path = f"/{author}/status/{post_id}"
    try:
        status, headers, body = PAGE_CLIENT.get(
            path,
            headers={
                "user-agent": USER_AGENT,
                "accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                "accept-language": "en",
            },
        )
    except Exception as e:
        if DIRECT_NETWORK:
            raise _directnet().DirectError(
                f"direct: page fetch failed for {post_id}: {e}"
            )
        return ""
    if status != 200:
        return ""
    ct = (headers.get("content-type") or "").lower()
    if ct and "html" not in ct:
        return ""
    return body.decode("utf-8", "replace")


# --- payload shaping ---------------------------------------------------------


def links_of(j) -> list:
    out = []
    entities = (j or {}).get("entities") or {}
    for e in list(entities.get("urls") or []) + list(entities.get("media") or []):
        if not isinstance(e, dict):
            continue
        expanded = e.get("expanded_url") or e.get("media_url_https")
        if e.get("url") and expanded:
            out.append({"tco": e["url"], "url": expanded})
    return out


def photos_of(j) -> list:
    """Photo attachments of a syndication payload, as download descriptors.

    Only type "photo" entries are returned. Videos and animated GIFs are
    dropped here, at the shaping boundary, so they never reach the media
    download or the output at all: videos and GIFs are not supported.
    """
    out = []
    for m in (j or {}).get("mediaDetails") or []:
        if not isinstance(m, dict) or m.get("type") != "photo":
            continue
        url = m.get("media_url_https")
        if not url:
            continue
        info = m.get("original_info") or {}
        out.append(
            {"url": url, "width": info.get("width"), "height": info.get("height")}
        )
    return out


def expand_links(text: str, links: list) -> str:
    out = text
    for link in sorted(links, key=lambda l: -len(l["tco"])):
        if link["tco"] in out:
            out = out.replace(link["tco"], link["url"])
    return out


def to_tweet(j) -> dict:
    quoted = (j or {}).get("quoted_tweet") or {}
    quotes = []
    if quoted.get("id_str"):
        quotes.append(
            {
                "id": str(quoted["id_str"]),
                "author": (quoted.get("user") or {}).get("screen_name") or "?",
                "favorite_count": quoted.get("favorite_count")
                if isinstance(quoted.get("favorite_count"), int)
                else None,
                "text": quoted.get("text") or "",
                "links": links_of(quoted),
                "media": photos_of(quoted),
            }
        )
    article = (j or {}).get("article") or {}
    return {
        "id": j["id_str"],
        "author": (j.get("user") or {}).get("screen_name") or "?",
        "created_at": j.get("created_at"),
        "favorite_count": j.get("favorite_count")
        if isinstance(j.get("favorite_count"), int)
        else None,
        "text": j.get("text") or "",
        "is_note": "note_tweet" in j,
        "is_article": bool(article),
        "article_title": article.get("title"),
        "article_preview": article.get("preview_text"),
        "full_text": None,
        "parent": j.get("in_reply_to_status_id_str") or None,
        "quotes": quotes,
        "links": links_of(j),
        "media": photos_of(j),
    }


def candidates_in(html: str, known: set, min_id: str) -> list:
    primary = REST_ID_RE.findall(html) + CONVERSATION_RE.findall(html)
    found = list(dict.fromkeys(primary))
    if found:
        return sorted(
            (c for c in found if id_cmp_key(c) > id_cmp_key(min_id) and c not in known),
            key=id_cmp_key,
        )
    return sorted(
        (
            c
            for c in dict.fromkeys(FALLBACK_ID_RE.findall(html))
            if id_cmp_key(c) > id_cmp_key(min_id) and c not in known
        ),
        key=id_cmp_key,
    )


# --- note full text ----------------------------------------------------------

_norm_re = re.compile(r"\s+")


def norm(s: str) -> str:
    return _norm_re.sub(" ", s).strip()


def json_str(raw: str):
    try:
        v = json.loads(f'"{raw}"')
        return v if isinstance(v, str) else None
    except Exception:
        return None


def decode_json_strings(html: str) -> list:
    unescaped = html.replace('\\"', '"').replace("\\\\", "\\")
    out = []
    for m in TEXT_RE.finditer(unescaped):
        v = json_str(m.group(1))
        if v is not None:
            out.append(v)
    return out
