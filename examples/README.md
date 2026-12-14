# Examples

```bash
# Full author thread as text
python3 ../x_thread.py "https://x.com/<user>/status/<id>"

# Structured output for a pipeline
python3 ../x_thread.py "https://x.com/<user>/status/<id>" --json > thread.json

# Single post only (long-form text may be truncated in this mode)
python3 ../x_thread.py <post-id> --mode post
```
