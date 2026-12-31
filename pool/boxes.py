"""
pool/boxes.py — Koşu sırasında posta kutularını izleme, toplu okuma ve temizlik.

Her kutu tek IMAP oturumuyla izlenir. Koşu başında klasörlerin sıradaki UID'si
kaydedilir ve yalnızca ondan sonra gelenler okunur; mesajlar okundu işaretlenmez.
Toplu okuma başarısız olursa mesajlar tek tek denenir: sunucunun okuyamadığı
bozuk bir mesaj diğerlerinin sonucunu etkilemez.
"""
from __future__ import annotations

import imaplib
import logging
import poplib
import re
import time
from dataclasses import dataclass
from typing import Iterator, Optional

from imap_folders import find_special, list_folders, parse_fetch, quote
from pool.core import MARKER_HEADER
from receiver import MailReceiver, Pop3Receiver, pop3_message

logger = logging.getLogger(__name__)

INBOX = "INBOX"
GROUP_BYTES, GROUP_COUNT = 4 << 20, 100         # tek FETCH ile okunacak en çok veri
RECONNECT_WAITS = (1, 5, 15, 30)                # kopan bağlantı için bekleme (sn)
_OURS = re.compile(rb"(?im)^(?:X-MTO-Case:[ \t]*MTO-[0-9a-f]{8}-[A-Z]{2,10}-\d{3,4}[ \t]*\r?$"
                   rb"|Message-ID:\s*<mto\.[0-9a-f]{8}\.[a-z]|Subject:.*\[MTO-[0-9a-f]{8}-[A-Z]{2,10}-\d{3,4}\])")


class BoxError(Exception):
    """Kutuya ulaşılamıyor."""


@dataclass
class Arrival:
    """Kutuya gelen bir mesaj."""
    role: str
    folder: str
    uid: int
    raw: Optional[bytes]                         # None: listede var ama içeriği okunamadı
    at: float
    junk: bool = False
    error: str = ""
    listed: Optional[list] = None                # ENVELOPE: istemcinin mesaj listesinde gösterdiği
    list_error: str = ""


def _reason(error) -> str:
    return " ".join(str(error).split())[:200] or type(error).__name__


def _chunks(items: list, size: int) -> Iterator[list]:
    return (items[i:i + size] for i in range(0, len(items), size))


def _joined(uids: list) -> str:
    return ",".join(map(str, uids))


class Box:
    """Bir posta kutusunun gelen kutusu ve Gereksiz klasörü."""

    def __init__(self, role: str, address: str, receiver: MailReceiver, waits=RECONNECT_WAITS):
        self.role, self.address, self.receiver, self.waits = role, address, receiver, waits
        self.imap = None
        self.selected = self.junk = ""
        self.marks: dict = {}                    # klasör → [UIDVALIDITY, okunacak ilk UID]
        self._ready: list = []

    # ── Bağlantı ─────────────────────────────────────────────────────
    def open(self, marks: Optional[dict] = None) -> bool:
        """Bağlanır ve başlangıç noktasını belirler: şimdiki durum ya da, kutu hâlâ
        aynıysa, sürdürülen koşunun ``marks`` kaydı. İkinci durumda True döner."""
        now = self._steady(self._state)
        same = bool(marks) and all((marks.get(name) or [None])[0] == state[0] for name, state in now.items())
        self.marks = {name: list(marks[name]) for name in now} if same else now
        return same

    def close(self) -> None:
        imap, self.imap, self.selected = self.imap, None, ""
        if imap is not None:
            try:
                imap.logout()
            except Exception:  # noqa: BLE001 — bağlantı zaten kopmuş olabilir
                pass

    def _connect(self) -> None:
        self.close()
        self.imap = self.receiver._connect()
        self.selected = INBOX

    def _steady(self, action):
        """İşlemi yapar; bağlantı koparsa bekleyip yeniden bağlanarak yineler."""
        for wait in (*self.waits, None):
            try:
                if self.imap is None:
                    self._connect()
                return action()
            except (imaplib.IMAP4.error, OSError) as e:
                self.close()
                if self.receiver.is_auth_error(e):
                    raise BoxError(f"{self.address} kutusuna giriş reddedildi: {_reason(e)}") from e
                if wait is None:
                    raise BoxError(f"{self.address} kutusu okunamıyor: {_reason(e)}") from e
                logger.warning(f"{self.address}: IMAP bağlantısı koptu ({_reason(e)}); {wait:g} sn sonra yeniden bağlanılacak.")
                time.sleep(wait)

    # ── Klasörler ────────────────────────────────────────────────────
    def _state(self) -> dict:
        self.junk = find_special(list_folders(self.imap), "\\Junk") or ""
        return {name: self._status(name) for name in filter(None, (INBOX, self.junk))}

    def _status(self, folder: str) -> list:
        typ, data = self.imap.status(quote(folder), "(UIDVALIDITY UIDNEXT)")
        text = b" ".join(d if isinstance(d, bytes) else b" ".join(d) for d in data or [] if d)
        values = [re.search(name + rb" (\d+)", text, re.I) for name in (b"UIDVALIDITY", b"UIDNEXT")]
        if typ != "OK" or not values[0]:
            raise imaplib.IMAP4.error(f"{folder} klasörünün durumu okunamadı: {_reason(text)}")
        if values[1]:
            return [int(v.group(1)) for v in values]
        self._select(folder)                     # UIDNEXT vermeyen eski sunucu
        return [int(values[0].group(1)), max(self._search("ALL"), default=0) + 1]

    def _select(self, folder: str) -> None:
        if self.selected == folder:
            self.imap.noop()                     # yeni mesajları duyurması için
            return
        self.selected = ""
        typ, data = self.imap.select(quote(folder))
        if typ != "OK":
            raise imaplib.IMAP4.error(f"{folder} açılamadı: {_reason(data)}")
        self.selected = folder

    def _search(self, *criteria) -> list:
        typ, data = self.imap.uid("SEARCH", None, *criteria)
        return sorted(int(uid) for uid in (data[0] or b"").split()) if typ == "OK" and data else []

    # ── Okuma ────────────────────────────────────────────────────────
    def poll(self) -> list:
        """Son okumadan beri gelen mesajlar."""
        self._steady(self._collect)
        ready, self._ready = self._ready, []
        return ready

    def _collect(self) -> None:
        if self.junk and self._status(self.junk)[1] > self.marks[self.junk][1]:
            self._read_new(self.junk)
        self._read_new(INBOX)

    def _read_new(self, folder: str) -> None:
        self._select(folder)
        first = self.marks[folder][1]
        uids = [uid for uid in self._search(f"UID {first}:*") if uid >= first]
        seen_at = time.time()
        sizes = self._fetch(folder, uids, "(UID RFC822.SIZE)") if uids else {}
        group, weight = [], 0
        for uid in uids:
            size = str(sizes.get(uid, {}).get("RFC822.SIZE") or "0")
            size = int(size) if size.isdigit() else 0
            if group and (weight + size > GROUP_BYTES or len(group) >= GROUP_COUNT):
                self._read_group(folder, group, seen_at)
                group, weight = [], 0
            group.append(uid)
            weight += size
        if group:
            self._read_group(folder, group, seen_at)

    def _read_group(self, folder: str, uids: list, seen_at: float) -> None:
        bodies = self._fetch(folder, uids, "(UID BODY.PEEK[])")
        lists = self._fetch(folder, uids, "(UID ENVELOPE BODYSTRUCTURE)")
        for uid in uids:
            body, view = bodies.get(uid) or {}, lists.get(uid) or {}
            raw = body.get("BODY[]")
            envelope = view.get("ENVELOPE")
            self._ready.append(Arrival(
                self.role, folder, uid, bytes(raw) if isinstance(raw, bytes) else None, seen_at, folder != INBOX,
                "" if isinstance(raw, bytes) else body.get("ERROR") or "sunucu içeriği göndermedi",
                envelope if isinstance(envelope, list) else None,
                "" if isinstance(envelope, list) and "BODYSTRUCTURE" in view else view.get("ERROR") or "sunucu yanıt vermedi"))
        self.marks[folder][1] = uids[-1] + 1     # okunan mesaj bir daha okunmaz

    def _fetch(self, folder: str, uids: list, items: str, last: bool = False) -> dict:
        """{UID: alanlar}. Grup okunamazsa mesajlar tek tek denenir; okunamayan
        mesajda ``ERROR`` alanı sunucunun yanıtını taşır."""
        try:
            typ, data = self.imap.uid("FETCH", _joined(uids), items)
            if typ == "OK":
                return {int(row["UID"]): row for row in parse_fetch(data) if str(row.get("UID", "")).isdigit()}
            error, lost = _reason(b" ".join(d for d in data or [] if isinstance(d, bytes)).decode("utf-8", "replace")), False
        except (imaplib.IMAP4.error, OSError) as e:
            error, lost = _reason(e), True
            self._connect()
            self._select(folder)
        if len(uids) > 1:
            return {uid: row for one in uids for uid, row in self._fetch(folder, [one], items).items()}
        if lost and not last:                    # tek seferlik kopma mesajın suçu değildir
            return self._fetch(folder, uids, items, last=True)
        return {uids[0]: {"ERROR": f"sunucu bağlantıyı kesti ({error})" if lost else error}}

    # ── Temizlik ─────────────────────────────────────────────────────
    def pool_messages(self) -> dict:
        """Kutudaki bütün havuz mesajları ({klasör: [UID]}), hangi koşudan olursa olsun."""
        return self._steady(self._find_pool_messages)

    def _find_pool_messages(self) -> dict:
        found = {}
        for folder in self.marks or self._state():
            self._select(folder)
            uids = set()
            for criteria in (("HEADER", MARKER_HEADER, '""'), ("HEADER", "Message-ID", '"<mto."'), ("SUBJECT", '"[MTO-"')):
                uids.update(self._search(*criteria))
            for group in _chunks(sorted(uids), 500):
                rows = self._fetch(folder, group, f"(UID BODY.PEEK[HEADER.FIELDS ({MARKER_HEADER} MESSAGE-ID SUBJECT)])")
                found.setdefault(folder, []).extend(
                    uid for uid, row in rows.items()
                    if any(key.startswith("BODY[") and isinstance(value, bytes) and _OURS.search(value)
                           for key, value in row.items()))
        return {folder: uids for folder, uids in found.items() if uids}

    def delete(self, uids: dict) -> str:
        """Yalnızca verilen mesajları siler ({klasör: [UID]}); varsa uyarı döndürür."""
        return self._steady(lambda: self._delete(uids))

    def _delete(self, uids: dict) -> str:
        caps = {str(c).upper() for c in self.imap.capabilities or ()}
        # Gmail'de silmek arşivlemektir; mesaj ancak Çöp Kutusu'na taşınırsa silinir.
        trash = find_special(list_folders(self.imap), "\\Trash") if "X-GM-EXT-1" in caps else ""
        for folder, wanted in uids.items():
            self._select(folder)
            for group in _chunks(sorted(set(wanted)), 200):
                if trash:
                    self.imap.uid("MOVE", _joined(group), quote(trash))
                    continue
                self.imap.uid("STORE", _joined(group), "+FLAGS.SILENT", "(\\Deleted)")
                if "UIDPLUS" in caps:
                    self.imap.uid("EXPUNGE", _joined(group))
        # Düz EXPUNGE kullanılmaz: kutudaki başka silinmiş mesajları da yok ederdi.
        return "" if trash or "UIDPLUS" in caps else (
            f"{self.address}: sunucu tek tek silmeyi (UIDPLUS) desteklemiyor; mesajlar yalnızca silindi olarak işaretlendi.")


class PopBox:
    """Aynı kutunun POP3 görünümü: Outlook'un indireceği mesajlar (silinmez)."""

    def __init__(self, receiver: Pop3Receiver):
        self.receiver = receiver
        self.before: set = set()

    def open(self, before=None) -> None:
        self.before = set(self._run(self._listing)) if before is None else set(before)

    @staticmethod
    def _listing(pop) -> dict:
        """{UIDL: sıra numarası}"""
        rows = (row.decode("utf-8", "replace").split(None, 1) for row in pop.uidl()[1])
        return {row[1].strip(): int(row[0]) for row in rows if len(row) == 2}

    def _run(self, action):
        pop = None
        try:
            pop = self.receiver._connect()
            return action(pop)
        except (poplib.error_proto, OSError) as e:
            raise BoxError(f"POP3 okunamadı ({self.receiver.host}): {_reason(e)}") from e
        finally:
            if pop is not None:
                try:
                    pop.quit()
                except Exception:  # noqa: BLE001
                    pass

    def read_new(self) -> Iterator[tuple]:
        """Başlangıçtan sonra gelen her mesaj için (ham mesaj | None, hata)."""
        done, retried = set(self.before), set()
        while True:
            broken = ""                          # okunurken bağlantının koptuğu mesaj
            pop = None
            try:
                pop = self.receiver._connect()
                for uid, number in self._listing(pop).items():
                    if uid in done:
                        continue
                    broken = uid
                    try:
                        raw, error = pop3_message(pop, number), ""
                    except poplib.error_proto as e:
                        if "EOF" in str(e):
                            raise
                        raw, error = None, _reason(e)
                    done.add(uid)
                    broken = ""
                    yield raw, error
                return
            except (poplib.error_proto, OSError) as e:
                if not broken:
                    raise BoxError(f"POP3 okunamadı ({self.receiver.host}): {_reason(e)}") from e
                if broken in retried:            # iki kez aynı mesajda koptu: neden bu mesajdır
                    done.add(broken)
                    yield None, f"sunucu bağlantıyı kesti ({_reason(e)})"
                retried.add(broken)
            finally:
                if pop is not None:
                    try:
                        pop.quit()
                    except Exception:  # noqa: BLE001
                        pass
