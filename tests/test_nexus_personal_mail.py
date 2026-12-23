"""The mail guard, the sealed conversations, and the server they meet.

Where Dovecot is installed, the same commands are given to it and to the
stand-in, and their answers compared.
"""

from __future__ import annotations

import contextlib
import imaplib
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from datetime import date, datetime, timezone
from email.message import EmailMessage
from email.policy import SMTP
from pathlib import Path
from unittest import mock

from atlas.errors import Refusal
from atlas.systems import nexus_personal_mail as nm

PASSWORD = 'p "w\\d'
DOCTOR = "shah@clinic.example"


def mail(sender: str, subject: str, body: str = "x",
         **headers: str) -> EmailMessage:
    message = EmailMessage()
    message["From"], message["To"] = sender, "ada@x.example"
    message["Subject"] = subject
    message["Date"] = "Mon, 10 Aug 2026 09:00:00 +0000"
    for name, value in headers.items():
        message[name.replace("_", "-")] = value
    message.set_content(body)
    return message


THREAD = (
    mail(f"Dr Shah <{DOCTOR}>", "Your résults", Message_ID="<a1>"),
    mail("Bo <bo@x.example>", "Re: results", Message_ID="<a2>",
         In_Reply_To="<a1>", References="<a1> <zz>"),
    mail("News <n@l.example>", "News ☃", "body\nline", Message_ID="<a3>",
         List_Id="<l.example>"),
    # answers the answer, and never names the doctor
    mail("Cy <cy@x.example>", "Re: Re: results", Message_ID="<a4>",
         In_Reply_To="<a2>"),
    mail("Di <di@x.example>", "Lunch", Message_ID="<a5>"),
    mail("Ed <ed@x.example>", "Lift", Message_ID="<a6>",
         Cc=f"Someone <{DOCTOR.upper()}>"),
)


@contextlib.contextmanager
def inbox(messages=THREAD):
    server = nm.ImapServer({"ada": PASSWORD})
    try:
        for n, message in enumerate(messages):
            server.deliver("ada", message, datetime(
                2026, 8, 8 + n, 12, tzinfo=timezone.utc))
        yield server, nm.Login("127.0.0.1", server.port, "ada", PASSWORD,
                               False)
    finally:
        server.stop()


class TestTheGuard(unittest.TestCase):
    def test_a_reader_can_send_nothing_that_changes_anything(self):
        with inbox() as (server, login), nm.Reader(login, ()) as reader:
            before, count = server.state("ada"), len(server.log)
            uid = reader.imap.uid
            for attempt in (
                    lambda: uid("STORE", "3", "+FLAGS", r"(\Deleted)"),
                    lambda: uid("STORE", "3", "+FLAGS.SILENT", "($ToRead)"),
                    lambda: uid("COPY", "3", "INBOX"),
                    lambda: uid("FETCH", "3", "(BODY[])"),
                    lambda: uid("FETCH", "3", "(BODY.PEEK[])"),
                    lambda: uid("FETCH", "1:*", "(FLAGS)"),
                    lambda: reader.imap.store("3", "+FLAGS", r"(\Deleted)"),
                    lambda: reader.imap.expunge(),
                    lambda: reader.imap.append("INBOX", "", "", b"x"),
                    lambda: reader.imap.select("INBOX"),
                    lambda: reader.imap.create("x"),
                    lambda: reader.imap.delete("INBOX"),
                    lambda: reader.imap.rename("INBOX", "x"),
                    lambda: reader.imap.close(),
                    lambda: reader.imap.send(b"X1 DELETE INBOX\r\n"),
                    lambda: reader.imap.send(b"ABCD1 NOOP\r\nX DELETE a\r\n"),
                    lambda: reader.imap.send(b"ABCD1 UID SEARCH {3}\r\n")):
                with self.assertRaises(nm.Restricted):
                    attempt()
            self.assertEqual(len(server.log), count)
            self.assertEqual(server.state("ada"), before)
            self.assertEqual(len(reader.refused), 17)
        self.assertTrue(issubclass(nm.Restricted, Refusal))

    def test_a_filer_can_set_one_keyword_on_one_message(self):
        with inbox() as (server, login), nm.Filer(login) as filer:
            before = server.state("ada")
            self.assertFalse(filer.flagged(3))
            filer.flag(3, True)
            self.assertTrue(filer.flagged(3))
            self.assertEqual([m.uid for m in server.boxes["ada"] if m.flags],
                             [3])
            filer.flag(3, False)
            self.assertEqual(server.state("ada"), before)
            uid = filer.imap.uid
            for attempt in (
                    lambda: uid("STORE", "3", "+FLAGS.SILENT", r"(\Deleted)"),
                    lambda: uid("STORE", "3", "FLAGS.SILENT", "($ToRead)"),
                    lambda: uid("STORE", "1:9", "+FLAGS.SILENT",
                                "($ToRead)"),
                    lambda: uid("FETCH", "1", "(BODY.PEEK[]<0.9>)"),
                    lambda: filer.imap.expunge()):
                with self.assertRaises(nm.Restricted):
                    attempt()
            with self.assertRaisesRegex(nm.MailError, "99 is gone"):
                filer.flagged(99)

    def test_the_password_is_not_shown_or_sent_in_the_clear(self):
        with inbox() as (server, login):
            self.assertNotIn("password", repr(login))
            wrong = nm.Login("127.0.0.1", server.port, "ada", "guess", False)
            with self.assertRaisesRegex(nm.MailError, "ada cannot log in"):
                nm.Reader(wrong, ())
            self.assertNotIn("guess", str(server.log))
        with self.assertRaisesRegex(nm.MailError, "unencrypted"):
            nm.Reader(nm.Login("imap.example.org", 143, "ada", "x", False),
                      ())
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        with self.assertRaisesRegex(nm.MailError, "cannot reach"):
            nm.Reader(nm.Login("127.0.0.1", port, "ada", "x", False), ())


class TestTheSeal(unittest.TestCase):
    def test_a_whole_conversation_is_sealed(self):
        with inbox() as (server, login), \
                nm.Reader(login, [DOCTOR]) as reader:
            self.assertEqual(reader.sealed, {1, 2, 4, 6})
            self.assertEqual(reader.uids, (1, 2, 3, 4, 5, 6))
            for uid in sorted(reader.sealed):
                with self.assertRaisesRegex(nm.Restricted, "sensitive"):
                    reader.read(uid)
            with self.assertRaisesRegex(nm.Restricted, "may open"):
                reader.read(99)
            letter = reader.read(3)
            self.assertEqual(
                (letter.sender, letter.address, letter.subject, letter.text,
                 letter.bulk, letter.uid, letter.cut),
                ("News", "n@l.example", "News ☃", "body\nline", True, 3,
                 False))
            fetched = [line for _, line in server.log if "FETCH" in line]
            self.assertEqual(len(fetched), 2)
            self.assertIn("(MESSAGE-ID IN-REPLY-TO REFERENCES)", fetched[0])
            self.assertTrue(fetched[1].startswith("UID FETCH 3 "))

    def test_nobody_sensitive_means_nothing_sealed(self):
        with inbox() as (server, login), nm.Reader(login, ()) as reader:
            self.assertEqual(reader.sealed, frozenset())
            self.assertFalse(any("FETCH" in line for _, line in server.log))

    def test_old_mail_is_not_opened(self):
        with inbox() as (_, login), nm.Reader(
                login, [DOCTOR], since=date(2026, 8, 10)) as reader:
            self.assertEqual(reader.uids, (3, 4, 5, 6))
            self.assertIn(4, reader.sealed, "by a thread older than the days")
            with self.assertRaisesRegex(nm.Restricted, "sensitive"):
                reader.read(1)


class TestWhatAMessageSays(unittest.TestCase):
    WORDS = ("urgent", "financial")

    def test_a_word_is_found_however_it_is_dressed(self):
        for text in ("URGENT Financial", "urgently, financially",
                     "ur\u200bgent fin\u00adancial", "ＵＲＧＥＮＴ ｆｉｎａｎｃｉａｌ",
                     "urgеnt finаnсіаl", "úrgent finàncial",
                     "𝐮𝐫𝐠𝐞𝐧𝐭 𝓯𝓲𝓷𝓪𝓷𝓬𝓲𝓪𝓵", "ﬁnancial urgent"):
            with self.subTest(text):
                self.assertEqual(nm.contains(text, self.WORDS),
                                 list(self.WORDS))
        self.assertEqual(nm.contains("urge gents, finance", self.WORDS), [])

    def test_markup_does_not_split_a_word_and_a_block_does(self):
        self.assertEqual(nm.visible("<p>ur<b>g</b>ent</p><p>a&amp;b</p>"),
                         "urgent\na&b")
        self.assertEqual(nm.visible("<td>one<td>two<script>three</script>"),
                         "one\ntwo")
        self.assertEqual(nm.visible('<img alt="urgent">x'), "urgent x")

    def test_every_part_is_searched_and_the_plain_one_is_read(self):
        message = mail("a@b.example", "Hi", "nothing here")
        message.add_alternative("<i>urgent</i>", subtype="html")
        message.add_attachment("financial", filename="a.txt")
        letter = nm.parse(message.as_bytes(policy=SMTP), "k", 1)
        self.assertEqual(nm.contains(letter.everything, self.WORDS),
                         list(self.WORDS))
        self.assertTrue(letter.text.startswith("nothing here"))
        self.assertNotIn("urgent", letter.text)

    def test_a_broken_message_is_still_a_letter(self):
        for raw in (b"", b"\xff\xfe\x00", b"Subject: =?utf-8?b?//8=?=\r\n\r\n",
                    b"From: <<<>>>\r\nContent-Type: text/plain; "
                    b"charset=\"nope\"\r\n\r\n\xffurgent",
                    b"Subject: a\r\n b\x00\r\n\r\n=?x?q?=ED=A0=80?="):
            with self.subTest(raw):
                letter = nm.parse(raw, "k", 1)
                letter.prompt().encode("utf-8")
                self.assertNotIn("\n", letter.subject + letter.sender)
        with mock.patch.object(nm, "_parse", side_effect=RuntimeError):
            letter = nm.parse(b"urgent \xff", "k", 1)
        self.assertTrue(letter.cut)
        self.assertIn("urgent", letter.everything)

    def test_a_message_past_the_limit_says_it_was_cut(self):
        long = mail("a@b.example", "Long", "word " * (nm.LIMIT // 5))
        with inbox((long, THREAD[4])) as (_, login), \
                nm.Reader(login, ()) as reader:
            self.assertTrue(reader.read(1).cut)
            self.assertFalse(reader.read(2).cut)


@contextlib.contextmanager
def dovecot(password: str):
    """A real server, on loopback, for this test alone."""
    root = Path(tempfile.mkdtemp(prefix="dovecot"))
    process = None
    try:
        root.chmod(0o755)
        (root / "run").mkdir()
        (root / "mail").mkdir()
        shutil.chown(root / "mail", "nobody", "nogroup")
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        (root / "conf").write_text(f"""
base_dir={root}/run
state_dir={root}/run
log_path={root}/log
protocols=imap
listen=127.0.0.1
ssl=no
disable_plaintext_auth=no
mail_location=maildir:{root}/mail/%u
first_valid_uid=0
passdb {{
  driver=static
  args=password={password}
}}
userdb {{
  driver=static
  args=uid=nobody gid=nogroup home={root}/mail/%u
}}
service imap-login {{
  inet_listener imap {{
    port={port}
  }}
  inet_listener imaps {{
    port=0
  }}
}}
""", encoding="utf-8")
        process = subprocess.Popen(["dovecot", "-F", "-c", str(root / "conf")],
                                   stderr=subprocess.DEVNULL)
        for _ in range(200):
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                time.sleep(0.05)
        yield port
    finally:
        if process is not None:
            process.terminate()
            process.wait(timeout=20)
        shutil.rmtree(root, ignore_errors=True)


@unittest.skipUnless(shutil.which("dovecot") and hasattr(os, "geteuid")
                     and os.geteuid() == 0, "needs dovecot, run as root")
class TestAgainstDovecot(unittest.TestCase):
    ASKED = (
        *(("SEARCH", *words) for words in (
            ("ALL",), ("FROM", f'"{DOCTOR}"'), ("CC", f'"{DOCTOR}"'),
            ("OR", "FROM", '"bo@"', "SUBJECT", '"lunch"'),
            ("NOT", "FROM", '"bo@"'), ("SUBJECT", '"re:"'), ("UID", "2:3"),
            ("UID", "2,4"), ("UID", "99"), ("UNKEYWORD", "$ToRead"),
            ("UNSEEN",), ("SINCE", "10-Aug-2026"),
            ("BEFORE", "10-Aug-2026"))),
        *(("FETCH", "1:4", items) for items in (
            "(FLAGS)", "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID IN-REPLY-TO "
            "REFERENCES)])", "(BODY.PEEK[]<0.50>)", "(BODY.PEEK[]<20.9999>)",
            "(RFC822.SIZE)", "(BODY.PEEK[HEADER])")),
        ("STORE", "3", "+FLAGS.SILENT", "($ToRead)"),
        ("SEARCH", "KEYWORD", "$toread"), ("FETCH", "3", "(FLAGS)"),
        ("STORE", "3", "-FLAGS.SILENT", "($toread)"),
        ("FETCH", "3", "(FLAGS)"), ("FETCH", "99", "(FLAGS)"))

    def answers(self, port: int) -> list:
        found = []
        imap = imaplib.IMAP4("127.0.0.1", port)
        imap.login("ada", "sesame")
        for n, message in enumerate(THREAD):
            imap.append("INBOX", "", f'"{8 + n:02}-Aug-2026 12:00:00 +0000"',
                        message.as_bytes(policy=SMTP))
        imap.select("INBOX")
        for asked in self.ASKED:
            status, rows = imap.uid(*asked)
            found.append((asked, status, sorted(re.sub(
                rb"\\Recent ?| (?=\))", b"", b" ".join(row) if isinstance(
                    row, tuple) else row) for row in rows
                if row not in (None, b")"))))
        imap.logout()
        return found

    def test_the_stand_in_answers_as_dovecot_does(self):
        server = nm.ImapServer({"ada": "sesame"})
        # APPEND's date is not kept here, so the days are set by hand
        deliver, days = server.deliver, iter(range(8, 20))
        server.deliver = lambda user, raw: deliver(  # type: ignore
            user, raw, datetime(2026, 8, next(days), 12, tzinfo=timezone.utc))
        try:
            mine = self.answers(server.port)
        finally:
            server.stop()
        with dovecot("sesame") as port:
            theirs = self.answers(port)
            login = nm.Login("127.0.0.1", port, "ada", "sesame", False)
            with nm.Reader(login, [DOCTOR]) as reader:
                self.assertEqual(reader.sealed, {1, 2, 4, 6})
                self.assertEqual(reader.read(3).subject, "News ☃")
            with nm.Filer(login) as filer:
                filer.flag(3, True)
                self.assertTrue(filer.flagged(3))
                filer.flag(3, False)
                self.assertFalse(filer.flagged(3))
        for ours, real in zip(mine, theirs):
            with self.subTest(ours[0]):
                self.assertEqual(ours, real)


if __name__ == "__main__":
    unittest.main()
