"""Товарный чек по запросу: поиск чеков, печатная форма, касса на ПК; сумма прописью."""
from conftest import MANAGER, db_query
from core.database import record_receipt
from test_kassa import client, kassa_login  # noqa: F401  (фикстура client)
from test_stores import _web
from utils.amount_words import amount_words


def _pid(a):
    return db_query("SELECT id FROM products WHERE article_number=%s", (a,))[0]['id']


def test_amount_words():
    assert amount_words(151000) == "Сто пятьдесят одна тысяча тенге 00 тиын"
    assert amount_words(1234567) == "Один миллион двести тридцать четыре тысячи пятьсот шестьдесят семь тенге 00 тиын"
    assert amount_words(2000) == "Две тысячи тенге 00 тиын"
    assert amount_words(11) == "Одиннадцать тенге 00 тиын"


def test_receipts_search_and_print(tg):
    admin = db_query("SELECT id FROM users WHERE role='admin'")[0]['id']
    ok, r1 = record_receipt([(_pid("A100"), 151000)], admin, "Наличные")
    ok, r2 = record_receipt([(_pid("A200"), 20000)], admin, "Kaspi")
    client = _web(tg, MANAGER)
    db_query("UPDATE users SET store_id=NULL WHERE role='manager'")
    page = client.get("/receipts").text                                     # сегодня
    assert f"/receipts/{r1['receipt_id']}/print" in page and f"/receipts/{r2['receipt_id']}/print" in page
    page = client.get("/receipts", params={"q": "A200"}).text
    assert f"/receipts/{r2['receipt_id']}/print" in page and f"/receipts/{r1['receipt_id']}/print" not in page
    page = client.get("/receipts", params={"q": f"№{r1['receipt_id']}"}).text
    assert f"/receipts/{r1['receipt_id']}/print" in page
    doc = client.get(f"/receipts/{r1['receipt_id']}/print").text
    assert f"ТОВАРНЫЙ ЧЕК № {r1['receipt_id']}" in doc and "A100" in doc and "151 000" in doc
    assert "Сто пятьдесят одна тысяча тенге 00 тиын" in doc and "М.П." in doc
    assert client.get("/receipts/999999/print").status_code == 404
    # менеджер другого магазина не видит чек ЦУМа
    db_query("UPDATE users SET store_id=2 WHERE role='manager'")
    assert client.get(f"/receipts/{r1['receipt_id']}/print").status_code == 403
    assert f"/receipts/{r1['receipt_id']}/print" not in client.get("/receipts", params={"q": "A100"}).text


def test_kassa_receipt_and_journal(tg, client):  # noqa: F811
    kassa_login(tg, client)
    r = client.post("/kassa/api/sale", json={"article": "A100", "price": "150 000", "payment": "Наличные"},
                    headers={"X-Kassa": "1"}).json()
    rid = r["receipt"]["id"]
    assert "ТОВАРНЫЙ ЧЕК" in client.get(f"/kassa/receipt/{rid}").text
    journal = client.get("/kassa/api/shift", headers={"X-Kassa": "1"}).json()["journal"]
    assert journal[0]["receipt"] == rid

    # чужой чек (продажа администратора в другом магазине) кассиру не открыть
    admin = db_query("SELECT id FROM users WHERE role='admin'")[0]['id']
    from core.database import record_receipt as rr
    ok, other = rr([(_pid("A200"), 20000)], admin, "Наличные")
    db_query("UPDATE receipts SET store_id=2 WHERE id=%s", (other['receipt_id'],))
    assert client.get(f"/kassa/receipt/{other['receipt_id']}").status_code == 403
