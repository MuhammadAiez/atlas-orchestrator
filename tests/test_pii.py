"""Personal data taken out of a text, and put back. Nobody here is real."""

from __future__ import annotations

import time
import unittest

from atlas.pii import Personal, column_kind


class TestText(unittest.TestCase):
    def kinds(self, text: str) -> str:
        return Personal().mask(text)

    def test_what_has_a_form_is_found(self):
        for text, masked in (
                ("Ask ada.l+x@mail.example.", "Ask [EMAIL_1]."),
                ("a@b.example,c@b.example", "[EMAIL_1],[EMAIL_2]"),
                ("+92 300 1234567 or (042) 3576-1234",
                 "[PHONE_1] or [PHONE_2]"),
                ("555-010-4477", "[PHONE_1]"), ("0300-1234567", "[PHONE_1]"),
                ("card 4111 1111 1111 1111!", "card [CARD_1]!"),
                ("GB82 WEST 1234 5698 7654 32", "[IBAN_1]"),
                ("ssn 219-09-9999, cnic 35202-1234567-1",
                 "ssn [ID_1], cnic [ID_2]"),
                ("from 192.168.10.7:80", "from [IP_1]:80")):
            with self.subTest(text):
                self.assertEqual(self.kinds(text), masked)

    def test_what_only_looks_like_it_is_left(self):
        for text in ("2026-07-01 to 2026-07-31", "order 1234567890",
                     "4111 1111 1111 1112", "version 10.2.3.400",
                     "3.14159265358979", "a @ b", "GB00 WEST 1234 5698 7654",
                     "12:30:45", "2026-08-02 10:30:00+00",
                     "1111 1111 1111 1111", "sum 1,234,567.25", "id_12345",
                     "SHA 219099999", "x@y"):
            with self.subTest(text):
                self.assertEqual(self.kinds(text), text)

    def test_one_value_has_one_mark(self):
        people = Personal()
        text = "ada@x.example wrote to Ada@X.example and bob@x.example"
        masked = people.mask(text)
        self.assertEqual(masked, "[EMAIL_1] wrote to [EMAIL_1] and [EMAIL_2]")
        self.assertEqual(people.mask(masked), masked, "a mark is no person")
        self.assertEqual(people.unmask("[EMAIL_2], [EMAIL_9], [X]"),
                         "bob@x.example, [EMAIL_9], [X]")
        self.assertEqual((people.original("[EMAIL_2]"), len(people)),
                         ("bob@x.example", 2))
        self.assertEqual(people.mark("NAME", "ada@x.example"), "[NAME_1]")

    def test_no_text_takes_more_than_its_length(self):
        people, started = Personal(), time.perf_counter()
        for part in ("a", "a.", "a@", "a@a.", "1", "1 ", "1-", "+1", "(12)",
                     "AB12 ", "AB12", "1.", "0300-", " "):
            people.mask(part * (200_000 // len(part)))
        self.assertLess(time.perf_counter() - started, 30)


class TestColumns(unittest.TestCase):
    def test_names_of_columns(self):
        for name, table, kind in (
                ("email", "", "EMAIL"), ("contactEmail", "", "EMAIL"),
                ("e_mail", "", "EMAIL"), ("mobile_no", "", "PHONE"),
                ("last_name", "", "NAME"), ("surname", "", "NAME"),
                ("customerName", "orders", "NAME"),
                ("name", "customers", "NAME"), ("name", "app_users", "NAME"),
                ("dob", "", "BIRTH"), ("cnic", "", "ID"),
                ("street_2", "", "ADDRESS"), ("ip_address", "", "IP"),
                ("iban", "", "IBAN"), ("name", "products", ""),
                ("name", "", ""), ("city", "customers", ""),
                ("emails_sent", "", "EMAIL"), ("product_name", "", ""),
                ("filename", "users", ""), ("tip", "", ""),
                ("company", "", ""), ("cellar", "", ""),
                ("placed", "orders", "")):
            with self.subTest(f"{table}.{name}"):
                self.assertEqual(column_kind(name, table), kind)


if __name__ == "__main__":
    unittest.main()
