#!/usr/bin/env python3.11
"""Multi-connection accelerated downloader for H3 workbench source assets.

Downloads a ModelScope file with N parallel HTTP Range connections,
writing chunks directly into a preallocated file. Chunk completion is
tracked in a JSON state file so interrupted runs resume without redoing
finished chunks. When every chunk is done, the file is renamed to the
final destination expected by h3-workbench (which validates by exact
byte size and will then skip its own download step).

Usage:
  python fast_download.py <url> <final_destination> <expected_size> [workers] [chunk_mb]
"""

import json
import os
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.request import Request, urlopen

USER_AGENT = "minimax-h3-edge-workbench/0.1"
MAX_RETRIES = 8


def fetch_range(url: str, start: int, end: int, timeout: float = 90.0) -> bytes:
    req = Request(url, headers={
        "Accept-Encoding": "identity",
        "User-Agent": USER_AGENT,
        "Range": f"bytes={start}-{end}",
    })
    last_err: Exception | None = None
    for attempt in range(MAX_RETRIES):
        try:
            with urlopen(req, timeout=timeout) as resp:  # noqa: S310
                status = getattr(resp, "status", resp.getcode())
                if status != 206:
                    raise RuntimeError(f"Expected HTTP 206, got {status}")
                data = resp.read()
                if len(data) != end - start + 1:
                    raise RuntimeError(f"Short read: {len(data)} != {end - start + 1}")
                return data
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            time.sleep(min(2 ** attempt, 30))
    raise RuntimeError(f"Chunk {start}-{end} failed after {MAX_RETRIES} retries: {last_err}")


def main() -> int:
    url, dest_arg, size_arg = sys.argv[1], sys.argv[2], int(sys.argv[3])
    workers = int(sys.argv[4]) if len(sys.argv) > 4 else 16
    chunk_size = int(sys.argv[5]) * 1024 * 1024 if len(sys.argv) > 5 else 64 * 1024 * 1024

    dest = Path(dest_arg).resolve()
    state_path = Path(str(dest) + ".fast.state.json")
    tmp_path = Path(str(dest) + ".fast.part")

    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size == size_arg:
        print(f"ALREADY_COMPLETE {dest}")
        return 0

    chunks = []
    for start in range(0, size_arg, chunk_size):
        chunks.append((start, min(start + chunk_size, size_arg) - 1))

    done: set[int] = set()
    if state_path.is_file():
        try:
            done = set(json.loads(state_path.read_text())["done"])
        except Exception:  # noqa: BLE001
            done = set()

    # Preallocate target file once.
    if not tmp_path.is_file() or tmp_path.stat().st_size != size_arg:
        with open(tmp_path, "wb") as f:
            f.truncate(size_arg)

    pending = [i for i, _ in enumerate(chunks) if i not in done]
    total_bytes = sum(e - s + 1 for s, e in chunks)
    done_bytes = sum(chunks[i][1] - chunks[i][0] + 1 for i in done)
    print(f"START url={url[:80]}... total={total_bytes / 1e9:.2f}GB "
          f"chunks={len(chunks)} done={len(done)} pending={len(pending)} workers={workers}")

    lock_file = open(tmp_path, "r+b")  # noqa: SIM115 - shared handle, closed at end
    state_lock = __import__("threading").Lock()
    started = time.monotonic()
    errors: list[str] = []

    def work(idx: int) -> None:
        if errors:
            return
        start, end = chunks[idx]
        data = fetch_range(url, start, end)
        with state_lock:
            lock_file.seek(start)
            lock_file.write(data)
        done.add(idx)
        with state_lock:
            state_path.write_text(json.dumps({"done": sorted(done)}))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(work, i): i for i in pending}
        last_report = time.monotonic()
        last_bytes = done_bytes
        for fut in as_completed(futures):
            try:
                fut.result()
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
                print(f"CHUNK_FAIL: {exc}", flush=True)
            now = time.monotonic()
            if now - last_report >= 10 and not errors:
                cur = sum(chunks[i][1] - chunks[i][0] + 1 for i in done)
                speed = (cur - last_bytes) / (now - last_report) / 1e6
                eta = (total_bytes - cur) / max(speed * 1e6, 1) / 60
                print(f"PROGRESS {cur / 1e9:.2f}/{total_bytes / 1e9:.2f}GB "
                      f"speed={speed:.1f}MB/s eta={eta:.0f}min", flush=True)
                last_report, last_bytes = now, cur
            if errors:
                break

    lock_file.close()
    if errors:
        print(f"FAILED with {len(errors)} errors; state saved, rerun to resume")
        return 1

    # Final integrity check: exact size.
    actual = tmp_path.stat().st_size
    if actual != size_arg:
        print(f"SIZE_MISMATCH {actual} != {size_arg}")
        return 1
    os.replace(tmp_path, dest)
    state_path.unlink(missing_ok=True)
    elapsed = time.monotonic() - started
    print(f"DONE {dest} in {elapsed / 60:.1f}min avg={total_bytes / elapsed / 1e6:.1f}MB/s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
