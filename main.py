"""
main.py — Mail Otomasyon Orkestratörü
======================================
Kullanım:
  python main.py                          # Tüm testleri çalıştır
  python main.py --combo 0               # Sadece 0. kombinasyonu çalıştır
  python main.py --scenario plain_text   # Sadece plain_text senaryolarını çalıştır
  python main.py --dry-run               # Bağlantı testi yap, mail gönderme
  python main.py --csv yol/dosya.csv    # Farklı CSV kullan
  python main.py --sandbox               # Hesapsız yerel deneme ortamında koş
  python main.py --sandbox --fault drop  # ...sunucu mesaj kaybederken
"""

import argparse
import json
import logging
import os
import re
import signal
import smtplib
import sys
import time
import uuid
import yaml
from datetime import datetime
from email.utils import formatdate, make_msgid
from pathlib import Path

# Proje modülleri
from csv_parser import parse_csv, TestCombination, SUPPORTED_SCENARIOS
from mail_transport import (
    SMTPLoginDisconnected, credential_problem, explain_connection_error, resolve_path,
)
from sender import MailSender, error_text
from receiver import MailReceiver, receiver_for
from plan_model import PlanError, TIERS, load_plan, resolve_plan_path
from analyzer import MailAnalyzer, NullAnalyzer
from reporter import generate_html_report, generate_csv_results
from scenario_catalog import (
    SPEC_SCENARIOS, GROUP_SHORT, BuildContext, expand_scenario_filter,
    llm_check_prompt, manual_steps_for,
)
from verifier import (
    verify, merge_verdicts, channel_checks, apply_channel_checks, delivery_checks,
    eas_view_checks, extra_recipient_check,
)
import manual_verify
import run_history
from message_templates import (
    get_template,
    get_reply_original,
    resolve_inline_html,
    resolve_html,
    html_to_plain,
    HTML_SCENARIOS,
    SIGNATURE_HTML,
)

# Çıkış kodları: CI/zamanlanmış koşular ve web arayüzü sonucu ayırt edebilsin.
EXIT_OK = 0              # tüm (atlanmayan) senaryolar PASS
EXIT_ERROR = 1           # araç/config hatası ya da hiç sonuç üretilemedi
EXIT_TEST_FAILURES = 2   # koşu tamamlandı, en az bir senaryo FAIL
EXIT_INTERRUPTED = 130   # Ctrl-C / arayüzden durdurma (kısmi rapor yazılır)

# prepare_test_files() tarafından üretilen ek örnek dosyalar — çoklu ek
# senaryosunun tek dosyayla anlamsızlaşmaması için.
EXTRA_TEST_FILES = ("test_files/test_data.csv", "test_files/test_notes.txt")

# ------------------------------------------------------------------ #
#  CSV path resolution
# ------------------------------------------------------------------ #
def resolve_csv_path(csv_path: str) -> str:
    """
    Resolve CSV path robustly relative to repo root.
    - Accept absolute paths.
    - Resolve relative paths against the directory containing this file.
    - If missing, try common fallbacks and pick a likely CSV in repo root.
    """
    repo_root = Path(__file__).parent
    p = Path(csv_path)

    candidates: list[Path] = [p]
    if not p.is_absolute():
        candidates += [repo_root / p, repo_root / p.name]
    candidates.append(repo_root / "mail_test_checklist.csv")

    for c in candidates:
        try:
            if c.exists() and c.is_file():
                return str(c)
        except OSError:
            continue

    csvs = [x for x in repo_root.glob("*.csv") if x.is_file()]
    if csvs:
        preferred = sorted(
            csvs,
            key=lambda x: (
                0 if "checklist" in x.name.lower() else 1,
                0 if "mail" in x.name.lower() else 1,
                len(x.name),
            ),
        )[0]
        return str(preferred)

    return csv_path

# ------------------------------------------------------------------ #
#  Logging kurulumu
# ------------------------------------------------------------------ #
def setup_logging(config: dict):
    log_cfg = config.get("logging") or {}
    log_file = Path(str(log_cfg.get("file") or "logs/automation.log"))
    log_file.parent.mkdir(parents=True, exist_ok=True)
    level = getattr(logging, str(log_cfg.get("level") or "INFO").upper(), None)
    if not isinstance(level, int):
        level = logging.INFO

    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(log_file, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ]
    )

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------ #
#  Server config resolver
# ------------------------------------------------------------------ #
SERVER_KEY_MAP = {
    "ems": "ems",
    "gmail": "gmail",
    "outlook": "outlook",
}

def get_server_config(config: dict, server_name: str) -> dict:
    key = SERVER_KEY_MAP.get(server_name.lower())
    if not key or key not in config:
        raise ValueError(f"Bilinmeyen sunucu: {server_name}. config.yaml'da tanımlı değil.")
    problem = credential_problem(config[key] or {})
    if problem:
        # Bozuk şifreyle bağlanmak hem anlamsız hem kurumsal hesabı kilitleyebilir.
        raise ValueError(f"{server_name}: {problem}")
    return config[key]


class _NoAliasLoader(yaml.SafeLoader):
    """Web arayüzüyle (app.py) aynı kural: YAML alias reddedilir. Eskiden CLI
    alias'lı dosyayı çalıştırırken arayüz aynı dosyayı okuyamıyordu."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.events.AliasEvent):
            event = self.peek_event()
            raise yaml.composer.ComposerError(
                None, None, "YAML alias (*) desteklenmiyor", event.start_mark)
        return super().compose_node(parent, index)


def load_config(path: str) -> dict:
    """config.yaml'ı okur; boş bölümleri {} yapar (``test:`` altı boş kalsa da
    çökmesin). Kök sözlük değilse ValueError."""
    with open(path, "r", encoding="utf-8") as f:
        try:
            config = yaml.load(f, Loader=_NoAliasLoader) or {}  # noqa: S506 — SafeLoader türevi
        except yaml.composer.ComposerError as e:
            if "alias" in str(e):
                raise ValueError(
                    "config.yaml YAML anchor/alias (&ad / *ad) içeriyor — web arayüzü bunları "
                    "güvenlik nedeniyle kabul etmiyor; değerleri açıkça yazın.") from e
            raise
    if not isinstance(config, dict):
        raise ValueError("config.yaml kökü 'anahtar: değer' yapısında olmalı")
    return {k: (v if v is not None else {}) for k, v in config.items()}


def _num(value, default, cast=int):
    """Config'den sayı oku: '15' (metin) da kabul edilir, bozuksa varsayılan."""
    try:
        return cast(float(value)) if value not in (None, "") else default
    except (TypeError, ValueError):
        logger.warning(f"Geçersiz sayısal config değeri {value!r} — varsayılan {default} kullanılıyor")
        return default


def _pause(test_config: dict, default: float) -> None:
    """Mesajlar arası bekleme. ``test.pause_seconds`` ile değiştirilir (gerçek
    sunucuyu yormamak için vardır; deneme ortamında 0'dır)."""
    time.sleep(max(0.0, _num(test_config.get("pause_seconds"), default, float)))


def _is_auth_failure(exc: BaseException) -> bool:
    """Kalıcı kimlik reddi mi? Yalnızca 5xx (ör. 535) — 4xx (ör. 454 "temporary
    authentication failure") geçicidir; eskiden sunucuyu koşu boyunca kilitleyip
    kalan senaryoları denemeden FAIL sayıyordu."""
    err = exc
    while err is not None:
        if isinstance(err, SMTPLoginDisconnected):
            # Girişte kopan bağlantı (sender bir kez yeniden denedi): sunucu ret
            # kodu vermese de her senaryoda yeniden denemek hesabı kilitletebilir.
            return True
        if isinstance(err, smtplib.SMTPAuthenticationError):
            code = getattr(err, "smtp_code", None)
            return not (isinstance(code, int) and 400 <= code < 500)
        err = err.__cause__ or err.__context__
    return False


# Giden SMTP portu kesildiğinde ortaya çıkan hatalar. Güvenlik duvarı paketi
# REJECT ederse ECONNREFUSED/ENETUNREACH gelir; DROP ederse (kurumsal ağlarda
# en yaygın davranış) hiçbir errno gelmez, bağlantı zaman aşımına uğrar.
_BLOCKED_PORT_ERRNOS = (
    97,   # EAFNOSUPPORT — adres ailesi desteklenmiyor (kısıtlı konteyner/sandbox)
    101,  # ENETUNREACH  — ağa erişilemiyor
    110,  # ETIMEDOUT    — bağlantı zaman aşımı
    111,  # ECONNREFUSED — bağlantı reddedildi
    113,  # EHOSTUNREACH — host'a erişilemiyor
)

_BLOCKED_PORT_TEXTS = (
    "network is unreachable", "no route to host", "timed out", "timeout",
    "connection refused", "address family not supported",
)


def _is_network_unreachable(exc: Exception) -> bool:
    """Giden SMTP portu engelli ya da erişilemez mi?

    Yalnızca gönderim/bağlantı hatalarında çağrılır. Zaman aşımı da yakalanır:
    paketi DROP eden güvenlik duvarları errno üretmez, sadece bekletir — bu
    durumda kullanıcı teşhis mesajı yerine anlamsız bir 'timed out' görüyordu.
    """
    # Sunucu yanıt verdiyse/bağlantı kurulduysa port engelli değildir: yavaş DATA
    # sonrası "Connection unexpectedly closed: timed out" eskiden "giden SMTP
    # portu engelli" diye raporlanıyordu.
    err = exc
    while err is not None:
        if isinstance(err, (smtplib.SMTPServerDisconnected, smtplib.SMTPResponseException)):
            return False
        err = err.__cause__ or err.__context__

    err = exc
    while err is not None:
        if isinstance(err, OSError):
            if getattr(err, "errno", None) in _BLOCKED_PORT_ERRNOS:
                return True
            if isinstance(err, TimeoutError):   # socket.timeout errno taşımaz
                return True
        err = err.__cause__ or err.__context__
    text = str(exc).lower()
    return any(t in text for t in _BLOCKED_PORT_TEXTS)


# ------------------------------------------------------------------ #
#  Test dosyalarını hazırla
# ------------------------------------------------------------------ #
def prepare_test_files():
    """Yoksa örnek test dosyaları oluşturur."""
    Path("test_files").mkdir(exist_ok=True)

    pdf_path = "test_files/test_document.pdf"
    if not os.path.exists(pdf_path):
        # Minimal geçerli PDF
        pdf_content = b"""%PDF-1.4
1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj
2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj
3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842]
  /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj
4 0 obj << /Length 44 >> stream
BT /F1 12 Tf 100 700 Td (Mail Otomasyon Test Dosyasi) Tj ET
endstream endobj
5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj
xref
0 6
0000000000 65535 f
0000000009 00000 n
0000000058 00000 n
0000000115 00000 n
0000000274 00000 n
0000000369 00000 n
trailer << /Size 6 /Root 1 0 R >>
startxref
441
%%EOF"""
        with open(pdf_path, "wb") as f:
            f.write(pdf_content)
        logger.debug(f"Test PDF oluşturuldu: {pdf_path}")

    img_path = "test_files/test_image.png"
    if not os.path.exists(img_path):
        # 1x1 kırmızı PNG
        png_bytes = bytes([
            137,80,78,71,13,10,26,10,0,0,0,13,73,72,68,82,
            0,0,0,1,0,0,0,1,8,2,0,0,0,144,119,83,222,0,0,0,
            12,73,68,65,84,8,215,99,248,207,192,0,0,0,2,0,1,
            226,33,188,51,0,0,0,0,73,69,78,68,174,66,96,130
        ])
        with open(img_path, "wb") as f:
            f.write(png_bytes)
        logger.debug(f"Test PNG oluşturuldu: {img_path}")

    # Çoklu ek senaryosu için farklı MIME tiplerinde küçük dosyalar
    csv_path = "test_files/test_data.csv"
    if not os.path.exists(csv_path):
        with open(csv_path, "w", encoding="utf-8") as f:
            f.write("id,ürün,adet,açıklama\n"
                    "1,Şarj Kablosu,12,Türkçe karakter testi ğüşıöç\n"
                    "2,Güç Kaynağı,3,İkinci satır\n")
        logger.debug(f"Test CSV oluşturuldu: {csv_path}")

    txt_path = "test_files/test_notes.txt"
    if not os.path.exists(txt_path):
        with open(txt_path, "w", encoding="utf-8") as f:
            f.write("Mail Otomasyon — Test Notları\n"
                    "================================\n"
                    "Bu dosya çoklu ek senaryosu için üretilmiştir.\n"
                    "Karakter sınaması: ğüşıöç ĞÜŞİÖÇ\n")
        logger.debug(f"Test TXT oluşturuldu: {txt_path}")


# ------------------------------------------------------------------ #
#  Tek senaryo çalıştır
# ------------------------------------------------------------------ #
def _resolve_attachment_paths(test_config: dict) -> list[str]:
    """Config'den attachment dosya yollarını çözümler.

    Önce ``test_attachment_paths`` (liste) kontrol edilir,
    yoksa eski ``test_attachment_path`` (tekil) kullanılır.
    """
    repo_root = Path(__file__).parent

    paths_cfg = test_config.get("test_attachment_paths")
    if paths_cfg and isinstance(paths_cfg, list):
        raw_list = paths_cfg
    else:
        raw_list = [test_config.get("test_attachment_path", "test_files/test_document.pdf")]

    resolved: list[str] = []
    for raw in raw_list:
        p = Path(raw)
        if p.exists():
            resolved.append(str(p))
        elif (repo_root / p).exists():
            resolved.append(str(repo_root / p))
        else:
            logger.warning(f"Ek dosya bulunamadı: {raw}")
    return resolved


# ------------------------------------------------------------------ #
#  Subject builder helpers
# ------------------------------------------------------------------ #
SCENARIO_LABELS: dict[str, str] = {
    "plain_text":       "Plain Text",
    "attachment":       "Ek Dosya",
    "inline_image":     "Inline Görsel",
    "reply_chain":      "Reply Chain",
    "smime":            "S/MIME İmza",
    "calendar_invite":  "Takvim Daveti",
    "i18n":             "Uluslararası Alfabe",
    "complex_html":     "Zengin HTML",
    "html_table":       "HTML Tablo",
    "forward":          "Mesaj İletme",
    "forward_chain":    "Mesaj İletme",
    "multi_attachment": "Çoklu Ek",
}
# Katalog (spec) senaryoları etiketlerini kendileri taşır.
SCENARIO_LABELS.update({key: spec.label for key, spec in SPEC_SCENARIOS.items()})

LENGTH_LABELS: dict[str, str] = {
    "short":  "Kısa",
    "medium": "Orta",
    "long":   "Uzun",
}

EXT_LABELS: dict[str, str] = {
    "pdf": "PDF", "csv": "CSV", "txt": "TXT", "docx": "DOCX",
    "xlsx": "XLSX", "png": "PNG", "jpg": "JPG", "jpeg": "JPG",
    "zip": "ZIP", "eml": "EML",
}


def _format_file_size(total_bytes: int) -> str:
    if total_bytes < 1024:
        return f"{total_bytes}B"
    if total_bytes < 1024 * 1024:
        return f"{total_bytes / 1024:.1f}KB"
    return f"{total_bytes / (1024 * 1024):.1f}MB"


def _attachment_tag(paths: list[str]) -> str:
    """Ek dosya bilgisini özet olarak döndürür. Ör: '3 Ek: PDF+CSV+TXT, 1.2MB'"""
    if not paths:
        return "Eksiz"
    existing = [p for p in paths if os.path.exists(p)]
    if not existing:
        return "Eksiz"
    exts = []
    total_size = 0
    for p in existing:
        ext = Path(p).suffix.lstrip(".").lower()
        label = EXT_LABELS.get(ext, ext.upper())
        if label not in exts:
            exts.append(label)
        total_size += os.path.getsize(p)
    count = len(existing)
    types_str = "+".join(exts)
    size_str = _format_file_size(total_size)
    return f"{count} Ek: {types_str}, {size_str}"


def _missing_configured_attachments(test_config: dict, scenario_key: str) -> list[str]:
    """Config'de AÇIKÇA belirtilmiş ama bulunamayan ek dosyaları.

    Eskiden bulunamayan ek sessizce varsayılan test_document.pdf ile
    değiştiriliyor, test yapılandırılandan başka bir dosyayla PASS oluyordu.
    """
    repo_root = Path(__file__).parent
    raw: list = []
    if scenario_key == "multi_attachment" and isinstance(
            test_config.get("test_multi_attachment_paths"), list) \
            and test_config.get("test_multi_attachment_paths"):
        raw = test_config["test_multi_attachment_paths"]
    elif scenario_key in ("attachment", "multi_attachment"):
        listed = test_config.get("test_attachment_paths")
        if isinstance(listed, list) and listed:
            raw = listed
        elif test_config.get("test_attachment_path"):
            raw = [test_config["test_attachment_path"]]
    return [str(r) for r in raw
            if not (Path(str(r)).exists() or (repo_root / str(r)).exists())]


def _resolve_multi_attachment_paths(test_config: dict) -> list[str]:
    """Çoklu ek senaryosu için dosya listesi.

    Öncelik ``test_multi_attachment_paths``; tanımlı değilse normal ek
    yolları + prepare_test_files()'ın ürettiği örnek dosyalar kullanılır.
    Senaryonun anlamlı olması için en az iki farklı dosya hedeflenir.
    """
    repo_root = Path(__file__).parent

    explicit = test_config.get("test_multi_attachment_paths")
    if explicit and isinstance(explicit, list):
        resolved = []
        for raw in explicit:
            p = Path(raw)
            if p.exists():
                resolved.append(str(p))
            elif (repo_root / p).exists():
                resolved.append(str(repo_root / p))
            else:
                logger.warning(f"Çoklu ek dosyası bulunamadı: {raw}")
        return resolved

    paths = list(_resolve_attachment_paths(test_config))
    for extra in EXTRA_TEST_FILES:
        # prepare_test_files() dosyaları çalışma dizinine (web arayüzünde
        # DATA_DIR) yazar; repo kökü yalnızca yedek.
        for candidate in (Path(extra), repo_root / extra):
            if candidate.exists():
                if str(candidate) not in paths:
                    paths.append(str(candidate))
                break
    return paths


# Sonuç/rapor dosyalarına yazılmayan gönderim alanları (ham içerik, beklenti).
_META_PRIVATE = ("raw_bytes", "expect", "check_prompt", "deterministic_checks",
                 "extra_recipients")

_BODY_CLOSE_RE = re.compile(r"</body\s*>", re.IGNORECASE)


def _stamp_html_run_id(html: str, run_id: str) -> str:
    """HTML gövdeye Run ID'yi </body> öncesine iliştirir.

    Düz metinde olduğu gibi sona eklemek </html>'den sonra metin bırakır ve
    bazı istemcilerde görünmez; bu yüzden gövdenin içine yazılır.

    Konum aramasında ``str.lower()`` KULLANILMAZ: Türkçe 'İ' küçültüldüğünde
    iki karaktere ('i' + U+0307) açılır, dizgenin boyu değişir ve küçük harfli
    kopyada bulunan indeks orijinal metinde kayar (kapanış etiketinin '<'
    karakteri yenirdi). Regex doğrudan orijinal metin üzerinde çalışır.
    """
    stamp = (f"<p style=\"font-size:11px;color:#999;margin-top:16px\">"
             f"[Run ID: {run_id}]</p>")
    matches = list(_BODY_CLOSE_RE.finditer(html))
    if matches:
        idx = matches[-1].start()
        return html[:idx] + stamp + html[idx:]
    return html + stamp


def _skipped_result(combo: TestCombination, scenario_key: str,
                    test_time: str, reason: str) -> dict:
    """Senaryo çalıştırılamadığında PASS/FAIL yerine SKIP sonucu üretir."""
    return {
        "combination": combo.label,
        "scenario_type": scenario_key,
        "scenario_key": scenario_key,
        "test_time": test_time,
        "analysis": {
            "passed": None,
            "confidence": "N/A",
            "checks": [],
            "summary": reason,
            "issues": [],
            "recommendations": [],
        },
        "skipped": True,
    }


def _error_result(combo: TestCombination, scenario_key: str, test_time: str,
                  summary: str, detail: str, recommendations: list | None = None,
                  check_name: str = "Çalıştırma") -> dict:
    """Senaryo yarıda kaldığında FAIL sonucu — sonuç ASLA sessizce düşmez."""
    return {
        "combination": combo.label,
        "scenario_type": scenario_key,
        "scenario_key": scenario_key,
        "test_time": test_time,
        "analysis": {
            "passed": False,
            "confidence": "HIGH",
            "checks": [{"name": check_name, "passed": False, "detail": detail}],
            "summary": summary,
            "issues": [detail],
            "recommendations": recommendations or [],
        },
    }


def _inline_image_tag(image_path: str) -> str:
    """Inline görsel bilgisini özet olarak döndürür. Ör: 'Gömülü PNG, 0.5KB'"""
    if not os.path.exists(image_path):
        return "Gömülü Görsel"
    ext = Path(image_path).suffix.lstrip(".").lower()
    label = EXT_LABELS.get(ext, ext.upper())
    size = _format_file_size(os.path.getsize(image_path))
    return f"Gömülü {label}, {size}"


def _build_subject(
    prefix: str,
    run_id: str,
    scenario_key: str,
    length_label: str,
    combo_label: str,
    detail_tag: str,
) -> str:
    """Standart subject satırı üretir.

    Format:
      [AUTO-TEST] #run_id | Senaryo: Plain Text (Eksiz) | Kısa | EMS/iOS←Gmail/Android
    """
    scenario_label = SCENARIO_LABELS.get(scenario_key, scenario_key)
    return (
        f"{prefix} #{run_id} | "
        f"Senaryo: {scenario_label} ({detail_tag}) | "
        f"{length_label} | {combo_label}"
    )


def run_scenario(
    scenario_key: str,
    combo: TestCombination,
    combo_index: int,
    sender: MailSender,
    receiver: MailReceiver,
    analyzer: MailAnalyzer,
    test_config: dict,
) -> dict:
    """Bir senaryo tipini end-to-end çalıştırır.

    ``combo_index`` mesaj şablonu rotasyonu (kısa/orta/uzun) için kullanılır.
    Sonuca kimlik (``result_id`` = konu satırındaki Run ID), konu ve alıcı
    istemcide elle bakılacak adımlar eklenir (Manuel Doğrulama için).
    """
    ctx: dict = {"evidence": {}}
    result = _run_scenario(scenario_key, combo, combo_index, sender, receiver,
                           analyzer, test_config, ctx)
    result = _identify(result, scenario_key, combo, ctx)
    # Kanıt: gönderilen ve her kanaldan okunan ham mesajlar koşu dizinine yazılır.
    run_dir = test_config.get("_run_dir") if isinstance(test_config, dict) else None
    if run_dir and result.get("send_meta"):
        sent = getattr(sender, "last_raw", None)
        messages = {**({"sent": sent} if isinstance(sent, bytes) else {}), **ctx["evidence"]}
        try:
            result["evidence"] = run_history.save_evidence(
                run_dir, result["result_id"], messages,
                _num(test_config.get("evidence_max_mb"),
                     run_history.DEFAULT_EVIDENCE_MAX_MB, float))
        except OSError as e:
            logger.warning(f"Kanıt yazılamadı ({result['result_id']}): {e}")
    return result


def _identify(result: dict, scenario_key: str, combo: TestCombination,
              ctx: dict | None = None) -> dict:
    ctx = ctx or {}
    result.setdefault("result_id", ctx.get("run_id") or uuid.uuid4().hex[:8])
    result.setdefault("subject", ctx.get("subject", ""))
    result.setdefault("receiver_client", getattr(combo, "receiver_client", ""))
    result.setdefault("receiver_server", getattr(combo, "receiver_server", ""))
    result.setdefault("manual_steps", manual_steps_for(scenario_key))
    # Plan kipinde manuel doğrulama İSTEMCİ başına sorulur. Senaryo istemciye
    # bağlı değilse ya da alan sunucuda tanımlı istemci yoksa hiç sorulmaz.
    clients = getattr(combo, "clients", None)
    if isinstance(clients, list):
        wanted = getattr(combo, "client_scenarios", None)
        relevant = clients if (wanted is None or scenario_key in wanted) else []
        result.setdefault("clients", relevant)
        if not relevant:
            result.setdefault("manual_scope", "none")
    return result


def _extra_recipient_checks(sender, receiver, send_meta: dict, retries: int,
                            retry_int: float) -> list:
    """Cc/Bcc alıcısı gönderen hesabın kendisiyse onun kutusu da okunur: alıcılardan
    birinin atlanması yalnızca Kime kutusuna bakılarak görülemez."""
    config = getattr(sender, "config", None)
    if not isinstance(config, dict) or not config.get("imap_host"):
        return []
    own = str(config.get("test_address") or "").lower()
    if own == str(receiver.config.get("test_address") or "").lower():
        return []                                   # aynı kutu: zaten okundu
    checks = []
    for address in send_meta.get("extra_recipients") or []:
        if str(address).lower() != own:
            continue
        other = MailReceiver(config)
        got = other.wait_for_message(expected_msg_id=send_meta["msg_id"], subject_prefix="",
                                     wait_seconds=0, max_retries=min(retries, 3),
                                     retry_interval=retry_int)
        # Gmail kendi gönderdiği mesajın kopyasını Message-ID'ye göre eleyebilir.
        gmail = "gmail" in str(config["imap_host"]).lower()
        found = got is not None or bool(getattr(other, "junk_folder", None))
        checks.append(extra_recipient_check(address, found, other.last_error, hard=not gmail))
    return checks


def _mailbox_checks(scenario_key, receiver, sender, send_meta, run_id, channel_hits,
                    test_config, retries, retry_int) -> list:
    from mailbox_ops import MailboxContext, run_mailbox_checks
    eas, eas_sid = None, None
    if "activesync" in channel_hits:
        eas, got = channel_hits["activesync"]
        imap_id = str((got or {}).get("imap_id") or "")
        eas_sid = imap_id[4:] if imap_id.startswith("eas:") else None
    pop3 = channel_hits.get("pop3")
    ctx = MailboxContext(
        server_config=receiver.config, message_id=send_meta["msg_id"], run_id=run_id,
        from_address=str(getattr(sender, "from_address", "") or ""),
        connect=receiver._connect, eas=eas, eas_server_id=eas_sid,
        pop3_read=bool(pop3 and pop3[1]),
        test_folder=str(test_config.get("mailbox_test_folder") or "MTO-Test"),
        retries=min(max(1, retries), 6), interval=retry_int)
    return run_mailbox_checks(scenario_key, ctx)


def _run_scenario(
    scenario_key: str,
    combo: TestCombination,
    combo_index: int,
    sender: MailSender,
    receiver: MailReceiver,
    analyzer: MailAnalyzer,
    test_config: dict,
    ctx: dict,
) -> dict:
    subject_prefix = str(test_config.get("subject_prefix") or "[AUTO-TEST]")
    wait = max(0, _num(test_config.get("wait_seconds"), 15))   # negatif → ValueError (sleep)
    retries = max(1, _num(test_config.get("max_retries"), 3))
    retry_int = max(0, _num(test_config.get("retry_interval"), 5))
    image_path = test_config.get("test_image_path", "test_files/test_image.png")

    attachment_paths = _resolve_attachment_paths(test_config)

    to_address = receiver.config["test_address"]
    run_id = uuid.uuid4().hex[:8]
    ctx["run_id"] = run_id

    spec = SPEC_SCENARIOS.get(scenario_key)
    tmpl = get_template(scenario_key, combo_index)
    # Katalog senaryolarında kısa/orta/uzun rotasyonu yok; konuya grup yazılır.
    variant = spec.group if spec else tmpl.length
    length_label = GROUP_SHORT[spec.group] if spec else LENGTH_LABELS.get(tmpl.length, tmpl.length)

    if spec is not None:
        detail_tag = spec.detail_tag
    elif scenario_key == "attachment":
        detail_tag = _attachment_tag(attachment_paths)
    elif scenario_key == "multi_attachment":
        multi_paths = _resolve_multi_attachment_paths(test_config)
        detail_tag = _attachment_tag(multi_paths)
    elif scenario_key == "inline_image":
        detail_tag = _inline_image_tag(image_path)
    elif scenario_key == "reply_chain":
        detail_tag = "Eksiz, Thread Testi"
    elif scenario_key == "smime":
        detail_tag = "Dijital İmzalı"
    elif scenario_key == "calendar_invite":
        detail_tag = "iTIP Daveti, ICS Ekli"
    elif scenario_key == "i18n":
        # Başlığın kendisi test edilen şey: ASCII dışı karakterler subject
        # header'ında RFC 2047 ile kodlanmalı. Bu yüzden şablonun emoji/çok
        # alfabeli etiketi doğrudan konuya taşınır.
        detail_tag = tmpl.subject_tag
    elif scenario_key == "complex_html":
        detail_tag = "Zengin CSS + Media Query"
    elif scenario_key == "html_table":
        detail_tag = "HTML Tablo Yapısı"
    elif scenario_key in ("forward", "forward_chain"):
        detail_tag = "İletilmiş Mesaj, RFC822 Kapsüllü"
    else:
        detail_tag = "Eksiz"

    subject = _build_subject(
        subject_prefix, run_id, scenario_key, length_label, combo.label, detail_tag,
    )
    ctx["subject"] = subject
    if scenario_key in HTML_SCENARIOS:
        html_body = resolve_html(tmpl.body)
        body = _stamp_html_run_id(html_body, run_id)
    else:
        body = f"{tmpl.body}\n\n[Run ID: {run_id}]"

    combination_meta = {
        "sender_server": combo.sender_server,
        "sender_client": combo.sender_client,
        "receiver_server": combo.receiver_server,
        "receiver_client": combo.receiver_client,
    }

    send_meta = None
    test_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    missing = _missing_configured_attachments(test_config, scenario_key)
    if missing:
        return _error_result(
            combo, scenario_key, test_time,
            f"Yapılandırılan ek dosyası bulunamadı: {', '.join(missing)}",
            f"Bulunamayan ek: {', '.join(missing)}",
            ["config.yaml → test.test_attachment_path(s) yolunu düzeltin "
             "(göreli yollar veri dizinine/proje köküne göre çözülür)."],
            check_name="Konfigürasyon")

    logger.info(
        f"▶ Senaryo: {scenario_key} ({variant}) | "
        f"Kombo: {combo.label} | run_id={run_id}"
    )

    try:
        if spec is not None:
            built = spec.build(BuildContext(
                from_address=sender.from_address, to_address=to_address,
                subject=subject, run_id=run_id, test_config=test_config,
                image_path=image_path, attachment_paths=attachment_paths,
            ))
            send_meta = sender.send_built(built, to_address, scenario_key)
            send_meta["check_prompt"] = llm_check_prompt(scenario_key)

        elif scenario_key == "plain_text":
            send_meta = sender.send_plain_text(to_address, subject, body)

        elif scenario_key == "attachment":
            send_meta = sender.send_with_attachment(
                to_address, subject, body, attachment_paths or "test_files/test_document.pdf",
            )

        elif scenario_key == "inline_image":
            html_body = resolve_inline_html(tmpl.body, "{{CID}}")
            send_meta = sender.send_inline_image(
                to_address, subject, image_path, html_body=html_body,
            )

        elif scenario_key == "smime":
            cert = str(resolve_path(test_config.get("smime_cert_path", "")) or "")
            key = str(resolve_path(test_config.get("smime_key_path", "")) or "")
            if cert and key and os.path.exists(cert) and os.path.exists(key):
                send_meta = sender.send_smime_signed(to_address, subject, body, cert, key)
            else:
                logger.warning("S/MIME sertifikası bulunamadı, senaryo atlanıyor.")
                return {
                    "combination": combo.label,
                    "scenario_type": "İmzalı Mesaj (S/MIME / PGP)",
                    "scenario_key": scenario_key,
                    "test_time": test_time,
                    "analysis": {
                        "passed": None,
                        "confidence": "N/A",
                        "checks": [],
                        "summary": "S/MIME sertifikası yapılandırılmamış — manuel test gerekli.",
                        "issues": ["smime_cert_path ve smime_key_path config.yaml'da tanımlı değil"],
                        "recommendations": ["config.yaml'a geçerli test sertifikası ekleyin"],
                    },
                    "skipped": True,
                }

        elif scenario_key == "reply_chain":
            orig_tmpl = get_reply_original(combo_index)
            orig_length = LENGTH_LABELS.get(orig_tmpl.length, orig_tmpl.length)
            orig_subject = _build_subject(
                subject_prefix, f"ORIG-{run_id}", "reply_chain",
                orig_length, combo.label, "Thread Başlangıç, Eksiz",
            )
            orig_body = f"{orig_tmpl.body}\n\n[Run ID: {run_id}]"

            original_meta = sender.send_plain_text(to_address, orig_subject, orig_body)
            _pause(test_config, 5)
            send_meta = sender.send_reply(
                to_address,
                orig_subject,
                original_meta.get("msg_id", ""),
                "",
                body,
            )

        elif scenario_key == "multi_attachment":
            paths = _resolve_multi_attachment_paths(test_config)
            if not paths:
                return _skipped_result(
                    combo, scenario_key, test_time,
                    "Çoklu ek senaryosu için en az bir dosya bulunamadı.",
                )
            send_meta = sender.send_with_attachment(to_address, subject, body, paths)
            send_meta["scenario"] = "multi_attachment"

        elif scenario_key in HTML_SCENARIOS:
            send_meta = sender.send_html_message(
                to_address, subject, body, html_to_plain(body), scenario=scenario_key,
            )

        elif scenario_key == "i18n":
            send_meta = sender.send_i18n(to_address, subject, body)

        elif scenario_key == "calendar_invite":
            send_meta = sender.send_calendar_invite(
                to_address, subject, body,
                summary=tmpl.subject_tag,
                duration_minutes=int(test_config.get("calendar_duration_minutes", 30)),
                location=test_config.get("calendar_location", "Çevrimiçi Toplantı"),
            )

        elif scenario_key in ("forward", "forward_chain"):
            # Reply chain gibi: önce gerçek bir orijinal mesaj gönderilir,
            # sonra o mesaj message/rfc822 olarak kapsüllenip iletilir.
            orig_tmpl = get_reply_original(combo_index)
            orig_length = LENGTH_LABELS.get(orig_tmpl.length, orig_tmpl.length)
            orig_subject = _build_subject(
                subject_prefix, f"ORIG-{run_id}", scenario_key,
                orig_length, combo.label, "İletme Kaynağı, Eksiz",
            )
            orig_body = f"{orig_tmpl.body}\n\n[Run ID: {run_id}]"

            original_meta = sender.send_plain_text(to_address, orig_subject, orig_body)
            _pause(test_config, 5)
            send_meta = sender.send_forward(
                to_address, orig_subject, body,
                {
                    "subject": orig_subject,
                    "from": sender.from_address,
                    "to": to_address,
                    "date": formatdate(localtime=True),
                    "msg_id": original_meta.get("msg_id", ""),
                    "body": orig_body,
                },
            )

        else:
            raise ValueError(f"Bilinmeyen senaryo tipi: {scenario_key}")

    except Exception as e:
        reason = error_text(e)
        logger.error(f"Gönderim hatası ({scenario_key}): {reason}", exc_info=True)
        hint = explain_connection_error(e, getattr(sender, "config", None))
        if hint:
            logger.error(f"💡 {hint}")
        if _is_auth_failure(e):
            summary = (f"SMTP girişinde sunucu bağlantıyı kesti: {reason}"
                       if isinstance(e, SMTPLoginDisconnected)
                       else f"SMTP kimlik doğrulaması reddedildi: {reason}")
            recommendations = [hint or "Kullanıcı adı/şifreyi kontrol edin",
                               "Hesap kilitlenmesin diye bu sunucunun kalan senaryoları denenmeyecek."]
            result = _error_result(combo, scenario_key, test_time, summary, reason,
                                   recommendations, check_name="Gönderim")
            result["auth_failed_server"] = combo.sender_server
            return result
        if _is_network_unreachable(e):
            target = ""
            sc = getattr(sender, "config", None)
            if isinstance(sc, dict) and sc.get("smtp_host"):
                target = f" ({sc.get('smtp_host')}:{sc.get('smtp_port')})"
            summary = (f"SMTP bağlantısı kurulamadı{target}. "
                       + (f"{hint} " if hint else "")
                       + "Diğer olasılık: giden SMTP portuna erişim ağ/platform tarafından engelli.")
            recommendations = [
                "Önce host/port ve TLS modunu (587 STARTTLS, 465 SSL) doğrulayın; "
                "sunucunun açık olduğundan emin olun.",
                "Render/Heroku ücretsiz planları, Railway Hobby planı ve bazı VPS "
                "sağlayıcıları (yeni hesaplarda) giden SMTP'yi engeller.",
                "Kurumsal ağlarda 587/465 güvenlik duvarında kapalı olabilir — "
                "bağlantı sessizce zaman aşımına uğrar; ağ yöneticinize danışın.",
                "SMTP çıkışı açık bir host kullanın (Railway Pro, Fly.io, portu açık "
                "bir VPS) ya da uygulamayı yerel makinede çalıştırın.",
                "Teşhis için /api/diagnostics/network adresini açın.",
            ]
        else:
            summary = f"Mesaj gönderilemedi: {reason}" + (f" — {hint}" if hint else "")
            recommendations = ([hint] if hint else []) + ["SMTP bağlantı ayarlarını kontrol edin"]
        return {
            "combination": combo.label,
            "scenario_type": scenario_key,
            "scenario_key": scenario_key,
            "test_time": test_time,
            "analysis": {
                "passed": False,
                "confidence": "HIGH",
                "checks": [{"name": "Gönderim", "passed": False, "detail": reason}],
                "summary": summary,
                "issues": [reason],
                "recommendations": recommendations,
            },
        }

    if send_meta and send_meta.get("skipped"):
        return {
            "combination": combo.label,
            "scenario_type": scenario_key,
            "scenario_key": scenario_key,
            "test_time": test_time,
            "analysis": {
                "passed": None,
                "confidence": "N/A",
                "checks": [],
                "summary": send_meta.get("skip_reason", "Atlandı"),
                "issues": [],
                "recommendations": [],
            },
            "skipped": True,
        }

    if isinstance(send_meta, dict) and send_meta.get("error"):
        # Gönderici hata sözlüğü döndürdü (ör. S/MIME imzalama başarısız): mesaj
        # hiç gitmedi. Eskiden tam bekleme süresi + tüm denemeler boyunca
        # beklenip "teslim edilemedi — timeout" deniyor, gerçek hata kayboluyordu.
        err = str(send_meta["error"]).strip()
        logger.info(f"◼ Sonuç: ❌ FAIL | {combo.label} / {scenario_key} | gönderilemedi")
        return _error_result(
            combo, scenario_key, test_time,
            f"Mesaj gönderilmedi: {err[:300]}", err,
            ["Gönderici loglarını inceleyin (ör. S/MIME sertifika/anahtar yolları)."],
            check_name="Gönderim")

    received = receiver.wait_for_message(
        expected_msg_id=send_meta["msg_id"],
        subject_prefix=subject_prefix,
        wait_seconds=wait,
        max_retries=retries,
        retry_interval=retry_int,
    )

    if received is not None and isinstance(received.get("raw_bytes"), bytes):
        ctx.setdefault("evidence", {})["imap"] = received["raw_bytes"]

    junk = getattr(receiver, "junk_folder", None) if received is None else None
    if isinstance(junk, str) and junk:
        logger.info(f"◼ Sonuç: ❌ FAIL | {combo.label} / {scenario_key} | Junk klasörüne düştü")
        result = _error_result(
            combo, scenario_key, test_time,
            f"Mesaj teslim edildi ama gelen kutusuna değil '{junk}' klasörüne düştü "
            "(spam filtresi) — kullanıcı mesajı gelen kutusunda göremez.",
            f"Mesaj '{junk}' klasöründe bulundu",
            ["Spam filtresi kurallarını ve gönderen itibarını (SPF/DKIM/DMARC) kontrol edin.",
             "Test göndericisini alıcı sunucuda güvenilir listeye almak sorunu gizler; "
             "önce mesajın neden spam sayıldığını inceleyin."],
            check_name="Teslim (Gelen Kutusu)")
        result["send_meta"] = {k: v for k, v in send_meta.items() if k not in _META_PRIVATE}
        result["junk_folder"] = junk
        return result

    receive_error = getattr(receiver, "last_error", None) if received is None else None
    if isinstance(receive_error, BaseException):
        # Mesaj gelmiş olabilir ama kontrol edilemedi — "teslim edilemedi
        # (timeout)" demek yanıltıcı olurdu.
        hint = explain_connection_error(receive_error, getattr(receiver, "config", None))
        result = _error_result(
            combo, scenario_key, test_time,
            f"Alıcı posta kutusu (IMAP) kontrol edilemedi: {receive_error}"
            + (f" — {hint}" if hint else ""),
            str(receive_error),
            ([hint] if hint else []) + ["IMAP host/port/SSL ve kimlik bilgilerini kontrol edin"],
            check_name="Mesaj Alımı (IMAP)",
        )
        result["send_meta"] = {k: v for k, v in send_meta.items() if k not in _META_PRIVATE}
        is_auth = getattr(receiver, "is_auth_error", None)
        if callable(is_auth) and is_auth(receive_error) is True:
            result["auth_failed_server"] = combo.receiver_server
        logger.info(f"◼ Sonuç: ❌ FAIL | {combo.label} / {scenario_key} | IMAP hatası")
        return result

    # Katalog senaryoları: karar bayt düzeyindeki deterministik karşılaştırmaya
    # aittir (her koşuda aynı sonuç); LLM yalnızca yorum/öneri katar.
    expect = send_meta.get("expect") if isinstance(send_meta, dict) else None
    det_checks = None
    if expect and received is not None:
        det_checks = verify(expect, received.get("raw_bytes") or b"")
        send_meta["deterministic_checks"] = det_checks

    analysis = analyzer.analyze(
        scenario_key, send_meta, received, combination_meta
    )
    if det_checks is not None:
        analysis = merge_verdicts(
            det_checks, None if isinstance(analyzer, NullAnalyzer) else analysis)

    if received is not None:
        analysis = apply_channel_checks(
            analysis, delivery_checks(received.get("copies"))
            + _extra_recipient_checks(sender, receiver, send_meta, retries, retry_int),
            label="Teslim hatası")

    # İkincil kanallar (ör. POP3): aynı mesaj istemcinin protokolüyle de okunur.
    extra = getattr(receiver, "extra_channels", None)
    channel_hits: dict = {}                          # kanal → (alıcı, okunan mesaj)
    if received is not None and isinstance(extra, list) and extra:
        primary_raw = received.get("raw_bytes") or b""
        extra_checks: list = []
        for channel, channel_receiver in extra:
            kwargs = dict(expected_msg_id=send_meta["msg_id"], subject_prefix=subject_prefix,
                          wait_seconds=0, max_retries=min(retries, 3), retry_interval=retry_int)
            if getattr(channel_receiver, "accepts_hint", False) is True:
                kwargs["subject_hint"] = run_id      # konudaki Run ID ile aday daralt
            got = channel_receiver.wait_for_message(**kwargs)
            channel_hits[channel] = (channel_receiver, got)
            err = getattr(channel_receiver, "last_error", None)
            if got and isinstance(got.get("raw_bytes"), bytes):
                ctx.setdefault("evidence", {})[channel] = got["raw_bytes"]
            extra_checks += channel_checks(
                channel, got.get("raw_bytes") if got else None, primary_raw, expect,
                error=f"{channel.upper()} bağlantı hatası: {err}" if got is None and err else None)
            if got and isinstance(got.get("eas_view"), dict):
                extra_checks += eas_view_checks(got["eas_view"], primary_raw, expect)
        analysis = apply_channel_checks(analysis, extra_checks)

    # Kutu işlemleri: kanal okumalarından SONRA çalışır (mesajı taşıyabilir/silebilir).
    if spec is not None and spec.mailbox and received is not None:
        analysis = apply_channel_checks(analysis, _mailbox_checks(
            scenario_key, receiver, sender, send_meta, run_id, channel_hits, test_config,
            retries, retry_int))

    status = "✅ PASS" if analysis.get("passed") else "❌ FAIL"
    logger.info(
        f"◼ Sonuç: {status} | {combo.label} / {scenario_key} ({variant}) "
        f"| confidence={analysis.get('confidence')}"
    )

    return {
        "combination": combo.label,
        "scenario_type": combo.scenarios.get(
            scenario_key,
            type("", (), {"scenario_type": scenario_key}),
        ).scenario_type if scenario_key in combo.scenarios else scenario_key,
        "scenario_key": scenario_key,
        "message_length": variant,
        "test_time": test_time,
        "send_meta": {k: v for k, v in send_meta.items() if k not in _META_PRIVATE},
        "received": bool(received),
        "analysis": analysis,
    }


# ------------------------------------------------------------------ #
#  Ana çalıştırıcı
# ------------------------------------------------------------------ #
def _combo_list(value: str) -> list[int]:
    """'3' → [3], '1,4,7' → [1, 4, 7] (sırası korunur, tekrarlar atılır)."""
    out: list[int] = []
    for part in str(value).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            n = int(part)
        except ValueError:
            raise argparse.ArgumentTypeError(f"geçersiz kombinasyon indeksi: {part!r}")
        if n < 0:
            raise argparse.ArgumentTypeError(f"kombinasyon indeksi negatif olamaz: {n}")
        if n not in out:
            out.append(n)
    if not out:
        raise argparse.ArgumentTypeError("en az bir kombinasyon indeksi gerekli")
    return out


def main():
    parser = argparse.ArgumentParser(description="Mail Otomasyon Testi")
    parser.add_argument("--config", default="config.yaml", help="Config dosyası yolu")
    parser.add_argument("--csv", default=None, help="Test CSV dosyası yolu")
    parser.add_argument("--combo", type=_combo_list, default=None,
                        help="Yalnızca bu kombinasyon(lar)ı çalıştır (0-index): 3 veya 1,4,7")
    parser.add_argument("--scenario", default=None,
                        help="Yalnızca bu senaryo(lar): plain_text · enc_base64,priority_high "
                             "· group:kodlama (gruplar: temel, kodlama, oncelik, adresleme, icerik)")
    parser.add_argument("--dry-run", action="store_true", help="Bağlantı testi, mail gönderme")
    parser.add_argument("--plan", default=None,
                        help="Test planı (test_plan.yaml). Verilirse CSV yerine plan kullanılır; "
                             "config.yaml → test.plan ile de ayarlanabilir")
    parser.add_argument("--tier", default=None, choices=TIERS,
                        help="Plan kademesi: duman < regresyon < tam (varsayılan: tam)")
    parser.add_argument("--impact", default=None,
                        help="Ne güncellendi? Sunucu (ems|gmail|outlook) ya da plandaki istemci "
                             "anahtarı — yalnızca etkilenen yollar koşar")
    parser.add_argument("--label", action="append", default=None, metavar="ETİKET",
                        help="Koşuya sürüm etiketi ekle (tekrarlanabilir): --label 'EMS 9.5.0' "
                             "--label 'Z-Push 2.7.1'. Rapor ve koşu geçmişinde görünür")
    parser.add_argument("--baseline", action="store_true",
                        help="Bu koşuyu referans (baseline) olarak işaretle")
    parser.add_argument("--manual", action="store_true",
                        help="Her senaryodan sonra alıcı istemcideki manuel doğrulama "
                             "adımlarını terminalde sor (durum + not)")
    parser.add_argument("--sandbox", nargs="?", const="", default=None, metavar="PORTLAR",
                        help="Gerçek hesap yerine yerel deneme ortamını kullan (config gerekmez). "
                             "Açık bir ortama bağlanmak için: --sandbox=SMTP,IMAP,POP3")
    parser.add_argument("--fault", action="append", default=None, metavar="HATA[=DEĞER][%%SIKLIK]",
                        help="Deneme ortamında açılacak hata (tekrarlanabilir): drop · delay=30 · "
                             "strip_attachment%%5 (her 5 mesajda bir)")
    parser.add_argument("--self-test", nargs="?", const="text", default=None, choices=("text", "json"),
                        help="Deneme ortamındaki her hatayı sırayla açıp aracın yakaladığını sına")
    args = parser.parse_args()

    # Config yükle
    if args.sandbox is None and not args.self_test and not os.path.exists(args.config):
        print(f"[HATA] Config dosyası bulunamadı: {args.config}")
        print("Web arayüzünden config.yaml oluşturun veya --config ile dosya belirtin.")
        print("Hesap girmeden denemek için: python main.py --sandbox")
        sys.exit(EXIT_ERROR)
    try:
        config = load_config(args.config) if os.path.exists(args.config) else {}
    except (OSError, ValueError, yaml.YAMLError) as e:
        print(f"[HATA] Config okunamadı: {e}")
        sys.exit(EXIT_ERROR)

    if args.self_test:
        sys.exit(_self_test(as_json=args.self_test == "json"))
    if args.fault and args.sandbox != "":
        print("[HATA] --fault yalnızca --sandbox ile (portsuz) kullanılır.")
        sys.exit(EXIT_ERROR)
    if args.sandbox is not None:
        from sandbox_server import FAULTS, Sandbox, parse_fault_arg, parse_ports, sandbox_config
        try:
            if args.sandbox:                       # arayüzün açtığı ortama bağlan
                config = sandbox_config(parse_ports(args.sandbox), config)
            else:
                sandbox = Sandbox()
                for text in args.fault or []:
                    key, value, every = parse_fault_arg(text)
                    sandbox.faults.set(key, True, value, every)
                config = sandbox.start().config(config)
                active = [FAULTS[key].label for key in sandbox.faults.active()]
                if active:
                    args.label = [f"Hata: {', '.join(active)}", *(args.label or [])]
        except (ValueError, OSError) as e:
            print(f"[HATA] Deneme ortamı başlatılamadı: {e}")
            sys.exit(EXIT_ERROR)

    setup_logging(config)
    logger.info("=" * 60)
    logger.info("Mail Otomasyon Başlıyor")
    logger.info("=" * 60)

    test_config = config.get("test") or {}
    plan = None
    plan_raw = args.plan or (None if args.csv else test_config.get("plan"))
    if plan_raw:
        plan_path = resolve_plan_path(str(plan_raw))
        if plan_path is None:
            logger.error(f"Test planı bulunamadı: {plan_raw}")
            sys.exit(EXIT_ERROR)
        try:
            plan = load_plan(plan_path)
            combinations = plan.combinations(args.tier or "tam", args.impact)
        except PlanError as e:
            logger.error(f"Test planı hatalı: {e}")
            sys.exit(EXIT_ERROR)
        logger.info(f"Test planı: {plan_path.name} | kademe={args.tier or 'tam'} | "
                    f"etki={args.impact or 'tümü'} | {len(combinations)} yol, "
                    f"{sum(len(c.scenarios) for c in combinations)} mesaj")
        if not combinations:
            logger.error("Seçilen kademe/etki ile eşleşen yol yok.")
            sys.exit(EXIT_ERROR)
    elif args.tier or args.impact:
        logger.error("--tier ve --impact yalnızca test planıyla (--plan / test.plan) kullanılır.")
        sys.exit(EXIT_ERROR)
    args.plan_info = ({"plan": Path(plan.path).name, "tier": args.tier or "tam",
                       "impact": args.impact or "",
                       "clients": [c.as_dict() for c in plan.clients.values()]}
                      if plan else {})
    if plan:
        csv_path = ""
    elif args.csv:
        explicit = Path(args.csv)
        if not explicit.exists() and not (Path(__file__).parent / explicit).exists():
            logger.error(f"CSV dosyası bulunamadı: {args.csv}")
            sys.exit(EXIT_ERROR)
        csv_path = resolve_csv_path(args.csv)
    else:
        configured = str(test_config.get("csv_input") or "mail_test_checklist.csv")
        csv_path = resolve_csv_path(configured)
        if Path(csv_path).name != Path(configured).name:
            logger.warning(f"CSV bulunamadı: {configured} — yerine {csv_path} kullanılıyor")

    # Test dosyalarını hazırla
    prepare_test_files()

    # CSV oku (plan kipinde kombinasyonlar plandan geldi)
    try:
        if plan is None:
            combinations = parse_csv(csv_path)
    except (OSError, ValueError, UnicodeDecodeError) as e:
        logger.error(f"CSV okunamadı ({csv_path}): {e}")
        sys.exit(EXIT_ERROR)
    if not combinations:
        logger.error("CSV'den test senaryosu okunamadı!")
        sys.exit(EXIT_ERROR)
    if not any(c.scenarios for c in combinations):
        logger.error(
            f"CSV'de {len(combinations)} kombinasyon bulundu ama hiç senaryo satırı okunamadı. "
            "Dosya ayracını (virgül/noktalı virgül) ve sütun başlıklarını kontrol edin.")
        sys.exit(EXIT_ERROR)

    # Filtrele — orijinal indeks korunur (şablon rotasyonu kombinasyona bağlı)
    indexed = list(enumerate(combinations))
    if args.combo is not None:
        invalid = [i for i in args.combo if i >= len(combinations)]
        if invalid:
            logger.error(f"Kombinasyon indeksi {invalid} geçersiz (toplam: {len(combinations)})")
            sys.exit(EXIT_ERROR)
        indexed = [(i, combinations[i]) for i in args.combo]
        for i, c in indexed:
            logger.info(f"Seçili kombinasyon #{i}: {c.label}")
    combinations = [c for _, c in indexed]

    # Arayüzdeki "Durdur" SIGTERM gönderir: Ctrl-C gibi ele alınır ki finally
    # blokları (2FA köprüsü temizliği) çalışsın ve o ana kadarki sonuçlar
    # raporlansın. Dry-run dahil tüm modlarda geçerli.
    def _on_sigterm(signum, frame):
        raise KeyboardInterrupt
    try:
        signal.signal(signal.SIGTERM, _on_sigterm)
    except (ValueError, OSError):
        pass  # ana thread değil (testler) — yoksay

    # Dry-run
    if args.dry_run:
        try:
            _dry_run(config, combinations)
        except KeyboardInterrupt:
            logger.warning("⏹ Dry-run durduruldu.")
            sys.exit(EXIT_INTERRUPTED)
        return

    _run_all(args, config, test_config, indexed)


def _self_test(as_json: bool = False) -> int:
    from sandbox_selftest import run_selftest
    logging.disable(logging.CRITICAL)              # beklenen hatalar ekranı doldurmasın

    def show(row: dict) -> None:
        if as_json:
            print(json.dumps(row, ensure_ascii=False), flush=True)
            return
        print(f"{'✅' if row['ok'] else '❌'} {row['label']:<32} {row['scenario']:<20} "
              f"beklenen {row['expected']} · araç {row['got']}"
              + ("" if row["ok"] else f"\n     {row['detail']}"), flush=True)
    rows = run_selftest(show)
    good = sum(row["ok"] for row in rows)
    if not as_json:
        print(f"\n{good}/{len(rows)} denemede araç doğru karar verdi.")
    return EXIT_OK if good == len(rows) else EXIT_TEST_FAILURES


def _dry_run(config: dict, combinations: list) -> None:
    logger.info("DRY RUN — Bağlantı testleri (mail gönderilmez):")
    failures = 0
    checked = set()
    for combo in combinations:
        for server_name in (combo.sender_server, combo.receiver_server):
            if server_name in checked:
                continue
            checked.add(server_name)
            try:
                sc = get_server_config(config, server_name)
            except ValueError as e:
                failures += 1
                logger.error(f"  ❌ {server_name}: {e}")
                continue
            probes = [("SMTP", lambda: MailSender(sc)._connect().quit()),
                      ("IMAP", lambda: MailReceiver(sc)._connect().logout())]
            # Plan kipi: bu sunucudan POP3 ile de okunacaksa onu da sına.
            if any(c.receiver_server == server_name
                   and "pop3" in (getattr(c, "receive_channels", None) or [])
                   for c in combinations):
                probes.append(("POP3", lambda: receiver_for(sc, "pop3")._connect().quit()))
            if sc.get("eas_url") and any(
                    (c.receiver_server == server_name
                     and "activesync" in (getattr(c, "receive_channels", None) or []))
                    or (c.sender_server == server_name
                        and getattr(c, "send_channel", "") == "activesync")
                    for c in combinations):
                probes.append(("ActiveSync", lambda: receiver_for(sc, "activesync")._connect()))
            for proto, connect in probes:
                host = (sc.get("smtp_host") if proto == "SMTP" else
                        sc.get("eas_url") if proto == "ActiveSync" else
                        (sc.get("pop_host") or sc.get("imap_host")) if proto == "POP3"
                        else sc.get("imap_host"))
                try:
                    connect()
                    logger.info(f"  ✅ {proto} OK: {server_name} ({host})")
                except Exception as e:  # noqa: BLE001
                    failures += 1
                    logger.error(f"  ❌ {proto} FAIL: {server_name} ({host}) — {e}")
                    hint = explain_connection_error(e, sc)
                    if hint:
                        logger.error(f"     ↳ {hint}")
                    if proto == "SMTP" and _is_network_unreachable(e):
                        logger.error(
                            "     ↳ Giden SMTP portuna (587/465) ulaşılamıyor — "
                            "bağlantı engelleniyor veya zaman aşımına uğruyor. "
                            "Ücretsiz PaaS'lar (Render/Heroku), bazı VPS sağlayıcıları ve "
                            "kurumsal güvenlik duvarları bu portları kapatır. "
                            "Teşhis: /api/diagnostics/network adresini açın."
                        )
    if failures:
        logger.error(f"DRY RUN: {failures} bağlantı başarısız.")
        sys.exit(EXIT_TEST_FAILURES)
    logger.info("DRY RUN: tüm bağlantılar başarılı.")


def _run_all(args, config: dict, test_config: dict, indexed: list) -> None:
    # Analiz için LLM — analysis.provider: claude (varsayılan) | gemini
    provider = (str((config.get("analysis") or {}).get("provider") or "claude")).lower()
    if provider in ("none", "yok", "off", "kapali", "kapalı"):
        analyzer = NullAnalyzer()
    elif provider == "gemini":
        gemini_cfg = config.get("gemini") or {}
        analyzer = MailAnalyzer(
            api_key=gemini_cfg.get("api_key", ""),
            model=gemini_cfg.get("model") or None,
            provider="gemini",
        )
    else:
        anthropic_cfg = config.get("anthropic") or {}
        analyzer_kwargs = {"api_key": anthropic_cfg.get("api_key", ""),
                           "model": anthropic_cfg.get("model") or None}
        if anthropic_cfg.get("effort"):
            analyzer_kwargs["effort"] = anthropic_cfg["effort"]
        analyzer = MailAnalyzer(**analyzer_kwargs)
    logger.info(f"Analiz sağlayıcısı: {provider} ({analyzer.model})")

    all_results = []
    auth_failed: dict[str, str] = {}   # sunucu → ilk kimlik hatası
    interrupted = False
    Path("reports").mkdir(exist_ok=True)

    html_path = test_config.get("report_output", "reports/test_report.html")
    csv_path_out = test_config.get("results_csv", "reports/test_results.csv")
    json_path = manual_verify.results_json_path(csv_path_out)
    manual_path = manual_verify.store_path(csv_path_out)
    run_info = {"started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "analysis_provider": provider, "model": analyzer.model,
                "finished": False, "note": "", **(getattr(args, "plan_info", None) or {})}
    reports_dir = Path(csv_path_out).parent
    run_dir = run_history.runs_dir(reports_dir) / run_history.new_run_id()
    run_info["run_id"] = run_dir.name
    sandboxed = test_config.get("environment") == "deneme"
    run_info["labels"] = run_history.clean_labels(
        (["Deneme ortamı"] if sandboxed else [])
        + list(getattr(args, "label", None) or []) + list(test_config.get("labels") or []))
    if sandboxed:
        run_info["environment"] = "deneme"
        logger.info("🧪 DENEME ORTAMI: mesajlar yalnızca bu bilgisayardaki yerel sunucuya gider.")
    run_info["servers"] = {}
    # Fark yalnızca AYNI kapsamdaki koşular arasında anlamlıdır.
    run_info["scope"] = {"plan": run_info.get("plan", ""), "tier": run_info.get("tier", ""),
                         "impact": run_info.get("impact", ""), "scenario": args.scenario or "",
                         "combo": list(args.combo) if args.combo else [],
                         # Deneme ortamı gerçek sunucu koşusuyla karşılaştırılmaz.
                         **({"environment": "deneme"} if sandboxed else {})}
    if test_config.get("evidence", True) not in (False, "false", "no", 0):
        test_config["_run_dir"] = str(run_dir)
    logger.info(f"Koşu: {run_dir.name}"
                + (f" | etiketler: {', '.join(run_info['labels'])}" if run_info["labels"] else ""))
    wanted = expand_scenario_filter(args.scenario)
    ask_manual = bool(getattr(args, "manual", False))
    if ask_manual and not sys.stdin.isatty():
        logger.warning("--manual etkileşimli terminal ister; bu ortamda sorulmayacak "
                       "(manuel doğrulamayı web arayüzünden yapabilirsiniz).")
        ask_manual = False

    def _record(result: dict) -> None:
        """Sonucu ekler ve JSON'u günceller — koşu sürerken arayüzdeki Manuel
        Doğrulama sihirbazı biten maddeleri görebilsin."""
        nonlocal ask_manual
        all_results.append(result)
        try:
            manual_verify.write_results_json(all_results, json_path, run_info)
        except Exception as e:  # noqa: BLE001 — yan dosya koşuyu düşürmesin
            logger.warning(f"Sonuç JSON'u yazılamadı ({json_path}): {e}")
        if ask_manual and manual_verify.is_eligible(result) and result.get("received"):
            for slot_id, client in manual_verify.slots(result):
                try:
                    entry = manual_verify.prompt_cli(result, client=client)
                except EOFError:
                    logger.warning("Girdi akışı kapandı — manuel doğrulama soruları durduruldu.")
                    ask_manual = False
                    return
                if entry:
                    manual_verify.save_entry(manual_path, slot_id, entry)

    try:
        for combo_idx, combo in indexed:
            logger.info(f"\n{'='*60}")
            logger.info(f"Kombinasyon [#{combo_idx}]: {combo.label}")
            logger.info(f"{'='*60}")

            scenarios_to_run = list(combo.scenarios.keys())
            if wanted is not None:
                scenarios_to_run = [s for s in scenarios_to_run if s in wanted]

            # Sender/Receiver kurulumu
            try:
                sender_config = get_server_config(config, combo.sender_server)
                receiver_config = get_server_config(config, combo.receiver_server)
                if getattr(combo, "send_channel", "smtp") == "activesync":
                    from activesync import EasSender
                    sender = EasSender(sender_config)
                else:
                    sender = MailSender(sender_config)
                receiver = MailReceiver(receiver_config)
                channels = getattr(combo, "receive_channels", None)
                if isinstance(channels, list) and len(channels) > 1:
                    extra = []
                    for ch in channels[1:]:
                        if ch == "activesync" and not receiver_config.get("eas_url"):
                            logger.warning(
                                f"{combo.receiver_server}: planda ActiveSync istemcisi var ama "
                                "eas_url tanımlı değil — Z-Push kanalı bu koşuda OKUNMAYACAK.")
                            continue
                        extra.append((ch, receiver_for(receiver_config, ch)))
                    receiver.extra_channels = extra
            except (ValueError, KeyError, TypeError) as e:
                # Kombinasyon çalıştırılamıyor — senaryoları sessizce düşmesin,
                # her biri FAIL satırı olarak rapora ve çıkış koduna yansısın.
                logger.error(f"Config hatası: {e} — kombinasyonun senaryoları FAIL sayılıyor.")
                test_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                for sc_key in scenarios_to_run:
                    _record(_identify(_error_result(
                        combo, sc_key, test_time,
                        f"Kombinasyon çalıştırılamadı — config hatası: {e}",
                        f"Config hatası: {e}",
                        ["config.yaml'da bu kombinasyonun gönderici/alıcı sunucu "
                         "bölümlerini (smtp_host, imap_host, test_address) tamamlayın."],
                        check_name="Konfigürasyon"), sc_key, combo))
                continue

            for sc_key in scenarios_to_run:
                test_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                if sc_key not in SUPPORTED_SCENARIOS:
                    logger.warning(f"Desteklenmeyen senaryo tipi atlandı: {sc_key}")
                    _record(_identify(_skipped_result(
                        combo, sc_key, test_time,
                        f"CSV'deki senaryo tipi desteklenmiyor: {sc_key}"), sc_key, combo))
                    continue
                blocked = [srv for srv in (combo.sender_server, combo.receiver_server)
                           if srv in auth_failed]
                if blocked:
                    srv = blocked[0]
                    _record(_identify(_error_result(
                        combo, sc_key, test_time,
                        f"{srv} kimlik doğrulaması bu koşuda daha önce reddedildi — "
                        "hesap kilitlenmesin diye yeniden denenmedi.",
                        auth_failed[srv],
                        ["Şifre/uygulama şifresi/2FA ayarlarını düzeltip testi yeniden çalıştırın."],
                        check_name="Kimlik Doğrulama"), sc_key, combo))
                    continue
                try:
                    result = run_scenario(
                        sc_key, combo, combo_idx, sender, receiver, analyzer, test_config,
                    )
                except Exception as e:  # noqa: BLE001 — sonuç asla sessizce düşmesin
                    logger.error(f"Beklenmeyen hata ({sc_key}): {e}", exc_info=True)
                    result = _error_result(
                        combo, sc_key, test_time,
                        f"Senaryo beklenmeyen bir hatayla yarıda kaldı: {type(e).__name__}: {e}",
                        f"{type(e).__name__}: {e}",
                        ["Logları inceleyin; tekrarlıyorsa hata kaydı açın."])
                if isinstance(result, dict):
                    _identify(result, sc_key, combo)
                failed_srv = result.get("auth_failed_server") if isinstance(result, dict) else None
                if failed_srv and failed_srv not in auth_failed:
                    auth_failed[failed_srv] = (result.get("analysis") or {}).get("summary", "")
                    logger.error(f"🔒 {failed_srv}: kimlik doğrulama reddedildi — bu sunucunun "
                                 "kalan senaryoları denenmeyecek.")
                _record(result)
                for srv, obj in ((combo.sender_server, sender), (combo.receiver_server, receiver)):
                    info = getattr(obj, "server_info", None)
                    if isinstance(info, dict):
                        run_info["servers"].setdefault(str(srv).lower(), {}).update(info)
                _pause(test_config, 3)
    except KeyboardInterrupt:
        interrupted = True
        logger.warning("⏹ Koşu durduruldu — o ana kadarki sonuçlar raporlanıyor.")

    # Raporla (durdurulsa bile)
    if not all_results:
        logger.warning("Hiçbir test sonucu üretilemedi.")
        sys.exit(EXIT_INTERRUPTED if interrupted else EXIT_ERROR)

    note = ("Koşu kullanıcı tarafından DURDURULDU — bu rapor kısmi sonuçları içerir; "
            "çalıştırılmayan senaryolar listede yoktur.") if interrupted else ""
    # Rapor yazılamazsa sonuçlar kaybolur: koşu "başarılı" (çıkış 0) bitmemeli.
    run_info.update({"finished": True, "note": note,
                     "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    try:
        manual_verify.write_results_json(all_results, json_path, run_info)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Sonuç JSON'u yazılamadı ({json_path}): {e}")
    # Yalnızca bu koşunun sonuçlarına ait manuel kayıtlar rapora girer.
    manual = manual_verify.for_results(manual_verify.load_store(manual_path), all_results)
    report_errors = []
    for kind, writer, path, kwargs in (
            ("HTML rapor", generate_html_report, html_path, {"note": note, "manual": manual}),
            ("CSV sonuç", generate_csv_results, csv_path_out, {"manual": manual})):
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            writer(all_results, path, **kwargs)
        except Exception as e:  # noqa: BLE001 — biri bozulsa diğeri yine yazılsın
            logger.error(f"{kind} yazılamadı ({path}): {e}", exc_info=True)
            report_errors.append(kind)
    # Koşuyu geçmişe yaz ve referans koşuyla karşılaştır.
    try:
        run_history.finalize_run(run_dir, all_results, run_info,
                                 {"report.html": html_path, "results.csv": csv_path_out})
        baseline = run_history.get_baseline(reports_dir)
        if getattr(args, "baseline", False) is True and not interrupted:
            run_history.set_baseline(reports_dir, run_dir.name)
            logger.info(f"📌 Bu koşu referans (baseline) olarak işaretlendi: {run_dir.name}")
        elif baseline:
            base = run_history.load_run(reports_dir, baseline)
            base_scope = ((base or {}).get("manifest") or {}).get("scope")
            if base and base_scope is not None and base_scope != run_info["scope"]:
                logger.info(f"Δ Referans koşunun ({baseline}) kapsamı farklı "
                            f"({base_scope} ≠ {run_info['scope']}) — fark hesaplanmadı. "
                            "Aynı plan/kademe/senaryo/kombinasyonla koşun ya da arayüzden "
                            "karşılaştırın.")
            elif base:
                diff = run_history.diff_runs(base, run_history.load_run(reports_dir, run_dir.name))
                run_history._write_json(run_dir / "diff_vs_baseline.json", diff)
                logger.info("Δ " + run_history.diff_summary(diff))
                for row in diff["rows"]:
                    if row["kind"] == "regression":
                        logger.error(f"  ⛔ YENİ HATA: {row['combination']} / {row['scenario_key']} "
                                     f"({row['before']} → {row['after']})")
    except Exception as e:  # noqa: BLE001 — geçmiş kaydı koşunun sonucunu etkilemesin
        logger.warning(f"Koşu geçmişe yazılamadı ({run_dir}): {e}")

    logger.info(f"\n{'='*60}")
    logger.info("TEST DURDURULDU (kısmi sonuç)" if interrupted else "TEST TAMAMLANDI")
    total = len(all_results)
    passed = sum(1 for r in all_results if (r.get("analysis") or {}).get("passed") is True)
    skipped = sum(1 for r in all_results if (r.get("analysis") or {}).get("passed") is None)
    effective = total - skipped
    failed = effective - passed
    rate = round(passed / effective * 100, 1) if effective else 0
    logger.info(f"Sonuç: {passed}/{effective} PASS ({rate}%) | {skipped} atlandı")
    logger.info(f"HTML Rapor: {'YAZILAMADI — ' if 'HTML rapor' in report_errors else ''}{html_path}")
    logger.info(f"CSV Sonuçlar: {'YAZILAMADI — ' if 'CSV sonuç' in report_errors else ''}{csv_path_out}")
    logger.info(f"{'='*60}")

    if interrupted:
        sys.exit(EXIT_INTERRUPTED)
    if total and not effective:
        # Her şey SKIP: hiçbir şey test edilmedi — "başarılı" (0) sayılmamalı.
        # (ör. CSV'de yazım hatalı senaryo adı, S/MIME-only koşu ve openssl yok)
        logger.error("Hiçbir senaryo çalıştırılmadı — tümü atlandı. Atlanma nedenleri "
                     "raporda; CSV senaryo adlarını ve önkoşulları kontrol edin.")
        sys.exit(EXIT_ERROR)
    if report_errors:
        logger.error(f"{' ve '.join(report_errors)} yazılamadı — sonuçlar kaydedilmedi.")
        sys.exit(EXIT_ERROR)
    if failed:
        sys.exit(EXIT_TEST_FAILURES)

if __name__ == "__main__":
    main()
