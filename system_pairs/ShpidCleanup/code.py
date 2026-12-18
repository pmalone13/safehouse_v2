own_pid = args["pid"]
was_removed = shpid_cleanup(own_pid)
result = {"removed": was_removed}
