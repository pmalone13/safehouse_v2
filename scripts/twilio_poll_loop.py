"""Standalone poll loop for Twilio SMS reply delivery. The INBOUND side
is a real pushed webhook (transports/twilio_webhook.py's own HTTP
server) -- there's no polling to do there. But a completed queue row
still needs an async process to notice it and actually send the SMS
back out (same "a slow outbound call shouldn't block message claiming"
reasoning as scripts/email_poll_loop.py). No ingest half here on
purpose -- that's the webhook's job; this process only ever reads
queue_db and calls transports.twilio_client.send_sms.

If twilio_webhook_port/twilio_webhook_url/twilio_allowed_sender_digits
aren't all configured for this node, inbound SMS is disabled (see
transports/twilio_webhook.py's own main()) and nothing will ever land
on channel 'text' -- this loop still starts (consistent with every
other run_node.py process) but logs once and exits immediately rather
than polling a channel nothing will ever populate.
"""
import time

from core import queue_db
from core.config import load_config
from core.logging_setup import get_logger
from transports import twilio_client

log = get_logger("scripts.twilio_poll_loop")

POLL_INTERVAL_SECONDS = 15
CHANNEL = "text"


def deliver_pending_replies(config) -> int:
    delivered = 0
    for row in queue_db.get_unreplied_done(CHANNEL):
        reply_text = row["reply"] or "(no reply text)"
        try:
            twilio_client.send_sms(config, row["source"], reply_text)
        except twilio_client.TwilioError as exc:
            if exc.retryable:
                log.error("failed to deliver SMS reply for message id=%s (will retry): %s", row["id"], exc)
                continue
            # A non-retryable rejection (bad number, bad auth, etc.) will
            # fail identically every single poll forever if left alone --
            # same shape of bug the 21617 body-too-large case already hit.
            # Give up and mark it delivered so it stops being resent; the
            # original undelivered reply is still visible in queue history.
            log.error("permanent Twilio failure delivering SMS reply for message id=%s -- giving up: %s",
                       row["id"], exc)
            queue_db.mark_replied(row["id"])
            continue
        queue_db.mark_replied(row["id"])
        if row["tag"]:
            log.info("delivered TEST-tagged [%s] SMS reply for message id=%s", row["tag"], row["id"])
        else:
            log.info("delivered SMS reply for message id=%s", row["id"])
        delivered += 1
    return delivered


def main() -> None:
    config = load_config()
    if not (config.twilio_webhook_port and config.twilio_webhook_url and config.twilio_allowed_sender_digits):
        log.warning("Twilio inbound not configured for node '%s' -- reply delivery loop exiting "
                    "(nothing will ever be enqueued on channel 'text')", config.node_name)
        return
    log.info("twilio_poll_loop starting for node '%s' (poll=%ss)", config.node_name, POLL_INTERVAL_SECONDS)
    while True:
        try:
            n = deliver_pending_replies(config)
            if n:
                log.info("delivered %s SMS reply/replies", n)
        except Exception as exc:
            log.error("twilio reply-delivery cycle failed: %s", exc)
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
