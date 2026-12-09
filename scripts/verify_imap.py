"""Run with python -m scripts.verify_imap from the project root."""

import asyncio
import imaplib
import ssl
from collections.abc import Awaitable
from threading import Event, get_ident
from unittest.mock import patch

from backend.models import Settings
from backend.services.imap_service import (
    NonRetryableError,
    RetryableError,
    check_imap_connection,
)


async def expect_error(operation: Awaitable[None], error_type: type[Exception]) -> None:
    try:
        await operation
    except error_type as error:
        assert "test-app-password" not in str(error)
    else:
        raise AssertionError(f"Expected {error_type.__name__}")


async def main() -> None:
    settings = Settings(
        imap_host="imap.example.test", email="mailbox@example.test", app_password="test-app-password"
    )
    event_loop_thread = get_ident()
    with patch("backend.services.imap_service.imaplib.IMAP4_SSL") as connect:
        connection = connect.return_value.__enter__.return_value

        def successful_login(email: str, password: str) -> tuple[str, list[bytes]]:
            assert get_ident() != event_loop_thread
            assert (email, password) == ("mailbox@example.test", "test-app-password")
            return "OK", [b"Authorized"]

        connection.login.side_effect = successful_login
        await check_imap_connection(settings)
        assert connect.call_args.args == ("imap.example.test", 993)
        assert connect.call_args.kwargs["ssl_context"].verify_mode == ssl.CERT_REQUIRED
        assert connect.call_args.kwargs["ssl_context"].check_hostname
        connect.return_value.__exit__.assert_called_once()

        connection.login.side_effect = imaplib.IMAP4.error("test-app-password")
        await expect_error(check_imap_connection(settings), NonRetryableError)

        connection.login.side_effect = None
        connection.login.return_value = ("NO", [b"Authorization failed"])
        await expect_error(check_imap_connection(settings), NonRetryableError)

        connect.side_effect = TimeoutError()
        await expect_error(check_imap_connection(settings), RetryableError)
        connect.side_effect = ssl.SSLCertVerificationError()
        await expect_error(check_imap_connection(settings), NonRetryableError)

        release_thread = Event()

        def blocked_login(*args):
            release_thread.wait(timeout=1)

        with patch("backend.services.imap_service._check_login", side_effect=blocked_login):
            try:
                await expect_error(check_imap_connection(settings, timeout_sec=0.01), RetryableError)
            finally:
                release_thread.set()

        calls = connect.call_count
        await expect_error(check_imap_connection(Settings()), NonRetryableError)
        assert connect.call_count == calls

    print("IMAP TLS, worker-thread login, error classification, and timeout checks passed")


if __name__ == "__main__":
    asyncio.run(main())
