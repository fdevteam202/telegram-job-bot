"""Mini Telegram bot: long-polling front-end for the job queue.

Commands:
    /ping    -> replies "pong" with a timestamp, immediately
    /status  -> replies with job counts per status from SQLite
    <text>   -> saves the message as a pending job and replies with its id

Security:
    - TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_CHAT_ID are read from a
      local .env file (see .env.example). Never hardcode the token here
      and never paste it into chat/logs.
    - Only messages from TELEGRAM_ALLOWED_CHAT_ID are processed. If it
      is not configured yet, the chat_id of incoming messages is printed
      to the console so you can fill it into .env, and nothing else runs.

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


def telegram_api(token: str, method: str, params: dict, timeout: int = 35) -> dict:
    """Call one Telegram Bot API method and return the parsed JSON."""
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(params).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def send_message(token: str, chat_id: int, text: str) -> None:
    telegram_api(token, "sendMessage", {"chat_id": chat_id, "text": text})


def handle_message(token: str, chat_id: int, text: str) -> None:
    """Handle one message from the allowed chat."""
    command = text.strip().split(maxsplit=1)[0].lower() if text.strip() else ""
    command = command.split("@", 1)[0]  # tolerate /ping@YourBot

    if command == "/ping":
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        send_message(token, chat_id, f"pong\n{timestamp}")
    elif command in ("/status", "/stats"):
        counts = db.status_counts()
        total = sum(counts.values())
        finished = counts["done"] + counts["failed"]
        rate = f"{counts['done'] / finished:.0%}" if finished else "—"
        lines = [
            "📊 Thống kê job:",
            f"- Tổng: {total}",
            f"- pending: {counts['pending']}",
            f"- processing: {counts['processing']}",
            f"- done: {counts['done']}",
            f"- failed: {counts['failed']}",
            f"- Tỉ lệ thành công: {rate}",
        ]
        recent = db.recent_jobs(1)
        if recent:
            lines.append(
                f"- Job gần nhất: #{recent[0]['id']} ({recent[0]['status']})"
            )
        send_message(token, chat_id, "\n".join(lines))
    elif command == "/jobs":
        recent = db.recent_jobs(5)
        if not recent:
            send_message(token, chat_id, "Chưa có job nào. Gửi một tin nhắn thường để tạo job đầu tiên.")
        else:
            lines = ["🗂 Job gần nhất:"]
            for job in recent:
                preview = job["text"].replace("\n", " ")[:60]
                lines.append(f"#{job['id']} [{job['status']}] {preview}")
            send_message(token, chat_id, "\n".join(lines))
    elif command in ("/start", "/help"):
        send_message(
            token,
            chat_id,
            "Bot quản lý task cá nhân.\n"
            "/ping — kiểm tra bot còn sống\n"
            "/status hoặc /stats — thống kê job\n"
            "/jobs — 5 job gần nhất\n"
            "/help — danh sách lệnh\n"
            "Gửi một tin nhắn thường để tạo job mới, worker sẽ xử lý và trả kết quả.",
        )
    elif command.startswith("/"):
        send_message(token, chat_id, f"Lệnh không hỗ trợ: {command}\nGõ /help để xem lệnh.")
    else:
        job_id = db.add_job(chat_id, text)
        send_message(token, chat_id, f"✅ Đã nhận job #{job_id} (pending). Worker sẽ xử lý sớm.")
        print(f"[bot] job #{job_id} created from chat {chat_id}", flush=True)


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

    allowed_raw = os.environ.get("TELEGRAM_ALLOWED_CHAT_ID", "").strip()
    allowed_chat_id: int | None = None
    if allowed_raw:
        try:
            allowed_chat_id = int(allowed_raw)
        except ValueError:
            print(
                f"TELEGRAM_ALLOWED_CHAT_ID không phải số nguyên: {allowed_raw!r}",
                file=sys.stderr,
            )
            return 1
    else:
        print(
            "[bot] TELEGRAM_ALLOWED_CHAT_ID chưa cấu hình: "
            "chat_id của tin nhắn đến sẽ được in ra console, chưa xử lý lệnh/job.",
            flush=True,
        )

    db.init_db()
    print("[bot] long-polling getUpdates... (Ctrl+C để dừng)", flush=True)

    offset: int | None = None
    while True:
        try:
            params: dict = {"timeout": 30, "allowed_updates": ["message"]}
            if offset is not None:
                params["offset"] = offset
            payload = telegram_api(token, "getUpdates", params, timeout=40)
            if not payload.get("ok"):
                print(f"[bot] getUpdates not ok: {payload.get('description')}", flush=True)
                time.sleep(3)
                continue

            for update in payload.get("result", []):
                offset = int(update["update_id"]) + 1
                message = update.get("message") or {}
                chat = message.get("chat") or {}
                chat_id = chat.get("id")
                text = message.get("text")
                if chat_id is None or not isinstance(text, str):
                    continue

                if allowed_chat_id is None:
                    print(
                        f"[bot] chat_id={chat_id} — điền số này vào "
                        "TELEGRAM_ALLOWED_CHAT_ID trong .env rồi chạy lại bot.py",
                        flush=True,
                    )
                    continue
                if int(chat_id) != allowed_chat_id:
                    print(f"[bot] bỏ qua tin từ chat lạ: {chat_id}", flush=True)
                    continue

                handle_message(token, int(chat_id), text)

        except KeyboardInterrupt:
            print("\n[bot] đã dừng.", flush=True)
            return 0
        except urllib.error.HTTPError as exc:
            # 401/404 usually means a wrong/revoked token; 409 means another
            # instance is polling the same bot. Never print the token/URL.
            print(f"[bot] Telegram HTTP {exc.code}: {exc.reason}", flush=True)
            time.sleep(5)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            print(f"[bot] lỗi mạng/parse: {exc!r} — thử lại sau 3s", flush=True)
            time.sleep(3)


if __name__ == "__main__":
    raise SystemExit(main())
