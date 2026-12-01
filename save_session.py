"""save_session.py — Tạo session Facebook và xuất Base64 (chạy 1 lần trên máy local).

Cách dùng:
    python save_session.py

Script mở Chromium CÓ GIAO DIỆN để bạn đăng nhập tài khoản Facebook phụ.
Sau khi đăng nhập xong và thấy News Feed, quay lại terminal và nhấn Enter.

Kết quả:
    * fb_state.json  (cùng thư mục — ĐÃ nằm trong .gitignore)
    * Chuỗi Base64 in ra terminal → dán vào Hugging Face Secret FB_SESSION_BASE64.

⚠️  Tuyệt đối KHÔNG commit fb_state.json hoặc chuỗi Base64 lên GitHub.
"""
from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

APP_DIR = Path(__file__).resolve().parent
STATE_FILE = APP_DIR / "fb_state.json"
PROFILE_DIR = APP_DIR / ".fb_profile"
LOGIN_URL = "https://www.facebook.com/login"


def main() -> int:
    print("=" * 72)
    print(" Smart DRL — tạo session Facebook cho crawler worker")
    print("=" * 72)
    print("Lưu ý:")
    print("  • Dùng TÀI KHOẢN PHỤ, không dùng tài khoản chính.")
    print("  • Không nhập mật khẩu vào terminal; chỉ đăng nhập trong cửa sổ Chromium.")
    print("  • Session chỉ dùng để đọc bài công khai, không vượt CAPTCHA.\n")

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=False,
            viewport={"width": 1280, "height": 900},
            locale="vi-VN",
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(LOGIN_URL, wait_until="domcontentloaded")

        print("→ Hãy đăng nhập Facebook trong cửa sổ vừa mở.")
        input("→ Sau khi đăng nhập xong, nhấn Enter tại đây để xuất session… ")

        cookies = context.cookies()
        if not any(c.get("name") == "c_user" and c.get("value") for c in cookies):
            print("\n✗ Không tìm thấy cookie 'c_user' — bạn chưa đăng nhập thành công.")
            context.close()
            return 1

        context.storage_state(path=str(STATE_FILE))
        context.close()

    raw = STATE_FILE.read_bytes()
    data = json.loads(raw)
    encoded = base64.b64encode(raw).decode("ascii")

    # Ghi bản copy để tiện copy/paste, nhưng vẫn là file local
    (APP_DIR / "fb_session_base64.txt").write_text(encoded, encoding="utf-8")
    try:
        os.chmod(APP_DIR / "fb_session_base64.txt", 0o600)
    except OSError:
        pass

    print(f"\n✓ Đã lưu {STATE_FILE.name} ({len(data.get('cookies', []))} cookies).")
    print("✓ Đã ghi chuỗi Base64 vào fb_session_base64.txt")
    print("\n--- DÁN GIÁ TRỊ NÀY VÀO HUGGING FACE SECRET 'FB_SESSION_BASE64' ---")
    print(encoded)
    print("-------------------------------------------------------------------")
    print("\nNhắc lại: KHÔNG commit fb_state.json / fb_session_base64.txt lên GitHub.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
