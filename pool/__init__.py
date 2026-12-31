"""
pool — Kategorili test mesajı havuzu.

Her mesajın değişmeyen bir kodu (ör. ``YAPI-012``), önem derecesi ve beklenen
sonucu vardır. Mesajlar ham bayt olarak üretilir: bozuk olması gereken mesaj
yolda "düzeltilmeden" gider. Liste: ``pool/katalog.csv``.

    from pool import Ctx, build, load_cases
    for case in load_cases():
        message = build(case, Ctx(case))      # PoolMessage(raw, recipients, ...)

Koşmak için: ``python main.py --pool`` (bkz. pool/command.py).
"""
from pool.core import (  # noqa: F401
    CATEGORIES, RULES, SEVERITIES, Case, Ctx, PoolMessage, build, load_cases, select_cases, user_cases,
)
