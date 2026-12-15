"""Does a shared team budget actually hold when workers run in parallel?

check() and charge() each take the lock separately, so between a worker's check and its
charge another worker can also pass. Whether that matters in practice depends on timing, so
measure it rather than argue about it.
"""
import threading
from concurrent.futures import ThreadPoolExecutor
from agentlab.policy import Budget, BudgetExceeded, LinkedBudget

CAP = 20


def worker(shared, per_worker_cap, barrier, work, atomic):
    b = LinkedBudget(shared, max_tool_calls=per_worker_cap, max_steps=10_000,
                     max_cost_usd=1e9, max_seconds=1e9)
    barrier.wait()                      # start together: the worst case, not the average
    n = 0
    for _ in range(200):
        if atomic:
            try:
                b.reserve(tool_calls=1)     # check and charge under one lock
            except BudgetExceeded:
                break
            work()
        else:
            try:
                b.check()
            except BudgetExceeded:
                break
            work()                      # the gap: a model call, in a real run
            b.charge(tool_calls=1)
        n += 1
    return n


def run(threads, work, label, atomic=False):
    shared = Budget(max_tool_calls=CAP, max_steps=10_000, max_cost_usd=1e9, max_seconds=1e9)
    barrier = threading.Barrier(threads)
    with ThreadPoolExecutor(max_workers=threads) as ex:
        done = [f.result() for f in [ex.submit(worker, shared, 200, barrier, work, atomic)
                                     for _ in range(threads)]]
    total = sum(done)
    over = total - CAP
    print(f"  {label:34} threads={threads}  cap={CAP}  used={total:3}  "
          f"overshoot={over:+3}  {'OK' if over <= 0 else 'OVER'}")
    return over


import time

print("shared tool-call budget under parallel workers")
print("the gap between check() and charge() in a real run is a model call, seconds long,")
print("so a microsecond gap tests nothing. 5 ms of sleep releases the GIL and models it.\n")
gap = lambda: time.sleep(0.005)
old = new = 0
for threads in (2, 4, 8):
    old = max(old, run(threads, gap, "check() then charge()"))
    new = max(new, run(threads, gap, "reserve() under one lock", atomic=True))
    print()
print(f"worst overshoot  check-then-charge {old:+}   reserve {new:+}")
print("reserve() takes the lock once and refuses the increment that would cross the cap,")
print("so a worker cannot pass a check another worker is about to invalidate.")
print("Cost is still charged after the call, because it is not knowable before: a cost cap")
print("can still be passed by up to one call per worker in flight.")
