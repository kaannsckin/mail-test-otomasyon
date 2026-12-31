"""
Havuzu listeler, dosyaya çıkarır ya da kataloğu yeniler.

  python -m pool                          # kategori özeti
  python -m pool --list ek                # bir kategorinin mesajları
  python -m pool --export klasor [ek …]   # mesajları .eml olarak yaz (Outlook/Thunderbird'de açmak için)
  python -m pool --write-catalog          # pool/katalog.csv dosyasını yenile
"""
from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

from pool.core import CATEGORIES, RISKY, SEVERITIES, Ctx, build, load_cases

CATALOG = Path(__file__).with_name("katalog.csv")
COLUMNS = ("Kod", "Kategori", "Önem", "Sınanan", "Beklenen", "Etiketler")


def catalog_rows() -> list:
    return [[c.code, CATEGORIES[c.category][1], SEVERITIES[c.severity], c.title, c.expected, " ".join(c.tags)]
            for c in load_cases()]


def write_catalog(path: Path = CATALOG) -> int:
    rows = catalog_rows()
    with open(path, "w", encoding="utf-8-sig", newline="") as f:      # BOM: Excel Türkçe harfleri doğru açsın
        writer = csv.writer(f, delimiter=";", lineterminator="\n")
        writer.writerow(COLUMNS)
        writer.writerows(rows)
    return len(rows)


def export(folder: Path, categories=(), risky: bool = False) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    count = 0
    for case in load_cases():
        if (categories and case.category not in categories) or (RISKY in case.tags and not risky):
            continue
        (folder / f"{case.code}.eml").write_bytes(build(case, Ctx(case)).raw)
        count += 1
    return count


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m pool", description="Test mesajı havuzu")
    parser.add_argument("categories", nargs="*", metavar="kategori", help=f"şunlardan biri: {', '.join(CATEGORIES)}")
    parser.add_argument("--list", action="store_true", help="mesajları tek tek yaz")
    parser.add_argument("--export", metavar="KLASOR", help="mesajları .eml dosyası olarak yaz")
    parser.add_argument("--risky", action="store_true", help="virüs/spam deneme mesajlarını da çıkar")
    parser.add_argument("--write-catalog", action="store_true", help="pool/katalog.csv dosyasını yenile")
    args = parser.parse_args()
    unknown = [c for c in args.categories if c not in CATEGORIES]
    if unknown:
        sys.exit(f"Bilinmeyen kategori: {', '.join(unknown)}. Seçenekler: {', '.join(CATEGORIES)}")
    if args.write_catalog:
        print(f"{write_catalog()} mesaj yazıldı: {CATALOG}")
    elif args.export:
        print(f"{export(Path(args.export), args.categories, args.risky)} mesaj yazıldı: {args.export}")
    elif args.list:
        for case in load_cases():
            if not args.categories or case.category in args.categories:
                print(f"{case.code:<13} {SEVERITIES[case.severity]:<7} {case.title}")
    else:
        cases = load_cases()
        for key, (_prefix, label, about) in CATEGORIES.items():
            levels = Counter(c.severity for c in cases if c.category == key)
            if levels:
                print(f"{sum(levels.values()):>5}  {label:<28} " + "  ".join(f"{SEVERITIES[s]} {levels[s]}" for s in SEVERITIES if levels[s]))
        print(f"{len(cases):>5}  toplam")


if __name__ == "__main__":
    main()
