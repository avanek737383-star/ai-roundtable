# AI Roundtable — archive snapshot

Clean snapshot pushed December 5, 2026. The source of truth remains the
original on Andrew's Mac (`~/Documents/AI Projects/AI-Roundtable/`).

`roundtable.py` is the whole application: it chairs a multi-voice AI panel
discussion (Bionic/LM Studio models) and renders the result to audio with
edge-tts voices.

## Excluded from this snapshot

- `episodes/` — generated episode audio and transcripts (output, not code).
- `.work/` — intermediate audio segments from episode production.
- `tts-venv/` — the Python virtual environment (reinstallable).
- `roundtable.py.bak-*` — a dated hand backup.
- `icon.png` — binary app icon; the snapshot push format carries text only.

A secrets audit found no credentials or keys in the code (it talks to local
model servers only).
