# Mini Telegram Bot + Job Queue

Bot Telegram cá nhân + hàng đợi job chạy cục bộ/VPS, chỉ dùng Python 3
thư viện chuẩn (`sqlite3`, `urllib`/`json`, `time`, `os`) — không cần
`pip install` gì cả.

## Kiến trúc

| File        | Vai trò |
|-------------|---------|
| `db.py`     | SQLite `jobs.db`, bảng `jobs` (`id, chat_id, text, status, result, created_at, updated_at`), status: `pending / processing / done / failed` |
| `bot.py`    | Long-polling `getUpdates`, chỉ nhận tin từ `TELEGRAM_ALLOWED_CHAT_ID`. `/ping` → `pong` + timestamp, `/status`/`/stats` → thống kê job, `/jobs` → 5 job gần nhất, `/help` → danh sách lệnh, tin nhắn thường → tạo job `pending` và reply `Đã nhận job #<id>` |
| `worker.py` | Mỗi 10–15 giây kiểm tra SQLite. Trống thì ngủ tiếp (không gọi API/LLM → 0 chi phí). Có job thì `processing` → `process_job(text)` → `done` → gửi kết quả qua `sendMessage` |

Muốn gắn API/LLM thật sau này: chỉ cần thay thân hàm `process_job(text)`
trong `worker.py`.

## Cài đặt

```bash
cd telegram-job-bot
cp .env.example .env
chmod 600 .env
```

Mở `.env` và điền token **mới** từ @BotFather vào `TELEGRAM_BOT_TOKEN`
(nếu token cũ từng bị lộ, dùng `/revoke` trong @BotFather để cấp token
mới). Không dán token vào chat, không commit `.env` (đã có trong
`.gitignore` cùng `*.db`).

Chưa biết `chat_id`: cứ để `TELEGRAM_ALLOWED_CHAT_ID` trống, chạy
`bot.py`, gửi 1 tin nhắn cho bot — console sẽ in `chat_id`. Điền số đó
vào `.env` rồi chạy lại `bot.py`.

## Chạy

Hai terminal riêng (hoặc hai service systemd/tmux trên VPS):

```bash
python3 bot.py      # terminal 1: nhận tin nhắn, tạo job
python3 worker.py   # terminal 2: xử lý job, gửi kết quả
```

## Test

1. Trong Telegram, mở chat với bot và gửi `/ping`
   → bot trả `pong` kèm timestamp ngay lập tức.
2. Gửi `/status` → bot báo số job theo từng trạng thái.
3. Gửi một tin nhắn thường, ví dụ `nhắc tôi họp lúc 9h`
   → bot reply `Đã nhận job #1`, trong vòng ~10–15 giây worker xử lý
   xong và gửi kết quả echo + thống kê độ dài về cùng chat.
4. Gửi `/status` lần nữa → `done` tăng lên 1.

Lưu ý: chỉ chạy **một** instance `bot.py` cho mỗi token (Telegram trả
lỗi 409 nếu hai nơi cùng long-poll một bot).
