peer_name = args["peer"]
question = args["question"]
file_path = args.get("file_path")
timeout_seconds = args.get("timeout_seconds", 180)
reply = ask_peer(peer_name, question, file_path=file_path, timeout_seconds=timeout_seconds)
result = {"peer": peer_name, "reply": reply}
