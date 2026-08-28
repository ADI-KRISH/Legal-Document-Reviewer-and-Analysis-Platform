"""
worker.py — Ingestion worker entry point.

Run one or more of these next to the API. They pull from the Redis queue, so
the worker tier scales independently of the API tier (scale it on queue depth,
not CPU). Upload processing can never starve the API answering a chat question,
because they are different processes.

    python -m system.queue.worker

Worker class is chosen by platform. RQ's default Worker forks a work horse per
job, which gives each job crash isolation and a hard timeout — but os.fork()
does not exist on Windows, where that Worker dies the moment it picks up a job.
SimpleWorker runs the job in-process instead: it works everywhere, at the cost
of that per-job isolation. Linux/macOS therefore keep the forking worker, and
Windows uses SimpleWorker.
"""

import logging
import os
import sys

from rq import SimpleWorker, Worker
from rq.timeouts import TimerDeathPenalty

from system.queue.tasks import DLQ_NAME, QUEUE_NAME, get_redis

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

log = logging.getLogger("worker")

#: os.fork is absent on Windows; SimpleWorker runs jobs in this process instead.
SUPPORTS_FORK = hasattr(os, "fork")


class WindowsWorker(SimpleWorker):
    """
    SimpleWorker with a timer-based job timeout.

    RQ enforces job timeouts with signal.SIGALRM, which Windows does not have,
    so the default death penalty raises AttributeError the moment a job
    finishes or a registry is cleaned. TimerDeathPenalty uses a thread timer
    instead and works on every platform.
    """

    death_penalty_class = TimerDeathPenalty


WorkerClass = Worker if SUPPORTS_FORK else WindowsWorker


def main(queues=None):
    conn = get_redis()
    names = queues or [QUEUE_NAME, DLQ_NAME]
    log.info(
        "worker_start queues=%s class=%s fork=%s",
        names,
        WorkerClass.__name__,
        SUPPORTS_FORK,
    )
    if not SUPPORTS_FORK:
        log.warning(
            "running SimpleWorker: jobs execute in this process, so a job that "
            "hard-crashes takes the worker with it. Run workers in Linux "
            "containers for per-job isolation."
        )
    WorkerClass(names, connection=conn).work(with_scheduler=True)


if __name__ == "__main__":
    main(sys.argv[1:] or None)
