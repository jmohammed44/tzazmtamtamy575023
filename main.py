import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import requests
import yt_dlp
from pymongo import MongoClient


class SilentLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


def username_to_number(username):
    alphabet = 'abcdefghijklmnopqrstuvwxyz'
    number = 0
    for char in username:
        number = number * 26 + alphabet.index(char)
    return number


def number_to_username(number, length):
    alphabet = 'abcdefghijklmnopqrstuvwxyz'
    username = ''
    for _ in range(length):
        username = alphabet[number % 26] + username
        number //= 26
    return username


def username_gen(start_after=None):
    MIN_LENGTH = 3
    if start_after is None:
        length = MIN_LENGTH
        number = 0
    else:
        length = max(len(start_after), MIN_LENGTH)
        number = username_to_number(start_after) + 1

    while True:
        if number >= 26 ** length:
            length += 1
            number = 0
        yield number_to_username(number, length)
        number += 1


# --- MongoDB (valid usernames) ---
mongo_client = MongoClient(os.environ["MONGODB_URI"], serverSelectionTimeoutMS=5000)
col = mongo_client["app_db"]["usernames"]


def add_username(username: str) -> None:
    cleaned = username.strip()
    if cleaned:
        col.insert_one({"u": cleaned})


# --- Telegram status reporting ---
TG_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TG_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]


def send_telegram_status(batch_num: int, current_username: str, valid_cnt: int, invalid_cnt: int, active_cnt: int) -> None:
    text = (
        f"{batch_num} complete\n"
        f"Current username: {current_username}\n"
        f"Valid (inactive): {valid_cnt}\n"
        f"Invalid: {invalid_cnt}\n"
        f"Active: {active_cnt}"
    )
    try:
        requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT_ID, "text": text},
            timeout=10,
        )
    except Exception as e:
        print(f"Telegram notify error: {e}", flush=True)


# --- Shared runtime counters for health endpoint ---
state_lock = threading.Lock()
counter = 0
latest_username = ""


def resolve_start_username() -> str | None:
    hardcoded = os.environ.get("START_USERNAME", "lzzzz").strip().lower()
    return hardcoded or None


def worker_loop() -> None:
    global counter, latest_username

    start_after = resolve_start_username()
    username_gen_obj = username_gen(start_after)

    ydl_opts = {
        'playlist_items': '1',
        'quiet': True,
        'no_warnings': True,
        'logger': SilentLogger(),
    }

    checked_in_batch = 0
    batch_valid = 0
    batch_invalid = 0
    batch_active = 0
    total_batches = 0

    while True:
        my_username = next(username_gen_obj)
        print(f'Username: {my_username}', flush=True)

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            video_year = 0
            short_year = 0
            invalid_flag = 0
            no_videos_flag = False
            no_shorts_flag = False

            for tab in ['videos', 'shorts']:
                try:
                    info = ydl.extract_info(
                        f'https://www.youtube.com/user/{my_username}/{tab}',
                        download=False,
                    )
                except Exception as e:
                    error_msg = str(e)
                    if '404' in error_msg:
                        invalid_flag = 1
                        print('Result: Invalid Username!', flush=True)
                        break
                    elif 'does not have' in error_msg:
                        if tab == 'videos':
                            no_videos_flag = True
                        else:
                            no_shorts_flag = True
                else:
                    try:
                        if tab == 'videos':
                            video_year = int(info['entries'][0]['upload_date'][0:4])
                        else:
                            short_year = int(info['entries'][0]['upload_date'][0:4])
                    except Exception as e:
                        print('Error:', e, flush=True)

            if invalid_flag == 1:
                batch_invalid += 1
            else:
                publish_year = max(video_year, short_year)
                if (no_videos_flag and no_shorts_flag) or publish_year <= 2012:
                    add_username(my_username)
                    batch_valid += 1
                    print('Result: Inactive Channel!', flush=True)
                else:
                    batch_active += 1
                    print('Result: Active Channel!', flush=True)

        with state_lock:
            counter += 1
            latest_username = my_username

        checked_in_batch += 1
        if checked_in_batch >= 1000:
            total_batches += 1
            send_telegram_status(
                batch_num=total_batches * 1000,
                current_username=my_username,
                valid_cnt=batch_valid,
                invalid_cnt=batch_invalid,
                active_cnt=batch_active,
            )
            checked_in_batch = 0
            batch_valid = 0
            batch_invalid = 0
            batch_active = 0

        time.sleep(0.5)


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        with state_lock:
            body = f"OK - count={counter} latest={latest_username}\n"
        self.wfile.write(body.encode())

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    threading.Thread(target=worker_loop, daemon=True).start()
    port = int(os.environ.get("PORT", 8000))
    HTTPServer(("0.0.0.0", port), HealthHandler).serve_forever()
