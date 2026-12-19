peer_name = args["peer"]
question = args["question"]
reply = ask_peer(peer_name, question)
result = {"peer": peer_name, "reply": reply}
