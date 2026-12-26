peer_name = args["peer"]
message = args["message"]
attachment_paths = args.get("attachment_paths")
subject = args.get("subject")
status = email_peer(peer_name, message, attachment_paths=attachment_paths, subject=subject)
result = {"peer": peer_name, "status": status}
