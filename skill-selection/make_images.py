#!/usr/bin/env python3
"""Renders the photos of documents that cases of `cases.jsonl` attach (fictional people, companies and numbers only)
into `images/`, with headless Chrome: make_images.py CHROME"""
import subprocess
import sys
import tempfile
from pathlib import Path

CSS = """body{margin:0;background:#6b5d4f}
.p{position:absolute;left:34px;top:26px;width:520px;padding:26px 30px;background:#fbfaf5;color:#222;
font:15px/1.45 'DejaVu Sans',sans-serif;transform:rotate(-1.2deg);box-shadow:0 4px 14px #0008}
h1{font-size:19px;margin:0 0 12px}p{margin:9px 0}table{width:100%;font-size:15px}td{padding:3px 0}td+td{text-align:right}"""
PAGES = {
    "insurance-policy": """<h1>СТРАХОВОЙ ПОЛИС № 0417-3321</h1><p>ООО «Тихая гавань Страхование»</p>
<table><tr><td>Страхователь</td><td>Нина Орешкина</td></tr><tr><td>Объект</td><td>квартира</td></tr>
<tr><td>Страховая сумма</td><td>1 500 000 ₽</td></tr><tr><td>Срок действия</td><td>с 15.03.2026 по 14.03.2027</td></tr></table>
<p>Для продления обратитесь к страховщику не позднее 28.02.2027.</p>""",
    "lease": """<h1>RESIDENTIAL LEASE, page 1</h1><p>Landlord: Martin Example. Tenant: Nina Oreshkina.</p>
<p>1. Rent: 640 euros, due on the 5th of each month.</p><p>2. The tenant keeps the flat clean, pays for electricity and
water, and reports any damage within 3 days.</p><p>3. No subletting without the landlord's written consent.</p>
<p>4. Either party may end the lease with 60 days' written notice.</p>""",
    "repair-receipt": """<h1>КВИТАНЦИЯ. Взнос на капитальный ремонт</h1><p>Фонд «Новый фасад»</p>
<table><tr><td>Лицевой счёт</td><td>000-112-58</td></tr><tr><td>Период</td><td>декабрь 2026</td></tr>
<tr><td>Площадь</td><td>54,0 м²</td></tr><tr><td><b>К оплате</b></td><td><b>783,00 ₽</b></td></tr>
<tr><td>Оплатить до</td><td>20.01.2027</td></tr></table>""",
    "warranty-card": """<h1>WARRANTY CARD</h1><table><tr><td>Product</td><td>Washing machine Lavella W7</td></tr>
<tr><td>Serial number</td><td>LV7-000482</td></tr><tr><td>Date of purchase</td><td>12 November 2026</td></tr>
<tr><td>Warranty</td><td>24 months</td></tr><tr><td>Shop</td><td>Example Appliances</td></tr></table>
<p>Keep this card together with the receipt.</p>""",
    "tax-letter": """<h1>НАЛОГОВАЯ ИНСПЕКЦИЯ № 00</h1><p>Требование № 15-07/204 от 21.12.2026</p>
<p>Уважаемая Нина Орешкина!</p><p>Просим представить пояснения к декларации за 2025 год: не подтверждён вычет на
лечение в размере 38 000 ₽.</p><p>Копии договора с клиникой и чеков направьте в инспекцию в течение 10 рабочих дней,
<b>до 22.01.2027</b>.</p>""",
    "parking-fine": """<h1>PARKING FINE</h1><p>Exampleton Town Council</p><table><tr><td>Notice number</td><td>EX-20419</td></tr>
<tr><td>Vehicle</td><td>AB 000 CD</td></tr><tr><td>Date of offence</td><td>28 December 2026, 14:35</td></tr>
<tr><td>Place</td><td>Mill Lane, no valid ticket</td></tr><tr><td><b>Amount</b></td><td><b>45.00 euros</b></td></tr>
<tr><td><b>Pay by</b></td><td><b>25 January 2027</b></td></tr></table><p>Paid by 11 January 2027: 22.50 euros.</p>""",
}


def main() -> None:
    images = Path(__file__).resolve().parent / "images"
    images.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        for name, body in PAGES.items():
            page = Path(tmp) / f"{name}.html"
            page.write_text(f"<!doctype html><meta charset='utf-8'><style>{CSS}</style><div class='p'>{body}</div>", "utf-8")
            subprocess.run([sys.argv[1], "--headless", "--no-sandbox", "--hide-scrollbars", "--window-size=650,400",
                            f"--user-data-dir={tmp}/profile", f"--screenshot={images / name}.png", page.as_uri()],
                           check=True, capture_output=True)


if __name__ == "__main__":
    main()
