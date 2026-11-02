"""
Automated Baseline Measurement Script for ATM V4 Refactor.
Collects hardware specs, database write latency & lock frequency, test suite performance,
and sequential translation throughput. Outputs baseline.json.
"""

import os
import sys
import time
import json
import platform
import subprocess
import psutil
from typing import Dict, Any

# Ensure project root is in sys.path
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from atm.storage.repositories.sqlite_game_lines import SQLiteGameLinesRepository

def get_hardware_info() -> Dict[str, Any]:
    cpu_name = platform.processor() or platform.machine()
    logical_cores = psutil.cpu_count(logical=True)
    physical_cores = psutil.cpu_count(logical=False)
    total_ram = round(psutil.virtual_memory().total / (1024**3), 2)
    os_name = f"{platform.system()} {platform.release()} ({platform.version()})"
    
    # Check media type on Windows
    disk_type = "SSD/NVMe"
    try:
        res = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", "Get-PhysicalDisk | Select-Object -ExpandProperty MediaType"],
            stderr=subprocess.DEVNULL,
            text=True
        )
        if "HDD" in res and "SSD" not in res:
            disk_type = "HDD"
    except Exception:
        pass

    return {
        "os": os_name,
        "cpu": f"{cpu_name} ({physical_cores}P / {logical_cores}L cores)",
        "ram_gb": total_ram,
        "disk_type": disk_type,
        "python_version": sys.version.split()[0]
    }

def measure_sqlite_baseline(iterations: int = 100) -> Dict[str, Any]:
    test_db = os.path.join(PROJECT_ROOT, "data", "test_baseline_lines.db")
    os.makedirs(os.path.dirname(test_db), exist_ok=True)
    if os.path.exists(test_db):
        try: os.remove(test_db)
        except OSError: pass

    repo = SQLiteGameLinesRepository(test_db)
    latencies = []
    lock_count = 0

    for i in range(iterations):
        t0 = time.perf_counter()
        try:
            repo.insert_or_ignore(
                game_id="baseline_game",
                original=f"Original dialogue line {i}",
                translated=f"Translated dialogue line {i}",
                source_file="baseline_scene.json"
            )
            latencies.append((time.perf_counter() - t0) * 1000)
        except Exception as e:
            if "locked" in str(e).lower():
                lock_count += 1
            else:
                raise

    # Cleanup
    try:
        if os.path.exists(test_db): os.remove(test_db)
        for ext in ("-wal", "-shm"):
            if os.path.exists(test_db + ext): os.remove(test_db + ext)
    except OSError:
        pass

    latencies.sort()
    avg_latency = sum(latencies) / len(latencies) if latencies else 0.0
    p95_index = int(len(latencies) * 0.95)
    p95_latency = latencies[p95_index] if latencies else 0.0

    return {
        "iterations": iterations,
        "lock_count": lock_count,
        "avg_write_latency_ms": round(avg_latency, 2),
        "p95_write_latency_ms": round(p95_latency, 2),
        "total_time_ms": round(sum(latencies), 2)
    }

def measure_sequential_translation_baseline(chunks: int = 10, lines_per_chunk: int = 25, mock_latency_per_chunk: float = 0.5) -> Dict[str, Any]:
    """
    Simulates current sequential chunk loop in LLMTranslator._do_translate_batch
    under realistic single-thread blocking execution.
    """
    total_lines = chunks * lines_per_chunk
    t0 = time.perf_counter()
    for _ in range(chunks):
        time.sleep(mock_latency_per_chunk)
    elapsed = time.perf_counter() - t0

    lines_per_min = (total_lines / elapsed) * 60 if elapsed > 0 else 0.0
    return {
        "mode": "sequential_blocking",
        "simulated_chunks": chunks,
        "lines_per_chunk": lines_per_chunk,
        "total_lines": total_lines,
        "simulated_api_delay_per_chunk_sec": mock_latency_per_chunk,
        "wall_time_sec": round(elapsed, 2),
        "throughput_lines_per_min": round(lines_per_min, 1)
    }

def measure_pytest_baseline() -> Dict[str, Any]:
    print("[Baseline] Running automated test suite via pytest...")
    t0 = time.perf_counter()
    res = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/", "-q"],
        cwd=PROJECT_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True
    )
    wall_time = time.perf_counter() - t0
    output = res.stdout.strip()
    
    import re
    passed_m = re.search(r"(\d+)\s+passed", output)
    failed_m = re.search(r"(\d+)\s+failed", output)
    time_m = re.search(r"in\s+([\d\.]+)s", output)
    
    passed = int(passed_m.group(1)) if passed_m else 0
    failed = int(failed_m.group(1)) if failed_m else 0
    runtime = float(time_m.group(1)) if time_m else round(wall_time, 2)
    
    return {
        "total_collected": passed + failed,
        "passed": passed,
        "failed": failed,
        "baseline_runtime_sec": runtime,
        "exit_code": res.returncode
    }

def main():
    from datetime import datetime, timezone
    print("[Baseline] Collecting hardware and system specs...")
    hw = get_hardware_info()

    print("[Baseline] Measuring SQLite write latency baseline...")
    sqlite_bench = measure_sqlite_baseline(iterations=100)

    print("[Baseline] Measuring Sequential Translation baseline...")
    trans_bench = measure_sequential_translation_baseline()

    test_bench = measure_pytest_baseline()

    baseline_data = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "hardware": hw,
        "tests": test_bench,
        "database": sqlite_bench,
        "translation_engine": trans_bench,
        "memory_rss_mb": round(psutil.Process().memory_info().rss / (1024 * 1024), 2)
    }

    bench_dir = os.path.join(PROJECT_ROOT, "docs", "benchmarks")
    os.makedirs(bench_dir, exist_ok=True)
    out_file = os.path.join(bench_dir, "baseline.json")
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(baseline_data, f, indent=2, ensure_ascii=False)

    print(f"[Baseline] Successfully generated baseline.json at {out_file}")
    print(json.dumps(baseline_data, indent=2))

if __name__ == "__main__":
    main()
