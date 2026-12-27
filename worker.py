"""Job-queue worker: polls SQLite, processes pending jobs, replies.

Every 10-15 seconds it checks SQLite for a pending job. When the queue
is empty it just sleeps again — no Telegram/API/LLM call is made, so an
idle worker costs nothing. When a job appears it is marked 'processing',
handled by process_job(), saved as 'done' (or 'failed'), and the result
is sent back to the originating chat via sendMessage.

To plug in a real API/LLM later, replace the body of process_job() —
everything else (queue, statuses, delivery) stays the same.

Standard library only: urllib, json, os, time.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

import db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_POLL_SECONDS = 12


def load_env(path: str | None = None) -> None:
    """Load KEY=VALUE lines from .env into os.environ (no override)."""
    path = path or os.path.join(BASE_DIR, ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


def send_message(token: str, chat_id: int, text: str) -> None:
    """Send one Telegram message (Bot API sendMessage)."""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not payload.get("ok"):
        raise RuntimeError(f"sendMessage not ok: {payload.get('description')}")


def process_job(text: str) -> str:
    """Process one job's text and return the result to send back.

    Sample implementation: echo + length statistics. Replace this body
    with a real API/LLM call later; keep the signature (text -> str).
    """
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    return (
        f"Echo: {text}\n"
        f"Độ dài: {len(text)} ký tự, {len(text.split())} từ\n"
        f"Xử lý lúc: {timestamp}"
    )


def poll_seconds() -> int:
    raw = os.environ.get("WORKER_POLL_SECONDS", "").strip()
    try:
        value = int(raw) if raw else DEFAULT_POLL_SECONDS
    except ValueError:
        value = DEFAULT_POLL_SECONDS
    return max(10, min(15, value))  # keep the idle poll within 10-15s


def main() -> int:
    load_env()
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print(
            "Thiếu TELEGRAM_BOT_TOKEN.\n"
            "Chạy: cp .env.example .env  rồi điền token mới từ @BotFather vào .env",
            file=sys.stderr,
        )
        return 1

    interval = poll_seconds()
    db.init_db()
    print(f"[worker] polling SQLite mỗi {interval}s... (Ctrl+C để dừng)", flush=True)

    while True:
        try:
            job = db.claim_next_pending()
            if job is None:
                time.sleep(interval)  # idle: no API/LLM call, zero cost
                continue

            job_id, chat_id, text = job["id"], job["chat_id"], job["text"]
            print(f"[worker] processing job #{job_id}", flush=True)
            try:
                result = process_job(text)
            except Exception as exc:  # keep the worker alive on a bad job
                error = f"Job #{job_id} thất bại: {exc!r}"
                db.finish_job(job_id, "failed", error)
                print(f"[worker] {error}", flush=True)
                try:
                    send_message(token, chat_id, f"❌ {error}")
                except Exception as send_exc:
                    print(f"[worker] gửi lỗi job #{job_id} thất bại: {send_exc!r}", flush=True)
                continue

            db.finish_job(job_id, "done", result)
            print(f"[worker] job #{job_id} done", flush=True)
            try:
                send_message(token, chat_id, f"✅ Job #{job_id} hoàn thành\n\n{result}")
            except (urllib.error.URLError, RuntimeError, json.JSONDecodeError) as exc:
                # The result is already saved as 'done' in SQLite; only
                # the Telegram delivery failed, so just log it.
                print(f"[worker] gửi kết quả job #{job_id} thất bại: {exc!r}", flush=True)

        except KeyboardInterrupt:
            print("\n[worker] đã dừng.", flush=True)
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
