import asyncio
import email
import imaplib
import re
import time
from typing import Optional


class RetryableError(Exception):
    pass


class NonRetryableError(Exception):
    pass


def _fetch_otp_sync(
    host: str,
    port: int,
    username: str,
    password: str,
    target_email: str,
) -> Optional[str]:
    try:
        mail = imaplib.IMAP4_SSL(host, port)
        mail.login(username, password)
    except imaplib.IMAP4.error as exc:
        raise NonRetryableError(f"IMAP login failed: {exc}") from exc

    try:
        mail.select("INBOX")
        status, data = mail.search(None, "UNSEEN")
        if status != "OK" or not data[0]:
            return None

        # Check newest unseen emails first
        for msg_id in reversed(data[0].split()):
            _, msg_data = mail.fetch(msg_id, "(BODY.PEEK[])")
            raw_email = msg_data[0][1]
            msg = email.message_from_bytes(raw_email)

            to_header = (msg.get("To") or "").lower()
            from_header = (msg.get("From") or "").lower()
            subject = (msg.get("Subject") or "").lower()

            if target_email.lower() not in to_header:
                continue
            if "tiktok" not in from_header and "tiktok" not in subject:
                continue

            body = ""
            if msg.is_multipart():
                for part in msg.walk():
                    if part.get_content_type() in ("text/plain", "text/html"):
                        payload = part.get_payload(decode=True)
                        if payload:
                            body += payload.decode(errors="ignore")
            else:
                payload = msg.get_payload(decode=True)
                if payload:
                    body = payload.decode(errors="ignore")

            match = re.search(r"\b(\d{6})\b", body)
            if match:
                # Mark as seen only after we successfully extract the code
                mail.store(msg_id, "+FLAGS", "\\Seen")
                return match.group(1)

        return None
    finally:
        try:
            mail.logout()
        except Exception:
            pass


async def wait_for_tiktok_otp(
    host: str,
    port: int,
    username: str,
    password: str,
    target_email: str,
    timeout_sec: int = 90,
    poll_interval: int = 5,
) -> Optional[str]:
    """Polls IMAP for a 6-digit TikTok OTP. Returns None on timeout so caller can trigger manual takeover."""
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        code = await asyncio.to_thread(
            _fetch_otp_sync, host, port, username, password, target_email
        )
        if code:
            return code
        await asyncio.sleep(poll_interval)
    return None