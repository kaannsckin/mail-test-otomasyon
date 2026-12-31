"""
run_output.py — Bir koşunun çıktıları: canlı sonuç dosyası, rapor, CSV, koşu
geçmişi, referans karşılaştırması ve çıkış kodu.

Senaryo koşusu (main.py) ile havuz koşusu (pool/command.py) aynı kodu kullanır.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

import manual_verify
import run_history
from reporter import generate_csv_results, generate_html_report

logger = logging.getLogger(__name__)

# Çıkış kodları: CI/zamanlanmış koşular ve web arayüzü sonucu ayırt edebilsin.
EXIT_OK = 0              # tüm (atlanmayan) senaryolar PASS
EXIT_ERROR = 1           # araç/config hatası ya da hiç sonuç üretilemedi
EXIT_TEST_FAILURES = 2   # koşu tamamlandı, en az bir senaryo FAIL
EXIT_INTERRUPTED = 130   # Ctrl-C / arayüzden durdurma (kısmi rapor yazılır)

# Arayüz, başlattığı koşunun çıktısında bu işaretle başlayan satırları ilerleme sayar.
PROGRESS_MARK, PROGRESS_ENV = "@@ilerleme ", "MTO_PROGRESS"
# Bu değişken varsa koşu, stdin'i kapandığında durur (bkz. main._listen_for_stop).
STOP_ENV = "MTO_STOP_WITH_STDIN"


def parse_progress(line: str) -> Optional[dict]:
    """Çıktı satırı bir ilerleme bildirimiyse durumu, değilse None."""
    if line.startswith(PROGRESS_MARK):
        try:
            return json.loads(line[len(PROGRESS_MARK):])
        except ValueError:
            pass
    return None


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class RunOutput:
    """``info`` sonuç dosyasına ve manifest'e yazılır; koşu sürerken güncellenebilir."""

    def __init__(self, test_config: dict, provider: str, model: str = "", scope: Optional[dict] = None,
                 labels: Iterable = (), run_id: str = "", **info):
        self.html = test_config.get("report_output", "reports/test_report.html")
        self.csv = test_config.get("results_csv", "reports/test_results.csv")
        self.json = manual_verify.results_json_path(self.csv)
        self.manual = manual_verify.store_path(self.csv)
        self.reports = Path(self.csv).parent
        self.dir = run_history.runs_dir(self.reports) / (run_id or run_history.new_run_id())
        self.sandboxed = test_config.get("environment") == "deneme"
        self.info = {
            "started_at": _now(), "analysis_provider": provider, "model": model, "finished": False, "note": "", **info,
            "run_id": self.dir.name,
            "labels": run_history.clean_labels((["Deneme ortamı"] if self.sandboxed else []) + list(labels or [])
                                               + list(test_config.get("labels") or [])),
            "servers": {},
            # Fark yalnızca AYNI kapsamdaki koşular arasında anlamlıdır; deneme
            # ortamı da gerçek sunucu koşusuyla karşılaştırılmaz.
            "scope": {**(scope or {}), **({"environment": "deneme"} if self.sandboxed else {})}}
        if self.sandboxed:
            self.info["environment"] = "deneme"
            logger.info("🧪 DENEME ORTAMI: mesajlar yalnızca bu bilgisayardaki yerel sunucuya gider.")
        logger.info(f"Koşu: {self.dir.name}"
                    + (f" | etiketler: {', '.join(self.info['labels'])}" if self.info["labels"] else ""))

    def publish(self, results: list) -> None:
        """Sonuç dosyasını günceller: arayüz koşu sürerken biten maddeleri görür."""
        try:
            manual_verify.write_results_json(results, self.json, self.info)
        except Exception as e:  # noqa: BLE001 — yan dosya koşuyu düşürmesin
            logger.warning(f"Sonuç JSON'u yazılamadı ({self.json}): {e}")

    def report(self, state: dict) -> None:
        """Koşunun nerede olduğunu arayüze bildirir (komut satırında bir şey yazmaz)."""
        if os.environ.get(PROGRESS_ENV):
            # Tek yazım: araya başka bir log satırı giremesin.
            sys.stdout.write(f"{PROGRESS_MARK}{json.dumps({**state, 'run_id': self.dir.name}, ensure_ascii=False)}\n")
            sys.stdout.flush()

    def finish(self, results: list, note: str = "", interrupted: bool = False, incomplete: bool = False,
               baseline: bool = False) -> int:
        """Raporları ve geçmişi yazar, özeti loglar, çıkış kodunu döndürür."""
        if not results:
            logger.warning("Hiçbir test sonucu üretilemedi.")
            return EXIT_INTERRUPTED if interrupted else EXIT_ERROR
        self.info.update({"finished": True, "note": note, "finished_at": _now()})
        self.publish(results)
        errors = self._write_reports(results, note)
        self._write_history(results, baseline and not interrupted and not incomplete)

        stopped = interrupted or incomplete
        totals = run_history.totals(results)
        effective = totals["total"] - totals["skipped"]
        rate = round(totals["passed"] / effective * 100, 1) if effective else 0
        logger.info(f"\n{'=' * 60}")
        logger.info("TEST DURDURULDU (kısmi sonuç)" if stopped else "TEST TAMAMLANDI")
        logger.info(f"Sonuç: {totals['passed']}/{effective} PASS ({rate}%) | {totals['skipped']} atlandı")
        logger.info(f"HTML Rapor: {'YAZILAMADI — ' if 'HTML rapor' in errors else ''}{self.html}")
        logger.info(f"CSV Sonuçlar: {'YAZILAMADI — ' if 'CSV sonuç' in errors else ''}{self.csv}")
        logger.info("=" * 60)

        if interrupted:
            return EXIT_INTERRUPTED
        if not effective:
            # Her şey SKIP: hiçbir şey test edilmedi — "başarılı" (0) sayılmamalı.
            # (ör. CSV'de yazım hatalı senaryo adı, S/MIME-only koşu ve openssl yok)
            logger.error("Hiçbir senaryo çalıştırılmadı — tümü atlandı. Atlanma nedenleri raporda; "
                         "CSV senaryo adlarını ve önkoşulları kontrol edin.")
            return EXIT_ERROR
        if errors:
            logger.error(f"{' ve '.join(errors)} yazılamadı — sonuçlar kaydedilmedi.")
        if errors or incomplete:
            return EXIT_ERROR
        return EXIT_TEST_FAILURES if totals["failed"] else EXIT_OK

    def _write_reports(self, results: list, note: str) -> list:
        """Rapor yazılamazsa sonuçlar kaybolur: koşu "başarılı" bitmemeli."""
        # Yalnızca bu koşunun sonuçlarına ait manuel kayıtlar rapora girer.
        manual = manual_verify.for_results(manual_verify.load_store(self.manual), results)
        errors = []
        for kind, writer, path, kwargs in (
                ("HTML rapor", generate_html_report, self.html,
                 {"note": note, "manual": manual, "provider": self.info["analysis_provider"]}),
                ("CSV sonuç", generate_csv_results, self.csv, {"manual": manual})):
            try:
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                writer(results, path, **kwargs)
            except Exception as e:  # noqa: BLE001 — biri bozulsa diğeri yine yazılsın
                logger.error(f"{kind} yazılamadı ({path}): {e}", exc_info=True)
                errors.append(kind)
        return errors

    def _write_history(self, results: list, make_baseline: bool) -> None:
        """Koşuyu geçmişe yazar ve aynı türden referans koşuyla karşılaştırır."""
        name = self.dir.name
        try:
            run_history.finalize_run(self.dir, results, self.info,
                                     {"report.html": self.html, "results.csv": self.csv})
            if make_baseline:
                run_history.set_baseline(self.reports, name)
                logger.info(f"📌 Bu koşu referans (baseline) olarak işaretlendi: {name}")
                return
            baseline = run_history.get_baseline(self.reports, run_history.kind_of(self.info))
            base = run_history.load_run(self.reports, baseline) if baseline and baseline != name else None
            if not base:
                return
            scope = (base.get("manifest") or {}).get("scope")
            if scope is not None and scope != self.info["scope"]:
                logger.info(f"Δ Referans koşunun ({baseline}) kapsamı farklı ({scope} ≠ {self.info['scope']}) — "
                            "fark hesaplanmadı. Aynı seçimle koşun ya da arayüzden karşılaştırın.")
                return
            diff = run_history.diff_runs(base, run_history.load_run(self.reports, name))
            run_history._write_json(self.dir / "diff_vs_baseline.json", diff)
            logger.info("Δ " + run_history.diff_summary(diff))
            for row in diff["rows"]:
                if row["kind"] == "regression":
                    logger.error(f"  ⛔ YENİ HATA: {row['combination']} / {row['scenario_key']} "
                                 f"({row['before']} → {row['after']})")
        except Exception as e:  # noqa: BLE001 — geçmiş kaydı koşunun sonucunu etkilemesin
            logger.warning(f"Koşu geçmişe yazılamadı ({self.dir}): {e}")
