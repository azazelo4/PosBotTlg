"""Инвентаризация: в магазине сканируют все изделия на витрине и в сейфе (старые ценники, новые ценники, коды
маркировки или артикул вручную). Каждый скан сразу сохраняется — сеанс можно продолжить с другого устройства
или после перерыва. Итог: найденные изделия получают остаток 1 и этот магазин (так исправляются перевезённые),
ненайденные изделия магазина — остаток 0.

Изделие, проданное уже после того, как его отсканировали, при применении остаток не получает. Товар, заведённый
в базу уже после начала инвентаризации (приход во время ревизии), без скана не обнуляется — он показан отдельно.
"""
import json
import logging

from core.database import (with_connection, with_transaction, BusinessError, get_product_by_article, find_by_mark_code,
                           own_store)
from utils import mark_codes
from utils.common import now

logger = logging.getLogger(__name__)

MAX_CODE = 128
LIST_LIMIT = 300


def can_use_store(user, store_id):
    """Менеджер, закреплённый за магазином, проводит инвентаризацию только своего магазина."""
    store = own_store(user)
    return store is None or store == store_id


@with_transaction
def start(cursor, store_id, user_id):
    """Открыть инвентаризацию магазина. Если уже идёт — вернуть её (сканируют вместе). (True, id)."""
    cursor.execute("SELECT id FROM stores WHERE id = %s", (store_id,))
    if not cursor.fetchone():
        raise BusinessError("Выберите магазин.")
    cursor.execute("SELECT id FROM inventories WHERE store_id = %s AND status = 'open' ORDER BY id LIMIT 1 FOR UPDATE",
                   (store_id,))
    row = cursor.fetchone()
    if row:
        return True, row['id']
    cursor.execute("SELECT COALESCE(MAX(id), 0) AS id FROM products")
    last_product = cursor.fetchone()['id']
    cursor.execute("""INSERT INTO inventories (store_id, user_id, status, started_at, last_product_id)
                      VALUES (%s, %s, 'open', %s, %s)""", (store_id, user_id, now(), last_product))
    logger.info("Инвентаризация #%s магазина %s начата пользователем %s", cursor.lastrowid, store_id, user_id)
    return True, cursor.lastrowid


@with_connection
def get(cursor, inventory_id):
    cursor.execute("""SELECT i.*, st.name AS store, u.name AS user_name, f.name AS finished_name,
                             (SELECT COUNT(*) FROM inventory_scans s WHERE s.inventory_id = i.id
                                                                        AND s.product_id IS NOT NULL) AS found,
                             (SELECT COUNT(*) FROM inventory_scans s WHERE s.inventory_id = i.id
                                                                        AND s.product_id IS NULL) AS unknown
                      FROM inventories i LEFT JOIN stores st ON st.id = i.store_id
                      LEFT JOIN users u ON u.id = i.user_id LEFT JOIN users f ON f.id = i.finished_by
                      WHERE i.id = %s""", (inventory_id,))
    row = cursor.fetchone()
    if row and row.get('result'):
        row['result'] = json.loads(row['result'])
    return row


@with_connection
def recent(cursor, store_id=None, limit=20):
    cursor.execute("""SELECT i.id, i.status, i.started_at, i.finished_at, st.name AS store, u.name AS user_name,
                             (SELECT COUNT(*) FROM inventory_scans s WHERE s.inventory_id = i.id
                                                                        AND s.product_id IS NOT NULL) AS found
                      FROM inventories i LEFT JOIN stores st ON st.id = i.store_id LEFT JOIN users u ON u.id = i.user_id
                      WHERE %s IS NULL OR i.store_id = %s
                      ORDER BY i.status = 'open' DESC, i.id DESC LIMIT %s""", (store_id, store_id, limit))
    return cursor.fetchall()


def _resolve(code):
    """Код со скана → товар или None. Код маркировки, артикул, «#id» с ценника, штрихкод старого ценника."""
    if mark_codes.looks_like_code(code):
        found = find_by_mark_code(code)
        if found:
            return found['product']
    product = get_product_by_article(code)
    if not product and code.isdigit() and code.lstrip("0") and code.lstrip("0") != code:
        product = get_product_by_article(code.lstrip("0"))          # EAN, дополненный нулями слева
    return product


def _item(product):
    details = " · ".join(str(x) for x in (
        f"{product['weight']:g} г" if product.get('weight') else None,
        f"р. {product['size']}" if product.get('size') else None) if x)
    return {"id": product['id'], "article": product['article_number'],
            "model": product.get('model') or product.get('product_type') or '',
            "details": details, "store": product.get('Store'), "store_id": product.get('store_id')}


@with_transaction
def scan(cursor, inventory_id, raw_code, user_id):
    """Скан одного кода. (True, {'status': found|again|unknown, 'other_store': bool, 'item': {...}, 'found', 'unknown'})."""
    code = "".join(str(raw_code or "").split())[:MAX_CODE]
    if not code:
        raise BusinessError("Пустой код.")
    cursor.execute("SELECT id, store_id, status FROM inventories WHERE id = %s FOR UPDATE", (inventory_id,))
    inv = cursor.fetchone()
    if not inv or inv['status'] != 'open':
        raise BusinessError("Инвентаризация уже завершена — начните новую.")
    product = _resolve(code)
    moment = now()
    scan_id = None
    if product:
        cursor.execute("SELECT id FROM inventory_scans WHERE inventory_id = %s AND product_id = %s",
                       (inventory_id, product['id']))
        status = 'again' if cursor.fetchone() else 'found'
        if status == 'found':
            cursor.execute("""INSERT INTO inventory_scans (inventory_id, product_id, code, user_id, scanned_at)
                              VALUES (%s, %s, %s, %s, %s)""", (inventory_id, product['id'], code, user_id, moment))
            scan_id = cursor.lastrowid
        item = _item(product)
        cursor.execute("SELECT COUNT(*) AS n FROM product_photos WHERE product_id = %s", (product['id'],))
        item['photos'] = cursor.fetchone()['n']
        other = bool(product.get('store_id')) and product['store_id'] != inv['store_id']
    else:
        status, other = 'unknown', False
        item = {"code": mark_codes.short(code) if mark_codes.looks_like_code(code) else code}
        cursor.execute("""INSERT INTO inventory_scans (inventory_id, product_id, code, user_id, scanned_at)
                          VALUES (%s, NULL, %s, %s, %s)""", (inventory_id, code, user_id, moment))
        scan_id = cursor.lastrowid
    cursor.execute("SELECT SUM(product_id IS NOT NULL) AS found, SUM(product_id IS NULL) AS unknown "
                   "FROM inventory_scans WHERE inventory_id = %s", (inventory_id,))
    counts = cursor.fetchone()
    return True, {"status": status, "other_store": other, "item": item, "scan_id": scan_id,
                  "found": int(counts['found'] or 0), "unknown": int(counts['unknown'] or 0)}


@with_transaction
def unscan(cursor, inventory_id, scan_id, user_id=None):
    """Убрать ошибочный скан (не то изделие, чужая витрина). С user_id — только свой скан (продавец)."""
    cursor.execute("SELECT status FROM inventories WHERE id = %s FOR UPDATE", (inventory_id,))
    inv = cursor.fetchone()
    if not inv or inv['status'] != 'open':
        raise BusinessError("Инвентаризация уже завершена.")
    cursor.execute("DELETE FROM inventory_scans WHERE id = %s AND inventory_id = %s AND (%s IS NULL OR user_id = %s)",
                   (scan_id, inventory_id, user_id, user_id))
    removed = cursor.rowcount
    cursor.execute("SELECT SUM(product_id IS NOT NULL) AS found, SUM(product_id IS NULL) AS unknown "
                   "FROM inventory_scans WHERE inventory_id = %s", (inventory_id,))
    counts = cursor.fetchone()
    return True, {"removed": removed, "found": int(counts['found'] or 0), "unknown": int(counts['unknown'] or 0)}


@with_connection
def photo_allowed(cursor, inventory_id, product_id):
    """Фото во время инвентаризации — только к изделию, отсканированному в этой (открытой) инвентаризации."""
    cursor.execute("""SELECT 1 FROM inventory_scans s JOIN inventories i ON i.id = s.inventory_id
                      WHERE s.inventory_id = %s AND s.product_id = %s AND i.status = 'open' LIMIT 1""",
                   (inventory_id, product_id))
    return cursor.fetchone() is not None


@with_connection
def open_list(cursor, store_id=None):
    """Открытые инвентаризации (одного магазина или всех) — к ним присоединяются продавцы."""
    cursor.execute("""SELECT i.id, i.store_id, st.name AS store FROM inventories i LEFT JOIN stores st ON st.id = i.store_id
                      WHERE i.status = 'open' AND (%s IS NULL OR i.store_id = %s) ORDER BY i.id""", (store_id, store_id))
    return cursor.fetchall()


def joinable(user, store_id=None):
    """Открытые инвентаризации, в которые сотрудник может сканировать: своего магазина (закреплён) или выбранного
    на кассе; незакреплённый без выбора — все."""
    own = own_store(user)
    rows = open_list(own or store_id) or []
    return [r for r in rows if not own or r['store_id'] == own]


@with_connection
def pending_invites(cursor):
    """Начатые инвентаризации, о которых ещё не сообщили продавцам магазина: [{id, store, staff: [chat_id…]}]."""
    cursor.execute("""SELECT i.id, i.store_id, i.user_id, st.name AS store FROM inventories i
                      LEFT JOIN stores st ON st.id = i.store_id WHERE i.status = 'open' AND i.notified = 0""")
    rows = cursor.fetchall()
    for r in rows:
        cursor.execute("""SELECT chat_id FROM users WHERE is_active = 1 AND role IN ('cashier', 'manager') AND chat_id > 0
                          AND (store_id = %s OR store_id IS NULL) AND id != %s""", (r['store_id'], r['user_id']))
        r['staff'] = [u['chat_id'] for u in cursor.fetchall()]
    return rows


@with_transaction
def mark_notified(cursor, inventory_id):
    cursor.execute("UPDATE inventories SET notified = 1 WHERE id = %s", (inventory_id,))
    return True, None


@with_connection
def scans(cursor, inventory_id, limit=30, user_id=None):
    cursor.execute("""SELECT s.id, s.code, s.scanned_at, s.product_id, p.article_number, p.model, p.weight, p.size,
                             p.store_id, st.name AS store, u.name AS user_name,
                             (SELECT COUNT(*) FROM product_photos ph WHERE ph.product_id = s.product_id) AS photos
                      FROM inventory_scans s LEFT JOIN products p ON p.id = s.product_id
                      LEFT JOIN stores st ON st.id = p.store_id LEFT JOIN users u ON u.id = s.user_id
                      WHERE s.inventory_id = %s AND (%s IS NULL OR s.user_id = %s)
                      ORDER BY s.id DESC LIMIT %s""", (inventory_id, user_id, user_id, limit))
    return cursor.fetchall()


MARKS = {
    'checked': "проверено",
    'added': "выявлено при инвентаризации",
    'moved': "перемещено при инвентаризации",
    'missing': "не найдено — остаток 0, требует уточнения",
    'resolved': "уточнено после инвентаризации",
}


def suggest_new(code):
    """Неизвестный код → поля нового товара: длинный цифровой код — штрихкод старого ценника, иначе артикул."""
    if code.isdigit() and len(code) >= 8:
        return {"barcode": code}
    return {"article_number": code}


def _classify(row, store):
    """Найденное изделие → (метка, примечание, новый остаток)."""
    qty, sold = row['quantity'] or 0, int(row['sold_after'] or 0)
    if row['store_id'] != store:
        mark, note = 'moved', f"из «{row['store'] or 'без магазина'}»" + (f", было {qty} шт." if qty != 1 else "")
    elif qty < 1:
        mark, note = 'added', "по базе было 0"
    else:
        mark, note = 'checked', (f"по базе было {qty} шт." if qty != 1 else "")
    if row.get('sold_before_info'):
        note = "; ".join(x for x in (note, "числится проданным " + row['sold_before_info']) if x)
    if sold:
        note = "; ".join(x for x in (note, "продано после скана") if x)
    return mark, note, max(0, 1 - sold)


_FOUND_SQL = """SELECT p.id, p.article_number, p.model, p.weight, p.size, p.quantity, p.store_id, st.name AS store,
                       (SELECT COUNT(*) FROM sales sa LEFT JOIN returns r ON r.original_sale_id = sa.id
                        WHERE sa.product_id = p.id AND sa.sale_date >= s.scanned_at AND r.id IS NULL) AS sold_after,
                       (SELECT sa.id FROM sales sa LEFT JOIN returns r ON r.original_sale_id = sa.id
                        WHERE sa.product_id = p.id AND sa.sale_date < s.scanned_at AND r.id IS NULL
                        ORDER BY sa.sale_date DESC, sa.id DESC LIMIT 1) AS sold_before
                FROM inventory_scans s JOIN products p ON p.id = s.product_id
                LEFT JOIN stores st ON st.id = p.store_id
                WHERE s.inventory_id = %s ORDER BY p.article_number"""
# не отсканированные товары магазина с остатком; {new} — заведены до начала (обнулятся) или после (приход во время
# ревизии: не трогаем). last_product_id NULL — инвентаризация начата до этой доработки: все считаются старыми.
_UNSCANNED_SQL = """SELECT p.id, p.article_number, p.model, p.weight, p.size, p.quantity, p.arrival_date FROM products p
                    WHERE p.store_id = %s AND p.quantity > 0 AND {new}
                      AND NOT EXISTS (SELECT 1 FROM inventory_scans s WHERE s.inventory_id = %s AND s.product_id = p.id)
                    ORDER BY p.article_number"""
_MISSING_SQL = _UNSCANNED_SQL.format(new="(%s IS NULL OR p.id <= %s)")
_ARRIVED_SQL = _UNSCANNED_SQL.format(new="p.id > %s")


def _unscanned(cursor, inv):
    """(ненайденные — будут обнулены, пришедшие во время ревизии — остаются как есть)."""
    last = inv.get('last_product_id')
    cursor.execute(_MISSING_SQL, (inv['store_id'], last, last, inv['id']))
    missing = cursor.fetchall()
    arrived = []
    if last is not None:
        cursor.execute(_ARRIVED_SQL, (inv['store_id'], last, inv['id']))
        arrived = cursor.fetchall()
    return missing, arrived


def _attach_sold(cursor, rows):
    """Найденные изделия, которые по базе проданы (остаток 0, продажа без возврата до скана): данные продажи."""
    flagged = [r for r in rows if r.get('sold_before') and (r['quantity'] or 0) < 1]
    ids = [r['sold_before'] for r in flagged]
    if not ids:
        return []
    marks = ",".join(["%s"] * len(ids))
    cursor.execute(f"""SELECT s.id, s.sale_date, s.sold_price, s.receipt_id, s.source, u.name AS user_name, st.name AS store
                       FROM sales s LEFT JOIN users u ON u.id = s.user_id LEFT JOIN stores st ON st.id = s.store_id
                       WHERE s.id IN ({marks})""", ids)
    sales = {r['id']: r for r in cursor.fetchall()}
    for r in flagged:
        sale = sales.get(r['sold_before'])
        if not sale:
            continue
        r['sold_sale'] = sale
        r['sold_before_info'] = f"{sale['sale_date']:%d.%m.%Y}" + (f", чек №{sale['receipt_id']}" if sale['receipt_id'] else "")
    return [r for r in flagged if r.get('sold_sale')]


@with_connection
def summary(cursor, inventory_id):
    """Что изменится при применении — по группам: снижено до 0 (не найдено), добавлено (по базе было 0), перенесено
    из других магазинов, проверено без изменений, нет в базе (предложить добавить), продано после скана."""
    cursor.execute("SELECT * FROM inventories WHERE id = %s", (inventory_id,))
    inv = cursor.fetchone()
    if not inv:
        return None
    store = inv['store_id']
    cursor.execute(_FOUND_SQL, (inventory_id,))
    found = cursor.fetchall()
    sold_found = _attach_sold(cursor, found)
    groups = {'checked': [], 'added': [], 'moved': [], 'reduced': []}
    for r in found:
        r['mark'], r['note'], r['new_qty'] = _classify(r, store)
        # «проверено», но остаток меняется (по базе было 3 → станет 1, продано после скана → 0) — показать отдельно
        key = 'reduced' if r['mark'] == 'checked' and r['new_qty'] != (r['quantity'] or 0) else r['mark']
        groups[key].append(r)
    cursor.execute("""SELECT code, COUNT(*) AS n, MAX(scanned_at) AS last FROM inventory_scans
                      WHERE inventory_id = %s AND product_id IS NULL GROUP BY code ORDER BY last DESC""", (inventory_id,))
    unknown = cursor.fetchall()
    for u in unknown:
        u['suggest'] = suggest_new(u['code'])
    missing, arrived = _unscanned(cursor, inv)
    return {
        "found": len(found),
        "checked": groups['checked'],
        "reduced": groups['reduced'],
        "added": groups['added'],
        "moved": groups['moved'],
        "sold_after": [r for r in found if r['sold_after']],
        "sold_found": sold_found,
        "unknown": unknown,
        "missing": missing,
        "arrived": arrived,
    }


@with_transaction
def apply(cursor, inventory_id, user_id):
    """Применить итог. Найденные: магазин инвентаризации, остаток 1 (0 — если после скана продано) и метка
    «проверено» / «выявлено» / «перемещено». Ненайденные товары магазина с остатком: остаток 0 и метка «не найдено —
    требует уточнения». (True, итог)."""
    cursor.execute("SELECT * FROM inventories WHERE id = %s FOR UPDATE", (inventory_id,))
    inv = cursor.fetchone()
    if not inv or inv['status'] != 'open':
        raise BusinessError("Инвентаризация уже завершена.")
    store, moment = inv['store_id'], now()
    cursor.execute(_FOUND_SQL + " FOR UPDATE", (inventory_id,))
    found = cursor.fetchall()
    _attach_sold(cursor, found)
    if not found:
        raise BusinessError("Ничего не отсканировано — применять нечего.")
    counts = {'checked': 0, 'added': 0, 'moved': 0}
    updates = []
    for r in found:
        mark, note, qty = _classify(r, store)
        counts[mark] += 1
        updates.append((store, qty, mark, moment, inventory_id, note[:255] or None, r['id']))
    cursor.executemany("""UPDATE products SET store_id = %s, quantity = %s, inv_mark = %s, inv_mark_at = %s,
                                              inv_mark_id = %s, inv_mark_note = %s WHERE id = %s""", updates)
    # найдено изделие, числившееся сданным на завод, — отметку снять, в журнал завода записать
    cursor.execute("""INSERT INTO factory_moves (product_id, kind, factory, note, quantity, user_id, created_at)
                      SELECT p.id, 'restored', p.factory_name, %s, p.quantity, %s, %s
                      FROM products p JOIN inventory_scans s ON s.product_id = p.id
                      WHERE s.inventory_id = %s AND p.factory_mark IN ('returned', 'exchanged')""",
                   (f"найдено при инвентаризации №{inventory_id}", user_id, moment, inventory_id))
    cursor.execute("""UPDATE products p JOIN inventory_scans s ON s.product_id = p.id
                      SET p.factory_mark = NULL, p.factory_mark_at = NULL, p.factory_name = NULL, p.factory_note = NULL
                      WHERE s.inventory_id = %s AND p.factory_mark IN ('returned', 'exchanged')""", (inventory_id,))
    # примечание — до обнуления: в UPDATE MySQL присваивает слева направо
    cursor.execute("""UPDATE products p SET p.inv_mark_note = CONCAT('по базе было ', p.quantity, ' шт.'),
                                            p.quantity = 0, p.inv_mark = 'missing', p.inv_mark_at = %s, p.inv_mark_id = %s
                      WHERE p.store_id = %s AND p.quantity > 0 AND (%s IS NULL OR p.id <= %s)
                        AND NOT EXISTS (SELECT 1 FROM inventory_scans s WHERE s.inventory_id = %s AND s.product_id = p.id)""",
                   (moment, inventory_id, store, inv['last_product_id'], inv['last_product_id'], inventory_id))
    zeroed = cursor.rowcount
    arrived = 0
    if inv['last_product_id'] is not None:
        cursor.execute(f"SELECT COUNT(*) AS n FROM ({_ARRIVED_SQL}) a", (store, inv['last_product_id'], inventory_id))
        arrived = cursor.fetchone()['n']
    cursor.execute("SELECT COUNT(DISTINCT code) AS n FROM inventory_scans WHERE inventory_id = %s AND product_id IS NULL",
                   (inventory_id,))
    unknown = cursor.fetchone()['n']
    result = {"found": len(found), **counts, "zeroed": zeroed, "unknown": unknown, "arrived": arrived}
    cursor.execute("UPDATE inventories SET status = 'applied', finished_at = %s, finished_by = %s, result = %s WHERE id = %s",
                   (moment, user_id, json.dumps(result), inventory_id))
    logger.info("Инвентаризация #%s применена пользователем %s: %s", inventory_id, user_id, result)
    return True, result


@with_transaction
def resolve(cursor, product_id, user_name):
    """Менеджер разобрался с ненайденным изделием (нашлось, продано без пробития, списано) — снять «требует уточнения».
    Остаток при этом не меняется: если нашлось, его исправляют в карточке."""
    cursor.execute("""UPDATE products SET inv_mark = 'resolved', inv_mark_at = %s,
                             inv_mark_note = LEFT(CONCAT(COALESCE(CONCAT(inv_mark_note, '; '), ''), 'уточнил(а) ', %s), 255)
                      WHERE id = %s AND inv_mark = 'missing'""", (now(), user_name or "менеджер", product_id))
    if not cursor.rowcount:
        raise BusinessError("Товар не ждёт уточнения.")
    return True, "Отмечено: уточнено."


@with_transaction
def resume(cursor, inventory_id, user_id):
    """Вернуть в работу отменённую инвентаризацию со всеми сканами. Если в магазине уже начали новую — её сканы
    переносятся сюда (повторы не дублируются), а новая закрывается. (True, перенесено сканов)."""
    cursor.execute("SELECT id, store_id, status FROM inventories WHERE id = %s FOR UPDATE", (inventory_id,))
    inv = cursor.fetchone()
    if not inv or inv['status'] != 'cancelled':
        raise BusinessError("Возобновить можно только отменённую инвентаризацию.")
    cursor.execute("SELECT id FROM inventories WHERE store_id = %s AND status = 'applied' AND id > %s LIMIT 1",
                   (inv['store_id'], inventory_id))
    newer = cursor.fetchone()
    if newer:
        raise BusinessError(f"После неё в магазине уже применена инвентаризация №{newer['id']} — старые сканы "
                            "устарели. Начните новую.")
    cursor.execute("""SELECT id, last_product_id FROM inventories WHERE store_id = %s AND status = 'open' AND id != %s
                      FOR UPDATE""", (inv['store_id'], inventory_id))
    moved = 0
    others = cursor.fetchall()
    for other in others:
        # неизвестный код, уже отсканированный здесь, — не дублировать (у них product_id NULL, UNIQUE не сработает)
        cursor.execute("""DELETE n FROM inventory_scans n JOIN inventory_scans o
                            ON o.inventory_id = %s AND o.product_id IS NULL AND o.code = n.code
                          WHERE n.inventory_id = %s AND n.product_id IS NULL""", (inventory_id, other['id']))
        cursor.execute("UPDATE IGNORE inventory_scans SET inventory_id = %s WHERE inventory_id = %s",
                       (inventory_id, other['id']))
        moved += cursor.rowcount
        cursor.execute("DELETE FROM inventory_scans WHERE inventory_id = %s", (other['id'],))
        cursor.execute("UPDATE inventories SET status = 'cancelled', finished_at = %s, finished_by = %s WHERE id = %s",
                       (now(), user_id, other['id']))
    # пересчёт фактически продолжился в более новой инвентаризации: «приход во время ревизии» — считаем от её начала
    later = [o['last_product_id'] for o in others if o['last_product_id'] is not None]
    cursor.execute("""UPDATE inventories SET status = 'open', finished_at = NULL, finished_by = NULL, notified = 1,
                             last_product_id = GREATEST(COALESCE(last_product_id, 0), %s)
                      WHERE id = %s AND (last_product_id IS NOT NULL OR %s)""",
                   (max(later, default=0), inventory_id, False))
    if not cursor.rowcount:      # начата до доработки (NULL) — остаётся NULL, только открыть
        cursor.execute("""UPDATE inventories SET status = 'open', finished_at = NULL, finished_by = NULL, notified = 1
                          WHERE id = %s""", (inventory_id,))
    logger.info("Инвентаризация #%s возобновлена пользователем %s (перенесено сканов: %s)", inventory_id, user_id, moved)
    return True, moved


@with_transaction
def cancel(cursor, inventory_id, user_id):
    cursor.execute("UPDATE inventories SET status = 'cancelled', finished_at = %s, finished_by = %s "
                   "WHERE id = %s AND status = 'open'", (now(), user_id, inventory_id))
    if not cursor.rowcount:
        raise BusinessError("Инвентаризация уже завершена.")
    return True, None
