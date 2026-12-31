"""
pool/command.py — ``main.py --pool``: seçim, kutular, sürdürme, yalnızca kalanlar
ve test mesajlarını silme.

  python main.py --sandbox --pool                 # bütün havuz, deneme ortamında
  python main.py --pool yapi,yuksek               # bozuk yapıdaki yüksek önemliler, EMS → EMS
  python main.py --pool --route ems:outlook       # başka bir yol (açıkça istenirse)
  python main.py --pool-resume                    # yarıda kalan koşuyu sürdür
  python main.py --pool-failed                    # son koşuda kalanları yeniden dene
  python main.py --pool-clean                     # kutulardaki bütün havuz mesajlarını sil
"""
from __future__ import annotations

import argparse
import logging
import time
from collections import Counter
from pathlib import Path
from typing import Callable, Optional

import run_history
from mail_transport import ACCOUNT_HINT, NoAccount, explain_connection_error
from pool.boxes import Box, BoxError, PopBox
from pool.core import CATEGORIES, SEVERITIES, load_cases, select_cases, selection_label, user_cases
from pool.runner import EXTRA_BOXES, JOURNAL, Journal, Options, PoolRun, pool_runs
from receiver import MailReceiver, Pop3Receiver
from run_output import EXIT_ERROR, EXIT_OK, EXIT_TEST_FAILURES, RunOutput
from sender import MailSender

logger = logging.getLogger(__name__)

SERVERS = ("ems", "gmail", "outlook")
KEEP = {"failed": "yalnızca kalanlar", "all": "hepsi", "none": "hiçbiri"}
OWN_FOLDER = "kendi_mesajlarim"
PUBLISH_SECONDS, LOG_SECONDS = 2.0, 5.0


class PoolError(ValueError):
    """Koşu başlatılamıyor (seçim ya da ayar hatası)."""


def add_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("mesaj havuzu")
    group.add_argument("--pool", nargs="?", const="", default=None, metavar="SEÇİM",
                       help="Mesaj havuzunu koş. Seçim: kategori, önem, etiket ya da kod (yapi,ek,yuksek "
                            "· gecmis-hata · YANIT-012); boşsa bütün havuz. Liste: python -m pool --list")
    group.add_argument("--route", default=None, metavar="GÖNDEREN:ALAN",
                       help="Havuzun gideceği yol: ems:ems (varsayılan), ems:outlook …")
    group.add_argument("--pool-resume", nargs="?", const="", default=None, metavar="KOŞU",
                       help="Yarıda kalan havuz koşusunu sürdür (varsayılan: sonuncusu)")
    group.add_argument("--pool-failed", nargs="?", const="", default=None, metavar="KOŞU",
                       help="Bir havuz koşusunda kalan mesajları yeniden dene (varsayılan: sonuncusu)")
    group.add_argument("--pool-clean", action="store_true",
                       help="Kutulardaki bütün havuz mesajlarını sil (başka mesaja dokunmaz)")
    group.add_argument("--pool-keep", choices=tuple(KEEP), default=None,
                       help="Koşu sonunda kutuda kalacak test mesajları: failed (varsayılan) | all | none")
    group.add_argument("--pool-risky", action=argparse.BooleanOptionalAction, default=None,
                       help="Virüs/spam deneme mesajlarını (EICAR, GTUBE) gerçek sunucuya da gönder")
    group.add_argument("--pool-pop3", action=argparse.BooleanOptionalAction, default=None,
                       help="Mesajları POP3'ten de oku (varsayılan: alan sunucuda pop_host tanımlıysa)")
    group.add_argument("--pool-wait", type=float, default=None, metavar="SANİYE",
                       help="Bir mesajın kutuya gelmesi için en uzun süre (varsayılan 120)")


def requested(args) -> bool:
    return any(getattr(args, name, None) is not None for name in ("pool", "pool_resume", "pool_failed")) \
        or bool(getattr(args, "pool_clean", False))


# ────────────────────────────────────────────────────────────────────
#  Ayarlar
# ────────────────────────────────────────────────────────────────────
def _flag(value, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "evet", "on")


def _number(value, default: float) -> float:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return default


def make_options(args, pool: dict, trial: bool) -> Options:
    keep = getattr(args, "pool_keep", None) or str(pool.get("keep") or "failed")
    if keep not in KEEP:
        raise PoolError(f"pool.keep geçersiz: {keep} (seçenekler: {', '.join(KEEP)})")
    wait, risky = getattr(args, "pool_wait", None), getattr(args, "pool_risky", None)
    options = Options(
        wait_seconds=_number(pool.get("wait_seconds") if wait is None else wait, 120.0),
        pause_seconds=_number(pool.get("pause_seconds"), 0.1),
        risky=_flag(pool.get("risky")) if risky is None else risky, keep=keep, trial=trial)
    if trial:                                    # yerel sunucuda beklemenin anlamı yok
        options.pause_seconds, options.poll_seconds, options.settle_seconds = 0.0, 0.5, 0.5
        options.retry_waits, options.max_refusals = (), 0
    return options


def parse_route(text: str) -> tuple:
    parts = tuple(part.strip().lower() for part in str(text).replace("→", ":").split(":"))
    if len(parts) != 2 or any(part not in SERVERS for part in parts):
        raise PoolError(f"Geçersiz yol: {text}. Biçim gönderen:alan, sunucular: {', '.join(SERVERS)} (ör. ems:ems)")
    return parts


def _address(section: dict) -> str:
    return str(section.get("test_address") or section.get("username") or "").strip()


def make_boxes(route: tuple, server: Callable[[str], dict], pool: dict, trial: bool) -> dict:
    """Koşuda izlenecek kutular. Ek kutular alan sunucunun bağlantı ayarlarını kullanır."""
    sender, receiver = server(route[0]), server(route[1])
    waits = {"waits": ()} if trial else {}
    boxes = {"to": Box("to", _address(receiver), MailReceiver(receiver), **waits)}
    for role, label in EXTRA_BOXES.items():
        address = str(pool.get(f"{role}_address") or "").strip()
        if not address:
            continue
        problem = ""
        if address.lower() in {box.address.lower() for box in boxes.values()}:
            problem = "başka bir kutuyla aynı adres"
        elif role == "twin" and address.partition("@")[0].lower() != boxes["to"].address.partition("@")[0].lower():
            problem = "kullanıcı adı alan kutununkiyle aynı olmalı, yalnızca alan adı farklı"
        if problem:
            logger.warning(f"{label} kullanılmayacak ({address}): {problem}.")
            continue
        boxes[role] = Box(role, address, MailReceiver({
            **receiver, "username": str(pool.get(f"{role}_username") or address), "test_address": address,
            "password": pool.get(f"{role}_password") or "", "auth_method": "password", "totp_secret": ""}), **waits)
    if _address(sender).lower() not in {box.address.lower() for box in boxes.values()} and sender.get("imap_host"):
        boxes["from"] = Box("from", _address(sender), MailReceiver(sender), **waits)
    return boxes


# ────────────────────────────────────────────────────────────────────
#  Komut
# ────────────────────────────────────────────────────────────────────
def _find_run(reports: Path, wanted: str, fits: Callable[[Path], bool], missing: str) -> str:
    for name in [wanted] if wanted else pool_runs(reports):
        path = run_history.runs_dir(reports) / name
        if run_history.RUN_ID_RE.match(name) and (path / JOURNAL).is_file() and fits(path):
            return name
    raise PoolError(f"{missing}{f' ({wanted})' if wanted else ''}.")


def _failed_codes(path: Path) -> list:
    rows = run_history._read_json(path / "results.json", {}).get("results") or []
    return [r.get("scenario_key") for r in rows if run_history.status_of(r) == "FAIL"]


def _describe(cases: list) -> str:
    groups = Counter(CATEGORIES[case.category][1] for case in cases)
    levels = Counter(case.severity for case in cases)
    return (f"{len(cases)} mesaj — " + ", ".join(f"{name} {count}" for name, count in groups.items())
            + " | önem: " + ", ".join(f"{label} {levels[key]}" for key, label in SEVERITIES.items() if levels[key]))


def run_pool(args, config: dict, server: Callable[[str], dict]) -> int:
    """Havuz komutunu yürütür; çıkış kodunu döndürür. ``server``: ad → sunucu ayarları."""
    try:
        return _run_pool(args, config, server)
    except NoAccount as e:
        logger.error(f"{e}. {ACCOUNT_HINT}")
    except ValueError as e:
        logger.error(str(e))
    except OSError as e:                         # koşu dizini açılamadı
        logger.error(f"Havuz koşusu başlatılamadı: {e}")
    return EXIT_ERROR


def _run_pool(args, config: dict, server: Callable[[str], dict]) -> int:
    test, pool = config.get("test") or {}, config.get("pool") or {}
    trial = test.get("environment") == "deneme"
    reports = Path(test.get("results_csv", "reports/test_results.csv")).parent
    options = make_options(args, pool, trial)
    cases = load_cases() + user_cases(pool.get("own_folder") or OWN_FOLDER)
    about = {"selection": str(getattr(args, "pool", None) or "").strip(), "labels": list(getattr(args, "label", None) or []),
             "route": args.route or pool.get("route") or "ems:ems", "failed_of": ""}
    resume, run_id = None, ""

    if args.pool_resume is not None:
        run_id = _find_run(reports, args.pool_resume, lambda path: _open_start(path) is not None, "Sürdürülecek yarım havuz koşusu yok")
        resume = Journal.load(run_history.runs_dir(reports) / run_id / JOURNAL)
        start = resume["start"]
        if bool(start.get("trial")) != trial:
            raise PoolError(f"{run_id} koşusu {'deneme ortamında' if start.get('trial') else 'gerçek sunucularda'} yapılmıştı; "
                            f"aynı ortamda sürdürün ({'--sandbox ile' if start.get('trial') else '--sandbox olmadan'}).")
        about.update({key: start[key] for key in ("selection", "labels", "route", "failed_of", "started_at") if key in start})
        options.risky = bool(start.get("risky", options.risky))
        codes = set(start.get("codes") or [])
        cases = [case for case in cases if case.code in codes]
        if len(cases) < len(codes):
            logger.warning(f"{len(codes) - len(cases)} mesaj artık havuzda yok; koşu kalanlarla sürecek.")
    elif args.pool_failed is not None:
        source = _find_run(reports, args.pool_failed, lambda path: bool(_failed_codes(path)), "Kalan mesajı olan bir havuz koşusu yok")
        start = Journal.load(run_history.runs_dir(reports) / source / JOURNAL)["start"] or {}
        about.update(route=args.route or start.get("route") or about["route"], failed_of=source, selection="")
        options.risky = bool(start.get("risky", options.risky))
        codes = set(_failed_codes(run_history.runs_dir(reports) / source))
        cases = [case for case in cases if case.code in codes]
        logger.info(f"{source} koşusunda kalan {len(cases)} mesaj yeniden denenecek.")
    else:
        cases = select_cases(cases, about["selection"])

    route = parse_route(about["route"])
    about["route"] = ":".join(route)
    boxes = make_boxes(route, server, pool, trial)
    if getattr(args, "pool_clean", False):
        return _clean(boxes)
    if not cases:
        raise PoolError("Seçime uyan mesaj yok" + (f": kendi .eml dosyalarınızı {pool.get('own_folder') or OWN_FOLDER} "
                                                  "klasörüne koyun." if "kendi" in about["selection"].lower() else "."))
    receiver, pop = server(route[1]), None
    use_pop3 = args.pool_pop3 if args.pool_pop3 is not None else \
        _flag(pool.get("pop3"), bool(receiver.get("pop_host") or receiver.get("pop_port")))
    if use_pop3:
        pop, options.pop3 = PopBox(Pop3Receiver(receiver)), True
    sender = MailSender(server(route[0]))
    logger.info(f"Mesaj havuzu: {_describe(cases)}")
    logger.info(f"Yol: {sender.from_address} → {boxes['to'].address} | POP3: {'okunacak' if pop else 'kapalı'} | "
                f"kutuda kalacak test mesajları: {KEEP[options.keep]}")
    if not trial and any(name != "ems" for name in route):
        logger.warning(f"Yol dış bir sağlayıcıdan geçiyor ({about['route']}): bozuk mesajlar hesabın geçici olarak "
                       "kısıtlanmasına yol açabilir. Test hesabı kullanın.")
    if getattr(args, "dry_run", False):
        return _check(sender, boxes, pop)

    out = RunOutput(test, "none", labels=about["labels"], run_id=run_id,
                    scope={"pool": about["selection"], "route": about["route"], **({"failed_of": about["failed_of"]} if about["failed_of"] else {})},
                    **({"started_at": about["started_at"]} if about.get("started_at") else {}),
                    pool={"selection": about["selection"], "title": selection_label(about["selection"]), "route": about["route"],
                          "failed_of": about["failed_of"], "count": len(cases)})
    about["started_at"] = out.info["started_at"]
    evidence = test.get("evidence", True) not in (False, "false", "no", 0)
    run = PoolRun(cases, options, sender, boxes, out.dir, pop, _Progress(out, sender, boxes, route),
                  _number(test.get("evidence_max_mb"), run_history.DEFAULT_EVIDENCE_MAX_MB) if evidence else 0, about)
    started = time.time()
    run.run(resume)
    logger.info(f"Havuz koşusu {_minutes(time.time() - started)} sürdü.")

    unfinished = run.interrupted or bool(run.stopped)
    out.info["pool"].update(warnings=run.warnings, resumable=unfinished)
    note = " ".join(run.warnings)
    if unfinished:
        left = len(run.items) - len(run.results)
        note = (f"{run.stopped or 'Koşu kullanıcı tarafından DURDURULDU.'} {left} mesaj sonuçlanmadı. "
                f"Kaldığı yerden sürdürmek için: --pool-resume {out.dir.name}. {note}").strip()
        logger.warning(f"Kaldığı yerden sürdürmek için: --pool-resume {out.dir.name}")
    return out.finish(run.results, note, run.interrupted, bool(run.stopped), getattr(args, "baseline", False) is True)


def _open_start(path: Path) -> Optional[dict]:
    """Bitmemiş koşunun başlangıç kaydı (bittiyse None)."""
    journal = Journal.load(path / JOURNAL)
    return journal["start"] if journal["end"] is None else None


def _minutes(seconds: float) -> str:
    return f"{seconds:.0f} sn" if seconds < 90 else f"{seconds / 60:.1f}".replace(".", ",") + " dk"


class _Progress:
    """Koşu sürerken sonuç dosyasını günceller ve ilerlemeyi loglar."""

    def __init__(self, out: RunOutput, sender, boxes: dict, route: tuple):
        self.out, self.route, self.sources = out, route, (sender, boxes["to"].receiver)
        self.published, self.logged = 0.0, time.time()

    def __call__(self, run: PoolRun) -> None:
        now, state = time.time(), run.progress
        self.out.report(state)
        if run.results and (now - self.published >= PUBLISH_SECONDS or state["done"] == state["total"]):
            for name, source in zip(self.route, self.sources):
                info = getattr(source, "server_info", None)
                if isinstance(info, dict):
                    self.out.info["servers"].setdefault(name, {}).update(info)
            self.out.publish(run.results)
            self.published = time.time()
        if now - self.logged >= LOG_SECONDS or state["phase"] == "bitti":
            logger.info(f"📊 {state['done']}/{state['total']} · geçti {state['passed']} · kaldı {state['failed']} · "
                        f"atlandı {state['skipped']} · {state['phase']}")
            self.logged = now


def _check(sender, boxes: dict, pop: Optional[PopBox]) -> int:
    """--dry-run: mesaj göndermeden bütün bağlantıları dener."""
    probes = [(f"SMTP {sender.from_address}", lambda: sender._connect().quit(), sender)]
    probes += [(f"IMAP {box.address}", box.open, box.receiver) for box in boxes.values()]
    if pop:
        probes.append((f"POP3 {boxes['to'].address}", pop.open, pop.receiver))
    failed = 0
    for name, connect, target in probes:
        try:
            connect()
            logger.info(f"  ✅ {name}")
        except Exception as e:  # noqa: BLE001 — her bağlantı ayrı raporlanır
            failed += 1
            logger.error(f"  ❌ {name} — {e}")
            hint = explain_connection_error(e.__cause__ or e, getattr(target, "config", None) or {})
            if hint:
                logger.error(f"     ↳ {hint}")
    for box in boxes.values():
        box.close()
    logger.info("DRY RUN: tüm bağlantılar başarılı." if not failed else f"DRY RUN: {failed} bağlantı başarısız.")
    return EXIT_TEST_FAILURES if failed else EXIT_OK


def _clean(boxes: dict) -> int:
    failed = 0
    for box in boxes.values():
        try:
            box.open()
            found = box.pool_messages()
            warning = box.delete(found) if found else ""
            logger.info(f"🧹 {box.address}: {sum(map(len, found.values()))} havuz mesajı silindi.")
            if warning:
                logger.warning(warning)
        except BoxError as e:
            failed += 1
            logger.error(str(e))
        finally:
            box.close()
    return EXIT_ERROR if failed else EXIT_OK
