"""verify 穷尽通道自测 (X-7, 2026-12-03)。

直接运行: python tests/test_search_verify.py
也可被 pytest 收集。

覆盖: 穷尽全部出现位置 / OCR 混淆变体并查 / 游标分页与 truncated /
零命中带 variants 账 (L-5) / 空查询防护。
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix='xsf_verify_')
os.environ['XSF_DATA'] = _TMP
os.environ['XSF_COLLECTIONS_DIR'] = os.path.join(_TMP, 'collections')
os.environ['XSF_SCAN_INTERVAL'] = '3600'

from xsf.db import init_db, get_conn  # noqa: E402
from xsf.search import search_verify, _fts_plan_parts  # noqa: E402


def _seed():
    init_db('verifytest')
    conn = get_conn('verifytest')
    conn.execute(
        "INSERT INTO documents (id, filename, title, cite_key, page_count) "
        "VALUES (1, 'a.pdf', '奏片甲', 'k1', 3)")
    conn.execute(
        "INSERT INTO documents (id, filename, title, cite_key, page_count) "
        "VALUES (2, 'b.pdf', '官报乙', 'k2', 2)")
    # 同一短语出现 3 处 (跨 doc/跨页) + 混淆错字 1 处 (已→己)
    rows = [
        (1, 3, 1, '學務大臣 奏據編書局 呈請學務大臣審定通行 例目',
         '呈請學務大臣審定通行'),
        (1, 3, 4, '通飭各屬 調查鄉土志目 擬通飭編輯片',
         '擬通飭編輯片'),
        (2, 11, 2, '東方雜誌 光緒三十一年 呈請學務大臣審定通行',
         '呈請學務大臣審定通行'),
        (2, 12, 1, '光緒己酉 錯字語料 (已→己 混淆对)',
         '光緒己酉記事'),
    ]
    for r in rows:
        conn.execute(
            "INSERT INTO blocks_fts (doc_id, page_num, block_num, text, raw) "
            "VALUES (?, ?, ?, ?, ?)", r)
    conn.commit()
    return conn


def main():
    _seed()

    # 1. 穷尽全部出现位置 (2 处, 跨 doc; 第 4 块是另一短语)
    r = search_verify('呈請學務大臣審定通行', 'verifytest')
    assert r['total'] == 2, f"total={r['total']}"
    assert len(r['results']) == 2
    assert {x['doc_id'] for x in r['results']} == {1, 2}
    assert all(x['channels'] == ['verify_phrase'] for x in r['results'])
    assert '呈請學務大臣審定通行' in r['results'][0]['excerpt']
    print('1. 穷尽 2 处命中 (跨 doc) ok')

    # 2. OCR 混淆变体并查: 查 正字「光緒已酉」命中 错字「光緒己酉」
    r2 = search_verify('光緒已酉記事', 'verifytest')
    assert r2['total'] >= 1, f"混淆变体未命中: {r2}"
    assert any('己酉' in x['excerpt'] for x in r2['results'])
    print('2. 混淆变体 (已→己) 并查 ok')

    # 3. 游标分页 + has_more
    r3 = search_verify('呈請學務大臣審定通行', 'verifytest',
                       limit=1, offset=0)
    assert len(r3['results']) == 1 and r3['has_more'] is True
    r4 = search_verify('呈請學務大臣審定通行', 'verifytest',
                       limit=1, offset=1)
    assert len(r4['results']) == 1 and r4['has_more'] is False
    print('3. 游标分页 ok')

    # 4. truncated (超过 max_blocks 不可穷尽)
    r5 = search_verify('呈請學務大臣審定通行', 'verifytest', max_blocks=1)
    assert r5['total'] == 2 and r5['truncated'] is True
    print('4. max_blocks truncated ok')

    # 5. 零命中带账 (variants 报告已试通道, L-5)
    r6 = search_verify('天顶星人', 'verifytest')
    assert r6['total'] == 0 and r6['variants'], '零命中必须带 variants 账'
    print('5. 零命中带 variants 账 ok')

    # 6. 空查询防护
    r7 = search_verify('  ', 'verifytest')
    assert r7['total'] == 0 and r7['results'] == []
    print('6. 空查询防护 ok')


if __name__ == '__main__':
    main()
    print('all ok')
