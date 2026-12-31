"""
sandbox_server.py — Hesapsız yerel deneme ortamı (SMTP + IMAP + POP3).

Gerçek posta hesabı olmadan aracı denemek ve hata yakalama gücünü ölçmek için
yalnızca bu makineden (127.0.0.1) erişilen küçük bir posta sunucusu. Mesajlar
bellekte tutulur, dışarıya hiçbir şey gönderilmez. ``sandbox_faults.py``
içindeki hatalar çalışırken açılıp kapatılabilir.

Komut satırı:
  python main.py --sandbox --scenario plain_text        # deneme ortamında koş
  python main.py --sandbox --fault drop                 # kayıp mesajı yakalıyor mu?
  python sandbox_server.py                              # yalnızca sunucuyu başlat
"""
from __future__ import annotations

import argparse
import base64
import binascii
import logging
import os
import re
import socket
import socketserver
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from email.utils import formatdate, getaddresses, parsedate_to_datetime
from typing import Callable, Optional

import mime_safe
from imap_folders import utf7_decode, utf7_encode
from sandbox_faults import FAULTS, FaultSet, boundary_of, parse_fault_arg, split_message, split_multipart

logger = logging.getLogger(__name__)

DOMAIN = "deneme.test"
PASSWORD = "deneme"
SERVER_LABELS = {"ems": "Deneme EMS", "gmail": "Deneme Gmail", "outlook": "Deneme Outlook"}
EXTRA_ACCOUNTS = ("ikinci", "ucuncu")            # çok alıcılı mesajlar için
TWIN_ADDRESS = "gmail@baska.test"                # aynı kullanıcı adı, başka alan adı
LOCAL_DOMAINS = (DOMAIN, TWIN_ADDRESS.rpartition("@")[2])
DEFAULT_PORTS = {"smtp": 2525, "imap": 2143, "pop3": 2110}
MAX_MESSAGE = 200 * 1024 * 1024
MAX_LINE = 1 << 20
QUOTA_KB = 1024 * 1024
INBOX, JUNK = "INBOX", "Gereksiz E-posta"
_FOLDERS = ((INBOX, ""), ("Gönderilmiş Öğeler", "\\Sent"), ("Taslaklar", "\\Drafts"),
            ("Silinmiş Öğeler", "\\Trash"), (JUNK, "\\Junk"), ("Arşiv", "\\Archive"))
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


# ────────────────────────────────────────────────────────────────────
#  Posta kutuları
# ────────────────────────────────────────────────────────────────────
class StoredMessage:
    __slots__ = ("uid", "raw", "flags", "date", "pop3_hidden", "faults", "_parsed", "_text")

    def __init__(self, uid: int, raw: bytes, flags=(), pop3_hidden: bool = False, faults=()):
        self.uid, self.raw, self.flags = uid, raw, set(flags)
        self.date = datetime.now().astimezone()
        self.pop3_hidden, self.faults = pop3_hidden, list(faults)
        self._parsed = self._text = None

    @property
    def parsed(self):
        if self._parsed is None:
            self._parsed = mime_safe.parse(self.raw)
        return self._parsed

    def header(self, name: str) -> str:
        """Aynı adlı bütün başlıkların çözülmüş metni."""
        try:
            values = self.parsed.get_all(name) or []
        except Exception:  # noqa: BLE001 — bozuk başlık aramayı düşürmesin
            values = []
        return " ".join(mime_safe.unfold(mime_safe.decode_header_value(v)) for v in values)

    @property
    def text(self) -> str:
        if self._text is None:
            self._text = "\n".join(mime_safe.part_text(p) for p in mime_safe.walk(self.parsed)
                                   if mime_safe.content_type(p).startswith("text/"))
        return self._text


class Folder:
    def __init__(self, name: str, use: str = ""):
        self.name, self.use = name, use
        self.uidvalidity = int(time.time())
        self.uidnext = 1
        self.messages: list = []

    def add(self, raw: bytes, flags=(), **meta) -> StoredMessage:
        message = StoredMessage(self.uidnext, raw, flags, **meta)
        self.uidnext += 1
        self.messages.append(message)
        return message


class Mailbox:
    def __init__(self, address: str):
        self.address = address
        self.folders = {name: Folder(name, use) for name, use in _FOLDERS}
        self.pending: list = []               # (zaman, klasör, ham mesaj, ek bilgi)

    def refresh(self) -> None:
        """Süresi dolan gecikmeli mesajları klasöre taşır."""
        now = time.monotonic()
        due = [p for p in self.pending if p[0] <= now]
        if due:
            self.pending = [p for p in self.pending if p[0] > now]
            for _, folder, raw, meta in sorted(due, key=lambda p: p[0]):
                self.folders[folder].add(raw, **meta)

    def find_folder(self, name: str) -> Optional[Folder]:
        if name.upper() == INBOX:
            return self.folders[INBOX]
        return self.folders.get(name)


# ────────────────────────────────────────────────────────────────────
#  Ortak soket sunucusu
# ────────────────────────────────────────────────────────────────────
class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False
    # Windows'ta SO_REUSEADDR dolu porta ikinci kez bağlanmaya izin verir.
    allow_reuse_address = os.name != "nt"

    def __init__(self, address, handler, sandbox: "Sandbox"):
        self.sandbox = sandbox
        self.open_sockets: set = set()
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        self.open_sockets.add(request)
        super().process_request(request, client_address)

    def shutdown_request(self, request):
        self.open_sockets.discard(request)
        super().shutdown_request(request)

    def handle_error(self, request, client_address):
        logger.debug("Deneme sunucusu bağlantı hatası", exc_info=True)


class _Session(socketserver.StreamRequestHandler):
    timeout = 600
    disable_nagle_algorithm = True

    @property
    def sandbox(self) -> "Sandbox":
        return self.server.sandbox

    def write(self, data: bytes) -> None:
        self.wfile.write(data)

    def line(self, text: str) -> None:
        self.write(text.encode("utf-8", "replace") + b"\r\n")

    def handle(self) -> None:
        try:
            self.converse()
        except (OSError, ValueError):          # istemci koptu / soket kapatıldı
            pass


# ────────────────────────────────────────────────────────────────────
#  SMTP
# ────────────────────────────────────────────────────────────────────
_PATH_RE = re.compile(r"^(?:MAIL FROM|RCPT TO):\s*<([^>]*)>\s*(.*)$", re.I)


class SmtpSession(_Session):

    def converse(self) -> None:
        self.user: Optional[Mailbox] = None
        self.delivered = 0
        self._reset()
        self.line(f"220 {DOMAIN} ESMTP Deneme Ortami")
        while True:
            line = self.rfile.readline(MAX_LINE)
            if not line:
                return
            text = line.decode("utf-8", "replace").strip()
            verb = text.split(" ", 1)[0].upper().split(":", 1)[0]
            handler = getattr(self, "smtp_" + verb.lower(), None) if verb.isalpha() else None
            if handler is None:
                self.line("500 5.5.1 Command unrecognized")
            elif handler(text) is False:
                return

    def _reset(self) -> None:
        self.sender: Optional[str] = None
        self.recipients: list = []

    def smtp_ehlo(self, _text):
        self._reset()
        limit = self.sandbox.faults.value("size_limit")
        size = limit * 1024 if limit else MAX_MESSAGE
        self.write("\r\n".join((
            f"250-{DOMAIN}", "250-PIPELINING", f"250-SIZE {size}", "250-8BITMIME",
            "250-SMTPUTF8", "250-ENHANCEDSTATUSCODES", "250 AUTH PLAIN LOGIN", "")).encode())

    def smtp_helo(self, _text):
        self._reset()
        self.line(f"250 {DOMAIN}")

    def smtp_noop(self, _text):
        self.line("250 2.0.0 OK")

    def smtp_rset(self, _text):
        self._reset()
        self.line("250 2.0.0 OK")

    def smtp_vrfy(self, _text):
        self.line("252 2.1.5 Cannot verify, will attempt delivery")

    def smtp_quit(self, _text):
        self.line("221 2.0.0 Bye")
        return False

    def _challenge(self, prompt: str) -> str:
        self.line("334 " + prompt)
        return self.rfile.readline(MAX_LINE).decode("ascii", "replace").strip()

    def smtp_auth(self, text):
        faults = self.sandbox.faults
        words = text.split()
        mechanism = words[1].upper() if len(words) > 1 else ""
        try:
            if mechanism == "PLAIN":
                blob = words[2] if len(words) > 2 else self._challenge("")
                _, user, password = base64.b64decode(blob).decode("utf-8").split("\0")
            elif mechanism == "LOGIN":
                user = words[2] if len(words) > 2 else self._challenge("VXNlcm5hbWU6")
                user = base64.b64decode(user).decode("utf-8")
                password = base64.b64decode(self._challenge("UGFzc3dvcmQ6")).decode("utf-8")
            else:
                self.line("504 5.5.4 Unrecognized authentication type")
                return
        except (ValueError, binascii.Error):
            self.line("501 5.5.2 Cannot decode credentials")
            return
        if faults.hit("login_drop"):
            self.sandbox.log("SMTP girişi", result="bağlantı kesildi", faults=["login_drop"])
            return False
        self.user = self.sandbox.login(user, password)
        if self.user is None:
            self.line("535 5.7.8 Authentication credentials invalid")
        else:
            self.line("235 2.7.0 Authentication successful")

    def smtp_mail(self, text):
        if self.user is None:
            self.line("530 5.7.0 Authentication required")
            return
        match = _PATH_RE.match(text)
        if not match:
            self.line("501 5.5.4 Syntax: MAIL FROM:<address>")
            return
        limit = self.sandbox.faults.value("size_limit")
        size = re.search(r"\bSIZE=(\d+)", match.group(2), re.I)
        if limit and size and int(size.group(1)) > limit * 1024:
            self.sandbox.log(match.group(1), result="ret", code=552, faults=["size_limit"],
                             size=int(size.group(1)))
            self.line("552 5.3.4 Message size exceeds fixed limit")
            return
        self._reset()
        self.sender = match.group(1)
        self.line("250 2.1.0 Sender OK")

    def smtp_rcpt(self, text):
        match = _PATH_RE.match(text)
        if self.sender is None or not match:
            self.line("503 5.5.1 Need MAIL command" if match else "501 5.5.4 Syntax: RCPT TO:<address>")
            return
        address = match.group(1)
        if self.sandbox.mailbox(address) is None:
            local = address.lower().rpartition("@")[2] in LOCAL_DOMAINS
            self.line("550 5.1.1 User unknown" if local else "554 5.7.1 Relay access denied")
            return
        self.recipients.append(address)
        self.line("250 2.1.5 Recipient OK")

    def _read_data(self) -> Optional[bytes]:
        """RFC 5321 §4.1.1.4: yalnızca CRLF.CRLF mesajı bitirir. Yalın LF ya da CR
        ile yazılmış '.' içeriktir (gevşek sunucularda mesaj kaçakçılığına yol açar)."""
        out, line_start = [], True
        while True:
            line = self.rfile.readline(MAX_LINE)
            if not line:
                return None
            if line_start and line == b".\r\n":
                return b"".join(out)
            if line_start and line.startswith(b"."):
                line = line[1:]
            out.append(line)
            line_start = line.endswith(b"\r\n")

    def smtp_data(self, _text):
        if not self.recipients:
            self.line("503 5.5.1 Need RCPT command")
            return
        limit = self.sandbox.faults.value("conn_limit")
        if limit and self.delivered >= limit:
            self.sandbox.log(self.sender, self.recipients, result="bağlantı kapatıldı", code=421,
                             faults=["conn_limit"])
            self.line("421 4.7.0 Too many messages in this connection")
            return False
        self.line("354 End data with <CR><LF>.<CR><LF>")
        raw = self._read_data()
        if raw is None:
            return False
        self.delivered += 1
        self.line(self.sandbox.accept(self.sender or "", self.recipients, raw))
        self._reset()


# ────────────────────────────────────────────────────────────────────
#  IMAP
# ────────────────────────────────────────────────────────────────────
CAPABILITIES = ("IMAP4rev1 LITERAL+ AUTH=PLAIN UIDPLUS MOVE SPECIAL-USE QUOTA NAMESPACE "
                "UNSELECT ID CHILDREN")
_SYSTEM_FLAGS = {f.lower(): f for f in ("\\Seen", "\\Answered", "\\Flagged", "\\Deleted", "\\Draft")}


class _No(Exception):
    pass


class _Bad(Exception):
    pass


class _Str(bytes):
    """Tırnaklı ya da literal değer (atomlardan ayırmak için)."""


def _tokenize(data: bytes, literals: list) -> list:
    """IMAP komut satırını atom (str), dizgi (_Str) ve liste olarak ayırır."""
    pos = 0

    def parse(closing: bool) -> list:
        nonlocal pos
        out = []
        while pos < len(data):
            char = data[pos:pos + 1]
            if char == b" ":
                pos += 1
            elif char == b"(":
                pos += 1
                out.append(parse(True))
            elif char == b")":
                pos += 1
                if closing:
                    return out
                raise _Bad("Fazladan ')'")
            elif char == b'"':
                match = re.compile(rb'"((?:[^"\\]|\\.)*)"', re.S).match(data, pos)
                if not match:
                    raise _Bad("Kapanmayan tırnak")
                pos = match.end()
                out.append(_Str(re.sub(rb"\\(.)", rb"\1", match.group(1), flags=re.S)))
            elif char == b"\0":
                end = data.index(b"\0", pos + 1)
                out.append(_Str(literals[int(data[pos + 1:end])]))
                pos = end + 1
            else:
                start = pos
                while pos < len(data) and data[pos:pos + 1] not in b' ()"\0':
                    if data[pos:pos + 1] == b"[":
                        close = data.find(b"]", pos)
                        if close < 0:
                            raise _Bad("Kapanmayan '['")
                        pos = close
                    pos += 1
                if pos == start:
                    raise _Bad("Çözülemeyen komut")
                out.append(data[start:pos].decode("latin-1"))
        if closing:
            raise _Bad("Kapanmayan '('")
        return out
    return parse(False)


def _text(token) -> str:
    return token.decode("utf-8", "replace") if isinstance(token, bytes) else str(token)


def _imap_date(when: datetime) -> str:
    return when.strftime(f"%d-{_MONTHS[when.month - 1]}-%Y %H:%M:%S %z")


def _search_day(token) -> datetime:
    try:
        day, month, year = _text(token).strip('"').split("-")
        return datetime(int(year), _MONTHS.index(month.capitalize()) + 1, int(day))
    except ValueError:
        raise _Bad("Tarih biçimi geçersiz") from None


def _nstring(value) -> bytes:
    """NIL, "tırnaklı" ya da {n} literal."""
    if value is None:
        return b"NIL"
    data = value if isinstance(value, bytes) else str(value).encode("utf-8", "surrogateescape")
    if len(data) < 500 and re.fullmatch(rb"[\x20-\x7e]*", data):
        return b'"' + data.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
    return b"{%d}\r\n" % len(data) + data


def _raw_header(message, name: str):
    try:
        value = message.get(name)
    except Exception:  # noqa: BLE001
        return None
    return None if value is None else mime_safe.unfold(value)


def _addresses(message, name: str) -> bytes:
    value = _raw_header(message, name)
    try:
        pairs = getaddresses([value]) if value else []
    except Exception:  # noqa: BLE001
        pairs = []
    out = []
    for display, address in pairs:
        local, _, host = address.rpartition("@")
        out.append(b"(" + b" ".join((_nstring(display or None), b"NIL",
                                     _nstring(local or address), _nstring(host))) + b")")
    return b"(" + b"".join(out) + b")" if out else b"NIL"


def envelope(message) -> bytes:
    sender = _addresses(message, "From")
    return b"(" + b" ".join((
        _nstring(_raw_header(message, "Date")), _nstring(_raw_header(message, "Subject")), sender,
        _addresses(message, "Sender") if message.get("Sender") else sender,
        _addresses(message, "Reply-To") if message.get("Reply-To") else sender,
        _addresses(message, "To"), _addresses(message, "Cc"), _addresses(message, "Bcc"),
        _nstring(_raw_header(message, "In-Reply-To")),
        _nstring(_raw_header(message, "Message-ID")))) + b")"


def _params(info, header: str) -> bytes:
    try:
        pairs = info.get_params(header=header, unquote=True) or []
        pairs = [(k, v) for k, v in pairs[1:] if isinstance(v, str)]
    except Exception:  # noqa: BLE001
        pairs = []
    if not pairs:
        return b"NIL"
    return b"(" + b" ".join(_nstring(k.upper()) + b" " + _nstring(v) for k, v in pairs) + b")"


def body_structure(raw: bytes, extended: bool, depth: int = 0) -> bytes:
    """BODY / BODYSTRUCTURE (RFC 3501 §7.4.2)."""
    head, _, body = split_message(raw)
    info = mime_safe.parse(head + b"\r\n\r\n")
    ctype = mime_safe.content_type(info)
    main, sub = ctype.split("/", 1)
    disposition = mime_safe.header(info, "Content-Disposition")
    tail = b""
    if extended:
        kind = disposition.split(";", 1)[0].strip()
        disp = (b"(" + _nstring(kind.upper()) + b" " + _params(info, "content-disposition") + b")"
                if kind else b"NIL")
        tail = b" " + disp + b" NIL NIL"
    if main == "multipart" and depth < 40:
        boundary = boundary_of(info)
        parts = split_multipart(body, boundary)[1] if boundary else []
        if parts:
            return (b"(" + b"".join(body_structure(p, extended, depth + 1) for _, p, _ in parts)
                    + b" " + _nstring(sub.upper())
                    + (b" " + _params(info, "content-type") + tail if extended else b"") + b")")
        main, sub = "text", "plain"
    fields = [_nstring(main.upper()), _nstring(sub.upper()), _params(info, "content-type"),
              _nstring(_raw_header(info, "Content-ID")),
              _nstring(_raw_header(info, "Content-Description")),
              _nstring((mime_safe.header(info, "Content-Transfer-Encoding") or "7bit").upper()),
              b"%d" % len(body)]
    if ctype == "message/rfc822" and depth < 40:
        fields += [envelope(mime_safe.parse(body)), body_structure(body, extended, depth + 1)]
    if main == "text" or ctype == "message/rfc822":
        fields.append(b"%d" % body.count(b"\n"))
    return b"(" + b" ".join(fields) + ((b" NIL" + tail) if extended else b"") + b")"


def fetch_section(raw: bytes, section: str) -> bytes:
    """BODY[<section>] içeriği."""
    section = section.strip()
    numbers = re.match(r"(\d+(?:\.\d+)*)\.?", section)
    scope, mime_part = raw, False
    if numbers:
        for number in numbers.group(1).split("."):
            head, _, body = split_message(scope)
            info = mime_safe.parse(head + b"\r\n\r\n")
            if mime_part and mime_safe.content_type(info) == "message/rfc822":
                head, _, body = split_message(body)
                info = mime_safe.parse(head + b"\r\n\r\n")
            boundary = boundary_of(info) if mime_safe.content_type(info).startswith("multipart/") else None
            parts = [p for _, p, _ in split_multipart(body, boundary)[1]] if boundary else []
            if not parts and number == "1" and not mime_part:
                scope, mime_part = raw, True         # tek parçalı mesajda 1 = gövde
                continue
            if not 1 <= int(number) <= len(parts):
                return b""
            scope, mime_part = parts[int(number) - 1], True
        section = section[numbers.end():]
        head, sep, body = split_message(scope)
        if not section:
            return body
        if section.upper() == "MIME":
            return head + b"\r\n\r\n"
        scope = body if mime_safe.content_type(
            mime_safe.parse(head + b"\r\n\r\n")) == "message/rfc822" else scope
    if not section:
        return scope
    head, sep, body = split_message(scope)
    upper = section.upper()
    if upper == "TEXT":
        return body
    if upper == "HEADER":
        return head + (sep or b"\r\n\r\n")
    match = re.match(r"HEADER\.FIELDS(\.NOT)?\s*\((.*)\)$", section, re.I | re.S)
    if not match:
        raise _Bad(f"Bilinmeyen bölüm: {section[:40]}")
    names = {n.strip('"').lower() for n in match.group(2).split()}
    lines, keep = [], False
    for line in head.splitlines(keepends=True):
        if line[:1] not in (b" ", b"\t"):
            name = line.split(b":", 1)[0].strip().decode("latin-1").lower()
            keep = (name in names) != bool(match.group(1))
        if keep:
            lines.append(line)
    text = b"".join(lines)
    if text and not text.endswith(b"\n"):
        text += b"\r\n"
    return text + b"\r\n"


class ImapSession(_Session):

    def converse(self) -> None:
        self.user: Optional[Mailbox] = None
        self.folder: Optional[Folder] = None
        self.readonly = False
        self.view: list = []
        self.line(f"* OK [CAPABILITY {CAPABILITIES}] Deneme Ortami")
        while True:
            command = self._read_command()
            if command is None:
                return
            tag, name, args = command
            try:
                handler = getattr(self, "imap_" + name.lower().replace(" ", "_"), None)
                if handler is None:
                    raise _Bad(f"Bilinmeyen komut: {name[:40]}")
                if self.user is None and name not in ("CAPABILITY", "LOGIN", "AUTHENTICATE",
                                                      "NOOP", "LOGOUT", "ID"):
                    raise _No("Önce giriş yapın")
                self._sync(expunge=name not in ("FETCH", "STORE", "SEARCH"))
                reply = handler(args) or f"{name} tamamlandi"
                self.line(f"{tag} OK {reply}")
            except _No as e:
                self.line(f"{tag} NO {e}")
            except _Bad as e:
                self.line(f"{tag} BAD {e}")
            except (IndexError, ValueError) as e:
                self.line(f"{tag} BAD Komut cozulemedi: {type(e).__name__}")
            if name == "LOGOUT":
                return

    def _read_command(self):
        text, literals = b"", []
        while True:
            line = self.rfile.readline(MAX_LINE)
            if not line:
                return None
            line = line.rstrip(b"\r\n").replace(b"\0", b"")
            match = re.search(rb"\{(\d+)(\+)?\}$", line)
            if not match:
                text += line
                break
            if int(match.group(1)) > MAX_MESSAGE:
                return None
            text += line[:match.start()] + b"\0%d\0" % len(literals)
            if not match.group(2):
                self.write(b"+ Hazir\r\n")
            literals.append(self.rfile.read(int(match.group(1))))
        try:
            tokens = _tokenize(text, literals)
        except _Bad as e:
            self.line(f"{text.split(b' ', 1)[0].decode('latin-1') or '*'} BAD {e}")
            return self._read_command()
        if len(tokens) < 2 or not isinstance(tokens[0], str) or not isinstance(tokens[1], str):
            self.line("* BAD Bos komut")
            return self._read_command()
        name, args = tokens[1].upper(), tokens[2:]
        if name == "UID" and args:
            name, args = f"UID {_text(args[0]).upper()}", args[1:]
        return tokens[0], name, args

    # ── Oturum ───────────────────────────────────────────────────────
    def imap_capability(self, _args):
        self.line(f"* CAPABILITY {CAPABILITIES}")

    def imap_noop(self, _args):
        return None

    imap_check = imap_noop

    def imap_id(self, _args):
        self.line('* ID ("name" "Deneme Ortami")')

    def imap_logout(self, _args):
        self.line("* BYE Gorusmek uzere")

    def _login(self, user: str, password: str):
        self.user = self.sandbox.login(user, password)
        if self.user is None:
            raise _No("[AUTHENTICATIONFAILED] Invalid credentials")

    def imap_login(self, args):
        self._login(_text(args[0]), _text(args[1]))

    def imap_authenticate(self, args):
        if _text(args[0]).upper() != "PLAIN":
            raise _No("Desteklenmeyen yontem")
        self.write(b"+ \r\n")
        blob = self.rfile.readline(MAX_LINE).strip()
        try:
            _, user, password = base64.b64decode(blob).decode("utf-8").split("\0")
        except (ValueError, binascii.Error):
            raise _Bad("Kimlik bilgisi cozulemedi") from None
        self._login(user, password)

    # ── Klasörler ────────────────────────────────────────────────────
    def _folder_arg(self, token) -> Folder:
        folder = self.user.find_folder(utf7_decode(_text(token)))
        if folder is None:
            raise _No("[NONEXISTENT] Klasor yok")
        return folder

    @staticmethod
    def _wire(name: str) -> str:
        return '"' + utf7_encode(name).replace("\\", "\\\\").replace('"', '\\"') + '"'

    def _list(self, args, command: str):
        pattern = utf7_decode(_text(args[0]) + _text(args[1]))
        if pattern == "":
            self.line(f'* {command} (\\Noselect) "/" ""')
            return
        regex = re.compile("".join(".*" if c == "*" else "[^/]*" if c == "%" else re.escape(c)
                                   for c in pattern), re.I | re.S)
        with self.sandbox.lock:
            folders = [f for f in self.user.folders.values() if regex.fullmatch(f.name)]
        for folder in folders:
            flags = " ".join(filter(None, ("\\HasNoChildren", folder.use)))
            self.line(f'* {command} ({flags}) "/" {self._wire(folder.name)}')

    def imap_list(self, args):
        if isinstance(args[0], list):          # LIST (SPECIAL-USE) "" "*"
            args = args[1:]
        self._list(args, "LIST")

    def imap_lsub(self, args):
        self._list(args, "LSUB")

    def imap_namespace(self, _args):
        self.line('* NAMESPACE (("" "/")) NIL NIL')

    def _select(self, args, readonly: bool):
        self.folder, self.view = None, []
        folder = self._folder_arg(args[0])
        with self.sandbox.lock:
            self.user.refresh()
            view = list(folder.messages)
        self.folder, self.view, self.readonly = folder, view, readonly
        unseen = next((i for i, m in enumerate(view, 1) if "\\Seen" not in m.flags), None)
        flags = " ".join(_SYSTEM_FLAGS.values())
        self.line(f"* FLAGS ({flags})")
        self.line(f"* {len(view)} EXISTS")
        self.line("* 0 RECENT")
        if unseen:
            self.line(f"* OK [UNSEEN {unseen}] ilk okunmamis")
        self.line(f"* OK [PERMANENTFLAGS ({flags} \\*)] kalici")
        self.line(f"* OK [UIDVALIDITY {folder.uidvalidity}] gecerli")
        self.line(f"* OK [UIDNEXT {folder.uidnext}] sonraki")
        return "[READ-ONLY] acildi" if readonly else "[READ-WRITE] acildi"

    def imap_select(self, args):
        return self._select(args, False)

    def imap_examine(self, args):
        return self._select(args, True)

    def imap_unselect(self, _args):
        self.folder, self.view = None, []

    def imap_close(self, _args):
        if not self.readonly:
            self._expunge(lambda m: True, silent=True)
        self.folder, self.view = None, []

    def imap_create(self, args):
        name = utf7_decode(_text(args[0])).rstrip("/")
        with self.sandbox.lock:
            if self.user.find_folder(name):
                raise _No("[ALREADYEXISTS] Klasor zaten var")
            self.user.folders[name] = Folder(name)

    def imap_delete(self, args):
        folder = self._folder_arg(args[0])
        if folder.name == INBOX:
            raise _No("INBOX silinemez")
        with self.sandbox.lock:
            del self.user.folders[folder.name]

    def imap_subscribe(self, _args):
        return None

    imap_unsubscribe = imap_subscribe

    def imap_status(self, args):
        folder = self._folder_arg(args[0])
        with self.sandbox.lock:
            self.user.refresh()
            values = {"MESSAGES": len(folder.messages), "RECENT": 0, "UIDNEXT": folder.uidnext,
                      "UIDVALIDITY": folder.uidvalidity,
                      "UNSEEN": sum("\\Seen" not in m.flags for m in folder.messages)}
        items = " ".join(f"{k} {values[k]}" for k in (_text(a).upper() for a in args[1]) if k in values)
        self.line(f"* STATUS {self._wire(folder.name)} ({items})")

    def imap_getquotaroot(self, args):
        self.line(f"* QUOTAROOT {self._wire(utf7_decode(_text(args[0])))} kullanici")
        self._quota()

    def imap_getquota(self, _args):
        self._quota()

    def _quota(self):
        with self.sandbox.lock:
            used = sum(len(m.raw) for f in self.user.folders.values() for m in f.messages)
        self.line(f"* QUOTA kullanici (STORAGE {used // 1024} {QUOTA_KB})")

    def imap_append(self, args):
        folder = self._folder_arg(args[0])
        flags = next((a for a in args[1:-1] if isinstance(a, list)), [])
        raw = args[-1]
        if not isinstance(raw, _Str):
            raise _Bad("Mesaj literal olmali")
        with self.sandbox.lock:
            message = folder.add(bytes(raw), self._flags(flags))
        return f"[APPENDUID {folder.uidvalidity} {message.uid}] eklendi"

    # ── Mesaj kümeleri ───────────────────────────────────────────────
    def _need_folder(self) -> Folder:
        if self.folder is None:
            raise _No("Secili klasor yok")
        return self.folder

    def _sync(self, expunge: bool) -> None:
        """Klasördeki değişiklikleri bu oturuma bildirir (EXISTS / EXPUNGE)."""
        if self.folder is None:
            return
        with self.sandbox.lock:
            self.user.refresh()
            current = list(self.folder.messages)
        if expunge:
            live = {id(m) for m in current}
            for i in range(len(self.view) - 1, -1, -1):
                if id(self.view[i]) not in live:
                    del self.view[i]
                    self.line(f"* {i + 1} EXPUNGE")
        known = {id(m) for m in self.view}
        fresh = [m for m in current if id(m) not in known]
        if fresh:
            self.view += fresh
            self.line(f"* {len(self.view)} EXISTS")

    def _resolve(self, token, by_uid: bool) -> list:
        """'1:3,7,*' → [(sıra, mesaj), …]"""
        self._need_folder()
        numbers = [(m.uid if by_uid else i, i, m) for i, m in enumerate(self.view, 1)]
        top = numbers[-1][0] if numbers else 0
        wanted = []
        for piece in _text(token).split(","):
            ends = [top if e == "*" else int(e) for e in piece.split(":")]
            wanted.append((min(ends), max(ends)))
        return [(i, m) for n, i, m in numbers if any(low <= n <= high for low, high in wanted)]

    @staticmethod
    def _flags(tokens) -> set:
        return {_SYSTEM_FLAGS.get(_text(t).lower(), _text(t)) for t in tokens}

    # ── SEARCH ───────────────────────────────────────────────────────
    def _criterion(self, tokens: list) -> Callable:
        token = tokens.pop(0)
        if isinstance(token, list):
            inner = self._criteria(token)
            return inner
        key = _text(token).upper()
        flags = {"SEEN": "\\Seen", "ANSWERED": "\\Answered", "FLAGGED": "\\Flagged",
                 "DELETED": "\\Deleted", "DRAFT": "\\Draft"}
        if key in ("ALL", "OLD"):
            return lambda i, m: True
        if key in ("NEW", "RECENT"):
            return lambda i, m: False
        if key in flags:
            return lambda i, m: flags[key] in m.flags
        if key.startswith("UN") and key[2:] in flags:
            return lambda i, m: flags[key[2:]] not in m.flags
        if key == "NOT":
            inner = self._criterion(tokens)
            return lambda i, m: not inner(i, m)
        if key == "OR":
            first, second = self._criterion(tokens), self._criterion(tokens)
            return lambda i, m: first(i, m) or second(i, m)
        if key in ("KEYWORD", "UNKEYWORD"):
            word = _text(tokens.pop(0))
            return lambda i, m: (word in m.flags) == (key == "KEYWORD")
        if key in ("SINCE", "BEFORE", "ON", "SENTSINCE", "SENTBEFORE", "SENTON"):
            day, kind = _search_day(tokens.pop(0)).date(), key.replace("SENT", "")

            def by_date(_i, m):
                when = m.date
                if key.startswith("SENT"):
                    try:
                        when = parsedate_to_datetime(m.header("Date"))
                    except (TypeError, ValueError):
                        return False
                return (when.date() >= day if kind == "SINCE" else
                        when.date() < day if kind == "BEFORE" else when.date() == day)
            return by_date
        if key in ("LARGER", "SMALLER"):
            size = int(_text(tokens.pop(0)))
            return lambda i, m: len(m.raw) > size if key == "LARGER" else len(m.raw) < size
        if key == "UID":
            chosen = {id(m) for _, m in self._resolve(tokens.pop(0), True)}
            return lambda i, m: id(m) in chosen
        if key in ("SUBJECT", "FROM", "TO", "CC", "BCC", "HEADER"):
            name = _text(tokens.pop(0)) if key == "HEADER" else key
            needle = _text(tokens.pop(0)).casefold()
            return lambda i, m: (m.parsed.get(name) is not None
                                 and needle in m.header(name).casefold())
        if key in ("BODY", "TEXT"):
            needle = _text(tokens.pop(0)).casefold()
            return lambda i, m: needle in m.text.casefold() or (
                key == "TEXT" and needle in split_message(m.raw)[0].decode("utf-8", "replace").casefold())
        if re.fullmatch(r"[\d:,*]+", key):
            chosen = {id(m) for _, m in self._resolve(key, False)}
            return lambda i, m: id(m) in chosen
        raise _Bad(f"Bilinmeyen arama anahtari: {key[:40]}")

    def _criteria(self, tokens: list) -> Callable:
        tokens, tests = list(tokens), []
        while tokens:
            tests.append(self._criterion(tokens))
        return lambda i, m: all(test(i, m) for test in tests)

    def _search(self, args, by_uid: bool):
        self._need_folder()
        if args and _text(args[0]).upper() == "CHARSET":
            charset = _text(args[1]).upper()
            if charset not in ("UTF-8", "US-ASCII") or (
                    charset == "UTF-8" and self.sandbox.faults.hit("search_tr")):
                raise _No("[BADCHARSET (US-ASCII)] Desteklenmeyen karakter seti")
            args = args[2:]
        matches = self._criteria(args)
        found = [str(m.uid if by_uid else i) for i, m in enumerate(self.view, 1) if matches(i, m)]
        self.line(" ".join(["* SEARCH"] + found))

    def imap_search(self, args):
        self._search(args, False)

    def imap_uid_search(self, args):
        self._search(args, True)

    # ── FETCH ────────────────────────────────────────────────────────
    _MACROS = {"FAST": ["FLAGS", "INTERNALDATE", "RFC822.SIZE"],
               "ALL": ["FLAGS", "INTERNALDATE", "RFC822.SIZE", "ENVELOPE"],
               "FULL": ["FLAGS", "INTERNALDATE", "RFC822.SIZE", "ENVELOPE", "BODY"]}

    def _fetch_item(self, message: StoredMessage, item: str) -> tuple:
        """(öğe metni, mesaj okundu sayılır mı)"""
        upper = item.upper()
        if upper == "FLAGS":
            return b"FLAGS (" + " ".join(sorted(message.flags)).encode() + b")", False
        if upper == "UID":
            return b"UID %d" % message.uid, False
        if upper == "INTERNALDATE":
            return b'INTERNALDATE "' + _imap_date(message.date).encode() + b'"', False
        if upper == "RFC822.SIZE":
            return b"RFC822.SIZE %d" % len(message.raw), False
        if upper == "ENVELOPE":
            return b"ENVELOPE " + envelope(message.parsed), False
        if upper in ("BODY", "BODYSTRUCTURE"):
            return upper.encode() + b" " + body_structure(message.raw, upper != "BODY"), False
        if upper in ("RFC822", "RFC822.HEADER", "RFC822.TEXT"):
            data = fetch_section(message.raw, upper[7:])
            return upper.encode() + b" {%d}\r\n" % len(data) + data, upper != "RFC822.HEADER"
        match = re.fullmatch(r"BODY(\.PEEK)?\[(.*)\](?:<(\d+)(?:\.(\d+))?>)?", item, re.I | re.S)
        if not match:
            raise _Bad(f"Bilinmeyen FETCH ogesi: {item[:40]}")
        data, label = fetch_section(message.raw, match.group(2)), f"BODY[{match.group(2)}]"
        if match.group(3) is not None:
            start = int(match.group(3))
            data = data[start:start + int(match.group(4))] if match.group(4) else data[start:]
            label += f"<{start}>"
        return label.encode() + b" {%d}\r\n" % len(data) + data, not match.group(1)

    def _fetch(self, args, by_uid: bool):
        messages = self._resolve(args[0], by_uid)
        items = args[1] if isinstance(args[1], list) else [args[1]]
        items = [_text(i) for i in items]
        if len(items) == 1:
            items = self._MACROS.get(items[0].upper(), items)
        if by_uid and not any(i.upper() == "UID" for i in items):
            items = ["UID"] + items
        for number, message in messages:
            pieces, seen = [], False
            for item in items:
                piece, marks = self._fetch_item(message, item)
                pieces.append(piece)
                seen = seen or marks
            if seen and not self.readonly and "\\Seen" not in message.flags:
                message.flags.add("\\Seen")
                pieces.append(self._fetch_item(message, "FLAGS")[0])
            self.write(b"* %d FETCH (" % number + b" ".join(pieces) + b")\r\n")

    def imap_fetch(self, args):
        self._fetch(args, False)

    def imap_uid_fetch(self, args):
        self._fetch(args, True)

    # ── Değişiklikler ────────────────────────────────────────────────
    def _writable(self) -> Folder:
        folder = self._need_folder()
        if self.readonly:
            raise _No("[READ-ONLY] Klasor salt okunur acildi")
        return folder

    def _store(self, args, by_uid: bool):
        self._writable()
        messages = self._resolve(args[0], by_uid)
        operation = _text(args[1]).upper()
        given = args[2] if isinstance(args[2], list) else args[2:]
        flags = self._flags(given)
        forget = self.sandbox.faults.hit("flags_lost")
        for number, message in messages:
            with self.sandbox.lock:
                new = (message.flags | flags if operation.startswith("+") else
                       message.flags - flags if operation.startswith("-") else set(flags))
                if not forget:
                    message.flags = new
            if not operation.endswith(".SILENT"):
                uid = f" UID {message.uid}" if by_uid else ""
                self.line(f"* {number} FETCH (FLAGS ({' '.join(sorted(new))}){uid})")

    def imap_store(self, args):
        self._store(args, False)

    def imap_uid_store(self, args):
        self._store(args, True)

    def _copy(self, args, by_uid: bool, move: bool):
        source = self._writable() if move else self._need_folder()
        messages = [m for _, m in self._resolve(args[0], by_uid)]
        target = self.user.find_folder(utf7_decode(_text(args[1])))
        if target is None:
            raise _No("[TRYCREATE] Hedef klasor yok")
        with self.sandbox.lock:
            copies = [target.add(m.raw, m.flags, pop3_hidden=m.pop3_hidden, faults=m.faults)
                      for m in messages]
            if move:
                moved = {id(m) for m in messages}
                source.messages = [m for m in source.messages if id(m) not in moved]
        code = ""
        if messages:
            code = (f"[COPYUID {target.uidvalidity} {','.join(str(m.uid) for m in messages)} "
                    f"{','.join(str(m.uid) for m in copies)}]")
        if move:
            if code:
                self.line(f"* OK {code} tasindi")
            self._sync(expunge=True)
            return None
        return f"{code} kopyalandi".strip()

    def imap_copy(self, args):
        return self._copy(args, False, False)

    def imap_uid_copy(self, args):
        return self._copy(args, True, False)

    def imap_move(self, args):
        return self._copy(args, False, True)

    def imap_uid_move(self, args):
        return self._copy(args, True, True)

    def _expunge(self, chosen: Callable, silent: bool = False):
        folder = self._writable()
        with self.sandbox.lock:
            folder.messages = [m for m in folder.messages
                               if not ("\\Deleted" in m.flags and chosen(m))]
        if not silent:
            self._sync(expunge=True)

    def imap_expunge(self, _args):
        self._expunge(lambda m: True)

    def imap_uid_expunge(self, args):
        wanted = {id(m) for _, m in self._resolve(args[0], True)}
        self._expunge(lambda m: id(m) in wanted)


# ────────────────────────────────────────────────────────────────────
#  POP3
# ────────────────────────────────────────────────────────────────────
class Pop3Session(_Session):

    def converse(self) -> None:
        self.name, self.user = "", None
        self.messages: list = []
        self.deleted: set = set()
        self.line("+OK Deneme Ortami POP3")
        while True:
            line = self.rfile.readline(MAX_LINE)
            if not line:
                return
            verb, _, rest = line.decode("utf-8", "replace").strip().partition(" ")
            handler = getattr(self, "pop_" + verb.lower(), None) if verb.isalpha() else None
            if handler is None or (self.user is None and verb.upper() not in (
                    "USER", "PASS", "CAPA", "QUIT")):
                self.line("-ERR Komut su an gecersiz")
                continue
            try:
                handler(rest)
            except (ValueError, IndexError):
                self.line("-ERR Boyle bir mesaj yok")
            if verb.upper() == "QUIT":
                return

    def _multi(self, first: str, data: bytes) -> None:
        """Çok satırlı yanıt: yalnızca CRLF'ten sonraki nokta ikilenir."""
        if data and not data.endswith(b"\r\n"):
            data += b"\r\n"
        stuffed = re.sub(rb"(\A|\r\n)\.", rb"\1..", data)
        self.write(first.encode() + b"\r\n" + stuffed + b".\r\n")

    def _message(self, number: str) -> StoredMessage:
        index = int(number)
        if index < 1 or index in self.deleted:
            raise IndexError
        return self.messages[index - 1]

    def _alive(self):
        return [(i, m) for i, m in enumerate(self.messages, 1) if i not in self.deleted]

    def pop_capa(self, _rest):
        self._multi("+OK", b"USER\r\nTOP\r\nUIDL\r\nPIPELINING\r\nUTF8\r\n")

    def pop_user(self, rest):
        self.name = rest.strip()
        self.line("+OK")

    def pop_pass(self, rest):
        self.user = self.sandbox.login(self.name, rest)
        if self.user is None:
            self.line("-ERR [AUTH] Invalid login or password")
            return
        with self.sandbox.lock:
            self.user.refresh()
            self.messages = [m for m in self.user.folders[INBOX].messages if not m.pop3_hidden]
        self.line(f"+OK {len(self.messages)} mesaj")

    def pop_stat(self, _rest):
        alive = self._alive()
        self.line(f"+OK {len(alive)} {sum(len(m.raw) for _, m in alive)}")

    def _listing(self, rest: str, value: Callable):
        if rest.strip():
            self.line(f"+OK {int(rest)} {value(self._message(rest))}")
        else:
            self._multi("+OK", "".join(f"{i} {value(m)}\r\n" for i, m in self._alive()).encode())

    def pop_list(self, rest):
        self._listing(rest, lambda m: len(m.raw))

    def pop_uidl(self, rest):
        validity = self.user.folders[INBOX].uidvalidity
        self._listing(rest, lambda m: f"{validity}-{m.uid}")

    def pop_retr(self, rest):
        message = self._message(rest)
        self._multi(f"+OK {len(message.raw)} octets", message.raw)

    def pop_top(self, rest):
        number, _, count = rest.partition(" ")
        head, _, body = split_message(self._message(number).raw)
        lines = body.split(b"\r\n")[:int(count or 0)]
        self._multi("+OK", head + b"\r\n\r\n" + b"".join(line + b"\r\n" for line in lines))

    def pop_dele(self, rest):
        self._message(rest)
        self.deleted.add(int(rest))
        self.line("+OK silindi")

    def pop_rset(self, _rest):
        self.deleted.clear()
        self.line("+OK")

    def pop_noop(self, _rest):
        self.line("+OK")

    def pop_quit(self, _rest):
        if self.user is not None and self.deleted:
            gone = {id(self.messages[i - 1]) for i in self.deleted}
            with self.sandbox.lock:
                inbox = self.user.folders[INBOX]
                inbox.messages = [m for m in inbox.messages if id(m) not in gone]
        self.line("+OK Gorusmek uzere")


# ────────────────────────────────────────────────────────────────────
#  Deneme ortamı
# ────────────────────────────────────────────────────────────────────
class Sandbox:
    """Üç sunucuyu ve bellekteki posta kutularını birlikte yönetir."""

    def __init__(self, ports: Optional[dict] = None, host: str = "127.0.0.1"):
        self.host = host
        self.wanted = dict(ports or {})
        self.lock = threading.RLock()
        self.faults = FaultSet()
        self.events: deque = deque(maxlen=5000)
        self._servers: dict = {}
        self._count = 0
        self._make_boxes()

    def _make_boxes(self) -> None:
        self.boxes = {address: Mailbox(address) for address in
                      (*(f"{name}@{DOMAIN}" for name in (*SERVER_LABELS, *EXTRA_ACCOUNTS)), TWIN_ADDRESS)}

    # ── Yaşam döngüsü ────────────────────────────────────────────────
    @property
    def running(self) -> bool:
        return bool(self._servers)

    @property
    def ports(self) -> dict:
        return {kind: server.server_address[1] for kind, server in self._servers.items()}

    def start(self) -> "Sandbox":
        """Sunucuları başlatır; istenen port doluysa boş bir port seçilir."""
        if self.running:
            return self
        started = {}
        try:
            for kind, handler in (("smtp", SmtpSession), ("imap", ImapSession), ("pop3", Pop3Session)):
                try:
                    server = _Server((self.host, int(self.wanted.get(kind) or 0)), handler, self)
                except OSError:
                    server = _Server((self.host, 0), handler, self)
                started[kind] = server
                threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1},
                                 name=f"deneme-{kind}", daemon=True).start()
        except OSError:
            for server in started.values():
                server.server_close()
            raise
        self._servers = started
        logger.info(f"Deneme ortamı açık: {self.host} "
                    + " ".join(f"{k}={p}" for k, p in self.ports.items()))
        return self

    def stop(self) -> None:
        servers, self._servers = self._servers, {}
        for server in servers.values():
            server.shutdown()
            server.server_close()
            for sock in list(server.open_sockets):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def __enter__(self) -> "Sandbox":
        return self.start()

    def __exit__(self, *_exc) -> None:
        self.stop()

    def reset(self) -> None:
        """Bütün kutuları ve kayıtları boşaltır; açık hatalar değişmez."""
        with self.lock:
            self._make_boxes()
            self.events.clear()

    # ── Teslim ───────────────────────────────────────────────────────
    def mailbox(self, address: str) -> Optional[Mailbox]:
        """Adresin kutusu; ad+etiket@ biçimi asıl kutuya gider."""
        local, at, domain = str(address).strip().lower().rpartition("@")
        return self.boxes.get(f"{local.partition('+')[0]}{at}{domain}")

    def login(self, user: str, password: str) -> Optional[Mailbox]:
        if self.faults.hit("auth_fail") or password != PASSWORD:
            return None
        return self.mailbox(user)

    def log(self, sender: str, recipients=(), raw: bytes = b"", result: str = "", code: int = 0,
            faults=(), size: int = 0) -> None:
        head = mime_safe.parse(split_message(raw)[0] + b"\r\n\r\n") if raw else None
        self.events.append({
            "time": datetime.now().strftime("%H:%M:%S"), "from": sender, "to": list(recipients),
            "subject": mime_safe.header(head, "Subject")[:200] if head else "",
            "message_id": mime_safe.header(head, "Message-ID") if head else "",
            "size": size or len(raw), "result": result, "code": code, "faults": list(faults)})

    def accept(self, sender: str, recipients: list, raw: bytes) -> str:
        """DATA bittikten sonra: hataları uygular, kutulara koyar, SMTP yanıtını döndürür."""
        faults, applied = self.faults, []
        if faults.hit("slow"):
            applied.append("slow")
            time.sleep(faults.value("slow") or 0)
        limit = faults.value("size_limit")
        for key, refused, reply in (
                ("size_limit", bool(limit) and len(raw) > limit * 1024,
                 "552 5.3.4 Message size exceeds fixed limit"),
                ("reject", faults.hit("reject"), "554 5.7.1 Message rejected (deneme ortami)"),
                ("tempfail", faults.hit("tempfail"), "451 4.3.0 Temporary failure, try again later")):
            if refused:
                self.log(sender, recipients, raw, "ret", int(reply[:3]), applied + [key])
                return reply
        with self.lock:
            self._count += 1
            queue_id = f"D{self._count:06d}"
        if faults.hit("drop"):
            self.log(sender, recipients, raw, "kayıp", 250, applied + ["drop"])
            return f"250 2.0.0 OK queued as {queue_id}"

        changed, edits = faults.transform(raw)
        applied += edits
        targets = {self.mailbox(r).address: r for r in reversed(recipients)}     # aynı kutuya bir kopya
        targets = list(reversed(targets.items()))
        if len(targets) > 1 and faults.hit("drop_recipient"):
            targets = targets[:-1]
            applied.append("drop_recipient")
        folder, copies, wait, hidden = INBOX, 1, 0, False
        if faults.hit("junk"):
            folder = JUNK
            applied.append("junk")
        if faults.hit("duplicate"):
            copies = 2
            applied.append("duplicate")
        if faults.hit("delay"):
            wait = faults.value("delay") or 0
            applied.append("delay")
        if faults.hit("pop3_hide"):
            hidden = True
            applied.append("pop3_hide")

        trace = (f"Received: from [127.0.0.1] by {DOMAIN} with ESMTPA id {queue_id};\r\n"
                 f"\t{formatdate(localtime=True)}\r\n")
        meta = {"pop3_hidden": hidden, "faults": applied}
        with self.lock:
            for box, address in targets:
                stored = f"Return-Path: <{sender}>\r\nDelivered-To: {address}\r\n{trace}".encode("utf-8")
                for _ in range(copies):
                    self.boxes[box].pending.append(
                        (time.monotonic() + wait, folder, stored + changed, meta))
                self.boxes[box].refresh()
        self.log(sender, recipients, raw, "gecikmeli" if wait else "teslim", 250, applied)
        return f"250 2.0.0 OK queued as {queue_id}"

    # ── Arayüz ve orkestratör ────────────────────────────────────────
    def config(self, base: Optional[dict] = None, wait_seconds: int = 3) -> dict:
        return sandbox_config(self.ports, base, wait_seconds, self.host)

    def summary(self) -> dict:
        with self.lock:
            boxes = []
            for address, box in self.boxes.items():
                box.refresh()
                boxes.append({"address": address, "waiting": len(box.pending),
                              "folders": [{"name": f.name, "count": len(f.messages)}
                                          for f in box.folders.values()]})
            events = list(self.events)
        return {"running": self.running, "host": self.host, "ports": self.ports,
                "password": PASSWORD, "boxes": boxes, "faults": self.faults.active(),
                "events": events[-200:][::-1],
                "totals": {"messages": sum(e["code"] == 250 for e in events),
                           "faulted": sum(bool(e["faults"]) for e in events)}}

    def messages(self, address: str, folder: str = INBOX, limit: int = 200) -> list:
        box = self.mailbox(address)
        target = box.find_folder(folder) if box else None
        if target is None:
            return []
        with self.lock:
            box.refresh()
            chosen = target.messages[-limit:][::-1]
        return [{"uid": m.uid, "subject": m.header("Subject")[:300], "from": m.header("From")[:200],
                 "date": m.date.strftime("%Y-%m-%d %H:%M:%S"), "size": len(m.raw),
                 "seen": "\\Seen" in m.flags, "faults": m.faults} for m in chosen]

    def raw(self, address: str, folder: str, uid: int) -> Optional[bytes]:
        box = self.mailbox(address)
        target = box.find_folder(folder) if box else None
        with self.lock:
            return next((m.raw for m in (target.messages if target else []) if m.uid == uid), None)


def sandbox_config(ports: dict, base: Optional[dict] = None, wait_seconds: int = 3,
                   host: str = "127.0.0.1") -> dict:
    """``main.py`` için ayarlar: üç sunucu da çalışan deneme ortamını gösterir.

    Yapay zekâ ve test ayarları kullanıcının config'inden gelir; anahtar
    girilmemişse koşu yapay zekâsız yapılır.
    """
    base, out = base or {}, {}
    for key, label in SERVER_LABELS.items():
        address = f"{key}@{DOMAIN}"
        out[key] = {
            "label": label, "username": address, "password": PASSWORD, "test_address": address,
            "auth_method": "password",
            "smtp_host": host, "smtp_port": ports["smtp"], "smtp_use_tls": False,
            "imap_host": host, "imap_port": ports["imap"], "imap_use_ssl": False,
            "pop_host": host, "pop_port": ports["pop3"], "pop_use_ssl": False,
        }
    for section in ("anthropic", "gemini", "local_ai", "logging"):
        if isinstance(base.get(section), dict):
            out[section] = dict(base[section])
    provider = str((base.get("analysis") or {}).get("provider") or "claude").lower()
    has_key = bool((base.get({"claude": "anthropic", "gemini": "gemini"}.get(provider, "")) or {})
                   .get("api_key")) or provider == "local"
    out["analysis"] = {**(base.get("analysis") or {}), "provider": provider if has_key else "none"}
    out["test"] = {**(base.get("test") or {}), "environment": "deneme", "wait_seconds": 0,
                   "max_retries": max(1, int(wait_seconds)) + 1, "retry_interval": 1,
                   "pause_seconds": 0}
    return out


def parse_ports(text: str) -> dict:
    """'2525,2143,2110' → {"smtp": 2525, "imap": 2143, "pop3": 2110}"""
    try:
        numbers = [int(part) for part in str(text).split(",")]
    except ValueError:
        numbers = []
    if len(numbers) != 3 or not all(0 < n < 65536 for n in numbers):
        raise ValueError(f"Portlar SMTP,IMAP,POP3 biçiminde olmalı: {text!r}")
    return dict(zip(("smtp", "imap", "pop3"), numbers))


def main() -> None:
    parser = argparse.ArgumentParser(description="Yerel deneme posta sunucusu")
    for kind, port in DEFAULT_PORTS.items():
        parser.add_argument(f"--{kind}", type=int, default=port, help=f"{kind.upper()} portu ({port})")
    parser.add_argument("--fault", action="append", default=[], metavar="HATA[=DEĞER][%%SIKLIK]",
                        help="Açılacak hata (tekrarlanabilir): " + ", ".join(FAULTS))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    sandbox = Sandbox({kind: getattr(args, kind) for kind in DEFAULT_PORTS})
    for text in args.fault:
        key, value, every = parse_fault_arg(text)
        sandbox.faults.set(key, True, value, every)
    with sandbox:
        print("Adresler:", ", ".join(sandbox.boxes), "| şifre:", PASSWORD)
        print("Kapatmak için Ctrl-C")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
