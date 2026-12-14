# Contributing

- One link, one build: no bulk collection, timelines, DMs or posting features.
- Standard library only; keep it a single runnable file.
- When X changes an endpoint, include the failing post ID and the
  `[x-thread] notes:` output in your issue (no cookies or tokens, ever).
- Test with `python3 x_thread.py --help` and one public thread in both
  digest and `--json` modes before opening a PR.
