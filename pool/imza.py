"""pool/imza.py — İmza ve şifreleme: S/MIME ve PGP.

İmzalar bir kez üretilip ``imza_veri.py`` içine konmuştur. ``signed`` beklentisi
olan mesajda imzalı bölüm alıcıda bayt bayt aynı olmalıdır; aksi hâlde imza bozulur.
"""
from __future__ import annotations

from pool import files
from pool.core import CRLF, PoolMessage, attach, b64, crlf, leaf, line, multi, rfc822, text
from pool.imza_veri import BLOBS, ENTITIES


def _smime(entity: bytes, signature: bytes, micalg: str = "sha-256", old: bool = False, name: str = "smime.p7s") -> bytes:
    kind = "application/x-pkcs7-signature" if old else "application/pkcs7-signature"
    part = leaf(f'{kind}; name="{name}"', signature, "base64", ("Content-Disposition", f'attachment; filename="{name}"'))
    return multi("signed", entity, part, params=f'; protocol="{kind}"; micalg={micalg}')


def _p7m(data: bytes, kind: str = "signed-data", ctype: str = "application/pkcs7-mime") -> bytes:
    return leaf(f'{ctype}; smime-type={kind}; name="smime.p7m"', data, "base64", ("Content-Disposition", 'attachment; filename="smime.p7m"'))


def _pgp(entity: bytes, signature: bytes) -> bytes:
    return multi("signed", entity, leaf('application/pgp-signature; name="signature.asc"', signature, "7bit",
                                        ("Content-Description", "OpenPGP digital signature"),
                                        ("Content-Disposition", 'attachment; filename="signature.asc"')),
                 params='; micalg=pgp-sha512; protocol="application/pgp-signature"')


def register(r) -> None:
    add = r.add
    valid = "İmza var ve içerik değişmemiş görünmeli (sertifika tanınmıyor uyarısı normaldir)."
    readable = "Mesaj metni okunmalı."
    locked = "Anahtar sizde olmadığı için açılmaz; mesaj listede görünmeli, smime.p7m kaybolmamalı."

    def signed(title, severity, entity, *, look=valid, ok=True, make=None):
        build = make or (lambda: _smime(ENTITIES[entity], BLOBS[f"imza_{entity}"]))
        add(title, severity, "ayni", lambda c: PoolMessage(c.msg(build()), expect={"signed": True} if ok else {}), look)

    signed("S/MIME imzalı düz metin", "kritik", "duz")
    signed("S/MIME imzalı, quoted-printable", "yuksek", "qp")
    signed("S/MIME imzalı, 8 bit Türkçe", "yuksek", "bit8")
    signed("S/MIME imzalı, satır sonu boşluklu", "yuksek", "bosluk")
    signed("S/MIME imzalı, From ve nokta ile başlayan satırlar", "yuksek", "from")
    signed("S/MIME imzalı HTML", "yuksek", "html")
    signed("S/MIME imzalı, PDF ekli", "kritik", "ekli", look=valid + " PDF açılmalı.")
    plain = ENTITIES["duz"]
    signed("S/MIME imzalı, eliptik eğri anahtarı", "orta", "duz", make=lambda: _smime(plain, BLOBS["imza_duz_ec"]))
    signed("S/MIME imzalı, SHA-512", "orta", "duz", make=lambda: _smime(plain, BLOBS["imza_duz_sha512"], "sha-512"))
    signed("S/MIME imzalı, eski SHA-1 özeti", "orta", "duz", make=lambda: _smime(plain, BLOBS["imza_duz_sha1"], "sha1"), look="Zayıf imza uyarısı çıkabilir.")
    signed("S/MIME imzalı, eski tür adı (x-pkcs7-signature)", "yuksek", "duz", make=lambda: _smime(plain, BLOBS["imza_duz"], old=True))
    signed("S/MIME imzalı, sertifikanın süresi dolmuş", "orta", "duz", make=lambda: _smime(plain, BLOBS["imza_duz_eski"]), look="Süresi dolmuş sertifika uyarısı görünmeli.")
    signed("S/MIME imzalı, sertifika mesajda yok", "orta", "duz", make=lambda: _smime(plain, BLOBS["imza_duz_sertifikasiz"]), look="İmza doğrulanamadı uyarısı görünebilir.")
    signed("S/MIME imzalı, micalg yazılmamış", "orta", "duz", make=lambda: _smime(plain, BLOBS["imza_duz"]).replace(b"; micalg=sha-256", b"", 1))
    signed("S/MIME imzalı ama içerik sonradan değiştirilmiş", "kritik", "duz", ok=False,
           make=lambda: _smime(ENTITIES["qp"], BLOBS["imza_duz"]), look="İmza geçersiz uyarısı görünmeli.")
    signed("S/MIME imzası bozuk (rastgele veri)", "yuksek", "duz", ok=False,
           make=lambda: _smime(plain, b"bozuk imza verisi" * 20), look="İmza geçersiz uyarısı görünmeli; metin okunmalı.")
    signed("S/MIME imzası boş dosya", "orta", "duz", ok=False, make=lambda: _smime(plain, b""), look=readable)
    add("S/MIME imzalı mesaj, imza eki eksik", "orta", "okunur", lambda c: c.msg(multi(
        "signed", text(c.body()), params='; protocol="application/pkcs7-signature"; micalg=sha-256')), readable)
    add("S/MIME kapalı imza (smime.p7m)", "yuksek", "ayni", lambda c: c.msg(_p7m(BLOBS["opak"])), "Metin imzayla birlikte görünmeli.")
    add("S/MIME kapalı imza, eski tür adı", "orta", "ayni", lambda c: c.msg(_p7m(BLOBS["opak"], ctype="application/x-pkcs7-mime")), "Metin imzayla birlikte görünmeli.")
    add("S/MIME kapalı imza, octet-stream türünde", "orta", "ayni", lambda c: c.msg(leaf(
        'application/octet-stream; name="smime.p7m"', BLOBS["opak"], "base64", ("Content-Disposition", 'attachment; filename="smime.p7m"'))), "Dosya eki kaybolmamalı.")
    add("S/MIME şifreli (AES-256)", "yuksek", "ayni", lambda c: c.msg(_p7m(BLOBS["sifreli"], "enveloped-data")), locked)
    add("S/MIME şifreli (eski 3DES)", "orta", "ayni", lambda c: c.msg(_p7m(BLOBS["sifreli_eski"], "enveloped-data")), locked)
    add("S/MIME imzalı ve şifreli", "yuksek", "ayni", lambda c: c.msg(_p7m(BLOBS["imzali_sifreli"], "enveloped-data")), locked)
    add("S/MIME yalnızca sertifika (certs-only)", "dusuk", "ayni", lambda c: c.msg(multi("mixed", text(c.body()), leaf(
        'application/pkcs7-mime; smime-type=certs-only; name="smime.p7c"', BLOBS["sertifika"], "base64",
        ("Content-Disposition", 'attachment; filename="smime.p7c"')))), "Sertifika eki görünmeli.")
    add("İmzalı mesajın dışına altbilgi eklenmiş", "yuksek", "ayni", lambda c: PoolMessage(c.msg(multi(
        "mixed", _smime(plain, BLOBS["imza_duz"]), text(f"Liste altbilgisi {c.marker}\n"))), expect={"signed": True}), "İmza ve altbilgi görünmeli.")
    add("İletilen mesaj S/MIME imzalı", "orta", "ayni", lambda c: PoolMessage(c.msg(multi(
        "mixed", text(c.body()), rfc822(c.msg(_smime(plain, BLOBS["imza_duz"]))))), expect={"signed": True}), "Ekteki mesaj açılmalı.")
    add("İki kez imzalanmış mesaj (iç içe)", "orta", "ayni", lambda c: PoolMessage(
        c.msg(_smime(_smime(plain, BLOBS["imza_duz"]), BLOBS["imza_html"])), expect={"signed": True}), readable)

    # ── PGP ────────────────────────────────────────────────────────
    entity = ENTITIES["pgp"]
    add("PGP/MIME imzalı", "yuksek", "ayni", lambda c: PoolMessage(c.msg(_pgp(entity, crlf(BLOBS["pgp_imza"]))), expect={"signed": True}),
        "Metin ve signature.asc eki görünmeli.")
    add("PGP/MIME şifreli", "yuksek", "ayni", lambda c: c.msg(multi(
        "encrypted", leaf("application/pgp-encrypted", b"Version: 1\r\n", "7bit"),
        leaf('application/octet-stream; name="encrypted.asc"', crlf(BLOBS["pgp_sifreli"]), "7bit", ("Content-Disposition", 'inline; filename="encrypted.asc"')),
        params='; protocol="application/pgp-encrypted"')), "encrypted.asc kaybolmamalı.")
    add("PGP gövde içinde imzalı", "orta", "ayni", lambda c: c.msg(text(BLOBS["pgp_acik"].decode() + f"\n{c.marker}\n", cte="quoted-printable")), readable)
    add("PGP gövde içinde şifreli", "orta", "ayni", lambda c: c.msg(text(BLOBS["pgp_govde_sifreli"].decode() + f"\n{c.marker}\n", cte="7bit")),
        "Şifreli blok satırları bozulmadan görünmeli.")
    add("PGP açık anahtar eki", "dusuk", "ayni", lambda c: c.msg(multi("mixed", text(c.body()), attach(
        "OpenPGP_0x1234.asc", crlf(BLOBS["pgp_anahtar"]), "application/pgp-keys", "7bit"))), "Ek görünmeli.")
    add("Autocrypt başlığı (PGP anahtarı başlıkta)", "dusuk", "ayni", lambda c: c.msg(text(c.body()), (
        "Autocrypt", b"addr=" + c.sender.encode() + b"; keydata=\r\n " + b64(b"anahtar" * 40).strip().replace(CRLF, b"\r\n "))), readable)
    add("Kayıtlı e-posta (KEP) benzeri düzen", "yuksek", "ayni", lambda c: PoolMessage(c.msg(_smime(multi(
        "mixed", text(c.body("Kayıtlı ileti")), attach("eyazisma.eyp", files.archive({"ustyazi.pdf": files.pdf()}), "application/octet-stream"),
        rfc822(c.msg(text(c.body("Özgün ileti"))))), BLOBS["imza_duz"])), expect={"signed": True}), "Metin, .eyp eki ve özgün ileti görünmeli (imza bilerek geçersizdir).")
    add("İmza eki var ama mesaj imzalı türde değil", "orta", "ayni", lambda c: c.msg(multi("mixed", text(c.body()), attach(
        "smime.p7s", BLOBS["imza_duz"], "application/pkcs7-signature"))), readable)
    add("İmzalı bölümün satır sonları boşlukla sarılmış başlıklı", "dusuk", "ayni", lambda c: PoolMessage(c.msg(_smime(
        line("Content-Type", "text/plain;\r\n charset=utf-8;\r\n format=flowed") + line("Content-Transfer-Encoding", "8bit") + CRLF
        + crlf(c.body("Başlığı katlanmış imzalı bölüm")), BLOBS["imza_duz"])), expect={"signed": True}),
        "Başlıkların katlanması değişmemeli (imza bilerek geçersizdir).")
