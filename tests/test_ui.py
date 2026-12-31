"""
test_ui.py — Tarayıcı tabanlı arayüz testleri (Playwright + Chromium).

templates/index.html ~600 satır inline JS içerir ve pytest bunu çalıştıramaz;
bu dosya gerçek bir tarayıcıda gerçek Flask sunucusuna karşı koşar.

Playwright veya tarayıcı yoksa tüm dosya atlanır — temel test paketi
(python -m pytest) ek bağımlılık olmadan çalışmaya devam eder.

Yerel kurulum:
    pip install playwright && playwright install chromium
    python -m pytest tests/test_ui.py
Kurulu bir tarayıcıyla (Windows'ta Edge): PW_CHANNEL=msedge
"""

import glob
import json
import os
import socket
import sys
import threading
from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

sync_playwright = pytest.importorskip(
    "playwright.sync_api", reason="playwright kurulu değil"
).sync_playwright

import app as app_mod
from tests.test_local_ai import FakeAi


# ── Tarayıcı bulma ───────────────────────────────────────────────────

def _chromium_executable():
    """Ortamda hazır Chromium varsa yolunu döndürür (indirme gerektirmez)."""
    env_path = os.environ.get("PW_CHROMIUM_PATH")
    if env_path and Path(env_path).exists():
        return env_path
    for pattern in ("/opt/pw-browsers/chromium-*/chrome-linux/chrome",
                    "/opt/pw-browsers/chromium-*/chrome-linux64/chrome"):
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[-1]
    return None


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        exe, channel = _chromium_executable(), os.environ.get("PW_CHANNEL")
        try:
            b = p.chromium.launch(channel=channel) if channel else p.chromium.launch(executable_path=exe)
        except Exception as e:                                   # tarayıcı indirilmemiş
            if channel:
                raise
            pytest.skip(f"Chromium başlatılamadı: {e}")
        yield b
        b.close()


# ── Canlı Flask sunucusu ─────────────────────────────────────────────

@pytest.fixture(scope="session")
def live_server():
    from werkzeug.serving import make_server

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    srv = make_server("127.0.0.1", port, app_mod.app, threaded=True)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}"
    srv.shutdown()
    thread.join(timeout=5)


@pytest.fixture
def local_ai_server():
    server = FakeAi()
    yield server
    server.close()


def _open(browser, url):
    """Sayfayı açar. Dış CDN istekleri (Google Fonts) kesilir — testler ağa
    bağımlı olmasın ve çevrimdışı ortamda font timeout'u beklemesin."""
    context = browser.new_context()
    context.route(
        "**/*",
        lambda route: route.abort()
        if "127.0.0.1" not in route.request.url and "localhost" not in route.request.url
        else route.continue_(),
    )
    page = context.new_page()
    page.goto(url)
    page.wait_for_selector("#page-dashboard", timeout=15000)
    return context, page


@pytest.fixture
def ui(browser, live_server, tmp_path, monkeypatch):
    """Temiz config + boş localStorage ile açılmış sayfa."""
    monkeypatch.setattr(app_mod, "CONFIG_PATH", tmp_path / "config.yaml")
    reports = tmp_path / "reports"
    reports.mkdir(exist_ok=True)
    monkeypatch.setattr(app_mod, "REPORTS_DIR", reports)
    app_mod.run_state.update({"running": False, "process": None,
                              "log_file": None, "exit_code": None})
    context, page = _open(browser, live_server)
    page.wait_for_timeout(300)   # ilk loadConfig/loadDashboard tamamlansın
    yield page
    context.close()


def _write_config(tmp_path, data):
    (tmp_path / "config.yaml").write_text(
        yaml.dump(data, allow_unicode=True), encoding="utf-8")


# ═══════════════════════════════════════════════════════════════════
#  Sayfa yükleme ve gezinme
# ═══════════════════════════════════════════════════════════════════

class TestNavigation:

    def test_page_loads_without_js_errors(self, browser, live_server, tmp_path, monkeypatch):
        monkeypatch.setattr(app_mod, "CONFIG_PATH", tmp_path / "config.yaml")
        errors = []
        context = browser.new_context()
        context.route(
            "**/*",
            lambda route: route.abort() if "127.0.0.1" not in route.request.url
            else route.continue_(),
        )
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(live_server)
        page.wait_for_selector("#page-dashboard", timeout=15000)
        page.wait_for_timeout(800)
        context.close()
        assert errors == [], f"Arayüzde JS hatası: {errors}"

    def test_dashboard_is_default_page(self, ui):
        assert ui.is_visible("#page-dashboard")

    @pytest.mark.parametrize("page_key", [
        "config", "security", "sandbox", "runner", "logs", "manual", "results", "history", "reports", "guide",
    ])
    def test_every_nav_item_opens_its_page(self, ui, page_key):
        ui.click(f'.nav-item[data-page="{page_key}"]')
        assert ui.is_visible(f"#page-{page_key}")

    def test_nav_item_marked_active(self, ui):
        ui.click('.nav-item[data-page="config"]')
        cls = ui.get_attribute('.nav-item[data-page="config"]', "class")
        assert "active" in cls

    @pytest.mark.parametrize("height", [650, 480])
    def test_top_bar_stays_on_small_screens(self, ui, height):
        """Menü ekrandan uzunken scrollIntoView dış çerçeveyi kaydırıp üst çubuğu gizliyordu."""
        ui.set_viewport_size({"width": 1366, "height": height})
        ui.click('.nav-item[data-page="guide"]')
        ui.evaluate("[...document.querySelectorAll('.guide-toc-item')].at(-1).click()")
        ui.wait_for_function("document.querySelector('.content').scrollTop > 0")
        ui.wait_for_timeout(700)                              # yumuşak kaydırma bitsin
        assert ui.evaluate("document.querySelector('.topbar').getBoundingClientRect().top") == 0
        assert ui.evaluate("document.querySelector('.sidebar-footer').getBoundingClientRect().bottom") <= height

    def test_server_tabs_switch_panels(self, ui):
        ui.click('.nav-item[data-page="config"]')
        assert ui.is_visible("#srv-ems")
        ui.click('#page-config .srv-tab:has-text("Gmail")')
        assert ui.is_visible("#srv-gmail")
        assert not ui.is_visible("#srv-ems")


# ═══════════════════════════════════════════════════════════════════
#  Secret gizliliği — güvenlik açısından kritik
# ═══════════════════════════════════════════════════════════════════

class TestSecretHandling:

    def test_saved_password_shown_masked_not_plaintext(self, browser, live_server,
                                                       tmp_path, monkeypatch):
        _write_config(tmp_path, {
            "ems": {"username": "u@t.local", "password": "COK-GIZLI-SIFRE",
                    "totp_secret": "JBSWY3DPEHPK3PXP", "smtp_host": "s.t", "smtp_port": 587},
            "anthropic": {"api_key": "sk-ant-COK-GIZLI"},
        })
        monkeypatch.setattr(app_mod, "CONFIG_PATH", tmp_path / "config.yaml")
        context, page = _open(browser, live_server)
        page.wait_for_timeout(400)
        html = page.content()
        pwd = page.input_value("#ems_password")
        api = page.input_value("#anthropic_api_key")
        context.close()

        assert "COK-GIZLI-SIFRE" not in html
        assert "sk-ant-COK-GIZLI" not in html
        assert set(pwd) == {"•"} and set(api) == {"•"}

    def test_localstorage_never_stores_secrets(self, ui, tmp_path):
        ui.click('.nav-item[data-page="config"]')
        ui.fill("#ems_password", "yeni-sifre-123")
        ui.select_option("#analysis_provider", "claude")
        ui.fill("#anthropic_api_key", "sk-ant-yeni")
        # TOTP alanı Güvenlik sekmesinde ve koşullu görünür — değeri doğrudan
        # atıyoruz; test edilen şey lsSave'in secret'ı ayıklaması.
        ui.evaluate("document.getElementById('ems_totp_secret').value = 'JBSWY3DPEHPK3PXP'")
        ui.click("text=💾 Kaydet")
        ui.wait_for_timeout(400)

        stored = ui.evaluate("localStorage.getItem('mail_otomasyon_config')")
        assert stored, "localStorage'a config yazılmalı"
        assert "yeni-sifre-123" not in stored
        assert "JBSWY3DPEHPK3PXP" not in stored
        assert "sk-ant-yeni" not in stored
        cfg = json.loads(stored)
        assert cfg["ems"].get("password") is None
        assert cfg["ems"].get("totp_secret") is None
        assert cfg.get("anthropic", {}).get("api_key") is None

    def test_saving_masked_form_preserves_password(self, browser, live_server,
                                                   tmp_path, monkeypatch):
        """En riskli akış: kullanıcı şifreye dokunmadan Kaydet'e basarsa
        maskeli değer düz metin olarak üzerine yazılmamalı."""
        cfg_path = tmp_path / "config.yaml"
        _write_config(tmp_path, {
            "ems": {"username": "u@t.local", "password": "ORIJINAL-SIFRE",
                    "smtp_host": "s.t", "smtp_port": 587},
            "anthropic": {"api_key": "sk-ant-ORIJINAL"},
        })
        monkeypatch.setattr(app_mod, "CONFIG_PATH", cfg_path)
        context, page = _open(browser, live_server)
        page.wait_for_timeout(400)
        page.click('.nav-item[data-page="config"]')
        page.fill("#ems_username", "yeni@t.local")     # secret'a dokunmadan başka alan
        page.click("text=💾 Kaydet")
        page.wait_for_timeout(500)
        context.close()

        saved = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        assert saved["ems"]["password"] == "ORIJINAL-SIFRE"
        assert saved["anthropic"]["api_key"] == "sk-ant-ORIJINAL"
        assert saved["ems"]["username"] == "yeni@t.local"

    def test_typed_password_reaches_server(self, ui, tmp_path):
        ui.click('.nav-item[data-page="config"]')
        ui.fill("#ems_password", "gercekten-yeni")
        ui.click("text=💾 Kaydet")
        ui.wait_for_timeout(500)
        saved = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
        assert saved["ems"]["password"] == "gercekten-yeni"


# ═══════════════════════════════════════════════════════════════════
#  Konfigürasyon formu
# ═══════════════════════════════════════════════════════════════════

class TestConfigForm:

    def test_form_filled_from_server_config(self, browser, live_server, tmp_path, monkeypatch):
        _write_config(tmp_path, {
            "ems": {"smtp_host": "ems.kurum.local", "smtp_port": 2525,
                    "username": "test@kurum.local", "label": "Kurum EMS"},
            "test": {"wait_seconds": 42, "subject_prefix": "[KURUM]"},
        })
        monkeypatch.setattr(app_mod, "CONFIG_PATH", tmp_path / "config.yaml")
        context, page = _open(browser, live_server)
        page.wait_for_timeout(400)
        page.click('.nav-item[data-page="config"]')
        assert page.input_value("#ems_smtp_host") == "ems.kurum.local"
        assert page.input_value("#ems_smtp_port") == "2525"
        assert page.input_value("#test_wait_seconds") == "42"
        assert page.input_value("#test_subject_prefix") == "[KURUM]"
        context.close()

    def test_missing_fields_keep_their_defaults(self, browser, live_server, tmp_path, monkeypatch):
        """Elle yazılmış ya da içe aktarılmış dosyada eksik olan alan, kaydedince boş ya da 0 yazılmaz."""
        monkeypatch.setattr(app_mod, "CONFIG_PATH", tmp_path / "config.yaml")
        _write_config(tmp_path, {"ems": {"smtp_host": "h"}, "test": {"max_retries": 7, "test_image_path": ""}})
        context, page = _open(browser, live_server)
        try:
            page.wait_for_function("document.getElementById('ems_smtp_host').value === 'h'")
            assert page.evaluate("saveConfig(true)")
            saved = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
            assert saved["gmail"]["smtp_host"] == "smtp.gmail.com" and saved["gmail"]["imap_port"] == 993
            assert saved["test"] | {"wait_seconds": 15, "max_retries": 7, "test_image_path": "test_files/test_image.png",
                                    "test_attachment_path": "test_files/test_document.pdf"} == saved["test"]
            page.evaluate("document.getElementById('test_wait_seconds').value = ''")
            assert page.evaluate("saveConfig(true)")
            assert yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))["test"]["wait_seconds"] == ""
        finally:
            context.close()

    def test_saving_the_untouched_form_changes_nothing(self, browser, live_server, tmp_path, monkeypatch):
        """Her "Hızlı Başlat" önce formu kaydeder; elle yazılmış ayarlar bozulmamalı."""
        monkeypatch.setattr(app_mod, "CONFIG_PATH", tmp_path / "config.yaml")
        written = yaml.safe_load((PROJECT_ROOT / "config.yaml.example").read_text(encoding="utf-8"))
        written["gmail"] |= {"label": "G Posta", "smtp_use_tls": False}
        written["test"] |= {"wait_seconds": 0, "pause_seconds": 0.5, "test_attachment_paths": ["a.pdf", "b.docx"]}
        _write_config(tmp_path, written)
        context, page = _open(browser, live_server)
        try:
            page.wait_for_function("document.getElementById('test_wait_seconds').value === '0'")
            assert page.evaluate("saveConfig(true)")
            saved = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
            assert {name: {key: saved[name].get(key) for key in section} for name, section in written.items()} == written
        finally:
            context.close()

    def test_save_shows_success_toast(self, ui):
        ui.click('.nav-item[data-page="config"]')
        ui.fill("#ems_smtp_host", "yeni.host.local")
        ui.click("text=💾 Kaydet")
        ui.wait_for_selector("#toasts >> text=kaydedildi", timeout=5000)

    def test_numeric_ports_saved_as_numbers(self, ui, tmp_path):
        ui.click('.nav-item[data-page="config"]')
        ui.fill("#ems_smtp_port", "465")
        ui.click("text=💾 Kaydet")
        ui.wait_for_timeout(500)
        saved = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
        assert saved["ems"]["smtp_port"] == 465
        assert isinstance(saved["ems"]["smtp_port"], int)

    def test_reload_restores_from_server(self, ui, tmp_path):
        ui.click('.nav-item[data-page="config"]')
        ui.fill("#ems_smtp_host", "kalici.host")
        ui.click("text=💾 Kaydet")
        ui.wait_for_timeout(400)
        ui.fill("#ems_smtp_host", "gecici-degisiklik")
        ui.click("text=↺ Yenile")
        ui.wait_for_timeout(400)
        assert ui.input_value("#ems_smtp_host") == "kalici.host"


class TestAnalysisProviderUi:
    """Eski: arayüzde Gemini seçilemiyordu (yalnız config.yaml elle düzenlenerek)."""

    def test_select_gemini_and_save(self, ui, tmp_path):
        ui.click('.nav-item[data-page="config"]')
        assert not ui.is_visible("#gemini_api_key")
        ui.select_option("#analysis_provider", "gemini")
        assert ui.is_visible("#gemini_api_key") and ui.is_visible("#gemini_model")
        assert ui.input_value("#gemini_model") == "gemini-flash-latest"
        ui.fill("#gemini_api_key", "AIza-UI-TEST")
        ui.click("text=💾 Kaydet")
        ui.wait_for_timeout(500)
        saved = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
        assert saved["analysis"]["provider"] == "gemini"
        assert saved["gemini"] == {"api_key": "AIza-UI-TEST", "model": "gemini-flash-latest"}
        stored = ui.evaluate("localStorage.getItem('mail_otomasyon_config')") or ""
        assert "AIza-UI-TEST" not in stored

    def test_saved_gemini_restored_masked(self, browser, live_server, tmp_path, monkeypatch):
        _write_config(tmp_path, {"analysis": {"provider": "gemini"},
                                 "gemini": {"api_key": "AIza-COK-GIZLI", "model": "gemini-3.5-flash"}})
        monkeypatch.setattr(app_mod, "CONFIG_PATH", tmp_path / "config.yaml")
        context, page = _open(browser, live_server)
        page.wait_for_timeout(400)
        page.click('.nav-item[data-page="config"]')
        assert page.input_value("#analysis_provider") == "gemini"
        assert page.input_value("#gemini_model") == "gemini-3.5-flash"
        assert set(page.input_value("#gemini_api_key")) == {"•"}
        assert "AIza-COK-GIZLI" not in page.content()
        assert page.is_visible("#gemini_api_key")
        context.close()

    def test_only_the_selected_provider_is_shown(self, ui):
        ui.click('.nav-item[data-page="config"]')
        fields = {"local": "#local_ai_base_url", "claude": "#anthropic_api_key", "gemini": "#gemini_api_key"}
        assert ui.input_value("#analysis_provider") == "none" and not ui.is_visible("#ai_test")
        for provider, field in fields.items():
            ui.select_option("#analysis_provider", provider)
            assert [ui.is_visible(f) for f in fields.values()] == [f == field for f in fields.values()]
            assert ui.is_visible("#ai_test")

    def test_local_ai_list_test_and_save(self, ui, local_ai_server, tmp_path):
        ui.click('.nav-item[data-page="config"]')
        ui.select_option("#analysis_provider", "local")
        ui.fill("#local_ai_base_url", local_ai_server.url.removeprefix("http://").removesuffix("/v1"))
        ui.click("#local_ai_list")
        ui.click("#local_ai_models >> text=qwen3:8b")
        assert ui.input_value("#local_ai_model") == "qwen3:8b"
        ui.fill("#local_ai_api_key", "gizli-anahtar")
        ui.click("#ai_test")
        ui.wait_for_selector("#ai_test_result:has-text('“tamam”')")
        assert local_ai_server.last["headers"]["Authorization"] == "Bearer gizli-anahtar"
        assert not (tmp_path / "config.yaml").exists(), "test kaydetmeden yapılır"

        ui.click("text=Gelişmiş")
        ui.fill("#local_ai_temperature", "0,2")
        ui.fill("#local_ai_max_tokens", "900")
        ui.click("text=💾 Kaydet")
        ui.wait_for_selector(".toast.ok")
        saved = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
        assert saved["analysis"] == {"provider": "local"}
        assert saved["local_ai"]["base_url"] == local_ai_server.url and saved["local_ai"]["api_key"] == "gizli-anahtar"
        assert (saved["local_ai"]["temperature"], saved["local_ai"]["max_tokens"]) == ("0,2", 900)
        assert "gizli-anahtar" not in (ui.evaluate("localStorage.getItem('mail_otomasyon_config')") or "")

        ui.reload()
        ui.click('.nav-item[data-page="config"]')
        ui.wait_for_function("document.getElementById('local_ai_model').value === 'qwen3:8b'")
        assert ui.input_value("#analysis_provider") == "local"
        assert set(ui.input_value("#local_ai_api_key")) == {"•"}

    def test_local_ai_error_is_shown_in_the_card(self, ui, local_ai_server):
        local_ai_server.reply = lambda body: (401, {"error": {"message": "invalid api key"}})
        ui.click('.nav-item[data-page="config"]')
        ui.select_option("#analysis_provider", "local")
        ui.click("#ai_test")
        ui.wait_for_selector("#ai_test_result:has-text('adresini yazın')")
        ui.fill("#local_ai_base_url", local_ai_server.url)
        ui.fill("#local_ai_model", "m")
        ui.click("#ai_test")
        ui.wait_for_selector("#ai_test_result:has-text('API anahtarı istiyor')")
        assert ui.is_enabled("#ai_test") and "test et" in ui.inner_text("#ai_test")
        local_ai_server.models = []
        ui.click("#local_ai_list")
        ui.wait_for_selector("#ai_test_result:has-text('yüklü model yok')")

    @pytest.mark.parametrize("provider", ["none", "local", "gemini", "claude"])
    def test_saving_the_form_keeps_the_provider(self, browser, live_server, tmp_path, monkeypatch, provider):
        """Eski: 'none' seçiliyken formu kaydetmek sağlayıcıyı Claude yapıyordu."""
        _write_config(tmp_path, {"analysis": {"provider": provider}, "anthropic": {"api_key": "sk"}})
        monkeypatch.setattr(app_mod, "CONFIG_PATH", tmp_path / "config.yaml")
        context, page = _open(browser, live_server)
        page.click('.nav-item[data-page="config"]')
        page.wait_for_function("document.getElementById('anthropic_api_key').value !== ''")
        page.click("text=💾 Kaydet")
        page.wait_for_selector(".toast.ok")
        context.close()
        saved = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
        assert saved["analysis"]["provider"] == provider and saved["anthropic"]["api_key"] == "sk"


# ═══════════════════════════════════════════════════════════════════
#  Test matrisi
# ═══════════════════════════════════════════════════════════════════

@pytest.fixture
def trial(monkeypatch, tmp_path):
    """Boş deneme ortamı; testten sonra kapatılır."""
    monkeypatch.setattr(app_mod.sandbox_manager.sandbox, "wanted", {})
    monkeypatch.setattr(app_mod, "DATA_DIR", tmp_path)
    monkeypatch.setattr(app_mod, "LOGS_DIR", tmp_path)
    yield app_mod.sandbox_manager.sandbox
    app_mod.sandbox_manager.stop()
    app_mod.sandbox_manager.sandbox.reset()
    app_mod.sandbox_manager.sandbox.faults.clear()


@pytest.mark.usefixtures("trial")
class TestSandboxUi:
    """Hesap girmeden: ortamı aç, hata aç, testi koş, sonucu gör."""

    def test_fault_is_caught_end_to_end(self, ui):
        ui.click('.nav-item[data-page="sandbox"]')
        ui.wait_for_selector(".fault-row")
        ui.click("#sbToggle")
        ui.wait_for_selector("#sbPorts span")
        ui.check('.fault-row[data-key="strip_attachment"] input[type=checkbox]')
        ui.wait_for_selector('.fault-row.on[data-key="strip_attachment"]')
        ui.click("text=Bu ortamda test koş")
        assert ui.input_value("#runEnv") == "deneme"
        assert "deneme ortamında" in ui.inner_text("#runEnvHint")
        ui.wait_for_selector(".combo-card")
        ui.click(".combo-card >> nth=0")
        ui.click('.pill[data-sc="nested_multipart"]')
        ui.click("#runBtn")
        ui.wait_for_selector("#runWhat:has-text('Koşu bitti, kalan var')", timeout=30000)
        assert ui.inner_text("#runDetail") == "1 / 1 · ✅ 0 geçti · ❌ 1 kaldı"
        ui.click("#runShow")
        ui.click(".res-row:has(.badge-fail)")
        assert "❌ Ek bütünlüğü" in ui.inner_text(".res-detail")
        ui.click(".res-detail >> text=IMAP'ten okunan mesaj")
        ui.wait_for_selector(".source:has-text('Message-ID')")

        ui.click('.nav-item[data-page="sandbox"]')
        ui.wait_for_selector("#sbMessages a[download]")
        assert "Ek silme" in ui.inner_text("#sbMessages")
        assert "Ek silme" in ui.inner_text("#sbEvents")
        ui.click("#sbToggle")
        ui.wait_for_function("document.getElementById('sbState').textContent === 'Kapalı'")

    def test_quick_start_without_accounts_says_why(self, ui):
        ui.click("#quickRunBtn")
        ui.wait_for_selector("#runWhat:has-text('Koşu tamamlanamadı')", timeout=30000)
        reason = ui.inner_text("#runDetail")
        assert reason.startswith("Hesap girilmemiş: ") and "deneme ortamını seçin" in reason

    def test_fault_value_and_frequency_saved(self, ui):
        ui.click('.nav-item[data-page="sandbox"]')
        ui.wait_for_selector(".fault-row")
        row = '.fault-row[data-key="delay"]'
        ui.check(f"{row} input[type=checkbox]")
        ui.fill(f"{row} .fault-value", "45")
        ui.press(f"{row} .fault-value", "Tab")
        ui.fill(f"{row} .fault-every", "3")
        ui.press(f"{row} .fault-every", "Tab")
        ui.wait_for_timeout(300)
        assert app_mod.sandbox_manager.sandbox.faults.active() == {"delay": {"value": 45, "every": 3}}
        ui.click("text=Hepsini kapat")
        ui.wait_for_selector(".fault-row.on", state="detached")

    def test_environment_choice_survives_reload_and_reaches_quick_start(self, ui, monkeypatch):
        ui.select_option("#runEnv", "deneme")
        ui.reload()
        ui.wait_for_function("document.getElementById('runEnv').value === 'deneme'")
        sent = []
        ui.route("**/api/run/start", lambda route: (
            sent.append(route.request.post_data_json),
            route.fulfill(status=400, content_type="application/json",
                          body='{"ok": false, "error": "deneme"}')))
        ui.click("#quickRunBtn")
        ui.wait_for_selector(".toast.err")
        assert sent == [{"environment": "deneme"}]


class TestPoolUi:
    """Havuz: seç, koş, sonucu gör, kalanı yeniden dene, kendi mesajını ekle."""

    @pytest.fixture
    def pool(self, ui, trial):
        ui.select_option("#runEnv", "deneme")
        ui.click('.nav-item[data-page="pool"]')
        ui.wait_for_selector(".pool-row")
        return ui

    @staticmethod
    def _rows(page):
        return [r.get_attribute("data-code") for r in page.locator(".pool-row").all()]

    def test_selection(self, pool):
        total = len(self._rows(pool))
        assert total > 1000 and f"Bütün havuzu koş ({total} mesaj)" in pool.inner_text("#poolRun")
        pool.click('#poolCategories .pill[data-key="imza"]')
        both = len(self._rows(pool))
        pool.click('#poolSeverities .pill[data-key="yuksek"]')
        codes = self._rows(pool)
        assert 0 < len(codes) < both and {c.split("-")[0] for c in codes} == {"IMZA"}
        assert pool.evaluate("poolChoice()") == {"selection": "imza,yuksek", "count": len(codes)}
        pool.fill("#poolSearch", "ŞIFRELI")                                # büyük harf ve Türkçe harf farkı gözetilmez
        found = self._rows(pool)
        assert 0 < len(found) < len(codes) and pool.evaluate("poolChoice().selection") == ",".join(found)
        pool.check(f'.pool-row[data-code="{found[0]}"] input')
        pool.fill("#poolSearch", "")
        assert "1 işaretli mesajı koş" in pool.inner_text("#poolRun") and pool.evaluate("poolChoice().selection") == found[0]
        pool.click("text=Seçimi temizle")
        assert len(self._rows(pool)) == total and pool.evaluate("poolChoice().selection") == ""

    def test_details_and_source(self, pool):
        pool.click('.pool-row[data-code="YAPI-001"] .pool-title')
        assert "Beklenen:" in pool.inner_text(".detail-box")
        pool.click("text=Kaynağını göster")
        pool.wait_for_selector(".source:has-text('YAPI-001')")
        pool.click("text=Kaynağını göster")
        pool.wait_for_selector(".source", state="detached")
        pool.fill("#poolSearch", "eicar")
        pool.click(".pool-title >> nth=0")
        assert pool.locator(".detail-box >> text=Kaynağını göster").count() == 0

    def test_run_then_retry_the_failed_ones(self, pool, trial):
        trial.faults.set("double_subject", True)
        pool.fill("#poolSearch", "EK-00")
        codes = self._rows(pool)
        pool.click("#poolRun")
        pool.wait_for_selector("#page-results.active")
        pool.wait_for_selector("#runWhat:has-text('kalan var')", timeout=60000)
        pool.wait_for_selector(".res-row >> nth=%d" % (len(codes) - 1))
        assert pool.inner_text("#rs-total") == pool.inner_text("#rs-failed") == str(len(codes))
        assert pool.is_visible("#resActions >> text=yeniden dene")

        trial.faults.set("double_subject", False)
        pool.click(".res-row >> nth=0")
        pool.click(".res-detail >> text=Yeniden dene")                      # yalnızca bu mesaj
        pool.wait_for_selector("#runWhat:has-text('kalan yok')", timeout=60000)
        pool.wait_for_function("document.getElementById('rs-total').textContent === '1'")
        pool.click('.nav-item[data-page="history"]')
        pool.click("#historyBody tr >> nth=1 >> text=Sonuçlar")             # ilk koşu
        pool.wait_for_selector("#resActions >> text=yeniden dene")
        pool.click("#resActions >> text=yeniden dene")
        pool.wait_for_selector("#runWhat:has-text('kalan yok')", timeout=60000)
        pool.wait_for_function(f"document.getElementById('rs-passed').textContent === '{len(codes)}'")
        assert "koşusunda kalanlar" in pool.inner_text("#resInfo")

    def test_stopped_run_is_resumed(self, pool, trial):
        trial.faults.set("delay", True, value=3)
        pool.fill("#poolSearch", "EK-0")
        count = len(self._rows(pool))
        pool.click("#poolRun")
        pool.wait_for_function("runInfo?.progress?.sent > 5", timeout=30000)
        pool.click("#topStopBtn")
        pool.wait_for_selector("#runWhat:has-text('Durduruldu')", timeout=30000)
        trial.faults.set("delay", False)
        pool.click('.nav-item[data-page="pool"]')
        pool.click("#poolLast >> text=Kaldığı yerden sürdür")
        pool.wait_for_selector("#runWhat:has-text('kalan yok')", timeout=60000)
        pool.wait_for_function(f"document.getElementById('rs-passed').textContent === '{count}'")

    def test_own_message_and_cleanup(self, pool, trial, tmp_path):
        pool.set_input_files("#poolFile", {"name": "müşteri.eml", "mimeType": "message/rfc822",
                                           "buffer": b"From: a@b.test\r\nSubject: Ornek\r\n\r\ngun\r\n"})
        pool.wait_for_function("document.querySelectorAll('.pool-row').length === 1")
        assert pool.inner_text(".pool-title") == "müşteri" and "1 mesajı koş" in pool.inner_text("#poolRun")
        pool.select_option("#pool_keep", "all")
        pool.click("#poolRun")
        pool.wait_for_selector("#runWhat:has-text('kalan yok')", timeout=60000)
        assert len(trial.mailbox("gmail@deneme.test").folders["INBOX"].messages) == 1

        pool.on("dialog", lambda d: d.accept())
        pool.click('.nav-item[data-page="pool"]')
        pool.click("text=Test mesajlarını sil")
        pool.wait_for_selector("#runWhat:has-text('Test mesajları silindi')", timeout=30000)
        assert not trial.mailbox("gmail@deneme.test").folders["INBOX"].messages
        pool.click('.nav-item[data-page="pool"]')
        pool.click(".pool-title")
        pool.click("text=Havuzdan sil")
        pool.wait_for_function("document.querySelectorAll('.pool-row').length > 1000")
        assert not list((tmp_path / "kendi_mesajlarim").iterdir())

    def test_settings_are_saved_and_passwords_stay_on_the_server(self, ui, tmp_path):
        ui.click('.nav-item[data-page="pool"]')
        ui.click("#page-pool details summary")
        ui.select_option("#pool_to", "gmail")
        assert "kısıtlanmasına yol açabilir" in ui.inner_text("#poolRouteHint")
        ui.fill("#pool_second_address", "iki@kurum.local")
        ui.fill("#pool_second_password", "gizli-iki")
        ui.fill("#pool_wait_seconds", "45")
        ui.evaluate("saveConfig()")
        ui.wait_for_selector(".toast.ok")
        saved = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))["pool"]
        assert saved["route"] == "ems:gmail" and saved["wait_seconds"] == 45 and saved["second_password"] == "gizli-iki"
        assert "gizli-iki" not in ui.evaluate("JSON.stringify(localStorage)")
        ui.reload()
        ui.wait_for_function("document.getElementById('pool_second_address').value === 'iki@kurum.local'")
        assert ui.input_value("#pool_to") == "gmail" and set(ui.input_value("#pool_second_password")) == {"•"}
        ui.select_option("#runEnv", "deneme")                              # deneme ortamında bunlar hazırdır
        ui.click('.nav-item[data-page="pool"]')
        assert not ui.is_visible("#pool_to") and ui.is_visible("#poolRun")


class TestCombinationsUi:

    def test_matrix_loads_18_combinations(self, ui):
        ui.wait_for_selector("#dashCombosTable tr", timeout=8000)
        rows = ui.locator("#dashCombosTable tr").count()
        assert rows >= 18

    def test_runner_page_lists_combinations(self, ui):
        ui.click('.nav-item[data-page="runner"]')
        ui.wait_for_selector("#comboGrid", timeout=8000)
        assert ui.locator("#comboGrid").inner_text().strip() != ""


# ═══════════════════════════════════════════════════════════════════
#  Canlı loglar
# ═══════════════════════════════════════════════════════════════════

class TestLogStreaming:

    def test_terminal_renders_polled_lines(self, ui, tmp_path):
        log = tmp_path / "run.log"
        log.write_text("▶ Senaryo: plain_text\n✅ PASS ğüşıöç\n", encoding="utf-8")
        app_mod.run_state["log_file"] = str(log)
        ui.click('.nav-item[data-page="logs"]')
        ui.evaluate("startLogStream()")
        ui.wait_for_selector("#terminalBody .log-line", timeout=8000)
        body = ui.locator("#terminalBody").inner_text()
        assert "Senaryo: plain_text" in body
        assert "ğüşıöç" in body                      # UTF-8 bozulmamalı
        assert "2 satır" in ui.locator("#logCount").inner_text()

    def test_stream_stops_when_run_finished(self, ui, tmp_path):
        log = tmp_path / "run.log"
        log.write_text("tek satır\n", encoding="utf-8")
        app_mod.run_state["log_file"] = str(log)
        ui.click('.nav-item[data-page="logs"]')
        ui.evaluate("startLogStream()")
        ui.wait_for_selector("#terminalBody .log-line", timeout=8000)
        # done=True gelince interval temizlenmeli — arka planda sonsuz poll kalmasın
        ui.wait_for_function("() => logPollInterval === null", timeout=10000)


# ═══════════════════════════════════════════════════════════════════
#  2FA modal
# ═══════════════════════════════════════════════════════════════════

class TestMfaModal:

    def test_modal_opens_when_server_requests_code(self, ui):
        ui.click('.nav-item[data-page="config"]')
        ui.fill("#ems_smtp_host", "smtp.kurum.local")
        ui.fill("#ems_username", "u@kurum.local")
        ui.fill("#ems_password", "sifre")
        ui.fill("#ems_label", "Kurum EMS")
        # 2FA yöntemi/alanları Güvenlik sekmesinde — JS durumunu doğrudan kuruyoruz
        ui.evaluate("document.getElementById('ems_mfa_method').value = 'sms'")
        ui.evaluate("authMethods.ems = 'totp_password'")
        ui.evaluate("testConn('ems')")
        ui.wait_for_selector("#connMfaModal", state="visible", timeout=10000)
        # etiket CSS ile büyük harfe çevriliyor — büyük/küçük duyarsız karşılaştır
        assert "KURUM EMS" in ui.locator("#connMfaLabel").inner_text().upper()

    def test_modal_can_be_cancelled(self, ui):
        ui.click('.nav-item[data-page="config"]')
        ui.fill("#ems_smtp_host", "smtp.kurum.local")
        ui.fill("#ems_username", "u@kurum.local")
        ui.fill("#ems_password", "sifre")
        ui.evaluate("document.getElementById('ems_mfa_method').value = 'sms'")
        ui.evaluate("authMethods.ems = 'totp_password'")
        ui.evaluate("testConn('ems')")
        ui.wait_for_selector("#connMfaModal", state="visible", timeout=10000)
        ui.evaluate("closeConnMfaModal()")
        ui.wait_for_selector("#connMfaModal", state="hidden", timeout=5000)

    def test_modal_hidden_initially(self, ui):
        assert not ui.is_visible("#mfaModal")
        assert not ui.is_visible("#connMfaModal")


# ═══════════════════════════════════════════════════════════════════
#  Sonuçlar ve raporlar
# ═══════════════════════════════════════════════════════════════════

class TestResultsAndReports:

    @staticmethod
    def _result(rid, passed, name="[Kesin] Konu", combo="EMS/iOS ← Gmail/Android", **extra):
        return {"result_id": rid, "combination": combo, "scenario_key": "plain_text", "skipped": passed is None, "send_meta": {},
                "analysis": {"passed": passed, "summary": f"özet-{rid}", "checks": [{"name": name, "passed": bool(passed), "detail": "<b>x</b>"}]}, **extra}

    def test_skipped_is_counted_apart_and_failures_come_first(self, ui, tmp_path):
        rows = [self._result("a", True), self._result("b", None), self._result("c", False), self._result("d", False, "[Kesin] Ek", "EMS/Web ← EMS/iOS"),
                self._result("e", True), self._result("f", True)]
        (tmp_path / "reports" / "test_results.json").write_text(
            json.dumps({"run": {"run_id": "20261113-100000-aaaaaa", "finished": True}, "results": rows}), encoding="utf-8")
        ui.click('.nav-item[data-page="results"]')
        ui.wait_for_selector(".res-row")
        shown = lambda: [r.get_attribute("data-id") for r in ui.locator(".res-row").all()]
        assert shown() == ["c", "d", "b", "a", "e", "f"] and "ATLANDI" in ui.inner_text(".res-row >> nth=2")
        assert [ui.inner_text(f"#rs-{k}") for k in ("total", "passed", "failed", "skipped", "rate")] == ["6", "3", "2", "1", "%60"]
        ui.click('.res-row[data-id="c"]')
        assert "<b>x</b>" in ui.inner_text(".res-detail")                  # HTML olarak yorumlanmaz
        ui.click('#resReasons .pill:has-text("Ek")')
        assert shown() == ["d"]
        ui.click('#resStatus .pill:has-text("Geçenler")')
        assert shown() == ["a", "e", "f"]
        ui.click('#resStatus .pill:has-text("Tümü")')
        ui.fill("#resSearch", "OZET-E")
        assert shown() == ["e"]
        ui.fill("#resSearch", "")
        ui.select_option("#resGroup", "EMS/Web ← EMS/iOS")
        assert shown() == ["d"]

        ui.click('.nav-item[data-page="dashboard"]')
        ui.wait_for_selector("#dashResults .badge-fail")
        assert ui.inner_text("#st-skipped") == "1" and ui.locator("#dashResults .badge-fail").count() == 2

    def test_report_list_shows_html_file(self, ui, tmp_path):
        (tmp_path / "reports" / "rapor.html").write_text("<h1>Rapor</h1>", encoding="utf-8")
        ui.click('.nav-item[data-page="reports"]')
        ui.wait_for_timeout(800)
        assert "rapor.html" in ui.locator("#reportList").inner_text()

    def test_empty_state_does_not_crash(self, ui):
        errors = []
        ui.on("pageerror", lambda e: errors.append(str(e)))
        ui.click('.nav-item[data-page="results"]')
        ui.wait_for_timeout(500)
        ui.click('.nav-item[data-page="reports"]')
        ui.wait_for_timeout(500)
        assert errors == []
