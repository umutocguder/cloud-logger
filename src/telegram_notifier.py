# Created by 11Hopem
# Copyright (c) 2026 11Hopem. All rights reserved.
# Licensed under the MIT License.

"""Secure Telegram notification client backed by environment variables or macOS Keychain.

Credentials are never stored in source code or repository files.
Long replies are automatically split along line boundaries to respect Telegram's 4096-char limit.
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import List, Optional

KEYCHAIN_SERVICE_TOKEN = "11hopem-telegram-bot-token"
KEYCHAIN_SERVICE_CHAT_ID = "11hopem-telegram-chat-id"
TELEGRAM_API_BASE = "https://api.telegram.org"
MAX_CHUNK_CHARS = 3800


@dataclass(frozen=True)
class TelegramCredentials:
    bot_token: str
    chat_id: str


def _read_keychain_secret(service: str) -> Optional[str]:
    """Read a generic password from macOS Keychain without printing it."""
    try:
        proc = subprocess.run(
            ["security", "find-generic-password", "-s", service, "-w"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def load_telegram_credentials() -> Optional[TelegramCredentials]:
    """Load Telegram bot token and authorized chat_id from env vars or macOS Keychain."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip() or _read_keychain_secret(KEYCHAIN_SERVICE_TOKEN)
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip() or _read_keychain_secret(KEYCHAIN_SERVICE_CHAT_ID)
    if not token or not chat_id:
        return None
    return TelegramCredentials(bot_token=token, chat_id=chat_id)


def split_telegram_message(text: str, max_chars: int = MAX_CHUNK_CHARS) -> List[str]:
    """Split a long Telegram message on newline boundaries without truncating content."""
    if len(text) <= max_chars:
        return [text]

    chunks: List[str] = []
    current: List[str] = []
    current_len = 0

    for line in text.splitlines(keepends=True):
        if len(line) > max_chars:
            if current:
                chunks.append("".join(current).rstrip())
                current, current_len = [], 0
            for idx in range(0, len(line), max_chars):
                chunks.append(line[idx : idx + max_chars].rstrip())
            continue

        if current_len + len(line) > max_chars and current:
            chunks.append("".join(current).rstrip())
            current, current_len = [], 0

        current.append(line)
        current_len += len(line)

    if current:
        chunks.append("".join(current).rstrip())

    return [c for c in chunks if c]


def _post_single_message(
    text: str,
    creds: TelegramCredentials,
    parse_mode: str = "HTML",
    disable_web_page_preview: bool = True,
    timeout: int = 12,
) -> bool:
    url = f"{TELEGRAM_API_BASE}/bot{creds.bot_token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": creds.chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": disable_web_page_preview,
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "cloud-logger-telegram/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return 200 <= res.status < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False


def send_telegram_message(
    text: str,
    credentials: Optional[TelegramCredentials] = None,
    parse_mode: str = "HTML",
    disable_web_page_preview: bool = True,
    timeout: int = 12,
) -> bool:
    """Send a Telegram message (splitting into multiple messages if needed). Never raises."""
    creds = credentials or load_telegram_credentials()
    if not creds:
        return False

    chunks = split_telegram_message(text)
    all_ok = True
    for chunk in chunks:
        if not _post_single_message(chunk, creds, parse_mode=parse_mode, disable_web_page_preview=disable_web_page_preview, timeout=timeout):
            all_ok = False
    return all_ok
