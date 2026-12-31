"""
pool/files.py — Havuzdaki ekler için gerçek (açılabilen) küçük dosyalar.

Depoda ikili dosya taşımamak için hepsi burada üretilir. Tarihler sabittir;
aynı dosya her koşuda aynı baytlarla çıkar.
"""
from __future__ import annotations

import base64
import gzip as _gzip
import io
import struct
import tarfile
import wave
import zipfile
import zlib

_WHEN = (2026, 1, 15, 10, 30, 0)


def pdf(text: str = "Mail Otomasyon deneme belgesi", pages: int = 1, eol: bytes = b"\n") -> bytes:
    """Geçerli PDF 1.4 (çapraz başvuru tablosu, seçilen satır sonuna göre doğru)."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(pages))
               + b"] /Count %d >>" % pages,
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    safe = text.encode("ascii", "replace").replace(b"(", b"[").replace(b")", b"]")
    for number in range(pages):
        stream = b"BT /F1 14 Tf 72 720 Td (" + safe + b" - sayfa %d) Tj ET" % (number + 1)
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents %d 0 R "
                       b"/Resources << /Font << /F1 3 0 R >> >> >>" % (5 + 2 * number))
        objects.append(b"<< /Length %d >>" % len(stream) + eol + b"stream" + eol + stream + eol + b"endstream")
    out, offsets = b"%PDF-1.4" + eol + b"%\xe2\xe3\xcf\xd3" + eol, []
    for index, content in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj" % index + eol + content + eol + b"endobj" + eol
    start, entry_end = len(out), b" \n" if eol == b"\n" else eol        # her satır tam 20 bayt
    out += b"xref" + eol + b"0 %d" % (len(objects) + 1) + eol + b"0000000000 65535 f" + entry_end
    out += b"".join(b"%010d 00000 n" % offset + entry_end for offset in offsets)
    return out + eol.join((b"trailer", b"<< /Size %d /Root 1 0 R >>" % (len(objects) + 1), b"startxref",
                           b"%d" % start, b"%%EOF", b""))


def png(width: int = 48, height: int = 24, color: tuple = (0, 114, 206)) -> bytes:
    """Tek renkli resim; dört bileşenli renkte sonuncusu saydamlıktır (0: saydam)."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    row = b"\0" + bytes(color) * width
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6 if len(color) == 4 else 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * height, 9)) + chunk(b"IEND", b""))


def png_mono(side: int) -> bytes:
    """Çok büyük çözünürlüklü ama birkaç KB'lık siyah-beyaz resim."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    row = b"\0" + b"\xff" * ((side + 7) // 8)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 1, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * side, 9)) + chunk(b"IEND", b""))


def gif(frames: int = 1) -> bytes:
    out = b"GIF89a" + struct.pack("<HHBBB", 2, 2, 0x80, 0, 0) + b"\xff\x00\x00\x00\x00\xff"
    if frames > 1:
        out += b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"
    for number in range(frames):
        out += b"\x21\xf9\x04\x00\x32\x00\x00\x00" + b"\x2c\x00\x00\x00\x00\x02\x00\x02\x00\x00"
        out += b"\x02\x03" + (b"\x04\x02\x05" if number % 2 == 0 else b"\x4c\x12\x05") + b"\x00"
    return out + b"\x3b"


def bmp() -> bytes:
    pixels = b"\x00\x00\xff\x00\xff\x00\x00\x00" * 2
    return b"BM" + struct.pack("<IHHI", 54 + len(pixels), 0, 0, 54) + struct.pack(
        "<IiiHHIIiiII", 40, 2, 2, 1, 24, 0, len(pixels), 2835, 2835, 0, 0) + pixels


def tiff() -> bytes:
    entries = [(256, 3, 1, 8), (257, 3, 1, 8), (258, 3, 1, 8), (259, 3, 1, 1), (262, 3, 1, 1),
               (273, 4, 1, 8), (277, 3, 1, 1), (278, 3, 1, 8), (279, 4, 1, 64)]
    ifd = struct.pack("<H", len(entries)) + b"".join(struct.pack("<HHII", *e) for e in entries) + b"\0" * 4
    return b"II*\0" + struct.pack("<I", 72) + bytes(range(0, 256, 4)) + ifd


def ico() -> bytes:
    image = png(16, 16)
    return struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", 16, 16, 0, 0, 1, 24, len(image), 22) + image


# Pillow ile üretilmiş 8x8 resimler (JPEG ve WebP kodlayıcı standart kütüphanede yok).
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABQODxIPDRQSEBIXFRQYHjIhHhwcHj0sLiQySUBMS0dARkVQWnNiUFVtVkVGZIhlbXd7"
    "gYKBTmCNl4x9lnN+gXz/2wBDARUXFx4aHjshITt8U0ZTfHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8"
    "fHx8fHx8fHz/wAARCAAIAAgDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAP/xAAbEAABBAMAAAAAAAAAAAAAAAAAMTRx"
    "dLGz4v/EABQBAQAAAAAAAAAAAAAAAAAAAAX/xAAXEQEBAQEAAAAAAAAAAAAAAAABAgAR/9oADAMBAAIRAxEAPwCDuxt6zKgBOqZe"
    "GMmSjrv/2Q==")
WEBP = base64.b64decode(
    "UklGRlQAAABXRUJQVlA4IEgAAAAwAgCdASoIAAgAA4BaJbACdLoAEeAFCXy44ADJU7hnGczrOQ6aVPHDOM5RCgf6tjjwgPU/wZPz"
    "4sv/hXEywzL6Rdv01pYwAAA=")

SVG = (b'<svg xmlns="http://www.w3.org/2000/svg" width="120" height="40"><rect width="120" height="40" '
       b'fill="#0072ce"/><text x="10" y="25" fill="#fff">Deneme</text></svg>')


def archive(files: dict, store: bool = False) -> bytes:
    """ZIP; {ad: içerik}."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED if store else zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, _WHEN)
            info.compress_type = zipfile.ZIP_STORED if store else zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
    return out.getvalue()


def locked_zip() -> bytes:
    """Parola korumalı görünen ZIP (şifreleme biti açık; tarayıcı içeriği okuyamaz)."""
    data = bytearray(archive({"gizli.txt": b"\x13\x37" * 40}, store=True))
    data[6] |= 1
    data[data.index(b"PK\x01\x02") + 8] |= 1
    return bytes(data)


def gz(data: bytes) -> bytes:
    return _gzip.compress(data, 9, mtime=0)


def tar(files: dict) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mtime = len(data), 1768462200
            t.addfile(info, io.BytesIO(data))
    return out.getvalue()


_RELS = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns='
         '"http://schemas.openxmlformats.org/package/2006/relationships">{}</Relationships>')
_REL = '<Relationship Id="rId{}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/{}" Target="{}"/>'


def _types(*overrides) -> str:
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Types xmlns='
            '"http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" '
            'ContentType="application/xml"/>' + "".join(
                f'<Override PartName="{name}" ContentType="application/vnd.openxmlformats-officedocument.{kind}+xml"/>'
                for name, kind in overrides) + "</Types>")


def docx(text: str = "Deneme belgesi: ğüşıöç ĞÜŞİÖÇ") -> bytes:
    body = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:document xmlns:w='
            '"http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>'
            f'{text}</w:t></w:r></w:p></w:body></w:document>')
    return archive({"[Content_Types].xml": _types(("/word/document.xml", "wordprocessingml.document.main")),
                    "_rels/.rels": _RELS.format(_REL.format(1, "officeDocument", "word/document.xml")),
                    "word/document.xml": body})


def xlsx(rows=(("Ürün", "Adet"), ("Kâğıt", 12), ("Çanta", 3))) -> bytes:
    cells = "".join("<row>" + "".join(
        f"<c><v>{v}</v></c>" if isinstance(v, (int, float)) else f'<c t="inlineStr"><is><t>{v}</t></is></c>'
        for v in row) + "</row>" for row in rows)
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    return archive({
        "[Content_Types].xml": _types(("/xl/workbook.xml", "spreadsheetml.sheet.main"),
                                      ("/xl/worksheets/sheet1.xml", "spreadsheetml.worksheet")),
        "_rels/.rels": _RELS.format(_REL.format(1, "officeDocument", "xl/workbook.xml")),
        "xl/workbook.xml": f'{head}<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
                           '<sheet name="Sayfa1" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": _RELS.format(_REL.format(1, "worksheet", "worksheets/sheet1.xml")),
        "xl/worksheets/sheet1.xml": f'{head}<worksheet xmlns="{main}"><sheetData>{cells}</sheetData></worksheet>'})


def odt(text: str = "Deneme belgesi: ğüşıöç") -> bytes:
    ns = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
          'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"')
    head = '<?xml version="1.0" encoding="UTF-8"?>\n'
    kind = "application/vnd.oasis.opendocument.text"
    return archive({
        "mimetype": kind,
        "content.xml": f'{head}<office:document-content {ns} office:version="1.2"><office:body><office:text>'
                       f"<text:p>{text}</text:p></office:text></office:body></office:document-content>",
        "META-INF/manifest.xml": f'{head}<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:'
                                 f'xmlns:manifest:1.0" manifest:version="1.2"><manifest:file-entry manifest:full-path="/" '
                                 f'manifest:media-type="{kind}"/><manifest:file-entry manifest:full-path="content.xml" '
                                 'manifest:media-type="text/xml"/></manifest:manifest>'}, store=True)


def wav(seconds: float = 0.2) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(1)
        w.setframerate(8000)
        w.writeframes(bytes(128 + (40 if i // 10 % 2 else -40) for i in range(int(8000 * seconds))))
    return out.getvalue()


RTF = rb"{\rtf1\ansi\ansicpg1254\deff0{\fonttbl{\f0 Arial;}}\f0\fs24 Deneme belgesi: \'f0\'fc\'fe\'fd\'f6\'e7\par}"

VCARD = ("BEGIN:VCARD\r\nVERSION:3.0\r\nN:Çalışkan;Ayşe Gül;;;\r\nFN:Ayşe Gül Çalışkan\r\n"
         "ORG:Örnek Üniversitesi;Bilgi İşlem\r\nEMAIL;TYPE=work:ayse@deneme.test\r\n"
         "TEL;TYPE=cell:+90 555 000 00 00\r\nEND:VCARD\r\n").encode("utf-8")


def ole(text: str = "Deneme") -> bytes:
    """Eski Office dosyası (.doc/.xls/.msg) imzası ve boş bir OLE2 kabı."""
    head = bytearray(512)
    head[:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HHHHH", head, 24, 0x3E, 3, 0xFFFE, 9, 6)
    struct.pack_into("<IIIIIIIII", head, 40, 0, 1, 1, 0, 4096, 0xFFFFFFFE, 0, 0xFFFFFFFE, 0)
    struct.pack_into("<I", head, 76, 0)
    for offset in range(80, 512, 4):
        struct.pack_into("<I", head, offset, 0xFFFFFFFF)
    fat = struct.pack("<II", 0xFFFFFFFD, 0xFFFFFFFE) + b"\xff" * (512 - 8)
    root = bytearray(512)
    name = "Root Entry".encode("utf-16-le")
    root[:len(name)] = name
    struct.pack_into("<HBBIII", root, 64, len(name) + 2, 5, 1, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF)
    struct.pack_into("<II", root, 116, 0xFFFFFFFE, 0)
    for entry in range(128, 512, 128):
        struct.pack_into("<III", root, entry + 68, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF)
    return bytes(head) + fat + bytes(root) + text.encode("utf-16-le")


def tnef(filename: str = "rapor.txt", data: bytes = b"TNEF icindeki dosya\r\n") -> bytes:
    """Outlook'un winmail.dat dosyası: içinde tek bir ek."""
    def attribute(level: int, tag: int, value: bytes) -> bytes:
        return struct.pack("<BII", level, tag, len(value)) + value + struct.pack("<H", sum(value) & 0xFFFF)
    return (struct.pack("<IH", 0x223E9F78, 1) + attribute(1, 0x00089006, struct.pack("<I", 0x00010000))
            + attribute(1, 0x00069007, struct.pack("<II", 1254, 0))
            + attribute(2, 0x00069002, struct.pack("<HIHHI", 1, 0xFFFFFFFF, 0, 0, 0))
            + attribute(2, 0x00018010, filename.encode("cp1254") + b"\0")
            + attribute(2, 0x0006800F, data))
