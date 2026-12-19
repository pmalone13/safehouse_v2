peer_name = args["peer"]
question = args["question"]
file_path = args.get("file_path")
reply = ask_peer(peer_name, question, file_path=file_path)
result = {"peer": peer_name, "reply": reply}
