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

# Twilio's own hard cap on the 'Body' param (error 21617 past this) --
# truncating here, before the call, means that error can never actually
# fire: a message this long would otherwise retry forever in
# scripts/twilio_poll_loop.py (same oversized body refailing every poll),
# which is the real cost -- not the one send, the unbounded resend. Real
# incident on ted-v2, 2026-12-28 (relayed here via Ted's own fix, qid
# 1721/1722): exactly this loop, caught and fixed there first.
MAX_SMS_BODY_LENGTH = 1600
_TRUNCATION_SUFFIX = " [truncated]"


class TwilioError(Exception):
    """status_code is None for a transport-level failure (DNS, connection
    refused, timeout -- worth retrying) or set to the HTTP status Twilio
    returned. `retryable` is False for a 4xx other than 429: that's
    Twilio rejecting this exact request (bad body, bad number, bad
    auth) and it will fail identically on every retry forever, so a
    caller looping on queued sends should give up rather than keep
    resending it. 429 (rate limited) and 5xx (Twilio's own fault) are
    still transient, same as a plain transport failure."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code

    @property
    def retryable(self) -> bool:
        if self.status_code is None:
            return True
        return self.status_code == 429 or self.status_code >= 500


def _truncate_body(body: str) -> str:
    if len(body) <= MAX_SMS_BODY_LENGTH:
        return body
    cut = MAX_SMS_BODY_LENGTH - len(_TRUNCATION_SUFFIX)
    return body[:cut] + _TRUNCATION_SUFFIX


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

    body = _truncate_body(body)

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
        raise TwilioError(f"Twilio send failed: HTTP {e.code}: {detail}", status_code=e.code) from e
    except urllib.error.URLError as e:
        raise TwilioError(f"Twilio send failed: {e}") from e
