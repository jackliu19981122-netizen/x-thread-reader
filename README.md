# x-thread-reader

Read a public X (Twitter) post or full author thread as clean text —
**no browser, no login, no API key**. One Python file, standard library only.

Built for AI agents and scripts: paste a status URL, get a digest with the
author's thread numbered in order, quoted posts and other people's replies
in their own marked sections, and t.co links already expanded.

## Quick start

```bash
python3 x_thread.py "https://x.com/<user>/status/<id>"
python3 x_thread.py "https://x.com/<user>/status/<id>" --json
python3 x_thread.py <post-id> --mode post     # single post, fastest
python3 x_thread.py "<url>" --media           # also save photo attachments
```

Accepted inputs: `x.com` / `twitter.com` status URLs (incl. `www.`,
`mobile.`, `/statuses/`), `fxtwitter.com` / `vxtwitter.com` mirrors,
`publish.twitter.com` oembed URLs, or a bare numeric post ID.

## Output

```
[x-thread] @author / 3 posts / root=<id> / start=<id>

1. <id> · <timestamp> · fav <n>
First post text, links expanded...

2. ...
```

`--json` emits `posts`, `ancestors`, `replies`, `quoted`, `excluded` and a
`diagnostics` object. Gaps are flagged in `[x-thread] notes:` lines instead
of being silently dropped. Exit codes: 0 ok, 3 post unavailable,
4 direct-network failure (fail-closed, never falls back to a proxy).

## How it works

Two unauthenticated HTTPS endpoints: the syndication tweet-result JSON and
the public status page HTML. The walk goes up to the thread root first,
then down the author's self-reply chain; other people's replies are kept
separate. Requests are serialized on persistent keep-alive connections.
`--direct-network` ignores environment proxies and resolves names via a
local zone file (`zone.hosts`) or DNS-over-HTTPS.

## Agent skill

`skill/SKILL.md` is a drop-in skill definition for agent harnesses that
support Markdown skills: share an X link, the agent reads it with this tool.

## Limits & disclaimer

- Public posts only. No timelines, DMs, posting, or bulk collection —
  one shared link is one build, by design.
- The syndication endpoint is unofficial and undocumented; X can change
  or retire it without notice. A sudden failure usually means upstream
  changed, not your setup.
- Videos/GIFs return text only. Reply lists show what the public page
  exposes without login, so counts are a floor, not a total.
- Respect X's terms and the content owners' rights; this tool only
  fetches what a public page already shows.

## 中文说明

免浏览器、免登录、免 API key 读取 X 公开帖子与作者整串：给状态链接，
输出编号正文、引用帖与他人回复分段、t.co 链接展开。`--json` 出结构化
数据，`--media` 存图片。仅限公开内容，不做批量采集。

## License

MIT. Python port of the `x-thread` OpenCode plugin from
[nyanshiba/harness-bonsai](https://github.com/nyanshiba/harness-bonsai)
(MIT); digest format matches the original. See LICENSE.
