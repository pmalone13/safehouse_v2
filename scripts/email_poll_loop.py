"""Standalone poll loop for the email transport -- ingests new
encrypted messages from registered peers and delivers any pending
replies, on a fixed interval. Separate process from the coordinator
so a slow Gmail API call never blocks message claiming.
"""
import time

from core.config import load_config
from core.logging_setup import get_logger
from transports import email_transport, google_client

log = get_logger("scripts.email_poll_loop")

POLL_INTERVAL_SECONDS = 30


def main() -> None:
    config = load_config()
    if not config.gmail_client_secret_path or not config.gmail_token_path:
        log.warning("no gmail_client_secret_path/gmail_token_path configured -- email transport disabled")
        return

    service = google_client.get_client(config.gmail_client_secret_path, config.gmail_token_path)
    # Resolved ONCE here, never per-message -- a label's id never
    # changes for the life of the account, same convention
    # paul_email_transport.py's own main() already uses for its two
    # labels. None if the label hasn't been created in this account yet
    # (get_label_id() is lookup-only) -- ingest() below treats that as
    # "archiving disabled for now," not an error.
    processed_label_id = (google_client.get_label_id(service, config.peer_email_processed_label)
                           if config.peer_email_processed_label else None)
    log.info("email_poll_loop starting for node '%s' (poll=%ss, peer_email_processed_label=%r->%r)",
              config.node_name, POLL_INTERVAL_SECONDS, config.peer_email_processed_label, processed_label_id)

    while True:
        try:
            n_in = email_transport.ingest(service, config.node_name, processed_label_id=processed_label_id)
            n_out = email_transport.deliver_pending_replies(service)
            if n_in or n_out:
                log.info("ingested %s, delivered %s", n_in, n_out)
        except Exception as exc:
            log.error("email poll cycle failed: %s", exc)
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
