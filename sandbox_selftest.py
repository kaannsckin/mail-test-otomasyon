"""
sandbox_selftest.py — Araç açılan her hatayı gerçekten yakalıyor mu?

Deneme ortamında hatalar tek tek açılır, her biri için ilgili bir senaryo koşulur
ve aracın kararı beklenenle karşılaştırılır. Zararsız değişikliklerde beklenen
karar PASS'tir (yanlış alarm denetimi).

  python main.py --sandbox --self-test
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

from sandbox_faults import FAULTS

# (hata, değer, senaryo, beklenen karar, sonuçta geçmesi gereken metin)
CASES = (
    ("", None, "nested_multipart", "PASS", ""),
    ("drop", None, "plain_text", "FAIL", "teslim edilemedi"),
    ("delay", 30, "plain_text", "FAIL", "teslim edilemedi"),
    ("junk", None, "plain_text", "FAIL", "Gereksiz"),
    ("duplicate", None, "plain_text", "FAIL", "Tek kopya"),
    ("pop3_hide", None, "enc_base64", "FAIL", "POP3 kanalı: teslim"),
    ("drop_recipient", None, "cc_reply_to", "FAIL", "Diğer alıcıya teslim"),
    ("reject", None, "plain_text", "FAIL", "554"),
    ("tempfail", None, "plain_text", "FAIL", "451"),
    ("size_limit", 100, "large_attachment", "FAIL", "552"),
    ("conn_limit", 1, "reply_chain", "PASS", ""),
    ("slow", 1, "plain_text", "PASS", ""),
    ("auth_fail", None, "plain_text", "FAIL", "kimlik doğrulaması reddedildi"),
    ("login_drop", None, "plain_text", "FAIL", "bağlantıyı kesti"),
    ("strip_attachment", None, "nested_multipart", "FAIL", "Ek bütünlüğü"),
    ("corrupt_attachment", None, "nested_multipart", "FAIL", "Ek bütünlüğü"),
    ("rename_attachment", None, "header_encoding", "FAIL", "Ek dosya adı"),
    ("drop_inline", None, "nested_multipart", "FAIL", "Gömülü görsel"),
    ("mojibake", None, "enc_base64", "FAIL", "Gövde metni"),
    ("double_subject", None, "header_encoding", "FAIL", "Konu korunumu"),
    ("truncate", None, "enc_base64", "FAIL", "Gövde metni"),
    ("drop_html", None, "html_links", "FAIL", "HTML gövde"),
    ("drop_headers", None, "custom_headers", "FAIL", "Başlık"),
    ("footer", None, "enc_base64", "PASS", "ek içerik eklemiş"),
    ("keep_dots", None, "smtp_transparency", "FAIL", "Gövde metni"),
    ("strip_8bit", None, "enc_8bit", "FAIL", "Gövde metni"),
    ("rewrite_id", None, "plain_text", "FAIL", "teslim edilemedi"),
    ("flags_lost", None, "mbx_read_sync", "FAIL", "Okundu"),
    ("search_tr", None, "mbx_search", "FAIL", "Arama"),
    ("reencode", None, "nested_multipart", "PASS", ""),
    ("add_trace", None, "nested_multipart", "PASS", ""),
)


def run_case(case: tuple) -> dict:
    """Kendi deneme sunucusunda tek bir hatayı sınar."""
    import main
    from analyzer import NullAnalyzer
    from csv_parser import TestCombination
    from receiver import MailReceiver, receiver_for
    from sandbox_server import Sandbox
    from sender import MailSender

    key, value, scenario, want, needle = case
    fault = FAULTS.get(key)
    with Sandbox() as sandbox:
        if fault:
            sandbox.faults.set(key, True, value)
        config = sandbox.config(wait_seconds=1)
        sender, receiver = MailSender(config["gmail"]), MailReceiver(config["ems"])
        receiver.extra_channels = [("pop3", receiver_for(config["ems"], "pop3"))]
        combo = TestCombination("Deneme EMS ← Deneme Gmail", "ems", "IMAP", "gmail", "SMTP")
        result = main.run_scenario(scenario, combo, 0, sender, receiver, NullAnalyzer(), config["test"])
    analysis = result["analysis"]
    got = "PASS" if analysis["passed"] else "FAIL"
    details = "\n".join([str(analysis.get("summary") or "")]
                        + [f"{c.get('name')}: {c.get('detail')}" for c in analysis.get("checks") or []
                           if want == "PASS" or not c.get("passed")])
    failed = [c for c in analysis.get("checks") or [] if not c.get("passed")]
    return {"fault": key, "label": fault.label if fault else "Hatasız sunucu", "scenario": scenario,
            "expected": want, "got": got, "ok": got == want and needle in details,
            "detail": (f"{failed[0]['name']}: {failed[0]['detail']}" if failed
                       else str(analysis.get("summary") or ""))[:300]}


def run_selftest(progress: Optional[Callable[[dict], None]] = None, workers: int = 4) -> list:
    """Bütün hataları dener; sonuçlar ``CASES`` sırasındadır."""
    from main import prepare_test_files
    prepare_test_files()
    rows = []
    with ThreadPoolExecutor(max_workers=min(workers, (os.cpu_count() or 2) * 2)) as pool:
        for row in pool.map(run_case, CASES):
            rows.append(row)
            if progress:
                progress(row)
    return rows


# Mesajı bozmayan, yalnızca yolu değiştiren hatalar: araç alarm vermemeli.
_NO_HARM = {"reencode", "add_trace", "slow", "conn_limit"}


def score_pool(events: list, results: list) -> dict:
    """Havuz koşusunda aracın yakalama oranı: sunucunun günlüğü (hangi mesaja ne
    yaptı) ile aracın kararları karşılaştırılır.

    ``missed``: bozulmuş ama fark edilmemiş mesajlar. ``alarms``: sağlam gelmiş ama
    başarısız sayılmış mesajlar.
    """
    done: dict = {}
    for event in events:
        done.setdefault(event.get("case"), set()).update(event["faults"])
    out: dict = {"faulted": 0, "caught": 0, "missed": [], "alarms": []}
    for result in results:
        analysis, code = result.get("analysis") or {}, result.get("scenario_key")
        if analysis.get("passed") is None:
            continue
        faults, failed = done.get(code, set()) - _NO_HARM, analysis["passed"] is False
        if faults == {"delay"} and not failed:
            continue                               # bekleme süresi gecikmeye yetti
        if not faults:
            out["alarms"] += [code] if failed else []
            continue
        out["faulted"] += 1
        # Reddedilebilir mesajın açıkça reddi doğru sonuçtur; not düşülen fark da görülmüştür.
        seen = failed or any(c.get("diff") for c in analysis.get("checks") or []) \
            or (faults <= {"reject", "size_limit"} and result.get("rule") == "serbest")
        out["caught"] += seen
        out["missed"] += [] if seen else [code]
    return out
