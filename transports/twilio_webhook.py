"""Inbound Twilio SMS/MMS webhook -- the piece transports/twilio_client.py's
own docstring and this repo's CLAUDE.md both explicitly left unbuilt,
pending Paul making the public-facing security-model decision himself
rather than it being guessed at. Built 2026-12-11 (live session, Paul
directing) once that decision was actually made: reuse Ted's existing
public domain+TLS+reverse-proxy (idealfed.com -- the SAME
infrastructure legacy Ted's own twilio_webhook.py already rides),
pointed at THIS node's own local port instead. See
node_config.example.json's twilio_webhook_port/twilio_webhook_url.
The nginx route change itself (repointing /twilio/inbound-sms's
proxy_pass to this node's port) is a per-machine operational step, not
something this repo can carry -- make it directly on each node once
this is pulled and configured there.

Ported from Ted's own legacy twilio_webhook.py, adapted to this
project's "plain stdlib http.server, no framework" convention (same
reasoning as core/webapp.py's own docstring -- Flask was never a
dependency here and isn't being added now just for this).

Security model, both load-bearing, identical to legacy's own:
  1. Signature validation (Twilio's own HMAC-SHA1-over-URL+sorted-params
     scheme) against the classic Account Auth Token
     (config.twilio_auth_token_path -- NOT the API Key/Secret pair
     transports/twilio_client.py uses for outbound sends, a different
     credential). Fails CLOSED: no token file on disk, or a signature
     mismatch, both reject outright (403) rather than trusting the
     request. Validated against config.twilio_webhook_url -- the one
     fixed value actually registered with Twilio -- never anything
     derived from request/proxy headers.
  2. Sender allowlist (config.twilio_allowed_sender_digits, digits
     only): only Paul's own registered number is ever enqueued for a
     real Claude turn. Anything else is logged and acknowledged with
     an empty TwiML response, never queued -- same posture as legacy's
     A2P-registered number serving an opt-in list it must never treat
     as two-way assistant access.

Whole feature is OFF by default -- main() refuses to bind unless
twilio_webhook_port, twilio_webhook_url, AND
twilio_allowed_sender_digits are all set in node_config.json. This is
the one genuinely public-facing surface in all of safehouse_v2;
absence is the safe default, matching every other optional feature's
"feature absent until configured" convention in this repo
(core/config.py's legacy_queue_db_path, paul_email_ingest_mode, etc).

TEST-tag / LEGACY-tag handling exactly mirrors
transports/paul_email_transport.py's own ingest(): a TEST-tagged
message is answered HERE, not diverted (legacy's own webhook is the
one that diverts, so the two systems never double-answer the same
tagged message). A LEGACY-tagged message, or anything while
email_routing_mode() reads 'legacy_only', relays straight into
legacy's own queue.db instead of being enqueued here -- the same
core/legacy_relay.py this node's email transport already uses,
generalized (2026-12-11) to take a `channel` argument for this.

No self-send guard needed here, unlike paul_email_transport.py's --
Twilio only ever calls this webhook for a genuine inbound SMS to the
Twilio number; this node's own outbound sends (transports/
twilio_client.py) go out FROM that same number TO Paul, which can
never trigger Twilio to call this webhook back. The email self-send
loop this guards against on the email side structurally can't happen
on this one.

**Known, accepted gap, scoped out of this pass deliberately**: legacy's
own twilio_webhook.py also downloads and transcribes audio MMS
attachments (voice_transcribe.py, faster-whisper) before enqueueing.
That dependency is NOT ported here -- pulling in a CPU-only
speech-to-text model is a real new dependency this fix shouldn't add
unreviewed. A voice message (or any other MMS media) arriving here
today is simply acknowledged and not enqueued (same as a non-audio MMS
already was on legacy) -- text-only for now, flagged here rather than
silently handled. Revisit if this actually comes up in practice.

Reply delivery is a SEPARATE process (scripts/twilio_poll_loop.py) --
this module only ever handles the inbound half. Same "separate
processes per concern" split as email (transports/paul_email_transport.py
does both ingest+deliver in one module since Gmail's API already
serves both directions; SMS doesn't have that shape -- inbound is a
pushed webhook, outbound is a deliberate poll of queue_db, so keeping
them as two processes avoids a slow/stuck webhook handler blocking
reply delivery or vice versa).
"""
import base64
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from core import legacy_relay, legacy_tag, queue_db
from core.config import load_config
from core.logging_setup import get_logger
from core.test_tag import detect

log = get_logger("transports.twilio_webhook")

CHANNEL = "text"
EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'


def _digits(s: str) -> str:
    return "".join(c for c in (s or "") if c.isdigit())


def _load_auth_token(config) -> str:
    return config.twilio_auth_token_path.read_text(encoding="utf-8").strip()


def _valid_signature(auth_token: str, url: str, params: dict, header_sig: str) -> bool:
    s = url + "".join(f"{k}{params[k]}" for k in sorted(params.keys()))
    digest = hmac.new(auth_token.encode("utf-8"), s.encode("utf-8"), hashlib.sha1).digest()
    computed = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(computed, header_sig or "")


def _parse_form(raw: bytes) -> dict:
    parsed = parse_qs(raw.decode("utf-8"))
    return {k: v[0] for k, v in parsed.items()}


class Handler(BaseHTTPRequestHandler):
    config = None  # set in main()

    def _twiml(self) -> None:
        body = EMPTY_TWIML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802 -- stdlib-mandated method name
        config = self.config
        webhook_path = urlparse(config.twilio_webhook_url).path
        if urlparse(self.path).path != webhook_path:
            self.send_response(404)
            self.end_headers()
            return

        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        params = _parse_form(raw)
        header_sig = self.headers.get("X-Twilio-Signature", "")

        try:
            auth_token = _load_auth_token(config)
        except OSError:
            log.warning("inbound SMS rejected: no Twilio auth token on disk, failing closed")
            self.send_response(403)
            self.end_headers()
            return

        if not _valid_signature(auth_token, config.twilio_webhook_url, params, header_sig):
            log.warning("inbound SMS rejected: signature mismatch from=%r", params.get("From"))
            self.send_response(403)
            self.end_headers()
            return

        from_number = params.get("From", "")
        message_sid = params.get("MessageSid", "")

        if _digits(from_number) != _digits(config.twilio_allowed_sender_digits):
            log.info("inbound SMS from unrecognized number %r (sid=%s) -- acknowledged, not enqueued",
                      from_number, message_sid)
            self._twiml()
            return

        body = params.get("Body", "").strip()
        num_media = int(params.get("NumMedia", "0") or "0")
        if not body:
            if num_media:
                log.info("inbound SMS sid=%s has %s media attachment(s) and no text body -- "
                          "media is not handled yet (see this module's own docstring), not enqueued",
                          message_sid, num_media)
            else:
                log.info("inbound SMS sid=%s had no usable text -- not enqueued", message_sid)
            self._twiml()
            return

        if config.legacy_queue_db_path is not None:
            mode = legacy_relay.email_routing_mode(config.email_routing_mode_path)
            is_legacy, remaining_body = legacy_tag.detect(body)
            if mode == "legacy_only" or is_legacy:
                legacy_relay.relay_to_legacy(
                    config.legacy_queue_db_path, from_number, "", remaining_body, channel="text",
                )
                log.info("relayed to legacy [mode=%s legacy_tag=%s] text from=%r sid=%s",
                          mode, is_legacy, from_number, message_sid)
                self._twiml()
                return

        tagged = detect(body)
        tag, remaining_body = tagged if tagged else (None, body)
        payload = {"text": remaining_body, "files": []}
        queue_db.enqueue(CHANNEL, from_number, payload, tag=tag, external_id=message_sid)
        if tag:
            log.info("enqueued TEST-tagged [%s] text from=%r sid=%s", tag, from_number, message_sid)
        else:
            log.info("enqueued text from=%r sid=%s len=%s", from_number, message_sid, len(remaining_body))
        self._twiml()

    def log_message(self, fmt, *args) -> None:  # route access logs through our own logger
        log.info("%s - " + fmt, self.address_string(), *args)


class WebhookServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    config = load_config()
    if not (config.twilio_webhook_port and config.twilio_webhook_url and config.twilio_allowed_sender_digits):
        log.warning("twilio_webhook_port/twilio_webhook_url/twilio_allowed_sender_digits not fully "
                    "configured for node '%s' -- inbound SMS webhook disabled", config.node_name)
        return
    Handler.config = config
    server = WebhookServer(("127.0.0.1", config.twilio_webhook_port), Handler)
    log.info("twilio inbound webhook listening on 127.0.0.1:%s for node '%s' (public URL %s)",
              config.twilio_webhook_port, config.node_name, config.twilio_webhook_url)
    print(f"twilio inbound webhook: 127.0.0.1:{config.twilio_webhook_port} -> {config.twilio_webhook_url}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
