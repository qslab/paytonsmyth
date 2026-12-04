# Payton Smyth (Base Script)

Minimal single-file Python 3 autonomous terminal AI agent **without** preconfigured API endpoints, keys, or web UI.

- Interactive configurator & docs: https://paytonsmyth.com/
- Full practical guide & 20 scenarios: [USE_CASES.md](USE_CASES.md)

## Quick Start

1. Open [`paytonsmyth.py`](paytonsmyth.py) and configure your own `API_BASE`, `API_KEY` (or `PAYTON_API_KEY` env var), and `MODEL`.
2. Run:

```bash
python3 paytonsmyth.py
```

## Controls

- `Ctrl+K` — interrupt the running command or API step cleanly
- `/memory` — inspect `paytonsmyth_memory.md`
- `/clear` — clear session history and `paytonsmyth_memory.md`
- `exit` or empty `Enter` — exit

## License

Microsoft Reciprocal License ([MS-RL](LICENSE)). See [NOTICE](NOTICE).
