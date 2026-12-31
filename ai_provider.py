"""ai_provider.py — Config'de hangi yapay zekânın seçili olduğu (none | local | claude | gemini)."""
import logging
import os

logger = logging.getLogger(__name__)

PROVIDER_LABELS = {"none": "Yapay zekâ yok", "local": "Yerel yapay zekâ", "claude": "Claude", "gemini": "Gemini"}
SECTIONS = {"local": "local_ai", "claude": "anthropic", "gemini": "gemini"}       # sağlayıcı → config bölümü
AI_FAILURE = "Yapay zekâ yorumu"          # yorum alınamadığında kontrolün adı (karar değil, arıza)
_ALIASES = {"anthropic": "claude", "google": "gemini", "yerel": "local", "openai": "local", "ollama": "local",
            "lmstudio": "local", "vllm": "local", "yok": "none", "off": "none", "kapali": "none", "kapalı": "none",
            "false": "none"}


def section_of(config: dict, provider: str) -> dict:
    """Sağlayıcının ayar bölümü; yoksa ya da bozuksa boş."""
    section = config.get(SECTIONS.get(provider, ""))
    return section if isinstance(section, dict) else {}


def provider_of(config: dict) -> str:
    """Seçili sağlayıcı. Hiç seçilmemişse Claude anahtarı varsa claude, yoksa none."""
    analysis = config.get("analysis")
    raw = analysis.get("provider") if isinstance(analysis, dict) else None
    name = "" if raw is None else str(raw).strip().lower()          # YAML'da 'off' ve 'no' False olur
    if not name:
        has_key = section_of(config, "claude").get("api_key") or os.environ.get("ANTHROPIC_API_KEY")
        return "claude" if has_key else "none"
    name = _ALIASES.get(name, name)
    if name not in PROVIDER_LABELS:
        logger.warning(f"analysis.provider '{name}' bilinmiyor (none | local | claude | gemini): "
                       "yapay zekâ kullanılmayacak.")
        return "none"
    return name
