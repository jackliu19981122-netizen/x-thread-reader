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
