"""
test_mail_compare.py — Gönderilen ile alınan mesajın karşılaştırması.

İki yönlü ölçülür: sunucunun bozduğu mesaj fark edilmeli, yolda olağan olan
değişiklikler (yeniden kodlama, iz başlıkları) alarm vermemeli.
"""
from __future__ import annotations

import pytest

import mime_safe
from imap_folders import Quoted, parse_fetch, tokenize
from mail_compare import compare, compare_listing, first_diff
from pool import Ctx, build, load_cases
from pool.core import LARGE, TR, attach, inline, multi, text
from sandbox_faults import FAULTS

CASES = [c for c in load_cases() if LARGE not in c.tags]
BY_TITLE = {c.title: c for c in CASES}
# Bu değişikliklerin alıcıya görünen bir etkisi yok (ayrı ayrı doğrulandı).
INVISIBLE = {"truncate": {"YAPI-126"}, "break_lines": {"YAPI-095", "EK-051"}, "strip_8bit": {"YAPI-030"}}


def _message(*parts, headers=()) -> bytes:
    head = {"From": "Ayşe <a@deneme.test>", "To": "<b@deneme.test>", "Subject": "Toplantı", "Message-ID": "<1@deneme.test>",
            "Date": "Thu, 15 Jan 2026 10:30:00 +0300", "MIME-Version": "1.0", **dict(headers)}
    rows = b"".join(f"{k}: {v}\r\n".encode() for k, v in head.items() if v is not None)
    return rows + (parts[0] if len(parts) == 1 else multi("mixed", *parts))


BODY = text(f"Merhaba\n{TR}\nSon satır\n")
PDF = attach("rapor.pdf", b"%PDF-1.4 " + bytes(range(256)) * 4, "application/pdf")


def compare_case(case, received=None):
    ctx = Ctx(case)
    message = build(case, ctx)
    return compare(message.raw, message.raw if received is None else received, case.rule == "ayni",
                   message.expect.get("keep", ()), cleanup_ok=case.category == "guvenlik" and case.rule == "serbest")


def failed(checks) -> list:
    return [c["name"].replace("[Kesin] ", "") for c in checks if not c["passed"]]


def noted(checks) -> list:
    return [c["name"].replace("[Bilgi] ", "") for c in checks if c.get("diff")]


# ────────────────────────────────────────────────────────────────────
#  Bütün havuz üzerinde
# ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("fault", ["", "reencode", "add_trace"])
def test_harmless_changes_never_raise_an_alarm(fault):
    for case in CASES:
        raw = build(case, Ctx(case)).raw
        checks = compare_case(case, FAULTS[fault].transform(raw, {}) if fault else raw)
        assert failed(checks) == [], (case.code, checks)
        assert set(noted(checks)) <= {"Gizli alıcılar"}, (case.code, checks)    # Bcc başlığı bırakılmış mesaj


@pytest.mark.parametrize("fault", sorted(k for k, f in FAULTS.items() if f.transform and k not in ("reencode", "add_trace")))
def test_every_damage_is_noticed(fault):
    changed = 0
    for case in CASES[::4] + [c for c in CASES if c.code in INVISIBLE.get(fault, ())]:
        raw = build(case, Ctx(case)).raw
        damaged = FAULTS[fault].transform(raw, {})
        if damaged == raw:
            continue
        changed += 1
        checks = compare_case(case, damaged)
        assert bool(failed(checks) or noted(checks)) != (case.code in INVISIBLE.get(fault, ())), (case.code, checks)
    assert changed


# ────────────────────────────────────────────────────────────────────
#  Tek tek alanlar
# ────────────────────────────────────────────────────────────────────
class TestFields:

    def test_identical_message(self):
        raw = _message(BODY, PDF)
        checks = compare(raw, raw)
        assert failed(checks) == noted(checks) == []
        names = {c["name"] for c in checks}
        assert {"[Kesin] Konu", "[Kesin] Gövde metni", "[Kesin] Ekler", "[Kesin] Gönderen"} <= names

    @pytest.mark.parametrize("headers,area", [
        ({"Subject": "Toplanti"}, "Konu"), ({"Subject": None}, "Konu"),
        ({"From": "Ayşe <baska@deneme.test>"}, "Gönderen"), ({"From": "Fatma <a@deneme.test>"}, "Gönderen"),
        ({"To": "<c@deneme.test>"}, "Alıcı başlıkları"), ({"Date": "Thu, 15 Jan 2026 11:30:00 +0300"}, "Tarih"),
    ])
    def test_changed_header(self, headers, area):
        checks = compare(_message(BODY), _message(BODY, headers=headers.items()))
        assert failed(checks) == [area]

    def test_same_instant_in_another_zone_is_the_same_date(self):
        checks = compare(_message(BODY), _message(BODY, headers={"Date": "Thu, 15 Jan 2026 07:30:00 +0000"}.items()))
        assert failed(checks) == noted(checks) == []

    def test_lost_renamed_and_damaged_attachment(self):
        sent = _message(BODY, PDF)
        for received, detail in ((_message(BODY), "rapor.pdf: kayıp"),
                                 (_message(BODY, PDF.replace(b"rapor.pdf", b"ek.pdf")), "ek.pdf"),
                                 (_message(BODY, attach("rapor.pdf", b"%PDF-1.4", "application/pdf")), "rapor.pdf")):
            checks = [c for c in compare(sent, received) if not c["passed"]]
            assert [c["name"] for c in checks] == ["[Kesin] Ekler"] and detail in checks[0]["detail"]

    def test_added_footer_is_a_note_but_a_changed_text_fails(self):
        sent = _message(BODY)
        footer = _message(text(f"Merhaba\n{TR}\nSon satır\n\n--\nKVKK uyarısı\n"))
        assert failed(compare(sent, footer)) == [] and noted(compare(sent, footer))
        changed = _message(text("Merhaba\ngusioc GUSIOC\nSon satır\n"))
        assert failed(compare(sent, changed)) == ["Gövde metni"]

    def test_inline_image_is_not_mixed_with_attachments(self):
        logo = inline("logo@x", b"\x89PNG" + b"x" * 40)
        sent = _message(multi("related", text('<p><img src="cid:logo@x"></p>', subtype="html"), logo))
        lost = _message(multi("related", text('<p><img src="cid:logo@x"></p>', subtype="html")))
        assert failed(compare(sent, lost)) == ["Gömülü resimler"]

    def test_broken_message_may_be_repaired_but_not_emptied(self):
        broken = _message(BODY.replace(b"\r\n\r\n", b"\r\n\r\n???", 1))
        repaired = _message(BODY)
        assert failed(compare(broken, repaired, strict=False)) == []
        empty = _message(text(""))
        assert failed(compare(broken, empty, strict=False)) == ["Gövde metni"]

    def test_kept_headers_and_required_lines(self):
        sent = _message(BODY, headers={"X-Kurum-Kodu": "42"}.items())
        without = _message(BODY)
        assert failed(compare(sent, without)) == []
        assert failed(compare(sent, without, keep=["X-Kurum-Kodu"])) == ["Korunması gereken başlıklar"]
        half = _message(text("Merhaba\n"))
        assert "Okunabilir metin" in failed(compare(sent, half, strict=False, must=["Son satır"], cleanup_ok=True))
        assert failed(compare(sent, half, strict=False, cleanup_ok=True)) == []

    def test_signed_part_must_stay_byte_identical(self):
        case = BY_TITLE[next(c.title for c in CASES if c.category == "imza" and build(c, Ctx(c)).expect.get("signed"))]
        raw = build(case, Ctx(case)).raw
        inner = raw.index(b"\r\n\r\n", raw.index(b"\r\n--") + 1) + 4
        touched = raw[:inner] + b" " + raw[inner:]
        assert "İmzalı bölüm" in failed(compare(raw, touched))

    def test_first_difference_is_readable(self):
        shown = first_diff("Sayın Ayşe Öğretmen", "Sayın AyÅŸe Öğretmen")
        assert "giden 'şe Öğretmen'" in shown and "gelen 'ÅŸe Öğretmen'" in shown


# ────────────────────────────────────────────────────────────────────
#  IMAP satırları ve mesaj listesi
# ────────────────────────────────────────────────────────────────────
class TestListing:

    RAW = _message(BODY, headers={"Subject": "=?utf-8?B?VG9wbGFudMSx?=", "From": "Biri <a@deneme.test>"}.items())

    @staticmethod
    def envelope(subject=b"=?utf-8?B?VG9wbGFudMSx?=", mailbox=b"a"):
        person = [["NIL", "NIL", Quoted(mailbox), Quoted(b"deneme.test")]]
        return [Quoted(b"date"), Quoted(subject), person, person, person, person, "NIL", "NIL", "NIL", Quoted(b"<1@deneme.test>")]

    def test_list_view_matches_the_message(self):
        assert compare_listing(self.RAW, self.envelope())["passed"]

    def test_list_view_shows_another_subject_or_sender(self):
        """Sahada görülen hata: mesaj listesinde konu ve gönderen başka görünüyordu."""
        for envelope in (self.envelope(subject=b"Baska konu"), self.envelope(mailbox=b"baska")):
            assert not compare_listing(self.RAW, envelope)["passed"]
        assert not compare_listing(self.RAW, None, "NO")["passed"]

    def test_fetch_rows_with_literals_and_flags(self):
        rows = parse_fetch([(b'1 (UID 5 BODY[] {5}', b'hello'), b')', b'2 (UID 6 FLAGS (\\Seen))',
                            (b'3 (UID 7 ENVELOPE ("d" {3}', b'a"b'), b' NIL) BODYSTRUCTURE ("text" "plain"))'])
        assert [r["UID"] for r in rows] == ["5", "6", "7"]
        assert rows[0]["BODY[]"] == b"hello" and rows[2]["ENVELOPE"][1] == b'a"b'

    def test_deep_structure_does_not_overflow(self):
        assert tokenize(b"(" * 5000 + b")" * 5000, [])

    @pytest.mark.parametrize("line", [b"(", b")", b'"abc', b"BODY[x", b"\x009\x00"])
    def test_broken_line_is_refused(self, line):
        with pytest.raises(ValueError):
            tokenize(line, [])
        assert parse_fetch([line]) == []


def test_split_message_and_parts_stay_readable():
    assert mime_safe.split_message(b"A: b\r\n\r\nx")[0] == b"A: b"
