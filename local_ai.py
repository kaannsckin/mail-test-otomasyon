"""
local_ai.py — Yerel ya da kurum içi yapay zekâ (OpenAI uyumlu sunucu).

Ollama, LM Studio, vLLM ve kurum ağ geçitleri aynı iki yolu sunar:

  GET  {adres}/models             model adları
  POST {adres}/chat/completions   sohbet

Anahtar isteğe bağlıdır. Mesaj içeriği yalnızca yazılan adrese gider: sunucunun
yönlendirmesi izlenmez, yerel adrese vekil sunucudan geçilmez, sertifika denetimi
hiçbir ayarla kapatılmaz.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import ssl
import urllib.request
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlsplit, urlunsplit

import certifi
import httpx

from mail_transport import resolve_path

DEFAULT_ADDRESS = "http://localhost:11434/v1"
DEFAULT_TIMEOUT = 180.0                     # sn — model ilk istekte belleğe yüklenir
DEFAULT_MAX_TOKENS = 4096
_THINKING = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.S | re.I)
_CORE_FIELDS = ("model", "messages", "stream")


class LocalAiError(Exception):
    """Kullanıcıya gösterilecek hata. ``permanent``: yeniden denemek işe yaramaz."""

    def __init__(self, message: str, status: int = 0, permanent: bool = False):
        super().__init__(message)
        self.status, self.permanent = status, permanent


@dataclass(frozen=True)
class Connection:
    base_url: str
    model: str = ""
    api_key: str = field(default="", repr=False)
    ca_file: str = ""
    timeout: float = DEFAULT_TIMEOUT
    max_tokens: int = DEFAULT_MAX_TOKENS
    temperature: Optional[float] = None
    reasoning_effort: str = ""
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_config(cls, section: Optional[dict]) -> "Connection":
        """config.yaml → ``local_ai`` bölümünden; geçersiz değerde LocalAiError."""
        section = section if isinstance(section, dict) else {}

        def text(key: str) -> str:
            return str(section.get(key) or "").strip()

        key = text("api_key")
        if not key.isascii() or re.search(r"\s", key):
            raise LocalAiError("API anahtarında boşluk ya da Türkçe karakter var; anahtarı yeniden yapıştırın.",
                               permanent=True)
        return cls(base_url=clean_address(text("base_url")), model=text("model"), api_key=key, ca_file=text("ca_file"),
                   timeout=_number(section, "timeout_seconds", "Süre sınırı", 5, 3600) or DEFAULT_TIMEOUT,
                   max_tokens=int(_number(section, "max_tokens", "En çok çıktı", 16, 1_000_000) or DEFAULT_MAX_TOKENS),
                   temperature=_number(section, "temperature", "Sıcaklık", 0, 2),
                   reasoning_effort=text("reasoning_effort"), extra=_extra_fields(section.get("extra_body")))


    def require_model(self) -> None:
        if not self.model:
            raise LocalAiError("Yerel yapay zekâ için model seçilmemiş. 'Listele' ile sunucudaki modellerden birini "
                               "seçin.", permanent=True)


def _number(section: dict, key: str, label: str, low: float, high: float) -> Optional[float]:
    raw = section.get(key)
    if raw in (None, ""):
        return None
    try:
        value = float(str(raw).replace(",", "."))
    except ValueError:
        value = float("nan")
    if not low <= value <= high:
        raise LocalAiError(f"{label} {low:g} ile {high:g} arasında bir sayı olmalı.", permanent=True)
    return value


def _extra_fields(raw) -> dict:
    """Ağ geçidine özgü ek istek alanları (JSON nesnesi)."""
    if raw in (None, ""):
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    if not isinstance(raw, dict):
        raise LocalAiError('Ek istek alanları bir JSON nesnesi olmalı, ör. {"top_p": 0.9}', permanent=True)
    return {key: value for key, value in raw.items() if key not in _CORE_FIELDS}


# ────────────────────────────────────────────────────────────────────
#  Adres
# ────────────────────────────────────────────────────────────────────
def _is_local(host: str) -> bool:
    """Bu bilgisayar ya da iç ağ: 'localhost', '192.168.1.5', 'sunucu', 'ai.kurum.local'."""
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return "." not in host or host.endswith((".localhost", ".local", ".lan", ".internal"))


def clean_address(text: str) -> str:
    """'localhost:11434' → 'http://localhost:11434/v1'"""
    text = str(text or "").strip()
    if not text:
        raise LocalAiError(f"Yapay zekâ sunucusunun adresini yazın, ör. {DEFAULT_ADDRESS}", permanent=True)
    try:
        if "://" not in text:
            host = urlsplit("//" + text).hostname or ""
            text = ("http://" if _is_local(host) else "https://") + text
        parts = urlsplit(text)
        host, _ = parts.hostname, parts.port            # geçersiz port burada ValueError verir
    except ValueError:
        host = None
    if not host or parts.scheme.lower() not in ("http", "https") or parts.username or parts.password:
        raise LocalAiError(f"Adres geçersiz. Örnek: {DEFAULT_ADDRESS}", permanent=True)
    path = re.sub(r"(?:/chat/completions|/models)$", "", parts.path.rstrip("/"))
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path or "/v1", "", ""))


def same_origin(first: str, second: str) -> bool:
    """Kayıtlı anahtar yalnızca girildiği adrese gönderilir."""
    try:
        return urlsplit(clean_address(first))[:2] == urlsplit(clean_address(second))[:2]
    except LocalAiError:
        return False


# ────────────────────────────────────────────────────────────────────
#  İstek
# ────────────────────────────────────────────────────────────────────
def _tls(ca_file: str) -> ssl.SSLContext:
    """İşletim sisteminin ve certifi'nin kökleri, varsa kurumun verdiği sertifika."""
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    if ca_file:
        try:
            context.load_verify_locations(cafile=str(resolve_path(ca_file)))
        except (OSError, ssl.SSLError) as e:
            raise LocalAiError(f"Kurum CA sertifikası okunamadı ({ca_file}): {e}", permanent=True) from None
    return context


def _through_proxy(host: str) -> bool:
    """Vekil sunucu yalnızca dış adres için; Windows'taki istisna listesine de bakılır."""
    return not _is_local(host) and not urllib.request.proxy_bypass(host)


def _detail(response: httpx.Response) -> str:
    """Sunucunun hata gövdesinden kısa açıklama."""
    try:
        data = response.json()
        error = data.get("error", data) if isinstance(data, dict) else data
        text = error.get("message") or error.get("detail") if isinstance(error, dict) else error
    except ValueError:
        text = "" if "<html" in response.text[:500].lower() else response.text
    text = " ".join(str(text or "").split())[:300]
    return f" Sunucunun yanıtı: {text}" if text else ""


def _status_error(connection: Connection, response: httpx.Response) -> LocalAiError:
    status, detail = response.status_code, _detail(response)
    if 300 <= status < 400:
        return LocalAiError(f"Sunucu isteği başka bir adrese yönlendiriyor: {response.headers.get('location', '?')[:200]}. "
                            "Son adresi yazın.", status, permanent=True)
    if status in (401, 403):
        text = "Sunucu API anahtarını kabul etmedi." if connection.api_key else "Sunucu API anahtarı istiyor."
        return LocalAiError(text + detail, status, permanent=True)
    if status == 404:
        return LocalAiError(f"Model ya da adres bulunamadı (model: {connection.model or '—'}). Model adını 'Listele' ile "
                            f"seçin; adres çoğunlukla /v1 ile biter.{detail}", status, permanent=True)
    if status == 429:
        return LocalAiError(f"Sunucu hız ya da kota sınırına ulaştı; biraz sonra yeniden deneyin.{detail}", status)
    if status >= 500:
        return LocalAiError(f"Yapay zekâ sunucusu hata verdi (HTTP {status}).{detail}", status)
    return LocalAiError(f"Yapay zekâ sunucusu isteği reddetti (HTTP {status}).{detail}", status)


def _request(connection: Connection, method: str, path: str, body: Optional[dict] = None,
             timeout: Optional[float] = None) -> dict:
    url, seconds = connection.base_url + path, timeout or connection.timeout
    parts = urlsplit(url)
    headers = {"Authorization": f"Bearer {connection.api_key}"} if connection.api_key else {}
    verify = _tls(connection.ca_file) if parts.scheme == "https" else True
    try:
        with httpx.Client(verify=verify, trust_env=_through_proxy(parts.hostname or ""), follow_redirects=False,
                          timeout=httpx.Timeout(seconds, connect=min(10.0, seconds))) as client:
            response = client.request(method, url, headers=headers, json=body)
    except httpx.ConnectTimeout:
        raise LocalAiError(f"{parts.netloc} adresine ulaşılamadı: bağlantı isteği yanıtsız kaldı.") from None
    except httpx.TimeoutException:
        raise LocalAiError(f"{seconds:.0f} sn içinde yanıt gelmedi. Model ilk istekte belleğe yükleniyor olabilir: "
                           "yeniden deneyin ya da süre sınırını artırın.") from None
    except httpx.ConnectError as e:
        if "CERTIFICATE_VERIFY_FAILED" in str(e):
            raise LocalAiError("Sunucunun sertifikası doğrulanamadı. Kurumun kök sertifikasını (PEM) "
                               f"'Kurum CA sertifikası' alanında gösterin. ({e})", permanent=True) from None
        hint = (" Araç Docker'da çalışıyor: bu bilgisayarın adresi localhost değil, host.docker.internal'dır."
                if parts.hostname in ("localhost", "127.0.0.1", "::1") and os.path.exists("/.dockerenv") else "")
        raise LocalAiError(f"{parts.netloc} adresine bağlanılamadı. Yapay zekâ sunucusu açık mı, adres ve port "
                           f"doğru mu?{hint} ({e})") from None
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as e:
        raise LocalAiError(f"{parts.netloc} ile bağlantı koptu: {type(e).__name__}: {e}") from None
    if response.status_code >= 300:
        raise _status_error(connection, response)
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise LocalAiError("Bu adreste OpenAI uyumlu bir sunucu yok: yanıt beklenen biçimde değil. "
                           "Adres çoğunlukla /v1 ile biter.", permanent=True)
    return data


def list_models(connection: Connection, timeout: float = 20.0) -> list:
    data = _request(connection, "GET", "/models", timeout=timeout).get("data")
    return sorted({str(m["id"]) for m in data or [] if isinstance(m, dict) and m.get("id")}, key=str.lower)


def _answer(data: dict) -> str:
    """Yanıt metni; modelin düşünme bölümü atılır."""
    choice = next((c for c in data.get("choices") or [] if isinstance(c, dict)), {})
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    text = _THINKING.sub("", str(content or ""))
    text = re.split(r"</think(?:ing)?>", text, flags=re.I)[-1]           # açılışı şablonda kalmış
    if choice.get("finish_reason") == "length":
        raise LocalAiError("Model yanıtını bitiremeden sınıra ulaştı. 'En çok çıktı' değerini ya da sunucudaki bağlam "
                           "uzunluğunu artırın (Ollama: OLLAMA_CONTEXT_LENGTH), olmazsa modelin düşünme kipini kapatın.")
    if not text.strip():
        raise LocalAiError("Model boş yanıt döndürdü.")
    return text.strip()


def chat(connection: Connection, prompt: str, schema: Optional[dict] = None, timeout: Optional[float] = None) -> str:
    """Tek soruluk sohbet. ``schema`` verilirse yanıtın bu JSON şemasına uyması istenir."""
    connection.require_model()
    # OpenAI'nin kendi adresi yeni modellerde max_tokens'ı kabul etmez.
    limit = "max_completion_tokens" if urlsplit(connection.base_url).hostname == "api.openai.com" else "max_tokens"
    body = {limit: connection.max_tokens, **connection.extra, "model": connection.model,
            "messages": [{"role": "user", "content": prompt}], "stream": False}
    if connection.temperature is not None:
        body["temperature"] = connection.temperature
    if connection.reasoning_effort:
        body["reasoning_effort"] = connection.reasoning_effort
    if schema:
        body["response_format"] = {"type": "json_schema",
                                   "json_schema": {"name": "sonuc", "strict": True, "schema": schema}}
    return _answer(_request(connection, "POST", "/chat/completions", body, timeout))
