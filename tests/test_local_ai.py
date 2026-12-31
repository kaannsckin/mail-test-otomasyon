"""
test_local_ai.py — Yerel / kurum içi yapay zekâ (OpenAI uyumlu sunucu).

Gerçek HTTP üzerinden, bu dosyadaki küçük taklit sunucuya karşı koşar: Ollama, LM Studio,
vLLM ve ağ geçitlerinin verdiği yanıt biçimleri burada tekrarlanır.
"""
import json
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import app as app_mod  # noqa: E402
import local_ai  # noqa: E402
from ai_provider import provider_of  # noqa: E402
from analyzer import MailAnalyzer, NullAnalyzer, check_connection, make_analyzer  # noqa: E402
from local_ai import Connection, LocalAiError, clean_address  # noqa: E402
from sandbox_server import sandbox_config  # noqa: E402

VERDICT = {"passed": True, "confidence": "HIGH", "checks": [{"name": "Yapı", "passed": True, "detail": "tamam"}],
           "summary": "Yerel modelin yorumu", "issues": [], "recommendations": []}


def answer(content, finish="stop", **message):
    return {"choices": [{"index": 0, "finish_reason": finish,
                         "message": {"role": "assistant", "content": content, **message}}]}


class FakeAi:
    """``reply``: istek gövdesini alır; sözlük, (durum, gövde) ya da (durum, gövde, başlıklar) döndürür."""

    def __init__(self, tls=None):
        self.requests, self.models = [], ["qwen3:8b", "llama3.2:3b"]
        self.reply = lambda body: answer(json.dumps(VERDICT) if "response_format" in body else "tamam")
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self, body=None):
                fake.requests.append({"path": self.path, "body": body, "headers": dict(self.headers)})
                if self.path.endswith("/models"):
                    out = {"object": "list", "data": [{"id": name, "object": "model"} for name in fake.models]}
                else:
                    out = fake.reply(body)
                status, payload, headers = (out + ({},))[:3] if isinstance(out, tuple) else (200, out, {})
                data = payload.encode() if isinstance(payload, str) else json.dumps(payload).encode()
                self.send_response(status)
                for key, value in {"Content-Type": "application/json", "Content-Length": len(data), **headers}.items():
                    self.send_header(key, str(value))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._handle()

            def do_POST(self):
                self._handle(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        if tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(*tls)
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.url = f"{'https://localhost' if tls else 'http://127.0.0.1'}:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    @property
    def last(self) -> dict:
        return self.requests[-1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def ai():
    server = FakeAi()
    yield server
    server.close()


def conn(server, **values) -> Connection:
    return Connection.from_config({"base_url": getattr(server, "url", server), "model": "qwen3:8b", **values})


@pytest.fixture
def dead_url():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{sock.getsockname()[1]}/v1"


# ═══════════════════════════════════════════════════════════════════
#  Adres ve ayarlar
# ═══════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("given,expected", [
    ("localhost:11434", "http://localhost:11434/v1"),
    ("http://localhost:11434/", "http://localhost:11434/v1"),
    (" HTTP://LocalHost:1234/v1/ ", "http://localhost:1234/v1"),
    ("http://10.0.0.5:8000/v1/chat/completions", "http://10.0.0.5:8000/v1"),
    ("http://10.0.0.5:8000/v1/models", "http://10.0.0.5:8000/v1"),
    ("gpu-sunucu:8000", "http://gpu-sunucu:8000/v1"),
    ("ai.kurum.local", "http://ai.kurum.local/v1"),
    ("ai.kurum.com.tr", "https://ai.kurum.com.tr/v1"),
    ("https://ai.kurum.com.tr/openai/", "https://ai.kurum.com.tr/openai"),
    ("[::1]:11434", "http://[::1]:11434/v1"),
])
def test_address_is_completed(given, expected):
    assert clean_address(given) == expected


@pytest.mark.parametrize("given", ["", "   ", "ftp://localhost/v1", "http://", "http://ali:sifre@ai.kurum.com.tr/v1",
                                   "localhost:99999", "http://[::1"])
def test_bad_address_is_explained(given):
    with pytest.raises(LocalAiError, match="Adres geçersiz|adresini yazın"):
        clean_address(given)


@pytest.mark.parametrize("values,message", [
    ({"temperature": "sıcak"}, "Sıcaklık 0 ile 2"),
    ({"temperature": 3}, "Sıcaklık 0 ile 2"),
    ({"max_tokens": 1}, "En çok çıktı"),
    ({"timeout_seconds": "nan"}, "Süre sınırı"),
    ({"extra_body": "{bozuk"}, "JSON nesnesi"),
    ({"extra_body": "[1, 2]"}, "JSON nesnesi"),
    ({"api_key": "anahtar ş"}, "API anahtarında"),
])
def test_bad_setting_is_explained(values, message):
    with pytest.raises(LocalAiError, match=message):
        conn("localhost:1", **values)


def test_blank_settings_use_defaults():
    c = conn("localhost:1", temperature="", max_tokens="", timeout_seconds=None, extra_body="")
    assert (c.temperature, c.max_tokens, c.timeout, c.extra) == (None, 4096, 180.0, {})
    assert conn("localhost:1", temperature="0,2").temperature == 0.2
    assert "gizli" not in repr(conn("localhost:1", api_key="gizli"))


@pytest.mark.parametrize("config,expected", [
    ({}, "none"),
    ({"anthropic": {"api_key": "sk-ant"}}, "claude"),
    ({"analysis": {"provider": "none"}, "anthropic": {"api_key": "sk-ant"}}, "none"),
    ({"analysis": {"provider": False}}, "none"),                  # YAML: provider: off
    ({"analysis": {"provider": " Claude "}}, "claude"),
    ({"analysis": {"provider": "gemini"}}, "gemini"),
    ({"analysis": {"provider": "local"}}, "local"),
    ({"analysis": {"provider": "Ollama"}}, "local"),
    ({"analysis": {"provider": "openai"}}, "local"),
    ({"analysis": {"provider": "bilinmeyen"}}, "none"),
    ({"analysis": None}, "none"),
])
def test_selected_provider(config, expected, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert provider_of(config) == expected


# ═══════════════════════════════════════════════════════════════════
#  İstek ve yanıt
# ═══════════════════════════════════════════════════════════════════

class TestRequest:

    def test_fields_sent(self, ai):
        c = conn(ai, temperature=0, reasoning_effort="low", max_tokens=300,
                 extra_body='{"top_p": 0.9, "model": "baska", "stream": true, "chat_template_kwargs": {"a": 1}}')
        assert local_ai.chat(c, "Merhaba ğüş") == "tamam"
        assert ai.last["path"] == "/v1/chat/completions"
        assert ai.last["body"] == {"model": "qwen3:8b", "messages": [{"role": "user", "content": "Merhaba ğüş"}],
                                   "stream": False, "max_tokens": 300, "temperature": 0, "reasoning_effort": "low",
                                   "top_p": 0.9, "chat_template_kwargs": {"a": 1}}

    def test_key_only_when_given(self, ai):
        local_ai.chat(conn(ai), "x")
        assert "Authorization" not in ai.last["headers"]
        local_ai.chat(conn(ai, api_key="gizli-anahtar"), "x")
        assert ai.last["headers"]["Authorization"] == "Bearer gizli-anahtar"

    @pytest.mark.parametrize("reply,expected", [
        (answer("<think>uzun düşünce</think>\n\ntamam"), "tamam"),
        (answer("düşünce, açılışı şablonda</think>tamam"), "tamam"),
        (answer("tamam", reasoning_content="ayrı alandaki düşünce"), "tamam"),
        (answer([{"type": "text", "text": "ta"}, {"type": "text", "text": "mam"}]), "tamam"),
    ])
    def test_thinking_is_dropped(self, ai, reply, expected):
        ai.reply = lambda body: reply
        assert local_ai.chat(conn(ai), "x") == expected

    @pytest.mark.parametrize("reply,message", [
        (answer(""), "boş yanıt"),
        (answer(None, reasoning_content="yalnızca düşündü"), "boş yanıt"),
        (answer("<think>bitmeyen düşünce", "length"), "En çok çıktı"),
        ({"choices": []}, "boş yanıt"),
        ({"choices": {"yanlış": "biçim"}}, "boş yanıt"),
        ("<html>Yönetim sayfası</html>", "OpenAI uyumlu bir sunucu yok"),
        ((401, {"error": {"message": "invalid key"}}), "API anahtarı istiyor.*invalid key"),
        ((404, {"error": {"message": "model 'qwen3:8b' not found"}}), "qwen3:8b.*bulunamadı|bulunamadı.*qwen3:8b"),
        ((400, {"detail": "bad request"}), "HTTP 400.*bad request"),
        ((429, {"error": "slow down"}), "kota sınırına.*slow down"),
        ((503, "<html><body>upstream</body></html>"), r"HTTP 503\)\.$"),
    ])
    def test_error_is_explained(self, ai, reply, message):
        ai.reply = lambda body: reply
        with pytest.raises(LocalAiError, match=message):
            local_ai.chat(conn(ai), "x")

    def test_rejected_key_differs_from_missing_key(self, ai):
        ai.reply = lambda body: (403, {})
        with pytest.raises(LocalAiError, match="kabul etmedi"):
            local_ai.chat(conn(ai, api_key="yanlis"), "x")

    def test_redirect_is_not_followed(self, ai):
        """Yönlendirme izlenseydi mesaj içeriği ve anahtar başka bir sunucuya giderdi."""
        other = FakeAi()
        try:
            ai.reply = lambda body: (307, {}, {"Location": other.url + "/chat/completions"})
            with pytest.raises(LocalAiError, match="yönlendiriyor.*" + str(other.server.server_port)):
                local_ai.chat(conn(ai, api_key="gizli"), "x")
            assert other.requests == []
        finally:
            other.close()

    def test_closed_port(self, dead_url):
        with pytest.raises(LocalAiError, match="bağlanılamadı") as error:
            local_ai.chat(conn(dead_url), "x")
        assert not error.value.permanent

    def test_slow_server(self, ai):
        ai.reply = lambda body: time.sleep(0.8) or answer("geç")
        with pytest.raises(LocalAiError, match="yanıt gelmedi"):
            local_ai.chat(conn(ai), "x", timeout=0.2)

    def test_local_address_bypasses_proxy(self, ai, dead_url, monkeypatch):
        for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            monkeypatch.setenv(name, dead_url.removesuffix("/v1"))
        for name in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(name, raising=False)
        assert local_ai.chat(conn(ai), "x") == "tamam"
        assert local_ai._through_proxy("ai.kurum.com.tr") and not local_ai._through_proxy("192.168.1.5")

    def test_model_list(self, ai):
        assert local_ai.list_models(conn(ai, model="")) == ["llama3.2:3b", "qwen3:8b"]
        assert ai.last["path"] == "/v1/models"
        ai.models = []
        assert local_ai.list_models(conn(ai)) == []

    @pytest.mark.skipif(not shutil.which("openssl"), reason="openssl yok")
    def test_corporate_certificate(self, tmp_path):
        cert, key = tmp_path / "ca.pem", tmp_path / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj",
                        "/CN=localhost", "-addext", "subjectAltName=DNS:localhost", "-keyout", str(key), "-out",
                        str(cert)], check=True, capture_output=True)
        server = FakeAi(tls=(str(cert), str(key)))
        try:
            with pytest.raises(LocalAiError, match="sertifikası doğrulanamadı") as error:
                local_ai.chat(conn(server), "x")
            assert error.value.permanent
            assert local_ai.chat(conn(server, ca_file=str(cert)), "x") == "tamam"
            with pytest.raises(LocalAiError, match="CA sertifikası okunamadı"):
                local_ai.chat(conn(server, ca_file=str(tmp_path / "yok.pem")), "x")
        finally:
            server.close()


# ═══════════════════════════════════════════════════════════════════
#  Çözümleyici
# ═══════════════════════════════════════════════════════════════════

def config_for(url, **values) -> dict:
    return {"analysis": {"provider": "local"}, "local_ai": {"base_url": url, "model": "qwen3:8b", **values}}


class TestAnalyzer:

    def test_verdict_with_json_schema(self, ai, received_msg, combination_meta):
        a = make_analyzer(config_for(ai.url))
        verdict = a.analyze("plain_text", {}, received_msg, combination_meta)
        assert (a.provider, a.model) == ("local", "qwen3:8b")
        assert verdict["passed"] is True and verdict["summary"] == "Yerel modelin yorumu"
        assert ai.last["body"]["response_format"]["json_schema"]["schema"]["required"]

    @pytest.mark.parametrize("status", [400, 422, 500])
    def test_server_without_json_schema(self, ai, status, received_msg, combination_meta):
        ai.reply = lambda body: ((status, {"error": "response_format is not supported"}) if "response_format" in body
                                 else answer("```json\n" + json.dumps(VERDICT) + "\n```"))
        a = make_analyzer(config_for(ai.url))
        for _ in range(2):
            assert a.analyze("plain_text", {}, received_msg, combination_meta)["passed"] is True
        assert ["response_format" in r["body"] for r in ai.requests] == [True, False, False]

    def test_permanent_error_stops_asking(self, ai, received_msg, combination_meta):
        ai.reply = lambda body: (404, {"error": {"message": "model not found"}})
        a = make_analyzer(config_for(ai.url))
        summaries = [a.analyze("plain_text", {}, received_msg, combination_meta)["summary"] for _ in range(3)]
        assert len(ai.requests) == 1 and all("bulunamadı" in s for s in summaries)

    def test_unreachable_server_is_given_up_after_three(self, dead_url, received_msg, combination_meta, monkeypatch):
        a, calls, real = make_analyzer(config_for(dead_url)), [], local_ai.chat
        monkeypatch.setattr(local_ai, "chat", lambda *args, **kw: calls.append(1) or real(*args, **kw))
        for _ in range(5):
            a.analyze("plain_text", {}, received_msg, combination_meta)
        assert len(calls) == 3

    @pytest.mark.parametrize("values,message", [({"base_url": ""}, "adresini yazın"), ({"model": ""}, "model seçilmemiş")])
    def test_incomplete_settings_do_not_stop_the_run(self, values, message, received_msg, combination_meta):
        a = make_analyzer(config_for("localhost:1", **values))
        verdict = a.analyze("plain_text", {}, received_msg, combination_meta)
        assert verdict["passed"] is False and message in verdict["summary"]

    def test_connection_check(self, ai):
        result = check_connection(config_for(ai.url))
        assert result["ok"] and result["reply"] == "tamam" and result["model"] == "qwen3:8b"
        assert "response_format" not in ai.last["body"]
        ai.reply = lambda body: (401, {})
        assert "API anahtarı istiyor" in check_connection(config_for(ai.url))["error"]
        assert check_connection({"analysis": {"provider": "none"}}) == {"ok": False, "error": "Yapay zekâ kapalı."}

    def test_connection_check_of_cloud_provider(self, monkeypatch):
        monkeypatch.setattr(MailAnalyzer, "_call_gemini", lambda self, prompt: '"tamam"')
        assert check_connection({"analysis": {"provider": "gemini"}, "gemini": {"api_key": "k"}})["reply"] == "tamam"
        assert "API key tanımlı değil" in check_connection({"analysis": {"provider": "gemini"}})["error"]

    def test_none_is_the_default(self, monkeypatch):
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        assert isinstance(make_analyzer({}), NullAnalyzer)

    def test_trial_environment_keeps_local_ai(self, ai):
        config = sandbox_config({"smtp": 1, "imap": 2, "pop3": 3}, config_for(ai.url))
        assert config["analysis"]["provider"] == "local" and config["local_ai"]["base_url"] == ai.url


# ═══════════════════════════════════════════════════════════════════
#  Web uçları
# ═══════════════════════════════════════════════════════════════════

@pytest.fixture
def web(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    monkeypatch.setattr(app_mod, "CONFIG_PATH", path)
    client = app_mod.app.test_client()

    class Web:
        def save(self, config):
            path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")

        def saved(self):
            return yaml.safe_load(path.read_text(encoding="utf-8"))

        def post(self, url, **config):
            return client.post(url, json={"config": config})

        def get(self):
            return client.get("/api/config").get_json()["config"]
    return Web()


class TestWeb:

    def test_models_and_test_use_form_values_without_saving(self, web, ai):
        body = web.post("/api/ai/models", local_ai={"base_url": ai.url}).get_json()
        assert body == {"ok": True, "models": ["llama3.2:3b", "qwen3:8b"]}
        body = web.post("/api/ai/test", **config_for(ai.url)).get_json()
        assert body["ok"] and body["reply"] == "tamam"
        assert not app_mod.CONFIG_PATH.exists()

    def test_errors_are_shown(self, web, dead_url):
        for path in ("/api/ai/models", "/api/ai/test"):
            body = web.post(path, **config_for(dead_url)).get_json()
            assert body["ok"] is False and "bağlanılamadı" in body["error"]
        assert "adresini yazın" in web.post("/api/ai/models").get_json()["error"]
        assert "bölümü" in web.post("/api/ai/test", local_ai="metin").get_json()["error"]

    def test_saved_key_goes_only_to_its_own_address(self, web, ai):
        other = FakeAi()
        try:
            web.save(config_for(ai.url, api_key="gizli-anahtar"))
            for typed in ("", "••••••••••••"):
                assert web.post("/api/ai/test", **config_for(ai.url, api_key=typed)).get_json()["ok"]
                assert ai.last["headers"]["Authorization"] == "Bearer gizli-anahtar"
                for path in ("/api/ai/test", "/api/ai/models"):
                    assert web.post(path, **config_for(other.url, api_key=typed)).get_json()["ok"]
                    assert "Authorization" not in other.last["headers"]
        finally:
            other.close()

    def test_key_never_reaches_the_browser(self, web, ai):
        web.save(config_for(ai.url, api_key="gizli-anahtar"))
        config = web.get()
        assert set(config["local_ai"]["api_key"]) == {"•"} and config["analysis"]["provider"] == "local"
        assert web.post("/api/config", **config).get_json() == {"ok": True}
        assert web.saved()["local_ai"]["api_key"] == "gizli-anahtar"

    def test_new_address_drops_the_old_key(self, web, ai):
        web.save(config_for(ai.url, api_key="gizli-anahtar"))
        body = web.post("/api/config", **config_for("yeni-sunucu:8000", api_key="")).get_json()
        assert body["ok"] and "API anahtarı silindi" in body["warning"]
        assert web.saved()["local_ai"] == {"base_url": "http://yeni-sunucu:8000/v1", "model": "qwen3:8b", "api_key": ""}

    def test_key_can_be_deleted_silently(self, web, ai):
        web.save(config_for(ai.url, api_key="gizli-anahtar"))
        assert web.post("/api/config", **config_for(ai.url, api_key=None)).get_json() == {"ok": True}
        assert web.saved()["local_ai"]["api_key"] == ""

    def test_bad_setting_is_not_saved(self, web):
        r = web.post("/api/config", **config_for("localhost:1", extra_body="{bozuk"))
        assert r.status_code == 400 and "JSON nesnesi" in r.get_json()["error"]
        assert not app_mod.CONFIG_PATH.exists()

    @pytest.mark.parametrize("saved,shown", [
        ({"analysis": {"provider": "none"}, "anthropic": {"api_key": "sk"}}, "none"),
        ({"anthropic": {"api_key": "sk"}}, "claude"),
        ({"ems": {"smtp_host": "x"}}, "none"),
        ({"analysis": {"provider": "yerel"}}, "local"),
    ])
    def test_form_gets_the_effective_provider(self, web, saved, shown, monkeypatch):
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        web.save(saved)
        assert web.get()["analysis"]["provider"] == shown


# ═══════════════════════════════════════════════════════════════════
#  Uçtan uca koşu
# ═══════════════════════════════════════════════════════════════════

def test_run_in_trial_environment_with_local_ai(ai, tmp_path):
    # Küçük modeller kesin kontrolleri kendi bulgusu gibi tekrarlayabiliyor: rapora ikinci kez girmez.
    echoed = {"name": "[Kesin] Konu korunumu", "passed": False, "detail": "tekrar"}
    ai.reply = lambda body: answer(json.dumps({**VERDICT, "checks": VERDICT["checks"] + [echoed],
                                               "recommendations": ["Yerel modelin önerisi"]}))
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(config_for(ai.url)), encoding="utf-8")
    run = subprocess.run([sys.executable, str(ROOT / "main.py"), "--config", str(config), "--sandbox", "--combo", "0",
                          "--scenario", "plain_text"], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8",
                         timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "Yerel yapay zekâ (qwen3:8b)" in run.stdout + run.stderr
    text = next((tmp_path / "reports").rglob("*.html")).read_text(encoding="utf-8")
    for expected in ("Yerel yapay zekâ destekli analiz", "Yerel modelin yorumu", "Yerel modelin önerisi",
                     "[Yapay zekâ] Yapı"):
        assert expected in text, expected
    assert "[Yapay zekâ] [Kesin]" not in text
    assert len(ai.requests) == 1
