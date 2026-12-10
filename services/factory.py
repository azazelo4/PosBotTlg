"""Работа с заводом: возврат изделий на завод, обмен (сдали старые — получили новые).

Пока без документов и взаиморасчётов: у товара — отметка («возвращено на завод», «сдано на завод по обмену»,
«получено с завода по обмену») с датой, заводом и комментарием, а каждое действие пишется в журнал factory_moves.
Сданное на завод снимается с остатка (остаток 0); отметку можно отменить — остаток вернётся.
"""
import logging
import re
from decimal import Decimal

from core.database import with_connection, with_transaction, BusinessError
from utils.common import now

logger = logging.getLogger(__name__)

KINDS = {
    'returned': "возвращено на завод",
    'exchanged': "сдано на завод по обмену",
    'received': "получено с завода по обмену",
}
MOVE_KINDS = dict(KINDS, restored="отмена: возвращено на остаток")
OUT_KINDS = ('returned', 'exchanged')
MAX_BATCH = 500


def _clean(text, limit):
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit] or None


def fine_weight(weight, fineness):
    """Вес в пересчёте на чистый металл по пробе: 2,05 г × 585 → 1,20 г."""
    m = re.match(r"\s*(\d{3})", str(fineness or ""))
    if not weight or not m:
        return None
    return (Decimal(str(weight)) * int(m.group(1)) / 1000).quantize(Decimal("0.01"))


@with_transaction
def send(cursor, product_ids, kind, factory, note, user_id):
    """Сдать изделия на завод (kind: returned — возврат, exchanged — обмен). Остаток → 0, отметка, запись в журнал.
    Изделия без остатка пропускаются. (True, {done, skipped: [артикулы]})."""
    if kind not in OUT_KINDS:
        raise BusinessError("Выберите: возврат или обмен.")
    factory, note = _clean(factory, 128), _clean(note, 255)
    if not factory:
        raise BusinessError("Укажите завод.")
    ids = sorted({int(i) for i in product_ids})
    if not ids:
        raise BusinessError("Не выбрано ни одного изделия.")
    if len(ids) > MAX_BATCH:
        raise BusinessError(f"За один раз — не больше {MAX_BATCH} изделий.")
    moment, done, skipped = now(), 0, []
    cursor.execute(f"SELECT id, article_number, quantity FROM products WHERE id IN ({','.join(['%s'] * len(ids))}) "
                   "ORDER BY id FOR UPDATE", ids)
    for p in cursor.fetchall():
        if (p['quantity'] or 0) <= 0:
            skipped.append(p['article_number'])
            continue
        cursor.execute("""UPDATE products SET quantity = 0, factory_mark = %s, factory_mark_at = %s, factory_name = %s,
                                              factory_note = %s WHERE id = %s""", (kind, moment, factory, note, p['id']))
        cursor.execute("""INSERT INTO factory_moves (product_id, kind, factory, note, quantity, user_id, created_at)
                          VALUES (%s, %s, %s, %s, %s, %s, %s)""", (p['id'], kind, factory, note, p['quantity'], user_id, moment))
        done += 1
    if not done:
        raise BusinessError("Нечего сдавать: у выбранных изделий нет остатка.")
    logger.info("На завод «%s» (%s) пользователем %s: %s изд., пропущено %s", factory, kind, user_id, done, len(skipped))
    return True, {"done": done, "skipped": skipped}


@with_transaction
def restore(cursor, product_id, user_id):
    """Отменить сдачу на завод: остаток — как был до сдачи, отметка снимается."""
    cursor.execute("SELECT id, quantity, factory_mark, factory_name FROM products WHERE id = %s FOR UPDATE", (product_id,))
    p = cursor.fetchone()
    if not p or p['factory_mark'] not in OUT_KINDS:
        raise BusinessError("Изделие не числится сданным на завод.")
    cursor.execute("""SELECT quantity FROM factory_moves WHERE product_id = %s AND kind IN ('returned', 'exchanged')
                      ORDER BY id DESC LIMIT 1""", (product_id,))
    last = cursor.fetchone()
    qty = (last['quantity'] if last else 0) or 1
    # остаток могли уже вернуть иначе (карточка, инвентаризация) — не прибавляем сверху, а не меньше прежнего
    cursor.execute("""UPDATE products SET quantity = GREATEST(quantity, %s), factory_mark = NULL, factory_mark_at = NULL,
                                          factory_name = NULL, factory_note = NULL WHERE id = %s""", (qty, product_id))
    cursor.execute("""INSERT INTO factory_moves (product_id, kind, factory, note, quantity, user_id, created_at)
                      VALUES (%s, 'restored', %s, NULL, %s, %s, %s)""", (product_id, p['factory_name'], qty, user_id, now()))
    return True, qty


@with_transaction
def clear_out_mark(cursor, product_id, user_id, reason):
    """Остаток сданного на завод изделия вернули иначе (вручную, инвентаризацией) — снять отметку, записать в журнал."""
    cursor.execute("SELECT quantity, factory_name FROM products WHERE id = %s AND factory_mark IN ('returned', 'exchanged') "
                   "FOR UPDATE", (product_id,))
    p = cursor.fetchone()
    if not p:
        return True, False
    cursor.execute("""UPDATE products SET factory_mark = NULL, factory_mark_at = NULL, factory_name = NULL,
                                          factory_note = NULL WHERE id = %s""", (product_id,))
    cursor.execute("""INSERT INTO factory_moves (product_id, kind, factory, note, quantity, user_id, created_at)
                      VALUES (%s, 'restored', %s, %s, %s, %s, %s)""",
                   (product_id, p['factory_name'], _clean(reason, 255), p['quantity'] or 0, user_id, now()))
    return True, True


@with_transaction
def mark_received(cursor, product_id, factory, note, user_id):
    """Новое изделие получено с завода по обмену — отметка и запись в журнал (остаток задаётся в карточке)."""
    factory, note = _clean(factory, 128), _clean(note, 255)
    if not factory:
        raise BusinessError("Укажите завод.")
    moment = now()
    cursor.execute("SELECT quantity FROM products WHERE id = %s FOR UPDATE", (product_id,))
    p = cursor.fetchone()
    if not p:
        raise BusinessError("Товар не найден.")
    cursor.execute("""UPDATE products SET factory_mark = 'received', factory_mark_at = %s, factory_name = %s,
                                          factory_note = %s WHERE id = %s""", (moment, factory, note, product_id))
    cursor.execute("""INSERT INTO factory_moves (product_id, kind, factory, note, quantity, user_id, created_at)
                      VALUES (%s, 'received', %s, %s, %s, %s, %s)""", (product_id, factory, note, p['quantity'] or 0,
                                                                        user_id, moment))
    return True, None


@with_connection
def factories(cursor):
    """Названия заводов, которые уже встречались, — подсказки в поле «Завод»."""
    cursor.execute("SELECT factory FROM factory_moves WHERE factory IS NOT NULL GROUP BY factory "
                   "ORDER BY MAX(created_at) DESC LIMIT 50")
    return [r['factory'] for r in cursor.fetchall()]


@with_connection
def products(cursor, product_ids):
    """Изделия для формы «На завод»: вес, проба, вес чистого металла."""
    ids = sorted({int(i) for i in product_ids})[:MAX_BATCH]
    if not ids:
        return []
    cursor.execute(f"""SELECT p.id, p.article_number, p.model, p.product_type, p.metal_type, p.fineness, p.weight,
                              p.size, p.price, p.quantity, st.name AS store
                       FROM products p LEFT JOIN stores st ON st.id = p.store_id
                       WHERE p.id IN ({','.join(['%s'] * len(ids))}) ORDER BY p.article_number""", ids)
    rows = cursor.fetchall()
    for r in rows:
        r['fine'] = fine_weight(r['weight'], r['fineness'])
    return rows


@with_connection
def journal(cursor, start_dt=None, end_dt=None, kind=None, factory=None, limit=1000):
    where, params = [], []
    if start_dt:
        where.append("m.created_at >= %s")
        params.append(start_dt)
    if end_dt:
        where.append("m.created_at < %s")
        params.append(end_dt)
    if kind in MOVE_KINDS:
        where.append("m.kind = %s")
        params.append(kind)
    if factory:
        where.append("m.factory = %s")
        params.append(factory)
    cursor.execute(f"""SELECT m.*, p.article_number, p.model, p.product_type, p.metal_type, p.fineness, p.weight,
                              p.price, u.name AS user_name
                       FROM factory_moves m JOIN products p ON p.id = m.product_id LEFT JOIN users u ON u.id = m.user_id
                       {'WHERE ' + ' AND '.join(where) if where else ''}
                       ORDER BY m.id DESC LIMIT %s""", params + [limit])
    rows = cursor.fetchall()
    for r in rows:
        r['fine'] = fine_weight(r['weight'], r['fineness'])
    return rows
