from datetime import date, datetime
from typing import Literal

from sqlalchemy import (
    JSON,
    DDL,
    CheckConstraint,
    ForeignKey,
    String,
    Text,
    event,
    false,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

MAX_PROXIES_PER_LIST = 10_000
VerificationMode = Literal["auto", "manual", "auto_fallback"]
DEFAULT_VERIFICATION_MODE: VerificationMode = "auto_fallback"


class Base(DeclarativeBase):
    pass


class Settings(Base):
    __tablename__ = "settings"
    __table_args__ = (CheckConstraint("id = 1", name="settings_singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    imap_host: Mapped[str | None] = mapped_column(String)
    imap_port: Mapped[int | None]
    email: Mapped[str | None] = mapped_column(String)
    app_password: Mapped[str | None] = mapped_column(String)
    captcha_provider: Mapped[str | None] = mapped_column(String)
    captcha_api_key: Mapped[str | None] = mapped_column(String)
    max_workers: Mapped[int] = mapped_column(server_default="1")
    default_retries: Mapped[int] = mapped_column(server_default="3")
    proxy_cooldown_mins: Mapped[int] = mapped_column(server_default="45")
    verification_mode: Mapped[VerificationMode] = mapped_column(
        String,
        CheckConstraint(
            "verification_mode IN ('auto', 'manual', 'auto_fallback')",
            name="settings_verification_mode",
        ),
        server_default=DEFAULT_VERIFICATION_MODE,
    )


class ProxyList(Base):
    __tablename__ = "proxy_lists"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)


class Proxy(Base):
    __tablename__ = "proxies"
    __table_args__ = (
        CheckConstraint("protocol IN ('http', 'socks5')", name="proxy_protocol"),
        CheckConstraint("port BETWEEN 1 AND 65535", name="proxy_port"),
        CheckConstraint("status IN ('active', 'cooldown', 'dead')", name="proxy_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    proxy_list_id: Mapped[int] = mapped_column(
        ForeignKey("proxy_lists.id", ondelete="CASCADE"), index=True
    )
    raw_string: Mapped[str] = mapped_column(Text)
    protocol: Mapped[str] = mapped_column(String)
    host: Mapped[str] = mapped_column(String)
    port: Mapped[int]
    username: Mapped[str | None] = mapped_column(String)
    password: Mapped[str | None] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, server_default="active")
    cooldown_until: Mapped[datetime | None]
    latency_ms: Mapped[int | None]
    is_sg: Mapped[bool] = mapped_column(server_default=false())


class ShippingProfile(Base):
    __tablename__ = "shipping_profiles"
    __table_args__ = (
        CheckConstraint(
            "postal_code GLOB '[0-9][0-9][0-9][0-9][0-9][0-9]'",
            name="shipping_postal_code",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String)
    use_dynamic_name: Mapped[bool] = mapped_column(server_default=false())
    static_full_name: Mapped[str | None] = mapped_column(String)
    use_random_sg_phone: Mapped[bool] = mapped_column(server_default=false())
    static_phone: Mapped[str | None] = mapped_column(String)
    postal_code: Mapped[str] = mapped_column(String(6))
    street_block: Mapped[str | None] = mapped_column(String)
    unit_number: Mapped[str | None] = mapped_column(String)
    building_estate: Mapped[str | None] = mapped_column(String)
    is_default: Mapped[bool] = mapped_column(server_default=false())


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'needs_manual_action', 'completed', 'failed')",
            name="task_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    task_code: Mapped[str] = mapped_column(String, unique=True)
    email: Mapped[str] = mapped_column(String)
    password: Mapped[str] = mapped_column(String)
    first_name: Mapped[str] = mapped_column(String)
    last_name: Mapped[str] = mapped_column(String)
    dob_year: Mapped[int]
    dob_month: Mapped[int]
    dob_day: Mapped[int]
    proxy_list_id: Mapped[int | None] = mapped_column(
        ForeignKey("proxy_lists.id", ondelete="SET NULL")
    )
    shipping_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("shipping_profiles.id", ondelete="SET NULL")
    )
    max_retries: Mapped[int] = mapped_column(server_default="3")
    retry_count: Mapped[int] = mapped_column(server_default="0")
    status: Mapped[str] = mapped_column(String, server_default="pending")
    error_message: Mapped[str | None] = mapped_column(Text)
    assigned_proxy_id: Mapped[int | None] = mapped_column(
        ForeignKey("proxies.id", ondelete="SET NULL")
    )


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String)
    password: Mapped[str] = mapped_column(String)
    dob: Mapped[date]
    full_name: Mapped[str] = mapped_column(String)
    phone: Mapped[str | None] = mapped_column(String)
    proxy_used: Mapped[str | None] = mapped_column(Text)
    cookies_json: Mapped[list | dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(server_default=func.current_timestamp())


# Enforce capacity for both bulk inserts and moves between lists.
for trigger_name, operation, moved in (
    ("proxy_list_capacity_insert", "INSERT", ""),
    (
        "proxy_list_capacity_move",
        "UPDATE OF proxy_list_id",
        "OLD.proxy_list_id != NEW.proxy_list_id AND",
    ),
):
    event.listen(
        Proxy.__table__,
        "after_create",
        DDL(
            f"""
            CREATE TRIGGER {trigger_name}
            BEFORE {operation} ON proxies
            WHEN {moved} EXISTS (
                SELECT 1 FROM proxies WHERE proxy_list_id = NEW.proxy_list_id
                LIMIT 1 OFFSET {MAX_PROXIES_PER_LIST - 1}
            )
            BEGIN
                SELECT RAISE(ABORT, 'Proxy list capacity is {MAX_PROXIES_PER_LIST}');
            END
            """
        ),
    )
