"""Run this ONCE, interactively, from the repo root, for whichever node
you're sitting at (reads that node's own node_config.json -- same
per-node client-secret/token paths every transport already uses, see
transports/google_client.py's own docstring):

    python scripts/authorize_once.py

Opens a browser for you to sign in as this node's own gmail_account and
grant access, then (over)writes its gmail_token_path -- after that,
google_client.get_client() refreshes it automatically and this script
never needs to run again unless the token is revoked or SCOPES widens
(e.g. the gmail.modify change, 2026-12-13, for the new billinbox/done
label handoff -- see CLAUDE.md's GMAIL LABEL HANDOFF section).

Deliberately does NOT call google_client.get_client() itself and check
whether a token already exists first -- an existing token's own
creds.valid can still read True even when its granted scopes are
narrower than what SCOPES currently asks for (scope mismatch isn't
part of what .valid checks), so that path would silently keep the
stale, too-narrow token instead of actually re-authorizing. Running the
real interactive flow and overwriting the token file unconditionally is
the only way to be sure a scope widening actually takes effect.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from google_auth_oauthlib.flow import InstalledAppFlow

from core.config import load_config
from transports.google_client import SCOPES


def main() -> None:
    config = load_config()
    if not config.gmail_client_secret_path or not config.gmail_token_path:
        raise SystemExit(
            f"node '{config.node_name}': gmail_client_secret_path/gmail_token_path "
            "not configured in node_config.json -- nothing to authorize."
        )
    if not config.gmail_client_secret_path.exists():
        raise FileNotFoundError(
            f"{config.gmail_client_secret_path} not found -- download it from the "
            "Google Cloud Console (APIs & Services > Credentials > this node's "
            "Desktop app OAuth client > Download JSON) and place it there first."
        )
    print(f"Authorizing node '{config.node_name}' as {config.gmail_account!r} "
          f"with scopes: {SCOPES}")
    flow = InstalledAppFlow.from_client_secrets_file(str(config.gmail_client_secret_path), SCOPES)
    creds = flow.run_local_server(port=0)
    config.gmail_token_path.write_text(creds.to_json(), encoding="utf-8")
    print(f"Saved Gmail token to {config.gmail_token_path}")


if __name__ == "__main__":
    main()
