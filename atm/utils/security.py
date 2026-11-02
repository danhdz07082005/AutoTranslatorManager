import os
import re
from typing import Optional
from urllib.parse import urlparse

SAFE_ID_REGEX = re.compile(r'^[a-zA-Z0-9_\-]+$')

BLOCKED_SSRF_HOSTS = {
    "169.254.169.254",
    "metadata.google.internal",
    "100.100.100.200",
}

def is_valid_id(identifier: Optional[str]) -> bool:
    """
    Validate that an identifier (e.g. game_id, job_id) contains only
    alphanumeric characters, dashes, and underscores without whitespace or newlines.
    Prevents path traversal and directory injection attacks.
    """
    if not identifier or not isinstance(identifier, str):
        return False
    return bool(SAFE_ID_REGEX.fullmatch(identifier))

def is_safe_path(base_dir: str, target_path: str) -> bool:
    """
    Prevent path traversal by verifying target_path resolves strictly within base_dir.
    """
    if not base_dir or not target_path or not isinstance(base_dir, str) or not isinstance(target_path, str):
        return False
    if not base_dir.strip() or not target_path.strip():
        return False
    try:
        real_base = os.path.realpath(base_dir)
        real_target = os.path.realpath(target_path)
        return os.path.commonpath([real_base]) == os.path.commonpath([real_base, real_target])
    except Exception:
        return False

def validate_llm_base_url(url: Optional[str]) -> str:
    """
    Validate custom LLM base URL against non-HTTP schemes and cloud metadata SSRF.
    Raises ValueError if the URL is invalid or unsafe.
    """
    if not url:
        return ""
    if not isinstance(url, str):
        raise ValueError("Invalid base_url type")
    cleaned = url.strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError(f"Unsafe URL scheme '{parsed.scheme}'. Only http and https are allowed.")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("Invalid URL: missing hostname.")
    if host in BLOCKED_SSRF_HOSTS or host.startswith("169.254."):
        raise ValueError(f"Blocked SSRF target host: {host}")
    return cleaned

