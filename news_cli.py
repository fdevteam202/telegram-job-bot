#!/usr/bin/env python3
"""Save a daily digest to SQLite and/or push it to Telegram.

Used by the daily 18:00 cron:
    python3 news_cli.py add --title "Bản tin 25/12/2026" --file digest.md
    python3 news_cli.py send <id>        # or: send-latest
Prints the news id on `add`. Sending goes to the owner chat in
deploy_config.json through the Secure Vault surrogate (muse_deploy).
"""

from __future__ import annotations

import argparse
import sys

import db
import muse_deploy


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_add = sub.add_parser("add")
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--file", required=True)
    p_send = sub.add_parser("send")
    p_send.add_argument("news_id", type=int)
    sub.add_parser("send-latest")
    sub.add_parser("channels")
    args = parser.parse_args()

    if args.cmd == "channels":
        rows = muse_deploy.channels()
        if not rows:
            print("no channels recorded")
        for row in rows:
            print(row)
        return 0

    if args.cmd == "add":
        with open(args.file, encoding="utf-8") as fh:
            body = fh.read().strip()
        if not body:
            print("empty digest file", file=sys.stderr)
            return 1
        print(db.add_news(args.title, body))
        return 0

    news = db.latest_news() if args.cmd == "send-latest" else db.get_news(args.news_id)
    if not news:
        print("news not found", file=sys.stderr)
        return 1
    chat_id = muse_deploy.allowed_chat_id()
    if chat_id is None:
        print("allowed_chat_id not configured", file=sys.stderr)
        return 1
    muse_deploy.send_long(chat_id, str(news["body"]))
    muse_deploy.send_message(chat_id, "— Hết bản tin —", muse_deploy.menu_markup())
    print(f"sent news #{news['id']} to owner chat")
    for channel in muse_deploy.channels():
        try:
            muse_deploy.send_long(int(channel["id"]), str(news["body"]))
            muse_deploy.send_message(
                int(channel["id"]),
                "— Hết bản tin —\nXem lại tin cũ: nhắn /history cho @MuseJavi_Bot")
            print(f"sent news #{news['id']} to channel "
                  f"{channel.get('title')!r} id={channel['id']}")
        except Exception as exc:
            print(f"channel {channel.get('title')!r} id={channel['id']} "
                  f"failed: {exc!r}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
