commit_message = args["message"]
commit_target = args.get("target", "private")
git_outcome = git_commit_and_push(commit_message, target=commit_target)
log(f"git_commit_and_push(target={commit_target}): {git_outcome}")
result = git_outcome
