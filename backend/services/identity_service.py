import random
import re
import secrets
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from itertools import product
from string import ascii_lowercase, ascii_uppercase, digits

from email_validator import EmailNotValidError, validate_email

# Pair given names and surnames from the same pool.
NAME_POOLS = (
    (
        (
            "Wei Ming", "Jia Hui", "Zhi Hao", "Mei Ling", "Jun Wei", "Hui Min", "Wen Jie",
            "Yi Lin", "Zi Xuan", "Xin Yi", "Kai Wen", "Yu Ting", "Zhi Wei", "Jia En", "Wei Jie",
            "Xin Hui", "Jun Hao", "Li Wen", "Shu Ying", "Hui Ting", "Ming Xuan", "Jia Min",
            "Wei Lun", "Jia Xin", "Jing Yi", "Yu Xuan", "Chen Yu", "Xiao Hui", "Boon Kiat",
            "Siew Ling", "Pei Shan", "Chun Kit", "Kah Mun", "Yong Sheng", "Yun Xuan", "En Qi",
            "Jia Qi", "Wei Qi", "Zhi Min", "Shu Hui", "Hui Qi", "Sze Min", "Xin Yan", "Li Ting",
            "Ethan", "Chloe", "Alyssa", "Brandon", "Claire", "Daniel", "Elena", "Grace", "Isaac",
            "Janelle", "Joel", "Lucas", "Marcus", "Michelle", "Natalie", "Rachel", "Ryan",
            "Sarah", "Shawn", "Sophie", "Sylvia", "Vanessa", "Vincent", "Zoe",
        ),
        (
            "Tan", "Lim", "Lee", "Ng", "Ong", "Wong", "Goh", "Chua", "Teo", "Koh", "Loh", "Yeo",
            "Ho", "Leong", "Low", "Sim", "Toh", "Ang", "Chew", "Chong", "Chan", "Cheong",
            "Cheng", "Quek", "Seah", "Tay", "Foo", "Neo", "Phua", "Boh", "Chia", "Soh", "Wee",
            "Lau", "Chin", "Teng", "Yap", "Liew", "Lian", "Kwan", "Fong", "Gan", "Loke", "Kwek",
            "Heng", "Peh", "Pang", "Tham", "Tiong", "Khoo",
        ),
    ),
    (
        (
            "Nurul", "Aisha", "Hafiz", "Farah", "Ain", "Aisyah", "Afiq", "Aiman", "Aqil", "Azim",
            "Danish", "Faris", "Fatin", "Hakim", "Hana", "Hanis", "Haziq", "Irfan", "Izzati",
            "Maisarah", "Nadia", "Nabila", "Nazira", "Nabil", "Raihan", "Sabrina", "Siti Aisyah",
            "Syafiq", "Yasmin", "Zafran",
        ),
        (
            "Ahmad", "Abdullah", "Abidin", "Abdul Rahman", "Abdul Aziz", "Abu Bakar", "Ali", "Amin",
            "Anwar", "Ariffin", "Aziz", "Bakri", "Daud", "Hamid", "Hassan", "Hussain", "Ibrahim",
            "Ismail", "Jamal", "Johari", "Mahmud", "Mansor", "Mohamed", "Osman", "Rahim", "Ramli",
            "Salleh", "Sulaiman", "Yusof", "Zakaria",
        ),
    ),
    (
        (
            "Arjun", "Priya", "Aditya", "Ajay", "Akash", "Amit", "Ananya", "Anika", "Anjali",
            "Anushka", "Aravind", "Deepa", "Dev", "Divya", "Ishaan", "Kavya", "Kiran", "Lakshmi",
            "Manoj", "Meera", "Maya", "Neha", "Nikhil", "Pranav", "Rahul", "Ravi", "Riya", "Sanjay",
            "Shreya", "Sneha", "Surya", "Tanvi", "Varun", "Vikram", "Vishal", "Vivaan",
        ),
        (
            "Nair", "Menon", "Iyer", "Iyengar", "Pillai", "Rao", "Reddy", "Shetty", "Patel",
            "Shah", "Mehta", "Desai", "Joshi", "Kulkarni", "Patil", "Sharma", "Verma", "Gupta",
            "Agarwal", "Kapoor", "Malhotra", "Khanna", "Seth", "Chawla", "Anand", "Kumar", "Singh",
            "Das", "Sen", "Bose", "Banerjee", "Mukherjee", "Ghosh", "Saha", "Roy", "Dutta",
            "Fernando", "Perera", "Rajan", "Krishnan",
        ),
    ),
)

FIRST_NAMES = tuple(dict.fromkeys(name for first_names, _ in NAME_POOLS for name in first_names))
LAST_NAMES = tuple(dict.fromkeys(name for _, last_names in NAME_POOLS for name in last_names))
_NAME_PAIRS = tuple(pair for first_names, last_names in NAME_POOLS for pair in product(first_names, last_names))
_ALPHANUMERIC = ascii_lowercase + digits
_SINGAPORE_TIME = timezone(timedelta(hours=8))
_FIRST_DOB = date(1985, 1, 1)
_LAST_DOB = date(2004, 12, 31)
_PASSWORD_GROUPS = (ascii_lowercase, ascii_uppercase, digits, "!@#$%^&*")


@dataclass(frozen=True)
class TaskIdentity:
    email: str
    first_name: str
    last_name: str
    dob: date


def generate_name() -> tuple[str, str]:
    return random.choice(_NAME_PAIRS)


def generate_sg_phone() -> str:
    return "+65" + random.choice("89") + "".join(random.choices(digits, k=7))


def generate_dob(*, today: date | None = None) -> date:
    if today is None:
        today = datetime.now(_SINGAPORE_TIME).date()
    try:
        age_cutoff = today.replace(year=today.year - 21)
    except ValueError:  # February 29 maps to the last day of February.
        age_cutoff = today.replace(year=today.year - 21, day=28)
    latest = min(_LAST_DOB, age_cutoff)
    if latest < _FIRST_DOB:
        raise ValueError("No DOB from 1985 through 2004 is old enough on that date")
    return _FIRST_DOB + timedelta(days=random.randrange((latest - _FIRST_DOB).days + 1))


def generate_password() -> str:
    alphabet = "".join(_PASSWORD_GROUPS)
    characters = [secrets.choice(group) for group in _PASSWORD_GROUPS]
    characters.extend(secrets.choice(alphabet) for _ in range(16))
    secrets.SystemRandom().shuffle(characters)
    return "".join(characters)


def generate_bulk_identities(emails: Iterable[str]) -> list[TaskIdentity]:
    identities = []
    for position, email in enumerate(emails, start=1):
        try:
            address = _normalize_email(email)
        except EmailNotValidError as error:
            raise ValueError(f"Email {position}: {error}") from None
        identities.append(TaskIdentity(address, *generate_name(), generate_dob()))
    return identities


def _normalize_email(address: str) -> str:
    return validate_email(address, check_deliverability=False, test_environment=True).normalized


def _parse_pattern(pattern: str) -> tuple[tuple[str | int, ...], int]:
    parts = []
    width = 0
    for index, part in enumerate(re.split(r"(%[^%]*%)", pattern)):
        if index % 2 == 0:
            if "%" in part:
                raise ValueError("Each catch-all token must begin and end with %")
        elif part not in {"%first%", "%last%"}:
            if not re.fullmatch(r"%X+%", part):
                raise ValueError("Use %first%, %last%, or a token containing one or more Xs")
            part = len(part) - 2
            width += part
        parts.append(part)
    if width > 254:
        raise ValueError("The pattern is too long to produce an email address")
    return tuple(parts), width


def _render(parts: tuple[str | int, ...], random_chars: str) -> str:
    chunks = []
    offset = 0
    for part in parts:
        if isinstance(part, int):
            chunks.append(random_chars[offset : offset + part])
            offset += part
        else:
            chunks.append(part)
    return "".join(chunks)


def _shuffled_indexes(size: int) -> Iterator[int]:
    # Fisher-Yates with a sparse map, so a large suffix space stays virtual.
    swaps: dict[int, int] = {}
    for last in range(size - 1, -1, -1):
        index = random.randrange(last + 1)
        value = swaps.pop(index, index)
        if index != last:
            swaps[index] = swaps.pop(last, last)
        yield value


def _random_characters(index: int, width: int) -> str:
    characters = []
    for _ in range(width):
        index, digit = divmod(index, len(_ALPHANUMERIC))
        characters.append(_ALPHANUMERIC[digit])
    return "".join(characters)


def generate_catchall_identities(
    pattern: str, task_count: int, existing_emails: Iterable[str]
) -> list[TaskIdentity]:
    parts, width = _parse_pattern(pattern)
    uses_names = "%first%" in parts or "%last%" in parts
    pairs = random.sample(_NAME_PAIRS, k=len(_NAME_PAIRS)) if uses_names else [generate_name()]
    variants = {}
    for first_name, last_name in pairs:
        values = {"%first%": "".join(first_name.lower().split()), "%last%": "".join(last_name.lower().split())}
        bound = tuple(values.get(part, part) for part in parts)
        variants.setdefault(bound, (first_name, last_name))

    valid_variants = []
    for bound, names in variants.items():
        try:
            _normalize_email(_render(bound, "a" * width))
        except EmailNotValidError:
            continue
        valid_variants.append((bound, names))
    if not valid_variants:
        raise ValueError("The pattern must produce a valid email address")

    suffix_count = len(_ALPHANUMERIC) ** width
    space_size = len(valid_variants) * suffix_count
    seen = {email.casefold() for email in existing_emails}
    identities = []
    if task_count <= space_size:
        for index in _shuffled_indexes(space_size):
            variant_index, suffix_index = divmod(index, suffix_count)
            bound, names = valid_variants[variant_index]
            try:
                email = _normalize_email(_render(bound, _random_characters(suffix_index, width)))
            except EmailNotValidError:
                continue
            key = email.casefold()
            if key in seen:
                continue
            seen.add(key)
            first_name, last_name = names if uses_names else generate_name()
            identities.append(TaskIdentity(email, first_name, last_name, generate_dob()))
            if len(identities) == task_count:
                return identities
    raise ValueError(f"The pattern cannot produce {task_count} new unique email addresses")
