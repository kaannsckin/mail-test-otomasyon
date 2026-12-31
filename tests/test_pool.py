"""
test_pool.py — Mesaj havuzu: her mesaj gerçekten başlığında yazanı sınıyor mu?

Bir havuz mesajının başlığı bir iddiadır ("998 karakterlik satır", "UID yok").
İddia tutmuyorsa mesaj hiçbir şey sınamaz; bu yüzden ölçülebilen her iddia
burada ham baytlar üzerinde ölçülür.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import shutil
import subprocess
import zipfile
from collections import Counter
from dataclasses import replace
from email.utils import getaddresses

import pytest

import mime_safe
import pool.__main__ as pool_cli
from pool import CATEGORIES, RULES, SEVERITIES, Ctx, build, load_cases, user_cases
from pool.core import (LARGE, MARKER_HEADER, MARKER_RE, OWN_CONNECTION, PAST_BUG, RISKY, SECOND_BOX, TWIN_BOX,
                       UTF8_SMTP, Registry)
from pool.imza_veri import ENTITIES
from sandbox_server import EXTRA_ACCOUNTS, TWIN_ADDRESS, Sandbox
from sender import MailSender

CASES = load_cases()
BY_TITLE = {c.title: c for c in CASES}
TAGS = {PAST_BUG, RISKY, LARGE, UTF8_SMTP, OWN_CONNECTION, SECOND_BOX, TWIN_BOX}
# Gerçek hesap adresleri deneme adreslerinden uzundur; iddialar onlarla da tutmalı.
REAL = dict(run="a1b2c3d4", sender="otomasyon.gonderen@posta.uzun-alan-adi.example.org",
            to="otomasyon.alici@baska-uzun-alan-adi.example.com")


def raw(title: str, **context) -> bytes:
    case = BY_TITLE[title]
    return build(case, Ctx(case, **context)).raw


def parsed(title: str, **context):
    return mime_safe.parse(raw(title, **context))


def head(title: str, **context) -> list:
    return raw(title, **context).split(b"\r\n\r\n", 1)[0].split(b"\r\n")


def header_value(title: str, name: str, **context) -> bytes:
    """Başlığın ham değeri (katlama satırlarıyla)."""
    match = re.search(rb"(?:^|\r\n)" + name.encode() + rb": ?(.*?)(?=\r\n[^ \t]|\r\n\r\n)",
                      raw(title, **context), re.S | re.I)
    return match.group(1)


def longest(title: str, **context) -> int:
    return max(map(len, raw(title, **context).split(b"\r\n")))


def leaves(title: str, prefix: str = "", **context) -> list:
    return [p for p in mime_safe.walk(parsed(title, **context))
            if not p.is_multipart() and mime_safe.content_type(p).startswith(prefix)]


def names(title: str) -> list:
    return [mime_safe.filename(p) for p in leaves(title) if mime_safe.filename(p)]


def html(title: str) -> str:
    return mime_safe.payload(leaves(title, "text/html")[0]).decode("utf-8")


def calendar(title: str) -> str:
    text = mime_safe.payload(leaves(title, "text/calendar")[0]).decode("utf-8")
    return text.replace("\r\n ", "")


def depth(message) -> int:
    return 1 + max(map(depth, message.get_payload())) if message.is_multipart() else 0


# ────────────────────────────────────────────────────────────────────
#  Havuzun bütünü
# ────────────────────────────────────────────────────────────────────
class TestCatalogue:

    def test_at_least_a_thousand_messages_in_every_category(self):
        assert len(CASES) >= 1000
        counts = Counter(c.category for c in CASES)
        assert set(counts) == set(CATEGORIES) - {"kendi"}
        assert min(counts.values()) >= 30

    def test_codes_and_titles_are_unique(self):
        assert len({c.code for c in CASES}) == len(CASES)
        assert [t for t, n in Counter(c.title for c in CASES).items() if n > 1] == []

    def test_every_message_has_severity_rule_and_known_tags(self):
        for case in CASES:
            assert case.severity in SEVERITIES and case.rule in RULES and set(case.tags) <= TAGS, case.code
            assert case.expected.startswith(RULES[case.rule])
            assert re.fullmatch(CATEGORIES[case.category][0] + r"-\d{3}", case.code)
        assert {c.severity for c in CASES} == set(SEVERITIES)

    def test_no_message_is_a_copy_of_another(self):
        """Kod, başlık ve açıklama eşitlenince iki mesajın baytları aynı kalmamalı."""
        seen = {}
        for case in CASES:
            plain = replace(case, code="AYNI-000", title="Başlık", look="", rule="ayni")
            message = case.maker(Ctx(plain))
            data = message if isinstance(message, bytes) else message.raw
            route = () if isinstance(message, bytes) else (message.recipients, message.mail_from)
            key = (hashlib.sha256(data).digest(), route)
            assert key not in seen, f"{case.code} ({case.title}) = {seen[key]}"
            seen[key] = f"{case.code} ({case.title})"

    def test_messages_are_the_same_in_every_run_except_the_run_id(self):
        for case in CASES:
            if LARGE in case.tags:
                continue
            first, again = build(case, Ctx(case)), build(case, Ctx(case))
            assert first == again, case.code
            other = build(case, Ctx(case, run="0f0f0f0f"))
            assert other.raw != first.raw and len(other.raw) == len(first.raw), case.code

    def test_every_message_carries_its_code(self):
        """Alıcıda eşleştirme bu işaretle yapılır (Message-ID'si bozuk mesajda da)."""
        for case in CASES:
            message = build(case, Ctx(case, run="a1b2c3d4"))
            found = MARKER_RE.search(message.raw)
            assert found and found.groups() == (b"a1b2c3d4", case.code.encode()), case.code

    def test_catalogue_file_is_up_to_date(self):
        """Kodlar sonuç arşivlerinde geçer: araya mesaj eklemek eski kodları kaydırmamalı.

        Yeni mesaj kategorinin SONUNA eklenir, sonra ``python -m pool --write-catalog``.
        """
        with open(pool_cli.CATALOG, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f, delimiter=";"))
        assert tuple(rows[0]) == pool_cli.COLUMNS
        assert rows[1:] == pool_cli.catalog_rows(), "katalog eski: python -m pool --write-catalog"

    def test_wrong_severity_or_rule_is_refused(self):
        with pytest.raises(ValueError):
            Registry("ek").add("x", "acil", "ayni", lambda c: b"")
        with pytest.raises(ValueError):
            Registry("ek").add("x", "orta", "belki", lambda c: b"")


# ────────────────────────────────────────────────────────────────────
#  Başlıktaki sayılar
# ────────────────────────────────────────────────────────────────────
class TestMeasuredClaims:

    @pytest.mark.parametrize("context", [{}, REAL], ids=["deneme", "gercek-adres"])
    def test_header_sizes(self, context):
        assert max(map(len, head("998 karakterlik başlık satırı (üst sınır)", **context))) == 998
        assert max(map(len, head("999 karakterlik başlık satırı (sınırın üstü)", **context))) == 999
        for title, length in (("Konu 1.500 karakter, tek satır", 1500), ("Konu 255 karakter", 255),
                              ("Konu 1.000 karakter, düzgün katlanmış", 1000)):
            assert len(mime_safe.header(parsed(title, **context), "Subject")) == length, title
        assert b"\r\n" not in header_value("Konu 1.500 karakter, tek satır", "Subject", **context)
        assert max(map(len, head("Konu 1.000 karakter, düzgün katlanmış", **context))) <= 78
        assert len(header_value("Message-ID 400 karakter", "Message-ID", **context)) == 400
        assert len(header_value("30 KB'lık tek başlık", "X-Veri", **context)) >= 30_000
        assert sum(len(r) + 2 for r in head("Toplam 100 KB başlık", **context)) >= 100_000
        assert len(head("1.000 başlık satırı", **context)) >= 1000

    def test_repeated_headers(self):
        for title, name, count in (("30 Received satırı", b"Received", 30),
                                   ("120 Received satırı (posta döngüsü koruması)", b"Received", 120),
                                   ("Aynı özel başlık 100 kez", b"X-Tekrar", 100),
                                   ("İki farklı konu satırı", b"Subject", 2), ("İki farklı From satırı", b"From", 2),
                                   ("İki To satırı", b"To", 2), ("İki farklı Message-ID", b"Message-ID", 2),
                                   ("İki MIME-Version satırı", b"MIME-Version", 2)):
            assert sum(r.startswith(name + b":") for r in head(title)) == count, title

    def test_missing_headers(self):
        for title, name in (("To başlığı yok", "To"), ("From başlığı yok", "From"), ("Konu başlığı yok", "Subject"),
                            ("Date başlığı yok", "Date"), ("Message-ID başlığı yok", "Message-ID"),
                            ("MIME-Version yok, metin Türkçe", "MIME-Version")):
            assert parsed(title).get(name) is None, title
            assert parsed("Ek türü: PDF").get(name) is not None

    def test_reference_chains(self):
        value = header_value("Konuşma başlığı: References 50 kimlik, katlanmış", "References")
        assert value.count(b"<mto.") == 50 and value.count(b"\r\n") == 49
        assert header_value("Konuşma başlığı: References 400 kimlik", "References").count(b"<mto.") == 400
        value = header_value("Konuşma başlığı: References tek satırda, 1.500 karakterden uzun", "References")
        assert len(value) > 1500 and b"\r\n" not in value

    @pytest.mark.parametrize("context", [{}, REAL], ids=["deneme", "gercek-adres"])
    def test_line_and_buffer_boundaries(self, context):
        """Adres uzunluğu değişse de sınır tam yerinde kalmalı."""
        for number, size in (("76", 76), ("998", 998), ("999", 999), ("1.000", 1000), ("2.049", 2049),
                             ("10.000", 10_000), ("100.000", 100_000)):
            rows = raw(f"{number} karakterlik satır", **context).split(b"\r\n")
            assert [len(r) for r in rows if r.startswith(b"<uu")] == [size]
        assert [r for r in raw("998 baytlık satır, Türkçe harflerle dolu", **context).split(b"\r\n")
                if len(r) == 998] == ["ş".encode() * 499]
        for number, size in (("65.535", 65_535), ("65.536", 65_536), ("65.537", 65_537)):
            assert len(raw(f"Mesaj tam {number} bayt", **context)) == size
        for number, size in (("2.048", 2048), ("4.096", 4096), ("8.192", 8192), ("16.384", 16_384), ("32.768", 32_768)):
            data = raw(f"Tek noktalı satır tam {number} bayt sonra", **context)
            assert data[size - 2:size + 3] == b"\r\n.\r\n"
        for number, size in (("4.096", 4096), ("8.192", 8192)):
            start = f"Tek noktalı satır, {number} bayt sınırı "
            assert (raw(start + "satır sonunun ortasında", **context)[:size][-1:],
                    raw(start + "satır sonunun ortasında", **context)[size:size + 4]) == (b"\r", b"\n.\r\n")
            assert raw(start + "noktadan hemen sonra", **context)[:size].endswith(b"\r\n.")
            assert raw(start + "noktanın ardındaki satır sonunun ortasında", **context)[:size].endswith(b"\r\n.\r")
        for number, size in (("2.048", 2048), ("4.096", 4096), ("8.192", 8192), ("65.536", 65_536)):
            data = raw(f"Türkçe harf {number} bayt sınırının iki yanında", **context)
            assert data[size - 1:size + 1] == "ş".encode()

    def test_attachment_sizes(self):
        for label, size in (("10 KB", 10_000), ("100 KB", 100_000), ("1 MB", 1 << 20), ("3 MB", 3 << 20), ("7 MB", 7 << 20)):
            assert len(mime_safe.payload(leaves(f"{label} ek", "application/")[0])) == size
        assert len(mime_safe.payload(leaves("Metin gövdesi 2 MB")[0])) >= 2 << 20
        for case in CASES:
            size = len(build(case, Ctx(case)).raw) if case.category != "boyut" or LARGE not in case.tags else 9 << 20
            assert (size >= 7 << 20) == (LARGE in case.tags), case.code

    def test_part_counts_and_nesting(self):
        for count in (5, 20, 60, 200):
            assert depth(parsed(f"{count} kat iç içe çok parçalı yapı")) == count
        for count in (100, 500):
            assert len(leaves(f"{count} küçük metin parçası")) == count
        for count in (2, 10, 50, 100, 300):
            assert len(set(names(f"{count} ek"))) == count
        assert len(leaves("On gömülü resim", "image/")) == 10
        for title, length in (("Sınır 70 karakter (izin verilen en uzun)", 70),
                              ("Sınır 200 karakter (izin verilenden uzun)", 200)):
            assert len(re.search(rb'boundary="([^"]+)"', raw(title)).group(1)) == length

    def test_html_sizes(self):
        assert html("HTML: 1.000 satırlık tablo").count("<tr") == 1000
        assert html("HTML: 50 kat iç içe tablo").count("<table") == 50
        assert html("HTML: 500 kat iç içe div").count("<div") == 500
        assert len(re.search(r'href="([^"]+)"', html("HTML: 2.000 karakterlik bağlantı")).group(1)) == 2000
        assert len(html("HTML: 102 KB'tan büyük (Gmail kısaltma sınırı)").encode()) > 102 * 1024
        assert max(map(len, html("HTML: tek satırda 20 KB").encode().split(b"\r\n"))) >= 20_000
        assert longest("HTML: 8 bit ve 5.000 karakterlik satır") == 5000
        only_lf = html("HTML: satır sonları yalnızca LF (base64 içinde)")
        assert "\n" in only_lf and "\r" not in only_lf

    def test_address_counts_and_lengths(self):
        for count in (5, 50, 200, 1000):
            assert len(getaddresses([header_value(f"To satırında {count} alıcı", "To").decode()])) == count
        assert [len(p) for p in header_value("To satırında 64 karakterlik kullanıcı adı", "To").strip(b"<>").split(b"@")][0] == 64
        assert [len(p) for p in header_value("To satırında 250 karakterlik alan adı", "To").strip(b"<>").split(b"@")][1] == 250
        assert len(re.match(rb'"([^"]*)"', header_value("Gönderen adı: 200 karakter", "From")).group(1)) == 200

    def test_file_name_lengths(self):
        for label, length in (("128 karakter", 128), ("255 karakter", 255), ("300 karakter", 300), ("200 Türkçe harf", 200)):
            assert [len(n) for n in names(f"Ek adı: {label}")] == [length]

    def test_calendar_claims(self):
        assert calendar("50 katılımcı").count("ATTENDEE") == 50
        assert len(re.search(r"DESCRIPTION:(.*)\r\n", calendar("2.000 karakterlik açıklama")).group(1)) >= 2000
        assert "UID:" in calendar("Toplantı daveti") and "UID:" not in calendar("Takvim verisinde UID yok")
        event = calendar("Takvim verisinde DTSTART yok").split("BEGIN:VEVENT")[1]
        assert "DTSTART" not in event and "DTEND" in event
        assert "END:VEVENT" not in calendar("Takvim verisinde END:VEVENT yok")
        assert "ORGANIZER" not in calendar("Düzenleyen yazılmamış")
        assert re.search(r"DTSTART[^\r]*:\d{4}13", calendar("Takvim verisinde geçersiz tarih (13. ay)"))

    def test_image_claims(self):
        def png(title):
            data = mime_safe.payload(leaves(title, "image/png")[0])
            return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"), data[25]
        assert png("Çok yüksek çözünürlük (12.000 x 12.000)")[:2] == (12_000, 12_000)
        assert png("1 x 1 piksel saydam resim") == (1, 1, 6)          # 6: saydamlık kanalı var
        assert len(re.search(r'src="data:([^"]+)', html("60 KB'lık data: resmi")).group(1)) >= 60_000


# ────────────────────────────────────────────────────────────────────
#  Karakterler
# ────────────────────────────────────────────────────────────────────
class TestCharacterClaims:

    def test_decomposed_turkish_letters_are_really_decomposed(self):
        """Düzenleyiciler birleşen işaretleri sessizce tek harfe çevirebilir."""
        name = names("Ek adı: ayrık yazılmış Türkçe harfler (macOS)")[0]
        body = mime_safe.payload(leaves("Ayrık yazılmış Türkçe harfler (NFD): gövdede")[0]).decode()
        for text in (name, body):
            assert "g\u0306" in text and "u\u0308" in text and "s\u0327" in text
        assert "ğ" not in name

    def test_invisible_characters_are_present(self):
        direction = mime_safe.payload(leaves("Yön değiştiren gizli karakterler: gövdede")[0]).decode()
        assert "\u202e" in direction and "\u200f" in direction
        zero = mime_safe.payload(leaves("Sıfır genişlikli karakterler: gövdede")[0]).decode()
        assert "\u200b" in zero and "\ufeff" in zero
        assert "\u202e" in names("Uzantı ters yazı karakteriyle gizlenmiş")[0]

    def test_punycode_domains(self):
        domain = header_value("To satırında punycode alan adı (örnek.test)", "To").strip(b"<>").split(b"@")[1]
        assert domain.decode("idna") == "örnek.test"
        fake = header_value("Benzer harfli sahte alan adı (Kiril o)", "From").rstrip(b">").split(b"@")[1].decode("idna")
        assert fake == "\u043ernek.test" != "ornek.test"

    def test_same_text_in_every_turkish_charset(self):
        for charset in ("utf-8", "iso-8859-9", "windows-1254"):
            for cte in ("base64", "quoted-printable", "8bit"):
                part = leaves(f"Türkçe gövde: {charset}, {cte}")[0]
                text = mime_safe.payload(part).decode(charset)
                assert "yağız şoföre" in text and "ğüşıöç ĞÜŞİÖÇ" in text
                assert mime_safe.header(part, "Content-Transfer-Encoding") == cte

    def test_wrong_charset_labels_are_really_wrong(self):
        data = mime_safe.payload(leaves("windows-1254 metin, utf-8 diye etiketli")[0])
        with pytest.raises(UnicodeDecodeError):
            data.decode("utf-8")
        assert "yağız" in data.decode("windows-1254")

    def test_bare_line_endings(self):
        assert b"\r" not in raw("Bütün satır sonları yalnızca LF")
        assert b"\n" not in raw("Gövdedeki satır sonları yalnızca CR").split(b"\r\n\r\n", 1)[1][:-2]
        assert b"\r\r\n" in raw("Satır sonları CR CR LF")
        for title, ending in (("LF . LF", b"ONCE\n.\nNOKTADAN"), ("CRLF . LF", b"ONCE\r\n.\nNOKTADAN"),
                              ("CR . CR", b"ONCE\r.\rNOKTADAN")):
            assert ending in raw(f"Standart dışı mesaj sonu işareti: {title}")


# ────────────────────────────────────────────────────────────────────
#  İmza ve zararlı görünümlü içerik
# ────────────────────────────────────────────────────────────────────
class TestSignatures:

    def test_signed_part_is_byte_identical(self):
        """İmza, bölümün tam baytları üzerinedir; havuz onu değiştirirse imza baştan geçersiz olur."""
        signed = [c for c in CASES if build(c, Ctx(c)).expect.get("signed") and "geçersiz" not in c.expected]
        assert len(signed) >= 10
        for case in signed:
            data = build(case, Ctx(case)).raw
            assert any(entity in data for entity in ENTITIES.values()), case.code

    def test_no_private_key_in_the_repository(self):
        for name in ("imza_veri.py", "imza.py"):
            assert "PRIVATE KEY" not in (pool_cli.CATALOG.parent / name).read_text(encoding="utf-8")

    @pytest.mark.skipif(not shutil.which("openssl"), reason="openssl kurulu değil")
    def test_signatures_verify_and_altered_content_does_not(self, tmp_path):
        def verify(title):
            message = raw(title)
            entity = message[message.index(b'Content-Type: multipart/signed'):]
            path = tmp_path / "imzali.eml"
            path.write_bytes(entity)
            return subprocess.run(["openssl", "cms", "-verify", "-noverify", "-in", str(path)],
                                  capture_output=True).returncode == 0
        for title in ("S/MIME imzalı düz metin", "S/MIME imzalı, 8 bit Türkçe", "S/MIME imzalı, satır sonu boşluklu",
                      "S/MIME imzalı, PDF ekli", "S/MIME imzalı, eliptik eğri anahtarı", "S/MIME imzalı, SHA-512"):
            assert verify(title), title
        for title in ("S/MIME imzalı ama içerik sonradan değiştirilmiş", "S/MIME imzası bozuk (rastgele veri)"):
            assert not verify(title), title


class TestRiskyContent:
    # Dizgiler burada da yazılmaz: dosyayı virüs tarayıcı işaretlerdi. Özetler herkese açık değerlerdir.
    EICAR_SHA256 = "275a021bbfb6489e54d471899f7db9d1663fc695ec2fe2a2c4538aabf651fd0f"
    GTUBE_WORDS = ("STANDARD", "ANTI", "UBE", "TEST", "EMAIL")

    @staticmethod
    def _contents(case) -> bytes:
        """Mesajın ham hâli, çözülmüş parçaları ve ZIP içleri."""
        data = build(case, Ctx(case)).raw
        out = [data]
        for part in mime_safe.walk(mime_safe.parse(data)):
            if part.is_multipart():
                continue
            out.append(mime_safe.payload(part))
            if zipfile.is_zipfile(io.BytesIO(out[-1])):
                with zipfile.ZipFile(io.BytesIO(out[-1])) as archive:
                    out += [archive.read(i) for i in archive.infolist() if not i.flag_bits & 1 and i.file_size < 1000][:50]
        return b"\0".join(out)

    def test_test_strings_are_the_official_ones(self):
        from pool.guvenlik import EICAR, GTUBE
        assert hashlib.sha256(EICAR).hexdigest() == self.EICAR_SHA256
        assert len(GTUBE) == 68 and GTUBE.startswith(b"XJS*C4JD") and GTUBE.endswith(b".34X")
        assert "-".join(self.GTUBE_WORDS[:2]) + "-" + self.GTUBE_WORDS[2] in GTUBE.decode()

    def test_only_risky_messages_contain_them(self):
        """Etiketsiz bir mesajda bulunursa gerçek sunucuya izinsiz virüs dizgisi giderdi."""
        from pool.guvenlik import EICAR, GTUBE
        for case in CASES:
            if LARGE in case.tags:
                continue
            content = self._contents(case)
            assert (EICAR in content or GTUBE in content) == (RISKY in case.tags), case.code
        assert sum(RISKY in c.tags for c in CASES) == 5

    def test_strings_are_not_readable_in_the_repository(self):
        from pool.guvenlik import EICAR, GTUBE
        for path in pool_cli.CATALOG.parent.glob("*.*"):
            data = path.read_bytes()
            assert EICAR[30:] not in data and GTUBE[20:] not in data, path.name

    def test_dangerous_names_hold_plain_text(self):
        for case in CASES:
            if case.title.startswith("Tehlikeli uzantılı ek"):
                part = [p for p in mime_safe.walk(mime_safe.parse(build(case, Ctx(case)).raw)) if mime_safe.filename(p)][0]
                assert mime_safe.payload(part).startswith(b"Bu dosya zararsiz")


# ────────────────────────────────────────────────────────────────────
#  Kendi mesajları ve komut
# ────────────────────────────────────────────────────────────────────
class TestOwnMessages:

    def test_eml_files_join_the_pool_with_stable_codes(self, tmp_path):
        (tmp_path / "müşteri şikâyeti.eml").write_bytes(b"Subject: Bir\n\nmerhaba\n")
        (tmp_path / "ikinci.eml").write_bytes(b"Subject: Iki\r\n\r\nmerhaba\r\n")
        (tmp_path / "not.txt").write_text("sayılmaz", encoding="utf-8")
        first = {c.title: c.code for c in user_cases(tmp_path)}
        assert set(first) == {"müşteri şikâyeti", "ikinci"}
        (tmp_path / "arada.eml").write_bytes(b"Subject: Uc\r\n\r\nx\r\n")
        again = {c.title: c.code for c in user_cases(tmp_path)}
        assert first.items() <= again.items() and len(again) == 3

    def test_content_is_sent_as_saved_with_a_marker_on_top(self, tmp_path):
        original = b"Subject: Kendi\r\nFrom: bozuk <\r\n\r\ng\xf6vde\r\n"
        (tmp_path / "a.eml").write_bytes(original)
        case = user_cases(tmp_path)[0]
        message = build(case, Ctx(case, run="a1b2c3d4")).raw
        assert message == f"{MARKER_HEADER}: MTO-a1b2c3d4-{case.code}\r\n".encode() + original

    def test_missing_folder_is_empty(self, tmp_path):
        assert user_cases(tmp_path / "yok") == [] and user_cases("") == []


class TestCommand:

    def test_summary_and_list(self, monkeypatch, capsys):
        monkeypatch.setattr("sys.argv", ["pool"])
        pool_cli.main()
        assert f"{len(CASES)}  toplam" in capsys.readouterr().out
        monkeypatch.setattr("sys.argv", ["pool", "--list", "takvim"])
        pool_cli.main()
        rows = capsys.readouterr().out.splitlines()
        assert len(rows) == sum(c.category == "takvim" for c in CASES) and rows[0].startswith("TAKVIM-001")

    def test_export_leaves_risky_messages_out(self, monkeypatch, capsys, tmp_path):
        monkeypatch.setattr("sys.argv", ["pool", "guvenlik", "--export", str(tmp_path / "cikti")])
        pool_cli.main()
        written = {p.stem for p in (tmp_path / "cikti").glob("*.eml")}
        expected = {c.code for c in CASES if c.category == "guvenlik" and RISKY not in c.tags}
        assert written == expected

    def test_unknown_category_is_explained(self, monkeypatch):
        monkeypatch.setattr("sys.argv", ["pool", "yok"])
        with pytest.raises(SystemExit, match="Bilinmeyen kategori: yok"):
            pool_cli.main()


# ────────────────────────────────────────────────────────────────────
#  Yol: mesaj bozulmadan sunucuya ulaşıyor mu?
# ────────────────────────────────────────────────────────────────────
class TestDelivery:

    def test_every_message_reaches_the_server_byte_for_byte(self):
        """Bozuk mesajı aracın kendisi "düzeltirse" sunucu hiç sınanmamış olur."""
        with Sandbox() as sandbox:
            sender = MailSender(sandbox.config()["ems"])
            roles = {"to": "gmail@deneme.test", "second": f"{EXTRA_ACCOUNTS[0]}@deneme.test",
                     "third": f"{EXTRA_ACCOUNTS[1]}@deneme.test", "twin": TWIN_ADDRESS}
            smtp = sender._connect()
            for case in CASES:
                if LARGE in case.tags:
                    continue
                message = build(case, Ctx(case))
                recipients = [roles.get(r, r) for r in message.recipients]
                result = sender.send_raw(message.raw, recipients, message.mail_from, smtp=smtp,
                                         smtputf8=UTF8_SMTP in case.tags)
                assert result["accepted"], (case.code, result)
                assert sorted(result.get("refused", {})) == sorted(message.expect.get("refuse", [])) or \
                    UTF8_SMTP in case.tags, (case.code, result)
                expected = message.raw if message.raw.endswith(b"\r\n") else message.raw + b"\r\n"
                for address in {a for a in recipients if sandbox.mailbox(a)}:
                    inbox = sandbox.mailbox(address).folders["INBOX"].messages
                    assert inbox[-1].raw.endswith(b"\r\n" + expected), case.code
                    assert len(inbox) == 1, case.code
                    inbox.clear()

    def test_plus_address_and_twin_domain(self):
        with Sandbox() as sandbox:
            sender = MailSender(sandbox.config()["ems"])
            result = sender.send_raw(b"Subject: x\r\n\r\ny\r\n", ["gmail+a@deneme.test", "gmail@deneme.test", TWIN_ADDRESS])
            assert result["accepted"] and "refused" not in result
            assert len(sandbox.messages("gmail@deneme.test")) == 1          # aynı kutuya tek kopya
            assert len(sandbox.messages(TWIN_ADDRESS)) == 1
            assert sender.send_raw(b"\r\n", ["yok@baska.test"])["code"] == 550
            assert sender.send_raw(b"\r\n", ["kisi@disarida.test"])["code"] == 554
