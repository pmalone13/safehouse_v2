requested_wait = args.get("max_seconds", 240)
wait_budget = min(requested_wait, 240)
elapsed_seconds = 0
work_found = False
while elapsed_seconds < wait_budget:
    if queue_has_pending():
        work_found = True
        break
    sleep(5)
    elapsed_seconds += 5
result = {"found": work_found, "elapsed_seconds": elapsed_seconds, "capped_at": wait_budget}
