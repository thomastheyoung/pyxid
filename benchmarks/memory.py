"""Memory profiling helper for pyxid ID generation."""

import argparse
import tracemalloc

import pyxid


def profile(count: int) -> None:
    tracemalloc.start()
    before = tracemalloc.take_snapshot()
    ids = [pyxid.new() for _ in range(count)]
    after = tracemalloc.take_snapshot()
    stats = after.compare_to(before, "filename")

    total_bytes = sum(stat.size_diff for stat in stats)
    per_id = total_bytes / count if count else 0

    print(f"Allocated approx. {total_bytes/1024:.1f} KiB for {count} IDs (~{per_id:.1f} bytes/id)")
    top = stats[:5]
    for stat in top:
        print(stat)

    # keep ids alive to avoid GC removing them before reporting
    if not ids:
        print("No IDs generated")


def main() -> None:
    parser = argparse.ArgumentParser(description="Profile memory usage of pyxid.new()")
    parser.add_argument("--count", type=int, default=100_000)
    args = parser.parse_args()
    profile(args.count)


if __name__ == "__main__":
    main()
