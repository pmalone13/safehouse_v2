"""Minimal Twilio REST client -- SEND ONLY, ported near-verbatim from
Ted's own twilio_client.py. No SDK dependency; Twilio's Messages API is
one Basic-Auth POST, not worth a whole package.

**Outbound only, deliberately.** This module makes plain outbound HTTPS
calls to api.twilio.com -- no new network exposure, no public endpoint,
nothing to decide about reachability. The INBOUND half (receiving a
real text, i.e. a webhook Twilio itself calls) is NOT built here --
unlike this file, an inbound webhook needs a real publicly-reachable
URL (Ted's own legacy twilio_webhook.py is registered against
`https://idealfed.com/twilio/inbound-sms`, which rides infrastructure
specific to that one AWS box) and is the first thing in this whole
safehouse_v2 architecture that would need to accept traffic from
outside the tailnet at all. That's a real security-model decision
(reuse Ted's existing public domain+TLS+reverse-proxy, pointed at a new
port, vs. something else) deliberately left for Paul to make explicitly
rather than guessed at here -- see CLAUDE.md's TWILIO section.

Credentials are read fresh from disk on every call (same "never cached
at import time, never on a command line" convention as every other
credential in this family of repos):
  - `config.twilio_keys_path`   line 1: API Key SID (starts "SK...")
                                 line 2: API Key Secret
  - `config.twilio_config_path` KEY=VALUE lines: TWILIO_ACCOUNT_SID,
                                 TWILIO_PHONE_NUMBER (the sending number)

Both default to $HOME/.keys/twilioKeys and $HOME/.keys/twilioConfig
(see core/config.py) -- same files Ted's own legacy client already
reads, so a node that's already set those up for the legacy system has
nothing new to create to make this module work too.
"""
import base64
import json
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://api.twilio.com/2010-04-01"


class TwilioError(Exception):
    pass


def _load_keys(config) -> tuple[str, str]:
    if not config.twilio_keys_path.exists():
        raise TwilioError(f"no Twilio API key file at {config.twilio_keys_path}")
    lines = config.twilio_keys_path.read_text(encoding="utf-8").splitlines()
    if len(lines) < 2:
        raise TwilioError(f"{config.twilio_keys_path} must have API Key SID on line 1, secret on line 2")
    return lines[0].strip(), lines[1].strip()


def _load_account_config(config) -> dict:
    if not config.twilio_config_path.exists():
        raise TwilioError(f"no Twilio config file at {config.twilio_config_path}")
    parsed = {}
    for line in config.twilio_config_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        parsed[key.strip()] = value.strip()
    for required in ("TWILIO_ACCOUNT_SID", "TWILIO_PHONE_NUMBER"):
        if required not in parsed:
            raise TwilioError(f"{config.twilio_config_path} is missing {required}")
    return parsed


def send_sms(config, to: str, body: str) -> dict:
    """Sends one SMS via the Twilio Messages API. Returns the parsed JSON
    response (includes 'sid', 'status', etc.) on success; raises
    TwilioError on missing credentials, any non-2xx response, or a
    transport failure."""
    api_key_sid, api_key_secret = _load_keys(config)
    account = _load_account_config(config)

    url = f"{API_BASE}/Accounts/{account['TWILIO_ACCOUNT_SID']}/Messages.json"
    data = urllib.parse.urlencode({
        "To": to, "From": account["TWILIO_PHONE_NUMBER"], "Body": body,
    }).encode("utf-8")

    auth = base64.b64encode(f"{api_key_sid}:{api_key_secret}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Authorization", f"Basic {auth}")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise TwilioError(f"Twilio send failed: HTTP {e.code}: {detail}") from e
    except urllib.error.URLError as e:
        raise TwilioError(f"Twilio send failed: {e}") from e
