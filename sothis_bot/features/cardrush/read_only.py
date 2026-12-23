"""Shared latest-price query plus a read-only sothis-qq repository."""
import asyncio
from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3
import unicodedata
from .parsing import clean_card_name, rarity_jp_to_en
from .models import PriceSnapshot
from .errors import CardrushRepositoryError


def _card_key(name):
    return clean_card_name(unicodedata.normalize('NFKC', name)).casefold()


def _matches_card(name, number, key):
    # 早期日版卡号可能没有 JP，只排除明确的其他语种和 Rush Duel。
    if re.search(r'^(?:RD/)|-(?:EN|AE|SC|TC|KR|FR|DE|IT|SP|PT)[A-Z]?\d', number or '', re.I):
        return False
    if re.search(r'英語(?:版|表記)|韓国語版|中国語版', name):
        return False
    # Cardrush 在卡名前后附加画面、封装等标记。不能用子串匹配，
    # 否则「ブラック・マジシャン」也会查到「ブラック・マジシャン・ガール」。
    name = unicodedata.normalize('NFKC', name)
    if _card_key(name) == key:
        return True
    name = re.sub(r'^(?:\[新\]|\((?:新|旧枠|未開封|封筒付き未開封)\))+', '', name)
    name = re.sub(r'(?:\([^()]*\)|『[^』]*』)+$', '', name)
    return _card_key(name) == key


def search_latest(
    self,
    name: str,
    rarity: str | list[str] | None = None,
    model_number: str | None = None,
    limit: int = 10,
    *, exact_card: bool = False,
) -> list[PriceSnapshot]:
    self.initialize()
    conditions = []
    params: list[object] = []
    latest_filter = ''
    if exact_card:
        key = _card_key(name)
        if not key:
            return []
        # 先取商品的最新记录，避免名称或版本更正后再次命中旧报价。
        latest_filter = 'AND matches_card(name, model_number)'
    else:
        conditions.append('name LIKE ?')
        params.append(f'%{name}%')

    if isinstance(rarity, list):
        if rarity:
            placeholders = ",".join("?" for _ in rarity)
            conditions.append(f"rarity IN ({placeholders})")
            params.extend(rarity)
        else:
            conditions.append("0")
    elif rarity is not None:
        conditions.append("IFNULL(rarity, '') = IFNULL(?, '')")
        params.append(rarity)
    if model_number is not None:
        conditions.append("model_number LIKE ?")
        params.append(f"%{model_number}%")

    where = " AND ".join(["price > 0", *conditions])
    try:
        with self._connect() as connection:
            if exact_card:
                connection.create_function('matches_card', 2, lambda n, m: _matches_card(n, m, key))
            rows = connection.execute(
                f"""
                WITH ranked AS (
                    SELECT
                        product_id,
                        name,
                        rarity,
                        model_number,
                        price,
                        changed_at,
                        ROW_NUMBER() OVER (
                            PARTITION BY product_id
                            ORDER BY datetime(changed_at) DESC, id DESC
                        ) AS rn
                    FROM card_price_history
                    WHERE {where}
                )
                SELECT
                    product_id,
                    name,
                    rarity,
                    model_number,
                    price,
                    changed_at
                FROM ranked
                WHERE rn = 1 {latest_filter}
                ORDER BY price DESC, product_id
                LIMIT ?
                """,
                [*params, limit],
            ).fetchall()
    except sqlite3.Error as exc:
        raise CardrushRepositoryError(
            f"Cardrush price search failed: {exc}"
        ) from exc

    return [
        PriceSnapshot(
            product_id=product_id,
            name=name_value,
            rarity=rarity_value,
            model_number=model_value,
            price=int(price),
            changed_at=changed_at,
        )
        for (
            product_id,
            name_value,
            rarity_value,
            model_value,
            price,
            changed_at,
        ) in rows
    ]

class ReadOnlyPrices:
    def __init__(self, path):
        self.path = Path(path)

    def initialize(self):
        pass

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
        try:
            connection.execute('PRAGMA query_only=ON')
            yield connection
        finally:
            connection.close()

    async def search_prices(self, name, rarity=None, model_number=None, limit=10):
        return await asyncio.to_thread(search_latest, self, name, rarity, model_number, limit)

    async def card_products(self, name, rarity=None, prefix=None):
        # 先取齐该卡每个商品的最近买取价，再按展示的罕贵度和完整盒号筛选。
        rows = await asyncio.to_thread(search_latest, self, name, limit=-1, exact_card=True)
        return [row for row in rows
                if (not rarity or rarity_jp_to_en(row.rarity or '').upper() == rarity.upper())
                and (not prefix or (row.model_number or '').upper().startswith(prefix.upper() + '-'))]

    async def get_price_history(self, product_id):
        from .repository import PriceRepository
        return await asyncio.to_thread(PriceRepository.get_history, self, product_id)

    async def get_daily_changes(self, date, *, exclude_prefixes=None):
        from .repository import PriceRepository
        return await asyncio.to_thread(PriceRepository.get_daily_changes, self, date,
                                      None, 0, True, exclude_prefixes)
