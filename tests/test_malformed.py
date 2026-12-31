"""
test_malformed.py — Araç, BİLEREK gönderdiği bozuk mesajlarda çökmemeli.

Ölçülen durum (düzeltmeden önce): elle yazılmış 46 bozuk örneğin 7'sinde
alıcı ya da doğrulayıcı exception atıyordu; alıcıdaki exception teslim edilmiş
mesajı "IMAP kontrol edilemedi" diye raporlatıyordu. Ayrıca mesajlar gönderim
öncesi ``email`` paketiyle yeniden yazıldığı için bozukluklarını yitiriyordu.
"""
from __future__ import annotations

import base64
import json
import random
import smtplib
import socket
import threading

import pytest

import mime_safe
import verifier
from analyzer import MailAnalyzer
from receiver import MailReceiver, Pop3Receiver
from sender import MailSender, dot_stuff

H = b"From: a@x\r\nTo: b@y\r\nSubject: %s\r\nMessage-ID: <1@x>\r\nMIME-Version: 1.0\r\n"
B64 = base64.b64encode("ğüşıöç merhaba".encode() * 20)


def _nested(depth: int) -> bytes:
    body = b"x"
    for i in range(depth):
        body = (b'Content-Type: multipart/mixed; boundary="B%d"\r\n\r\n--B%d\r\n' % (i, i)
                + body + b"\r\n--B%d--\r\n" % i)
    return H % b"s" + body


SAMPLES = {
    "kapanmayan boundary": H % b"s" + b'Content-Type: multipart/mixed; boundary="B"\r\n\r\n--B\r\nContent-Type: text/plain\r\n\r\nmerhaba\r\n',
    "boundary yok": H % b"s" + b"Content-Type: multipart/mixed\r\n\r\n--B\r\nContent-Type: text/plain\r\n\r\nmerhaba\r\n--B--\r\n",
    "bos boundary": H % b"s" + b'Content-Type: multipart/mixed; boundary=""\r\n\r\n----\r\n\r\nx\r\n------\r\n',
    "yanlis boundary": H % b"s" + b'Content-Type: multipart/mixed; boundary="A"\r\n\r\n--B\r\n\r\nx\r\n--B--\r\n',
    "kirik base64": H % b"s" + b"Content-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: base64\r\n\r\n" + B64[:-3] + b"!!*\r\n",
    "bilinmeyen CTE": H % b"s" + b"Content-Type: text/plain\r\nContent-Transfer-Encoding: x-rot13\r\n\r\nabc\r\n",
    "uuencode bozuk": H % b"s" + b"Content-Type: text/plain\r\nContent-Transfer-Encoding: x-uuencode\r\n\r\nbegin 644 a\r\nZZZ\r\nend\r\n",
    "olmayan charset": H % b"s" + b"Content-Type: text/plain; charset=klingon-8\r\n\r\nabc\r\n",
    "charset NUL baytli": H % b"s" + b'Content-Type: text/plain; charset="utf-8\x00"\r\n\r\nabc\r\n',
    "charset ham 8bit": H % b"s" + b"Content-Type: text/plain; charset=\xfe\xff\r\n\r\nabc\r\n",
    "charset 2231 bozuk": H % b"s" + b"Content-Type: text/plain; charset*=foo'bar'%FF%FE\r\n\r\nabc\r\n",
    "charset idna": H % b"s" + b"Content-Type: text/plain; charset=idna\r\n\r\n\xc4\x9f" + b"a" * 80 + b"\r\n",
    "charset undefined": H % b"s" + b"Content-Type: text/plain; charset=undefined\r\n\r\nabc\r\n",
    "charset rot13": H % b"s" + b"Content-Type: text/plain; charset=rot13\r\n\r\nabc\r\n",
    "charset hex": H % b"s" + b"Content-Type: text/plain; charset=hex\r\n\r\nabc\r\n",
    "charset unicode_escape": H % b"s" + b"Content-Type: text/plain; charset=unicode_escape\r\n\r\n\\x\r\n",
    "ham 8bit konu": H % "Şifre ğüş".encode() + b"\r\nabc\r\n",
    "bozuk encoded-word": H % b"=?utf-8?B?!!!?= =?utf-8?Q?=ZZ?=" + b"\r\nabc\r\n",
    "encoded-word bilinmeyen": H % b"=?foo?B?YWJj?=" + b"\r\nabc\r\n",
    "encoded-word undefined": H % b"=?undefined?B?YWJj?=" + b"\r\nabc\r\n",
    "encoded-word idna": H % b"=?idna?B?xJ8=?=" + b"\r\nabc\r\n",
    "encoded-word rot13": H % b"=?rot13?Q?abc?=" + b"\r\nabc\r\n",
    "NUL konu": H % b"a\x00b" + b"\r\nabc\r\n",
    "yalin LF": (H % b"s" + b"\r\nabc\r\n").replace(b"\r\n", b"\n"),
    "yalin CR": (H % b"s" + b"\r\nabc\r\n").replace(b"\r\n", b"\r"),
    "baslik yok": b"\r\nsadece govde\r\n",
    "tamamen bos": b"\r\n",
    "iki From/Subject": H % b"s" + b"From: c@z\r\nSubject: ikinci\r\n\r\nabc\r\n",
    "1MB baslik": H % b"s" + b"X-Uzun: " + b"a" * 1_000_000 + b"\r\n\r\nabc\r\n",
    "5000 baslik": H % b"s" + b"".join(b"X-%d: v\r\n" % i for i in range(5000)) + b"\r\nabc\r\n",
    "rfc822 bos": H % b"s" + b"Content-Type: message/rfc822\r\n\r\n",
    "rfc822 base64": H % b"s" + b"Content-Type: message/rfc822\r\nContent-Transfer-Encoding: base64\r\n\r\n" + B64 + b"\r\n",
    "delivery-status bozuk": H % b"s" + b"Content-Type: message/delivery-status\r\n\r\n\r\n\r\n\r\nfoo\r\n",
    "partial": H % b"s" + b'Content-Type: message/partial; number=1; total=3; id="x"\r\n\r\nabc\r\n',
    "external-body": H % b"s" + b"Content-Type: message/external-body; access-type=URL\r\n\r\nContent-Type: image/png\r\n\r\n",
    "dosya adi bozuk 2231": H % b"s" + b"Content-Type: application/pdf; name=a.pdf\r\nContent-Disposition: attachment; filename*=utf-99''%FF%ZZ; filename=b.pdf\r\n\r\nabc\r\n",
    "dosya adi 2231 idna": H % b"s" + b"Content-Type: application/pdf\r\nContent-Disposition: attachment; filename*=idna''%C4%9F\r\n\r\nabc\r\n",
    "dosya adi 2231 eksik parca": H % b"s" + b"Content-Type: application/pdf\r\nContent-Disposition: attachment; filename*1*=b; filename*3=c\r\n\r\nabc\r\n",
    "dosya adi 2231 dev sayi": H % b"s" + b"Content-Type: application/pdf\r\nContent-Disposition: attachment; filename*" + b"9" * 5000 + b"=c\r\n\r\nabc\r\n",
    "Content-Type copu": H % b"s" + b"Content-Type: ;;;===\r\n\r\nabc\r\n",
    "Content-Type iki kez": H % b"s" + b"Content-Type: text/plain\r\nContent-Type: multipart/mixed; boundary=B\r\n\r\n--B\r\n\r\nx\r\n--B--\r\n",
    "bozuk adres": b"From: <<>>@@,;:\r\nTo: =?utf-8?B?!!?= <a@\r\nSubject: s\r\nMessage-ID: <1@x>\r\n\r\nabc\r\n",
    "bozuk tarih": H % b"s" + b"Date: 32 Foo 99999 99:99:99\r\n\r\nabc\r\n",
    "400 kat ic ice": _nested(400),
    "900 kat ic ice": _nested(900),
    "1500 kat ic ice": _nested(1500),
}

EXPECT = {
    "subject": "s", "body_text": "abc",
    "attachments": [{"filename": "a.pdf", "sha256": "0", "size": 1}],
    "address_headers": {"To": [["", "b@y"]]}, "headers_equal": {"X-A": "1"},
    "priority_level": "high", "html_contains": ["x"], "leaf_types": ["text/plain"],
    "declared": {"charset": "utf-8", "cte": "base64"}, "inline": [{"cid": "a", "sha256": "0"}],
}
COMBO = {"sender_server": "ems", "sender_client": "a", "receiver_server": "ems", "receiver_client": "b"}


def _mutations(count: int, seed: int = 7):
    rnd = random.Random(seed)
    base = (H % "=?utf-8?B?xJ/DvMWf?=".encode()
            + b'Content-Type: multipart/mixed; boundary="B"\r\n\r\n--B\r\nContent-Type: text/plain; '
              b"charset=utf-8\r\nContent-Transfer-Encoding: base64\r\n\r\n" + B64
            + b'\r\n--B\r\nContent-Type: application/pdf; name="a.pdf"\r\n'
              b'Content-Disposition: attachment; filename="a.pdf"\r\n\r\nPDF\r\n--B--\r\n')
    for _ in range(count):
        b = bytearray(base)
        for _ in range(rnd.randint(1, 12)):
            p, op = rnd.randrange(len(b)), rnd.random()
            if op < .5:
                b[p] = rnd.randrange(256)
            elif op < .75:
                del b[p:p + rnd.randint(1, 20)]
            else:
                b[p:p] = bytes(rnd.randrange(256) for _ in range(rnd.randint(1, 8)))
        yield bytes(b)


@pytest.fixture(scope="module")
def receiver():
    return MailReceiver({"imap_host": "x", "imap_port": 1, "username": "u", "password": "p"})


@pytest.fixture(scope="module")
def analyzer():
    return MailAnalyzer(api_key="x")


def _full_pass(receiver, analyzer, raw: bytes) -> dict:
    """Mesajın aracın içinden geçtiği bütün okuma adımları."""
    details = receiver._extract_details(mime_safe.parse(raw), raw, "1")
    verifier.verify(EXPECT, raw)
    verifier.channel_checks("pop3", raw, raw, EXPECT)
    verifier.eas_view_checks({"subject": "x", "from": "a@x", "body": "x"}, raw, EXPECT)
    analyzer._build_prompt("plain_text", {"msg_id": "1"}, details, COMBO).encode("utf-8")
    # Sonuç dosyaları UTF-8 yazılır; yalnız surrogate burada patlardı.
    json.dumps({k: v for k, v in details.items() if k != "raw_bytes"},
               ensure_ascii=False).encode("utf-8")
    return details


class TestNoCrash:

    @pytest.mark.parametrize("name", SAMPLES)
    def test_every_reading_stage_survives(self, name, receiver, analyzer):
        details = _full_pass(receiver, analyzer, SAMPLES[name])
        assert details["raw_size"] == len(SAMPLES[name])

    def test_random_mutations(self, receiver, analyzer):
        for raw in _mutations(400):
            _full_pass(receiver, analyzer, raw)

    def test_too_deep_message_is_reported_not_lost(self, receiver, caplog):
        raw = SAMPLES["1500 kat ic ice"]
        details = receiver._extract_details(mime_safe.parse(raw), raw, "1")
        assert details["headers"]["message_id"] == "<1@x>"
        assert "derin" in details["parse_warning"] and "teslim edildi" in caplog.text
        checks = verifier.verify({"subject": "s"}, raw)
        assert [c["passed"] for c in checks if c["name"].startswith("[Kesin]")] == [True]
        assert any("derin" in c["detail"] for c in checks)

    def test_unknown_charset_text_still_readable(self):
        msg = mime_safe.parse(SAMPLES["charset idna"])
        assert mime_safe.part_text(msg).startswith("ğaaa")
        assert mime_safe.decode_header_value("=?idna?B?xJ8=?=") == "ğ"

    def test_filename_with_unusable_charset(self):
        assert mime_safe.filename(mime_safe.parse(SAMPLES["dosya adi 2231 idna"])) == "ğ"

    def test_filename_keeps_inner_spaces_and_unfolds(self):
        raw = b'Content-Disposition: attachment;\r\n filename="iki  bosluk\r\n .pdf"\r\n\r\nx'
        assert mime_safe.filename(mime_safe.parse(raw)) == "iki  bosluk .pdf"

    def test_walk_matches_stdlib_order(self):
        raw = SAMPLES["400 kat ic ice"]
        msg = mime_safe.parse(raw)
        assert [id(p) for p in mime_safe.walk(msg)] == [id(p) for p in msg.walk()]


class TestReceiverFindsMalformed:
    """Teslim edilmiş bozuk mesaj 'kontrol edilemedi' değil 'bulundu' olmalı."""

    @pytest.mark.parametrize("name", ["encoded-word undefined", "encoded-word idna",
                                      "dosya adi 2231 idna", "1500 kat ic ice"])
    def test_imap(self, name, monkeypatch):
        raw = SAMPLES[name]

        class FakeImap:
            def search(self, *_a):
                return "OK", [b"1"]

            def fetch(self, *_a):
                return "OK", [(b"1 (BODY[] {%d}" % len(raw), raw), b")"]

            def logout(self):
                pass

        r = MailReceiver({"imap_host": "x", "imap_port": 1, "username": "u", "password": "p"})
        monkeypatch.setattr(r, "_connect", FakeImap)
        got = r.wait_for_message("<1@x>", "", 0, 1, 0)
        assert r.last_error is None and got and got["raw_bytes"] == raw

    def test_pop3(self, monkeypatch):
        raw = SAMPLES["encoded-word idna"]

        class FakePop:
            def stat(self):
                return 1, len(raw)

            def top(self, *_a):
                return b"+OK", raw.split(b"\r\n"), 0

            def retr(self, *_a):
                return b"+OK", raw[:-2].split(b"\r\n"), 0

            def quit(self):
                pass

        r = Pop3Receiver({"imap_host": "x", "username": "u", "password": "p"})
        monkeypatch.setattr(r, "_connect", FakePop)
        got = r.wait_for_message("<1@x>", "", 0, 1, 0)
        assert r.last_error is None and got["raw_bytes"] == raw


# ═══════════════════════════════════════════════════════════════════
#  Ham gönderim
# ═══════════════════════════════════════════════════════════════════

class RecordingSmtp:
    """Kablodaki DATA baytlarını olduğu gibi saklayan gerçek soketli sunucu."""

    def __init__(self, replies: dict | None = None):
        self.replies = replies or {}
        self.commands: list = []
        self.data: list = []
        self.connections = 0
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._session, args=(conn,), daemon=True).start()

    def _session(self, conn):
        f = conn.makefile("rb")
        send = lambda s: conn.sendall(s.encode() + b"\r\n")  # noqa: E731
        send("220 test ESMTP")
        try:
            while line := f.readline():
                cmd = line.decode("latin-1").strip()
                self.commands.append(cmd)
                key = cmd.upper().split(":")[0].split(" ")[0]
                if key == "EHLO":
                    send("250-test\r\n250-SIZE 1000000\r\n250-8BITMIME\r\n250-SMTPUTF8\r\n250 AUTH PLAIN LOGIN")
                elif key == "AUTH":
                    send("235 ok")
                elif key == "DATA":
                    if self.replies.get("DATA_START"):
                        send(self.replies["DATA_START"])
                        continue
                    send("354 gonder")
                    buf = b""
                    while not (buf.endswith(b"\r\n.\r\n") or buf == b".\r\n"):
                        chunk = f.readline()
                        if not chunk:
                            return
                        buf += chunk
                    self.data.append(buf)
                    if self.replies.get("DATA") == "kop":
                        conn.shutdown(socket.SHUT_RDWR)
                        return
                    send(self.replies.get("DATA", "250 kabul"))
                elif key == "QUIT":
                    send("221 bye")
                    return
                else:
                    send(self.replies.get(key, "250 ok"))
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.sock.close()


@pytest.fixture
def smtp_server():
    made = []

    def make(**kw):
        made.append(RecordingSmtp(**kw))
        return made[-1]
    yield make
    for s in made:
        s.close()


def _sender(server) -> MailSender:
    return MailSender({"smtp_host": "127.0.0.1", "smtp_port": server.port, "smtp_use_tls": False,
                       "username": "u", "password": "p", "test_address": "gonderen@test"})


class TestSendRaw:

    @pytest.mark.parametrize("name", SAMPLES)
    def test_bytes_leave_unchanged(self, name, smtp_server):
        """46 örneğin 10'u eski yolda yolda düzeliyor ya da hiç gönderilemiyordu."""
        srv, raw = smtp_server(), SAMPLES[name]
        result = _sender(srv).send_raw(raw, ["alici@test"])
        assert result["accepted"], result
        wire = srv.data[0]
        assert wire.endswith(b"\r\n.\r\n") or wire == b"\r\n.\r\n"
        got = wire[:-3]                                          # sondaki nokta satırı
        got = got[1:] if got.startswith(b".") else got
        got = got.replace(b"\r\n..", b"\r\n.")
        assert got == (raw if raw.endswith(b"\r\n") else raw + b"\r\n")

    def test_dot_stuffing_only_after_crlf(self):
        assert dot_stuff(b".a\r\n.b\r\nc\n.d\r\n") == b"..a\r\n..b\r\nc\n.d\r\n"
        assert dot_stuff(b"son satir") == b"son satir\r\n"

    def test_rejection_is_a_result_not_an_exception(self, smtp_server):
        srv = smtp_server(replies={"DATA": "554 5.6.0 bozuk MIME"})
        r = _sender(srv).send_raw(SAMPLES["NUL konu"], ["alici@test"])
        assert (r["accepted"], r["stage"], r["code"]) == (False, "DATA", 554)
        assert "bozuk MIME" in r["response"] and not r["connection_lost"]

    def test_recipient_rejected(self, smtp_server):
        srv = smtp_server(replies={"RCPT": "550 yok"})
        r = _sender(srv).send_raw(b"Subject: x\r\n\r\ny\r\n", ["alici@test"])
        assert (r["stage"], r["code"]) == ("RCPT TO", 550) and srv.data == []

    def test_dropped_connection_is_reported(self, smtp_server):
        srv = smtp_server(replies={"DATA": "kop"})
        r = _sender(srv).send_raw(b"Subject: x\r\n\r\ny\r\n", ["alici@test"])
        assert not r["accepted"] and r["connection_lost"] and r["code"] is None

    def test_connection_reused(self, smtp_server):
        srv = smtp_server()
        s = _sender(srv)
        smtp = s._connect()
        for _ in range(5):
            assert s.send_raw(b"Subject: x\r\n\r\ny\r\n", ["alici@test"], smtp=smtp)["accepted"]
        smtp.quit()
        assert srv.connections == 1 and len(srv.data) == 5

    def test_options_follow_server_features(self, smtp_server):
        srv = smtp_server()
        _sender(srv).send_raw("Subject: ğ\r\n\r\ny\r\n".encode(), ["alici@test"],
                              mail_from="", smtputf8=True)
        mail = next(c for c in srv.commands if c.upper().startswith("MAIL"))
        assert mail.upper().startswith("MAIL FROM:<> ")          # boş zarf göndericisi (NDR/MDN)
        assert "BODY=8BITMIME" in mail and "SMTPUTF8" in mail and "size=" in mail

    def test_size_parameter_rejected_then_retried(self, smtp_server):
        srv = smtp_server(replies={"MAIL": "555 Unknown argument : size=20"})
        s = _sender(srv)
        r = s.send_raw(b"Subject: x\r\n\r\ny\r\n", ["alici@test"])
        mails = [c for c in srv.commands if c.upper().startswith("MAIL")]
        assert len(mails) == 2 and "size=" not in mails[1] and r["code"] == 555

    def test_non_ascii_address_without_smtputf8_is_a_result(self, smtp_server):
        """Komut hiç yazılmadığı için bağlantı sağlam kalır ve sonraki mesaj gider."""
        srv = smtp_server()
        s = _sender(srv)
        smtp = s._connect()
        smtp.esmtp_features.pop("smtputf8")
        r = s.send_raw(b"Subject: x\r\n\r\ny\r\n", ["çağrı@test"], smtp=smtp, smtputf8=True)
        assert (r["accepted"], r["unsupported"], r["connection_lost"]) == (False, "smtputf8", False)
        assert s.send_raw(b"Subject: x\r\n\r\ny\r\n", ["alici@test"], smtp=smtp)["accepted"]
        smtp.quit()
        assert srv.connections == 1

    def test_421_marks_connection_lost(self, smtp_server):
        srv = smtp_server(replies={"DATA": "421 cok fazla mesaj"})
        r = _sender(srv).send_raw(b"Subject: x\r\n\r\ny\r\n", ["alici@test"])
        assert r["connection_lost"] and r["code"] == 421


def test_plain_smtplib_would_change_bare_lf():
    """Neden kendi nokta ikilememiz var: smtplib yalın LF'den sonrakini de ikiler."""
    assert smtplib._quote_periods(b"a\n.b\r\n") == b"a\n..b\r\n"
    assert dot_stuff(b"a\n.b\r\n") == b"a\n.b\r\n"
