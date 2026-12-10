"""Удаление ошибочно заведённого товара: только без истории, менеджер и администратор."""
from conftest import MANAGER, CASHIER, db_query, login
from core.database import record_receipt
from services import product_delete, photos
from test_stores import _web, _csrf


def _pid(article):
    return db_query("SELECT id FROM products WHERE article_number=%s", (article,))[0]['id']


def _admin():
    return db_query("SELECT id FROM users WHERE role='admin'")[0]['id']


def test_delete_only_without_history(tg, tmp_path, monkeypatch):
    from test_photos import _img
    monkeypatch.setattr(photos, "root", lambda: tmp_path)
    a300, a100 = _pid("A300"), _pid("A100")
    assert photos.add(a300, _img(), _admin())[0]
    assert (tmp_path / str(a300)).exists()
    assert record_receipt([(a100, 150000)], _admin(), "Наличные")[0]             # у A100 есть продажа
    ok, r = product_delete.delete([a300, a100], _admin())
    assert ok and r['deleted'] == ["A300"] and r['kept'] == [("A100", "есть продажи")]
    assert not db_query("SELECT id FROM products WHERE article_number='A300'")
    assert not db_query("SELECT id FROM product_photos WHERE product_id=%s", (a300,))
    assert not (tmp_path / str(a300)).exists()
    log = db_query("SELECT article_number, data FROM product_deletions")[0]
    assert log['article_number'] == "A300" and '"model"' in log['data']
    ok, msg = product_delete.delete([a100], _admin())
    assert not ok and "есть продажи" in msg and "остаток 0" in msg


def test_delete_web(tg):
    client = _web(tg, MANAGER)
    a300, a200 = _pid("A300"), _pid("A200")
    csrf = _csrf(client, f"/products/{a300}")
    assert "🗑 Удалить товар" in client.get(f"/products/{a300}").text
    r = client.post(f"/products/{a300}/delete", data={"csrf": csrf})
    assert "Удалено товаров: 1 (A300)" in r.text
    r = client.post("/products/delete", data={"csrf": csrf, "ids": f"{a200}"})
    assert "Удалено товаров: 1 (A200)" in r.text
    assert client.post("/products/delete", data={"ids": f"{_pid('A100')}"}).status_code in (400, 403)   # без CSRF
    assert db_query("SELECT COUNT(*) AS n FROM products")[0]['n'] == 1
    # кассир в веб-админку не попадает
    login(tg, CASHIER)
    from fastapi.testclient import TestClient
    from web.app import app
    assert TestClient(app).post(f"/products/{_pid('A100')}/delete", data={"csrf": "x"},
                                follow_redirects=False).status_code in (303, 401, 403)
    assert db_query("SELECT COUNT(*) AS n FROM products")[0]['n'] == 1


def test_duplicate_article_and_buyback(tg):
    admin = _admin()
    a100 = _pid("A100")
    db_query("""INSERT INTO trade_ins (old_item_description, old_metal_type, old_weight, old_item_value, new_product_article,
                new_sale_price, price_difference, user_id, trade_in_date) VALUES ('к', 'золото', 1, 1, 'A100', 1, 0, %s, NOW())""",
             (admin,))
    db_query("""INSERT INTO products (article_number, model, product_type, metal_type, weight, price, min_price,
                arrival_date, quantity, store_id) SELECT article_number, model, product_type, metal_type, weight, price,
                min_price, arrival_date, 1, store_id FROM products WHERE id=%s""", (a100,))
    dup = db_query("SELECT MAX(id) AS id FROM products WHERE article_number='A100'")[0]['id']
    ok, r = product_delete.delete([dup], admin)                             # дубль без истории — удаляется
    assert ok and r['deleted'] == ["A100"]
    ok, msg = product_delete.delete([a100], admin)                         # оригинал с Trade-In — нет
    assert not ok and "Trade-In" in msg
    assert product_delete.delete([999999], admin) == (False, "Товары не найдены — возможно, уже удалены.")
