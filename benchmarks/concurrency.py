"""Concurrency benchmark exploring thread/process throughput."""

import argparse
import concurrent.futures
import time

import pyxid


def _generate(count: int) -> None:
    for _ in range(count):
        pyxid.new()


def _run_pool(executor_cls, workers: int, per_worker: int) -> float:
    start = time.perf_counter()
    with executor_cls(max_workers=workers) as executor:
        executor.map(_generate, [per_worker] * workers)
    return time.perf_counter() - start


def benchmark(workers: int, per_worker: int) -> None:
    thread_time = _run_pool(concurrent.futures.ThreadPoolExecutor, workers, per_worker)
    process_time = _run_pool(concurrent.futures.ProcessPoolExecutor, workers, per_worker)

    total_ids = workers * per_worker
    print(f"Threads : {total_ids/thread_time:,.0f} ids/sec ({total_ids} ids / {thread_time:.3f}s)")
    print(f"Processes: {total_ids/process_time:,.0f} ids/sec ({total_ids} ids / {process_time:.3f}s)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Concurrency benchmark for pyxid")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--per-worker", type=int, default=50_000)
    args = parser.parse_args()
    benchmark(args.workers, args.per_worker)
