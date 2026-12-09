from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, SecretStr, StringConstraints

from .models import DEFAULT_VERIFICATION_MODE, VerificationMode


class SettingsFields(BaseModel):
    imap_host: str | None = None
    imap_port: int | None = Field(default=None, ge=1, le=65535)
    email: str | None = None
    captcha_provider: str | None = None
    max_workers: int = Field(default=1, ge=1)
    default_retries: int = Field(default=3, ge=0)
    proxy_cooldown_mins: int = Field(default=45, ge=0)
    verification_mode: VerificationMode = DEFAULT_VERIFICATION_MODE


class SettingsWrite(SettingsFields):
    model_config = ConfigDict(extra="forbid")

    app_password: SecretStr | None = None
    captcha_api_key: SecretStr | None = None


class SettingsRead(SettingsFields):
    model_config = ConfigDict(from_attributes=True)

    id: int


class ShippingProfileWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    use_dynamic_name: bool = False
    static_full_name: str | None = None
    use_random_sg_phone: bool = False
    static_phone: str | None = None
    postal_code: Annotated[
        str, StringConstraints(min_length=6, max_length=6, pattern=r"^[0-9]{6}$")
    ]
    street_block: str | None = None
    unit_number: str | None = None
    building_estate: str | None = None
    is_default: bool = False


class ShippingProfileRead(ShippingProfileWrite):
    model_config = ConfigDict(from_attributes=True)

    id: int


class ProxyListWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ProxyListRead(ProxyListWrite):
    model_config = ConfigDict(from_attributes=True)

    id: int


class ProxyImportWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    protocol: Literal["http", "socks5"]
    lines: str = Field(description="Newline-delimited ip:port or ip:port:user:pass entries")


class ProxyImportResult(BaseModel):
    imported: int
    duplicates: int


class ProxyTestResult(BaseModel):
    tested: int
    active: int
    dead: int
    singapore: int
    inconclusive: int
    updated: int


MAX_TASK_BATCH_SIZE = 1_000


class TaskCreateOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: SecretStr | None = Field(
        default=None, min_length=1, description="Omit to generate a strong password for each task"
    )
    proxy_list_id: PositiveInt | None = None
    shipping_profile_id: PositiveInt | None = None
    max_retries: int | None = Field(default=None, ge=0)


class BulkTaskCreate(TaskCreateOptions):
    mode: Literal["bulk"]
    emails: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]] = Field(
        min_length=1, max_length=MAX_TASK_BATCH_SIZE
    )


class CatchallTaskCreate(TaskCreateOptions):
    mode: Literal["catchall"]
    pattern: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    task_count: PositiveInt = Field(le=MAX_TASK_BATCH_SIZE)


TaskCreate = Annotated[BulkTaskCreate | CatchallTaskCreate, Field(discriminator="mode")]


class TaskRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_code: str
    email: str
    first_name: str
    last_name: str
    dob_year: int
    dob_month: int
    dob_day: int
    proxy_list_id: int | None
    shipping_profile_id: int | None
    max_retries: int
    retry_count: int
    status: str
    error_message: str | None
    assigned_proxy_id: int | None


class TaskResume(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manual_otp: SecretStr | None = None


class TaskResumed(BaseModel):
    task_id: int
    status: Literal["running"] = "running"
