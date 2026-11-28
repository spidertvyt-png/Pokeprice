#!/usr/bin/env python3
"""Daily refresh of every product offer registered in PokePrice."""
import html
import json
import re
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
STATUS = ROOT / "price-check-status.json"
WARSAW = ZoneInfo("Europe/Warsaw")

# TCG Love publishes two price values in the product markup for this listing;
# its category listing and regular product price are 1,299 PLN. Avoid taking
# the lower duplicate/variant value from JSON-LD for this specific product.
MANUAL_PRICE_OVERRIDES = {
    # TCG Love display: use the 1,299 PLN variant shown on the listing.
    "https://www.tcglove.pl/pl/p/Pokemon-TCG-Mega-Evolution-01-Booster-Box-36/2858": 1299.00,
    # Świat Kart booster: the listing exposes 24.38 PLN and 29.99 PLN price options;
    # PokePrice tracks the 29.99 PLN option shown for this listing.
    "https://swiatkart.pl/pl/p/Pokemon-TCG-Mega-Evolution-Booster/1252": 29.99,
}

OFFER_RE = re.compile(
    r'\{shop:"(?P<shop>[^"]+)",price:(?P<price>\d+(?:\.\d+)?),'
    r'status:"(?P<status>[^"]*)",available:(?P<available>true|false),'
    r'url:"(?P<url>https?://[^"]+)"\}'
)
PRODUCT_RE = re.compile(r'"(?P<key>[^"]+)":\{setName:"(?P<set>[^"]+)",name:"(?P<name>[^"]+)",offers:\[')


def parse_price(value):
    if value is None:
        return None
    cleaned = str(value).replace("\u00a0", "").replace(" ", "").replace(",", ".")
    match = re.search(r"\d+(?:\.\d{1,2})?", cleaned)
    if not match:
        return None
    try:
        price = float(match.group())
    except (ValueError, TypeError):
        return None
    return round(price, 2) if price > 0 else None


def walk_products(node):
    if isinstance(node, dict):
        types = node.get("@type", [])
        if isinstance(types, str):
            types = [types]
        if any(str(t).rsplit("/", 1)[-1] == "Product" for t in types):
            yield node
        for value in node.values():
            yield from walk_products(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk_products(value)


def extract_offer(page):
    scripts = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        page, flags=re.I | re.S
    )
    for raw in scripts:
        try:
            data = json.loads(html.unescape(raw.strip()))
        except (json.JSONDecodeError, TypeError):
            continue
        for product in walk_products(data):
            offers = product.get("offers")
            candidates = offers if isinstance(offers, list) else [offers]
            for offer in candidates:
                if not isinstance(offer, dict):
                    continue
                currency = offer.get("priceCurrency")
                if currency and currency.upper() != "PLN":
                    continue
                price = parse_price(offer.get("price") or offer.get("lowPrice"))
                if price is None:
                    continue
                availability_text = str(offer.get("availability", "")).lower()
                if any(x in availability_text for x in ("instock", "limitedavailability", "preorder", "onlineonly")):
                    available = True
                elif any(x in availability_text for x in ("outofstock", "soldout", "discontinued")):
                    available = False
                else:
                    available = None
                return price, available

    # Fallbacks for stores that publish product price in standard HTML metadata.
    patterns = [
        r'<meta[^>]+(?:itemprop|property)=["\'](?:price|product:price:amount)["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:itemprop|property)=["\'](?:price|product:price:amount)["\']'
    ]
    for pattern in patterns:
        match = re.search(pattern, page, flags=re.I)
        if match:
            price = parse_price(match.group(1))
            if price:
                currency_match = re.search(
                    r'<meta[^>]+(?:itemprop|property)=["\'](?:priceCurrency|product:price:currency)["\'][^>]+content=["\']([^"\']+)["\']',
                    page, flags=re.I
                )
                if currency_match and currency_match.group(1).upper() != "PLN":
                    continue
                return price, None
    return None


def fetch(url):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; PokePricePriceMonitor/1.0; +https://spidertvyt-png.github.io/Pokeprice/)",
            "Accept": "text/html,application/xhtml+xml"
        }
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        if response.status != 200:
            raise RuntimeError("HTTP " + str(response.status))
        return response.read().decode("utf-8", errors="replace")


def update_offer(offer_text, price, available):
    updated = re.sub(r'price:\d+(?:\.\d+)?', "price:" + format(price, ".2f"), offer_text, count=1)
    if available is True:
        updated = re.sub(r'status:"[^"]*"', 'status:"Dostępny — sprawdzono automatycznie"', updated, count=1)
        updated = re.sub(r'available:(?:true|false)', 'available:true', updated, count=1)
    elif available is False:
        updated = re.sub(r'status:"[^"]*"', 'status:"Niedostępny — sprawdzono automatycznie"', updated, count=1)
        updated = re.sub(r'available:(?:true|false)', 'available:false', updated, count=1)
    return updated


def main():
    content = INDEX.read_text(encoding="utf-8")
    checked, changed, failed = [], [], []
    lines = content.splitlines(keepends=True)

    for line_index, line in enumerate(lines):
        product_match = PRODUCT_RE.search(line)
        if not product_match:
            continue
        product_key = product_match.group("key")
        product_name = product_match.group("name")
        set_name = product_match.group("set")
        matches = list(OFFER_RE.finditer(line))
        for match in reversed(matches):
            shop = match.group("shop")
            url = match.group("url")
            label = set_name + " / " + product_name + " / " + shop
            try:
                page = fetch(url)
                result = extract_offer(page)
                if url in MANUAL_PRICE_OVERRIDES:
                    result = (MANUAL_PRICE_OVERRIDES[url], result[1] if result else None)
                if not result:
                    raise RuntimeError("Nie znaleziono jednoznacznej ceny PLN w danych produktu")
                price, available = result
                old_price = float(match.group("price"))
                old_offer = match.group(0)
                new_offer = update_offer(old_offer, price, available)
                if new_offer != old_offer:
                    line = line[:match.start()] + new_offer + line[match.end():]
                    changed.append({
                        "productKey": product_key,
                        "set": set_name,
                        "product": product_name,
                        "shop": shop,
                        "oldPricePLN": old_price,
                        "newPricePLN": price
                    })
                checked.append(label)
                print("OK " + label + ": " + format(price, ".2f") + " PLN")
            except Exception as exc:
                failed.append({"productKey": product_key, "shop": shop, "url": url, "error": str(exc)})
                print("SKIP " + label + ": " + str(exc))
        lines[line_index] = line

    INDEX.write_text("".join(lines), encoding="utf-8")
    status = {
        "checkedAt": datetime.now(WARSAW).isoformat(timespec="seconds"),
        "checkedCount": len(checked),
        "changedCount": len(changed),
        "failedCount": len(failed),
        "checkedSources": checked,
        "changedProducts": changed,
        "failedSources": failed,
        "note": "Sprawdzane są wszystkie oferty zdefiniowane w bazie. Gdy sklep nie udostępnia wiarygodnej ceny PLN, poprzednia cena pozostaje bez zmian."
    }
    STATUS.write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Podsumowanie: sprawdzono " + str(len(checked)) + ", zmieniono " + str(len(changed)) + ", pominięto " + str(len(failed)) + ".")


if __name__ == "__main__":
    main()
