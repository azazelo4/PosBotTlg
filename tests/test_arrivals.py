"""Отчёт «Приход товара»: новые товары по дате поступления, скупка, Trade-In; Excel."""
import io
from datetime import timedelta

import openpyxl

from conftest import MANAGER, db_query
from services import arrivals
from test_stores import _web
from utils.common import today


def test_arrivals_report(tg):
    d = today()
    db_query("UPDATE products SET arrival_date=%s", (d - timedelta(days=30),))
    db_query("UPDATE products SET arrival_date=%s, fineness='585' WHERE article_number IN ('A100','A200')", (d,))
    admin = db_query("SELECT id FROM users WHERE role='admin'")[0]['id']
    db_query("""INSERT INTO buybacks (description, metal_type, weight, buyback_price, payment_type, user_id, store_id,
                buyback_date) VALUES ('цепь лом', 'золото', 5.5, 120000, 'Наличные', %s, 1, %s)""",
             (admin, f"{d} 12:00:00"))                                            # дата теста, не NOW() базы
    r = arrivals.report(d, d)
    assert r['count'] == 2 and {p['article_number'] for p in r['items']} == {"A100", "A200"}
    assert len(r['buybacks']) == 1 and int(r['buybacks_total']) == 120000
    only_cum = arrivals.report(d, d, store_id=1)
    assert [p['article_number'] for p in only_cum['items']] == ["A100"] and len(only_cum['buybacks']) == 1
    total = db_query("SELECT COUNT(*) AS n FROM products")[0]['n']
    month = arrivals.report(d - timedelta(days=31), d)
    assert month['count'] == total and len(month['by_day']) == 2
    # себестоимость 0 — указана; пустой текст в Excel — без апострофа
    db_query("UPDATE products SET cost_price=0 WHERE article_number='A100'")
    assert arrivals.report(d, d)['with_cost'] == 1
    assert arrivals._txt("") == "" and arrivals._txt("=1+1") == "'=1+1"

    client = _web(tg, MANAGER)
    page = client.get("/arrivals").text
    assert "Приход товара" in page and "A100" in page and "цепь лом" in page and "A300" not in page
    x = client.get(f"/arrivals.xlsx?start={d}&end={d}")
    wb = openpyxl.load_workbook(io.BytesIO(x.content))
    assert wb.sheetnames == ["Сводка", "Новые товары", "Скупка", "Trade-In принято"]
    assert wb["Новые товары"].max_row == 3 and wb["Скупка"].max_row == 2
