"""Scheduling measures from real timestamps.

TAT  turnaround = finished - submitted
WT   waiting    = seconds spent in the ready queue (ready to run, but no slot / not chosen)
RT   response   = first start - submitted
RUN  seconds actually running; BLOCKED seconds waiting for resources
Times a job spends waiting for its dependencies count towards TAT but not WT.
"""
from .model import DONE, FINISHED, READY, RUNNING, BLOCKED


def job_row(job, now):
    end = job.finished_at if job.finished_at is not None else now
    return {
        "id": job.id, "name": job.name, "state": job.state, "priority": job.priority,
        "submitted": job.submitted_at, "first_run": job.first_run_at, "finished": job.finished_at,
        "run": job.time_in(RUNNING, now), "wait": job.time_in(READY, now), "blocked": job.time_in(BLOCKED, now),
        "tat": (end - job.submitted_at) if job.finished_at is not None else None,
        "rt": (job.first_run_at - job.submitted_at) if job.first_run_at is not None else None,
        "preemptions": job.preemptions, "dispatches": job.dispatches, "attempts": job.attempts,
        "rollbacks": job.rollbacks, "peak_mem_mb": round(job.peak_mem_mb, 1), "exit_code": job.exit_code,
    }


def summarize(jobs, slots, now):
    rows = [job_row(j, now) for j in jobs]
    done = [r for r in rows if r["state"] == DONE]

    def avg(key, rs):
        vals = [r[key] for r in rs if r[key] is not None]
        return sum(vals) / len(vals) if vals else None

    starts = [j.submitted_at for j in jobs]
    ends = [j.finished_at for j in jobs if j.finished_at is not None]
    unfinished = any(j.state not in FINISHED for j in jobs)
    span = ((now if unfinished or not ends else max(ends)) - min(starts)) if starts else 0.0
    busy = sum(r["run"] for r in rows)
    return {
        "jobs": len(rows), "done": len(done),
        "failed": sum(r["state"] != DONE and r["state"] in FINISHED for r in rows),
        "avg_wait": avg("wait", done), "avg_tat": avg("tat", done), "avg_rt": avg("rt", done),
        "avg_run": avg("run", done), "max_wait": max((r["wait"] for r in done), default=None),
        "throughput_per_min": (len(done) / span * 60) if span > 0 else None,
        "utilization": (busy / (slots * span)) if span > 0 and slots else None,
        "preemptions": sum(r["preemptions"] for r in rows),
        "context_switches": sum(r["dispatches"] for r in rows),
        "span": span,
    }
