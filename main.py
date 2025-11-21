#!/usr/bin/env python3
# main.py - Zoho web-scrape -> Telegram forwarder using Playwright
import os
import time
import json
import traceback
import requests
from pathlib import Path
from playwright.sync_api import sync_playwright

# ENV
ZOHO_EMAIL = os.getenv("ZOHO_EMAIL")
ZOHO_PASSWORD = os.getenv("ZOHO_PASSWORD")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
POLL_INTERVAL = int(os.getenv("POLL_INTERVAL", "12"))  # seconds
USER_DATA_DIR = os.getenv("USER_DATA_DIR", "/tmp/zoho_profile")  # browser profile (optional)

INBOX_URL = "https://mail.zoho.com/"

STATE_PATH = Path("/tmp/last_seen.json")

def load_state():
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text())
        except:
            return {}
    return {}

def save_state(state):
    STATE_PATH.write_text(json.dumps(state))

def send_telegram(text):
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    data = {"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"}
    try:
        r = requests.post(url, data=data, timeout=20)
        return r.ok
    except Exception as e:
        print("Telegram send error:", e)
        return False

def format_message(sender, subject, snippet, link=None):
    text = f"📩 <b>New Mail</b>\n<b>From:</b> {sender}\n<b>Subject:</b> {subject}\n\n{snippet}"
    if link:
        text += f"\n\n<a href=\"{link}\">Open in Zoho</a>"
    return text

def ensure_logged_in(page):
    # If logged out, perform login flow.
    # This is resilient but may need small adjustments if Zoho changes layout.
    page.goto(INBOX_URL, wait_until="networkidle", timeout=60000)
    if "login" in page.url or "signin" in page.url or page.query_selector("input[type='email']"):
        print("Logging in to Zoho...")
        # email
        email_input = page.wait_for_selector("input[type='email']", timeout=20000)
        email_input.fill(ZOHO_EMAIL)
        page.click("button[type='submit'], button:has-text('Next'), button:has-text('Sign in')", timeout=10000)
        # password
        page.wait_for_selector("input[type='password']", timeout=20000)
        page.fill("input[type='password']", ZOHO_PASSWORD)
        page.click("button[type='submit'], button:has-text('Sign in')", timeout=10000)
        # wait for inbox
        page.wait_for_load_state("networkidle", timeout=45000)
        print("Login attempt finished, page:", page.url)
    else:
        print("Already logged in or no login required. URL:", page.url)

def scrape_inbox_and_forward(page, state):
    # Assumes page at inbox. We'll select message list nodes and extract readily-available fields.
    page.goto(INBOX_URL, wait_until="networkidle", timeout=60000)
    time.sleep(1)
    # Wait for mailbox list present
    # The exact selectors may vary with Zoho layout; choose robust ones:
    # Each message row often has attribute data-message-id or href.
    rows = page.query_selector_all("div[id*='msglist'] div[role='row'], div[data-messageid], li.message-row")
    if not rows:
        # fallback: search for generic items
        rows = page.query_selector_all("a.mailRow, .zmMailListItem")
    new_seen = False
    for r in rows:
        try:
            # Try to extract a unique id
            msg_id = r.get_attribute("data-messageid") or r.get_attribute("data-message-id") or r.get_attribute("data-id")
            # Extract sender/subject/snippet with tolerant selectors
            sender = ""
            subject = ""
            snippet = ""
            # sender
            e = r.query_selector("span.from, .from, .senderName, .zmFrom")
            if e:
                sender = e.inner_text().strip()
            # subject
            e = r.query_selector("span.subject, .subject, .zmSubject, .title")
            if e:
                subject = e.inner_text().strip()
            # snippet / preview
            e = r.query_selector("span.preview, .preview, .snippet")
            if e:
                snippet = e.inner_text().strip()
            # fallback to link text
            if not subject:
                a = r.query_selector("a")
                if a:
                    subject = a.inner_text().strip()
            if not msg_id:
                # if no id, use subject+sender+snippet hash
                msg_id = f"hash-{hash((sender, subject, snippet))}"
            if not subject and not sender:
                continue
            if state.get("seen_id") and msg_id == state.get("seen_id"):
                # we've reached already processed messages (assuming list newest-first). break to avoid duplicates.
                break
            # If msg_id not in list of already forwarded -> forward
            forwarded_ids = state.get("forwarded", [])
            if msg_id not in forwarded_ids:
                # Optionally create a link to open email in Zoho (user must be logged in)
                link = None
                # try to get href from anchor
                a = r.query_selector("a")
                if a:
                    href = a.get_attribute("href")
                    if href and href.startswith("http"):
                        link = href
                text = format_message(sender or "(no sender)", subject or "(no subject)", snippet or "(no preview)", link)
                ok = send_telegram(text)
                print("Forwarded:", subject, "=>", ok)
                if ok:
                    forwarded_ids.insert(0, msg_id)
                    # keep list to limited size
                    state["forwarded"] = forwarded_ids[:500]
                    new_seen = True
            else:
                # already forwarded
                pass
        except Exception as e:
            print("Row parse error:", e)
            traceback.print_exc()
    # update seen id to newest top row (if exists)
    if rows:
        try:
            top = rows[0]
            top_id = top.get_attribute("data-messageid") or top.get_attribute("data-message-id") or top.get_attribute("data-id")
            if not top_id:
                # fallback
                top_sender = top.query_selector(".from") and top.query_selector(".from").inner_text().strip() or ""
                top_subject = top.query_selector(".subject") and top.query_selector(".subject").inner_text().strip() or ""
                top_id = f"hash-{hash((top_sender, top_subject))}"
            state["seen_id"] = top_id
        except Exception:
            pass
    return new_seen

def main():
    if not all([ZOHO_EMAIL, ZOHO_PASSWORD, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID]):
        print("Missing one of required env vars: ZOHO_EMAIL, ZOHO_PASSWORD, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID")
        raise SystemExit(1)

    state = load_state()
    print("Starting Zoho->Telegram forwarder (web-scrape).")
    print("STATE:", state.keys())
    with sync_playwright() as p:
        browser = p.chromium.launch_persistent_context(USER_DATA_DIR, headless=True,
                                                       args=["--no-sandbox", "--disable-setuid-sandbox"])
        page = browser.new_page()
        try:
            ensure_logged_in(page)
            while True:
                try:
                    changed = scrape_inbox_and_forward(page, state)
                    if changed:
                        save_state(state)
                    time.sleep(POLL_INTERVAL)
                except Exception as e:
                    print("Loop error:", e)
                    traceback.print_exc()
                    # try to recover by reloading
                    try:
                        page.goto(INBOX_URL, wait_until="networkidle", timeout=30000)
                    except:
                        pass
                    time.sleep(5)
        finally:
            browser.close()

if __name__ == "__main__":
    main()
