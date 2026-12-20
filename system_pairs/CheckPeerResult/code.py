peer_name = args["peer"]
queue_id = args["queue_id"]
reply = check_peer_result(peer_name, queue_id)
result = {"peer": peer_name, "queue_id": queue_id, "reply": reply}
