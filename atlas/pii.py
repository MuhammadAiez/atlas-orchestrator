"""Personal data, taken out of what a model is given and put back afterwards.

    from atlas.pii import Personal
    people = Personal()
    people.mask("Write to ada@mail.example")     # "Write to [EMAIL_1]"
    people.unmask("[EMAIL_1] has 3 orders")      # "ada@mail.example has ..."

One value always has one mark, so a model can still tell two people apart,
count them and ask about one of them. The values stay in this object.

It finds what has a form of its own: e-mail addresses, telephone numbers,
payment cards, bank accounts, IP addresses and some national numbers. A name
or a street has none, so for a table ``column_kind`` goes by what the column
is called. Neither finds everything, and a text that says who somebody is
without any of these goes through as it is.
"""

from __future__ import annotations

import re
import threading
from typing import Any

__all__ = ["Personal", "column_kind"]


def _luhn(text: str) -> bool:
    digits = [int(c) for c in text if c.isdigit()]
    for n in range(len(digits) - 2, -1, -2):
        digits[n] = digits[n] * 2 - (9 if digits[n] > 4 else 0)
    return 13 <= len(digits) <= 19 and sum(digits) % 10 == 0 \
        and len(set(digits)) > 1


def _iban(text: str) -> bool:
    text = text.replace(" ", "")
    turned = text[4:] + text[:4]
    return 15 <= len(text) <= 34 and int("".join(
        str(int(c, 36)) for c in turned)) % 97 == 1


def _phone(text: str) -> bool:
    return 9 <= sum(c.isdigit() for c in text) <= 15


_FORMS = (
    ("EMAIL", re.compile(r"(?<![\w.+-])[\w.+-]{1,64}@(?:[A-Za-z0-9-]{1,63}"
                         r"\.){1,8}[A-Za-z]{2,24}(?![\w-])"), None),
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}"
                        r"(?: ?[A-Z0-9]{1,3})?\b"), _iban),
    ("CARD", re.compile(r"(?<![\w.-])\d(?:[ -]?\d){12,18}(?![\w-]|\.\d)"),
     _luhn),
    ("ID", re.compile(r"(?<![\w.-])(?:(?!000|666|9)\d{3}-(?!00)\d\d-(?!0000)"
                      r"\d{4}|\d{5}-\d{7}-\d)(?![\w-]|\.\d)"), None),
    ("IP", re.compile(r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}"
                      r"(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\w]|\.\d)"), None),
    ("PHONE", re.compile(r"(?<![\w.+-])(?:\+\d{1,3}[ .-]?(?:\(\d{1,4}\)"
                         r"[ .-]?)?\d(?:[ .-]?\d){6,12}|\(\d{2,5}\)[ .-]?"
                         r"\d(?:[ .-]?\d){5,10}|0\d{2,4}[ -]\d(?:[ -]?\d)"
                         r"{5,9}|\d{3}[-.]\d{3}[-.]\d{4})(?![\w-]|\.\d)"),
     _phone))
_MARK = re.compile(r"\[([A-Z]+)_(\d{1,9})\]")

_PEOPLE = re.compile(r"(?:^|_)(?:customer|client|user|person|people|employee"
                     r"|staff|patient|contact|member|student|teacher|driver"
                     r"|tenant|guest|account_holder|author|owner|donor"
                     r"|applicant|candidate|subscriber|lead)s?(?:_|$)")
_COLUMNS = (
    ("EMAIL", re.compile(r"(?:^|_)e?_?mail(?:_address)?$|^email")),
    ("PHONE", re.compile(r"(?:^|_)(?:phone|mobile|cell|tel|telephone|fax"
                         r"|whatsapp|msisdn)(?:_|$)")),
    ("BIRTH", re.compile(r"(?:^|_)(?:dob|birth|birthday|birthdate|born)"
                         r"(?:_|$)")),
    ("ID", re.compile(r"(?:^|_)(?:ssn|cnic|passport|national_id|nin|tax_id"
                      r"|driving_licen[cs]e|licen[cs]e_no)(?:_|$)")),
    ("IBAN", re.compile(r"(?:^|_)(?:iban|bank_account)(?:_|$)")),
    ("CARD", re.compile(r"(?:^|_)(?:card_number|card_no|pan)$")),
    ("IP", re.compile(r"(?:^|_)ip(?:_address|_addr)?$")),
    ("ADDRESS", re.compile(r"(?:^|_)(?:address|street|postcode|zip|zip_code"
                           r"|postal_code)(?:_|\d|$)")),
    ("NAME", re.compile(r"(?:^|_)(?:first|last|full|middle|maiden|given"
                        r"|family|sur|fore)_?name$")))


def column_kind(name: str, table: str = "") -> str:
    """What sort of personal data a column of this name holds, or nothing.
    A ``name`` is one where the table is about people."""
    def snake(text: str) -> str:
        return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text).lower()
    name, table = snake(name), snake(table)
    for kind, form in _COLUMNS:
        if form.search(name):
            return kind
    if re.search(r"(?:^|_)name$", name) and (
            _PEOPLE.search(name[:-4]) or name == "name"
            and _PEOPLE.search(table)):
        return "NAME"
    return ""


class Personal:
    """The values that were taken out, each with its mark."""

    def __init__(self) -> None:
        self._marks: dict[tuple[str, str], str] = {}
        self._values: dict[str, str] = {}
        self._counts: dict[str, int] = {}
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._values)

    def __bool__(self) -> bool:
        return True                         # one that is empty is one as well

    def mark(self, kind: str, value: str) -> str:
        """The mark for a value, which is the same each time."""
        key = kind, value.casefold() if kind == "EMAIL" else value
        with self._lock:
            if key not in self._marks:
                self._counts[kind] = self._counts.get(kind, 0) + 1
                self._marks[key] = f"[{kind}_{self._counts[kind]}]"
                self._values[self._marks[key]] = value
            return self._marks[key]

    def mask(self, text: str) -> str:
        for kind, form, check in _FORMS:
            def put(found: re.Match[str], kind: str = kind,
                    check: Any = check) -> str:
                value = found.group()
                return value if check is not None and not check(
                    value) else self.mark(kind, value)
            text = form.sub(put, text)
        return text

    def unmask(self, text: str) -> str:
        return _MARK.sub(lambda m: self._values.get(m.group(), m.group()),
                         text)

    def original(self, mark: str) -> str | None:
        return self._values.get(mark)
