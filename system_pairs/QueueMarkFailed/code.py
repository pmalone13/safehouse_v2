message_id = args["id"]
failure_reason = args.get("reason", "")
queue_mark_failed(message_id, failure_reason)
result = {"marked_failed": message_id}
