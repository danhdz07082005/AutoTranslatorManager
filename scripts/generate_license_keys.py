"""
CLI Utility to generate batch One-Time License Keys for Google Sheets (Option A).

Usage:
    python scripts/generate_license_keys.py --count 100 --output license_keys.csv
"""

from __future__ import annotations

import argparse
import csv
import os
import secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from atm.services.license_service import (
    LICENSE_SHARED_SECRET,
    _ALPHABET,
    compute_key_checksum,
)


def generate_single_key(secret: str = LICENSE_SHARED_SECRET) -> str:
    """Generate one cryptographically random key `ATM-XXXX-XXXX-XXXX-CCCC`."""
    groups = ["".join(secrets.choice(_ALPHABET) for _ in range(4)) for _ in range(3)]
    body = f"ATM-{groups[0]}-{groups[1]}-{groups[2]}"
    chk = compute_key_checksum(body, secret=secret)
    return f"{body}-{chk}"


def generate_batch(count: int, secret: str = LICENSE_SHARED_SECRET) -> list[str]:
    keys: set[str] = set()
    while len(keys) < count:
        keys.add(generate_single_key(secret=secret))
    return sorted(keys)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate ATM Pro one-time license keys for Google Sheets.")
    parser.add_argument("--count", type=int, default=50, help="Number of keys to generate (default: 50)")
    parser.add_argument("--output", type=str, default="license_keys.csv", help="Output CSV path")
    args = parser.parse_args()

    keys = generate_batch(max(1, args.count))
    with open(args.output, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["license_key", "status", "machine_id", "activated_at", "note"])
        for k in keys:
            writer.writerow([k, "UNUSED", "", "", ""])

    print(f"[OK] Generated {len(keys)} one-time keys -> {os.path.abspath(args.output)}")
    print("Preview (first 5 keys):")
    for sample in keys[:5]:
        print(f"  {sample}")


if __name__ == "__main__":
    main()
