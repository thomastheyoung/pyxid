"""Simple throughput benchmark suite for pyxid."""

import argparse
import statistics
import time
import uuid

import pyxid


def _time_fn(fn, iterations: int) -> float:
    start = time.perf_counter()
    for _ in range(iterations):
        fn()
    return time.perf_counter() - start


def benchmark(iterations: int) -> None:
    xid_times = [_time_fn(pyxid.new, iterations) for _ in range(5)]
    uuid_times = [_time_fn(uuid.uuid4, iterations) for _ in range(5)]

    xid_rate = [iterations / t for t in xid_times]
    uuid_rate = [iterations / t for t in uuid_times]

    print(f"pyxid.new()   : {statistics.mean(xid_rate):,.0f} ids/sec (± {statistics.pstdev(xid_rate):,.0f})")
    print(f"uuid.uuid4()  : {statistics.mean(uuid_rate):,.0f} ids/sec (± {statistics.pstdev(uuid_rate):,.0f})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Benchmark pyxid throughput versus uuid")
    parser.add_argument("--iterations", type=int, default=100_000)
    args = parser.parse_args()
    benchmark(args.iterations)
