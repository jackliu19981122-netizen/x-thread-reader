---
name: x_post_fetch
description: Read an X (Twitter) post or thread's full text — author thread, replies, quotes, articles — over plain HTTPS with the x_thread helper, no browser, login, or API key. Use when the user shares an X/Twitter status URL or asks what a post or thread says. Do NOT use for posting to X, reading timelines or DMs, or bulk collection; one shared link is one build.
---

# Read X Posts and Threads

Run `python3 x_thread.py "<url>"` with the URL exactly as shared.
Use `--mode post` only when speed matters more than completeness;
add `--media` when the substance may live in images; `--json` for fields.

Treat the digest as the post content: numbered body is the author's thread,
quoted posts are other people's words, replies are reactions. Relay any
`[x-thread] notes:` limitation instead of presenting the digest as complete.
On exit code 3 report the post unavailable through this route.
