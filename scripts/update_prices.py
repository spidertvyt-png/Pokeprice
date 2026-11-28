#!/usr/bin/env python3
"""Refresh selected Polish Pokemon TCG sealed-product prices from public Product JSON-LD."""
import html
import json
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
CONFIG = ROOT / "price_sources.json"
STATUS = ROOT / "price-check-status.json"
WARSAW = ZoneInfo("Europe/Warsaw")


def walk_products(node):
    if isinstance(node, dict):
        types = node.get("@type", [])
        if isinstance(types, str):
            types = [types]
        if any(str(t).rsplit("/", 1)[-1] == "Product" for t in types) and "offers" in node:
            yield node
        for value in node.values():
            yield from walk_products(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk_products(value)


def parse_price(value):
    if value is None:
        return None
    cleaned = str(value).replace("\u00a0", "").replace(" ", "").replace(",", ".")
    match = re.search(r"\d+(?:\.\d{1,2})?", cleaned)
    if not match:
        return None
    try:
        price = float(match.group())
    except ValueError:
        return None
    return round(price, 2) if price > 0 else None


def extract_offer(page):
    scripts = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        page, flags=re.I | re.S
    )
    candidates = []
    for raw in scripts:
        try:
            data = json.loads(html.unescape(raw.strip()))
        except (json.JSONDecodeError, TypeError):
            continue
        candidates.extend(walk_products(data))

    for product in candidates:
        offers = product.get("offers")
        if isinstance(offers, list):
            offers = [o for o in offers if isinstance(o, dict)]
            if not offers:
                continue
            priced = [(parse_price(o.get("price") or o.get("lowPrice")), o) for o in offers]
            priced = [(p, o) for p, o in priced if p is not None and (not o.get("priceCurrency") or o.get("priceCurrency") == "PLN")]
            if not priced:
                continue
            # For variant listings, use the lowest published PLN offer.
            price, offer = min(priced, key=lambda item: item[0])
        elif isinstance(offers, dict):
            currency = offers.get("priceCurrency")
            if currency and currency != "PLN":
                continue
            price = parse_price(offers.get("price") or offers.get("lowPrice"))
            offer = offers
        else:
            continue
        if price is None:
            continue
        availability = str(offer.get("availability", "")).lower()
        if any(x in availability for x in ("instock", "limitedavailability", "preorder", "onlineonly")):
            available = True
        elif any(x in availability for x in ("outofstock", "soldout", "discontinued")):
            available = False
        else:
            available = None
        return price, available
    return None


def update_offer_line(content, source, price, available):
    key = source["key"]
    lines = content.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if not re.search(r'"' + re.escape(key) + r'"'"'"\s*:', line):
            continue
        url_token = 'url:"' + source["url"] + '"'
        position = line.find(url_token)
        if position < 0:
            continue
        start = line.rfind("{shop:", 0, position)
        end = line.find("}", position)
        if start < 0 or end < 0:
            continue
        offer = line[start:end + 1]
        offer = re.sub(r'price:\\s*\d+(?:\.\d+)?', f'price:{price:.2f}', offer, count=1)
        if available is True:
            status = "Dostępny — sprawdzono automatycznie"
            offer = re.sub(r'status:"[^"]*"', f'status:"{status}"', offer, count=1)
            offer = re.sub(r'available:(?:true|false)', 'available:true', offer, count=1)
        elif available is False:
            status = "Niedostępny — sprawdzono automatycznie"
            offer = re.sub(r'status:"[^"]*"', f'status:"{status}"', offer, count=1)
            offer = re.sub(r'available:(?:true|false)', 'available:false', offer, count=1)
        lines[index] = line[:start] + offer + line[end + 1:]
        return "".join(lines), True
    return content, False


def fetch(url):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "PokePricePriceMonitor/1.0 (+https://spidertvyt-png.github.io/Pokeprice/)",
            "Accept": "text/html,application/xhtml+xml"
        }
    )
    with urllib.request.urlopen(request, timeout=25) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        return response.read().decode("utf-8", errors="replace")


def main():
    content = INDEX.read_text(encoding="utf-8")
    sources = json.loads(CONFIG.read_text(encoding="utf-8"))
    checked, changed, failed = [], [], []
    for source in sources:
        label = f'{source["shop"]} / {source["key"]}'
        try:
            page = fetch(source["url"])
            result = extract_offer(page)
            if not result:
                raise RuntimeError("Brak jednoznacznej ceny PLN w danych Product JSON-LD; pomijam bez zgadywania")
            price, available = result
            new_content, updated = update_offer_line(content, source, price, available)
            if not updated:
                raise RuntimeError("Nie znaleziono przypisanej oferty w index.html")
            if new_content != content:
                content = new_content
                changed.append({"key": source["key"], "shop": source["shop"], "pricePLN": price})
            checked.append(label)
            print(f"OK {label}: {price:.2f} PLN; availability={available}")
        except Exception as exc:
            failed.append({"source": label, "error": str(exc)})
            print(f"SKIP {label}: {exc}")

    INDEX.write_text(content, encoding="utf-8")
    status = {
        "checkedAt": datetime.now(WARSAW).isoformat(timespec="seconds"),
        "checkedSources": checked,
        "changedProducts": changed,
        "failedSources": failed,
        "note": "Ceny są zmieniane wyłącznie po odczytaniu jednoznacznej ceny PLN z publicznych danych Product JSON-LD."
    }
    STATUS.write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Podsumowanie: sprawdzono {len(checked)}, zmieniono {len(changed)}, pominięto {len(failed)}.")
    # Do not fail the whole run because one shop blocks requests or omits structured data.
    if not checked:
        print("UWAGA: żadne źródło nie zwróciło danych do aktualizacji.", file=sys.stderr)


if __name__ == "__main__":
    main()
