"""卡库合成数据：每进程建一次模板，每用例获得独立可写副本。"""
from contextlib import closing
import shutil

import pytest

def record(cid, code, name, *, type_code=17, atk=3000, race=8192, attribute=16):
    return {'cid': cid, 'id': code, 'cn_name': name, 'sc_name': name,
            'cnocg_n': '蓝眼白龙' if cid == 1 else name,
            'jp_name': '青眼の白龍' if cid == 1 else name,
            'en_name': 'Blue-Eyes White Dragon' if cid == 1 else name,
            'jp_ruby': 'ブルーアイズ',
            'text': {'types': '[怪兽|通常]', 'desc': '原文效果', 'pdesc': ''},
            'data': {'type': type_code, 'ot': 11, 'atk': atk, 'def': 2500,
                     'race': race, 'attribute': attribute, 'level': 8}}


@pytest.fixture(scope="session")
def catalog_seed(tmp_path_factory):
    from scripts.card_catalog import catalog as importer
    path = tmp_path_factory.mktemp("catalog-seed") / "catalog.sqlite3"
    records = [record(1, 1234, '青眼白龙'),
               record(2, 2000, '相同种族属性', atk=2000),
               record(3, 3000, '只有属性相同', atk=2000, race=1),
               record(4, 4000, '不能入库的衍生物', type_code=0x4001),
               record(5, 5000, '魔法卡', type_code=2, race=0, attribute=0),
               record(6, 100000002, '待发行卡')]
    with closing(importer.connect(path)) as db, db:
        importer.import_cards(db, {str(r['cid']): r for r in records}, {'100000001': 1234})
        db.execute("INSERT INTO card_artwork_ids VALUES (1235,1,'mc:alias')")
    return path


@pytest.fixture
def catalog(tmp_path, catalog_seed):
    from sothis_bot.services.card_catalog import CardCatalog
    path = tmp_path / "catalog.sqlite3"
    shutil.copyfile(catalog_seed, path)
    return CardCatalog(path)
