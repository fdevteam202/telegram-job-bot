#!/usr/bin/env python3
"""Trial deployment of telegram-job-bot on Muse's machine.

This runner is ONLY for running inside Muse. It does not read a token
from .env and never sees the real bot token: the token lives in Muse's
Secure Vault as the `custom.telegram` connection, and this script calls
api.telegram.org through an `hsurr:` surrogate that Muse swaps for the
real token on approved requests.

For your own machine/VPS, ignore this file and run bot.py + worker.py
with a local .env instead (see README.md).

Allowed chat: deploy_config.json next to this file, e.g.
    {"allowed_chat_id": 123456789}
While it is null, the bot only replies with the sender's chat_id so the
owner can confirm it in Muse; no commands/jobs are processed.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import (  # noqa: E402
    DynamicCredentialError,
    dynamic_credential_entry,
    ensure_allowed_url,
    read_json_response,
)

import bot  # noqa: E402
import db  # noqa: E402
import worker  # noqa: E402

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "deploy_config.json")
CONNECTION = "custom.telegram"
API_HOST = "api.telegram.org"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RuntimeError("redirect refused on authenticated request")


def api_call(method: str, payload: dict | None = None, timeout: int = 40) -> object:
    """Call a Telegram Bot API method through the credential surrogate."""
    ensure_allowed_url(f"https://{API_HOST}/botx/{method}", [API_HOST])
    entry = dynamic_credential_entry(CONNECTION)
    surrogate = str(entry["surrogate"]).strip()
    if not surrogate.startswith("hsurr:"):
        raise DynamicCredentialError("authd returned a non-surrogate value")
    # Do NOT URL-quote the surrogate: quoting encodes the colon in
    # "hsurr:..." as %3A, the credential swap then does not recognise
    # it, and Telegram returns 404 (verified 2026-12-24: quoted -> 404,
    # unquoted -> 200). url_with_surrogate_path_segment() quotes, so the
    # URL is built directly here.
    url = f"https://{API_HOST}/bot{surrogate}/{method}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload or {}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.build_opener(_NoRedirect).open(
        request, timeout=timeout
    ) as response:
        data = read_json_response(response)
    if not data.get("ok"):
        raise RuntimeError(f"{method} failed: {data.get('description', 'unknown error')}")
    return data.get("result")


def send_message(chat_id: int, text: str, reply_markup: dict | None = None) -> object:
    payload: dict = {"chat_id": chat_id, "text": text}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return api_call("sendMessage", payload, timeout=20)


def chunk_text(text: str, size: int = 3500) -> list[str]:
    """Split long digests under Telegram's 4096-char message limit."""
    chunks, rest = [], text.strip()
    while len(rest) > size:
        cut = rest.rfind("\n", 0, size)
        if cut < size // 2:
            cut = size
        chunks.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        chunks.append(rest)
    return chunks or ["(trống)"]


def send_long(chat_id: int, text: str) -> None:
    for chunk in chunk_text(text):
        send_message(chat_id, chunk)


def menu_markup() -> dict:
    return {"inline_keyboard": [
        [{"text": "📰 Tin mới nhất", "callback_data": "latest"}],
        [{"text": "🗂 Lịch sử tin", "callback_data": "hist:0"}],
    ]}


MENU_TEXT = (
    "🎬 Bot bản tin AI video & AI UGC\n\n"
    "Mỗi ngày 18:00 (giờ Việt Nam) bot tự gửi bản tin mới.\n"
    "Lệnh: /menu · /latest · /history"
)

PAGE_SIZE = 5


def history_view(page: int) -> tuple[str, dict]:
    """(text, inline keyboard) for one /history page, newest first."""
    total = db.count_news()
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    rows = db.list_news(PAGE_SIZE, page * PAGE_SIZE)
    text = f"🗂 Lịch sử bản tin — tổng {total} tin · trang {page + 1}/{pages}\nBấm một tin để xem lại:"
    keyboard = []
    for row in rows:
        date = str(row["created_at"])[:10]
        title = str(row["title"]).replace("\n", " ")[:48]
        keyboard.append([{"text": f"#{row['id']} · {date} · {title}",
                          "callback_data": f"news:{row['id']}"}])
    nav = []
    if page > 0:
        nav.append({"text": "⬅️ Trước", "callback_data": f"hist:{page - 1}"})
    if page < pages - 1:
        nav.append({"text": "Sau ➡️", "callback_data": f"hist:{page + 1}"})
    if nav:
        keyboard.append(nav)
    keyboard.append([{"text": "🏠 Menu", "callback_data": "menu"}])
    return text, {"inline_keyboard": keyboard}


def show_news(chat_id: int, news: dict | None) -> None:
    if not news:
        send_message(chat_id, "Chưa có bản tin nào. Bản đầu tiên gửi lúc 18:00.",
                     menu_markup())
        return
    send_long(chat_id, str(news["body"]))
    send_message(chat_id, "— Hết bản tin —", menu_markup())


def handle_command(chat_id: int, text: str) -> None:
    """Only 3 commands: /menu, /latest, /history (/start = /menu)."""
    cmd = text.strip().split()[0].lower().split("@")[0] if text.strip() else ""
    if cmd in ("/menu", "/start"):
        send_message(chat_id, MENU_TEXT, menu_markup())
    elif cmd == "/latest":
        show_news(chat_id, db.latest_news())
    elif cmd == "/history":
        text_out, markup = history_view(0)
        send_message(chat_id, text_out, markup)
    else:
        send_message(chat_id, "Bot chỉ có 3 lệnh: /menu · /latest · /history",
                     menu_markup())


def handle_callback(callback: dict, allowed: int) -> None:
    """Inline buttons. Navigation edits the same message (no clutter);
    opening a digest deletes the list message first."""
    data = str(callback.get("data") or "")
    message = callback.get("message") or {}
    chat_id = int((message.get("chat") or {}).get("id") or 0)
    message_id = message.get("message_id")
    try:
        api_call("answerCallbackQuery", {"callback_query_id": callback.get("id")},
                 timeout=15)
    except Exception:
        pass
    if chat_id != allowed:
        return

    def edit(text: str, markup: dict) -> None:
        try:
            api_call("editMessageText",
                     {"chat_id": chat_id, "message_id": message_id,
                      "text": text, "reply_markup": markup}, timeout=20)
        except Exception:  # message too old / unchanged: send fresh
            send_message(chat_id, text, markup)

    if data == "menu":
        edit(MENU_TEXT, menu_markup())
    elif data == "latest":
        show_news(chat_id, db.latest_news())
    elif data.startswith("hist:"):
        try:
            page = int(data.split(":", 1)[1])
        except ValueError:
            page = 0
        text_out, markup = history_view(page)
        edit(text_out, markup)
    elif data.startswith("news:"):
        try:
            news = db.get_news(int(data.split(":", 1)[1]))
        except ValueError:
            news = None
        try:
            api_call("deleteMessage",
                     {"chat_id": chat_id, "message_id": message_id}, timeout=15)
        except Exception:
            pass
        show_news(chat_id, news)


def load_config() -> dict:
    try:
        with open(CONFIG_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(config: dict) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump(config, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def allowed_chat_id() -> int | None:
    """Re-read each time so confirming the ID needs no restart."""
    value = load_config().get("allowed_chat_id")
    try:
        return int(value) if value is not None else None
    except (ValueError, TypeError):
        return None


def channels() -> list[dict]:
    """Channels/groups the bot was added to (recorded from updates)."""
    rows = load_config().get("channels") or []
    return [r for r in rows if isinstance(r, dict) and r.get("id")]


def record_channel(chat: dict, status: str) -> None:
    """Remember a channel/group the bot joined; forget it when removed."""
    chat_id = chat.get("id")
    chat_type = chat.get("type")
    if chat_id is None or chat_type not in ("channel", "group", "supergroup"):
        return
    config = load_config()
    rows = [r for r in (config.get("channels") or [])
            if isinstance(r, dict) and r.get("id") != chat_id]
    if status in ("administrator", "member", "creator"):
        rows.append({
            "id": int(chat_id),
            "type": chat_type,
            "title": chat.get("title"),
            "username": chat.get("username"),
            "status": status,
        })
        print(f"[deploy] channel recorded: {chat.get('title')!r} "
              f"@{chat.get('username')} id={chat_id} status={status}", flush=True)
    else:
        print(f"[deploy] channel removed: id={chat_id} status={status}", flush=True)
    config["channels"] = rows
    save_config(config)


def worker_loop() -> None:
    """Same queue behaviour as worker.py, sending via the surrogate."""
    while True:
        try:
            job = db.claim_next_pending()
            if job is None:
                time.sleep(12)  # idle: no API/LLM call
                continue
            job_id, chat_id, text = job["id"], job["chat_id"], job["text"]
            print(f"[deploy-worker] processing job #{job_id}", flush=True)
            try:
                result = worker.process_job(text)
            except Exception as exc:
                error = f"Job #{job_id} thất bại: {exc!r}"
                db.finish_job(job_id, "failed", error)
                send_message(chat_id, f"❌ {error}")
                continue
            db.finish_job(job_id, "done", result)
            send_message(chat_id, f"✅ Job #{job_id} hoàn thành\n\n{result}")
            print(f"[deploy-worker] job #{job_id} done", flush=True)
        except Exception as exc:  # keep the trial worker alive
            print(f"[deploy-worker] error: {exc!r}", flush=True)
            time.sleep(5)


def main() -> int:
    # bot.handle_message sends through bot.send_message(token, chat_id, text);
    # route it through the surrogate and ignore the token argument.
    bot.send_message = lambda _token, chat_id, text: send_message(chat_id, text)

    db.init_db()
    me = api_call("getMe", timeout=20)
    username = me.get("username") if isinstance(me, dict) else None
    print(f"[deploy] verified bot: @{username}", flush=True)
    print(f"[deploy] allowed_chat_id={allowed_chat_id()}", flush=True)

    print("[deploy] news bot: /menu /latest /history", flush=True)
    print("[deploy] long-polling getUpdates... (Ctrl+C để dừng)", flush=True)

    offset: int | None = None
    while True:
        try:
            params: dict = {"timeout": 30,
                            "allowed_updates": ["message", "callback_query",
                                                "my_chat_member", "channel_post"]}
            if offset is not None:
                params["offset"] = offset
            updates = api_call("getUpdates", params, timeout=40) or []
            for update in updates:
                offset = int(update["update_id"]) + 1
                allowed_now = allowed_chat_id()
                if update.get("my_chat_member"):
                    member = update["my_chat_member"]
                    status = ((member.get("new_chat_member") or {})
                              .get("status") or "")
                    record_channel(member.get("chat") or {}, status)
                    continue
                if update.get("channel_post"):
                    post = update["channel_post"]
                    record_channel(post.get("chat") or {}, "administrator")
                    continue
                if update.get("callback_query") and allowed_now is not None:
                    handle_callback(update["callback_query"], allowed_now)
                    continue
                message = update.get("message") or {}
                chat_id = (message.get("chat") or {}).get("id")
                text = message.get("text")
                if chat_id is None or not isinstance(text, str):
                    continue
                chat_id = int(chat_id)

                allowed = allowed_chat_id()
                if allowed is None:
                    print(f"[deploy] setup chat_id={chat_id}", flush=True)
                    send_message(
                        chat_id,
                        "Bot đang ở chế độ cài đặt.\n"
                        f"chat_id của bạn là: {chat_id}\n"
                        "Hãy xác nhận ID này trong Muse để mở bot cho riêng bạn.",
                    )
                    continue
                if chat_id != allowed:
                    print(f"[deploy] bỏ qua chat lạ: {chat_id}", flush=True)
                    continue
                print(f"[deploy] {text[:60]!r}", flush=True)
                handle_command(chat_id, text)
        except KeyboardInterrupt:
            print("\n[deploy] đã dừng.", flush=True)
            return 0
        except (urllib.error.URLError, TimeoutError, RuntimeError,
                DynamicCredentialError) as exc:
            print(f"[deploy] error: {exc!r} — thử lại sau 5s", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
