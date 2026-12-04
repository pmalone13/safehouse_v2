# safehouse_v2

Shared Safehouse runtime -- one codebase for every node (Ted, Rufus,
the Pixel phone). See `CLAUDE.md` for the full orientation doc.

Quick start:
1. `python -m venv venv && venv/bin/pip install -r requirements.txt`
   (`venv\Scripts\pip.exe` on Windows)
2. Copy `node_config.example.json` -> `node_config.json` and
   `peers.example.json` -> `peers.json`, fill in this node's real
   settings (both gitignored).
3. `python scripts/run_node.py`
