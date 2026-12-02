"""coverage 覆盖率自测 (2026-12-03)。

直接运行: python tests/test_coverage.py
也可被 pytest 收集。

覆盖: 字段正确性 / 零命中带分母 / 缓存命中 / reindex 写 index_meta。
"""

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix='xsf_cov_')
os.environ['XSF_DATA'] = _TMP
os.environ['XSF_COLLECTIONS_DIR'] = os.path.join(_TMP, 'collections')
os.environ['XSF_SCAN_INTERVAL'] = '3600'

from xsf.db import init_db, get_conn  # noqa: E402
import xsf.search as search  # noqa: E402


def _seed():
    init_db('covtest')
    conn = get_conn('covtest')
    conn.execute(
        "INSERT INTO documents (id, filename, title, cite_key, page_count) "
        "VALUES (1, 'a.pdf', '有文本', 'k1', 1)")
    conn.execute(
        "INSERT INTO documents (id, filename, title, cite_key, page_count) "
        "VALUES (2, 'b.pdf', '无文本', 'k2', 0)")
    conn.execute(
        "INSERT INTO blocks_fts (doc_id, page_num, block_num, text, raw) "
        "VALUES (1, 1, 1, '测试 内容', '测试内容')")
    conn.commit()
    return conn


def test_fields():
    conn = _seed()
    cov = search.shelf_coverage(conn, 'covtest')
    assert cov['docs_total'] == 2, cov
    assert cov['docs_no_text'] == 1, cov
    assert cov['docs_searchable'] == 1, cov
    assert cov['shelves_searched'] == ['covtest']
    assert cov['shelves_skipped'] == []
    assert set(cov['fields_not_indexed']) >= {
        'toc', 'entities', 'doc_cards', 'annotations'}, cov
    assert cov['enhancement']['entities'] == 0
    conn.close()


def test_cache():
    conn = get_conn('covtest')
    t0 = time.time()
    search.shelf_coverage(conn, 'covtest')
    first = time.time() - t0
    t0 = time.time()
    search.shelf_coverage(conn, 'covtest')
    second = time.time() - t0
    assert search._COV_CACHE, '缓存未命中'
    assert second < first + 0.01, (first, second)
    conn.close()


def test_zero_hit_api():
    from fastapi.testclient import TestClient
    from xsf.api import app
    with TestClient(app) as client:
        r = client.get('/collections/covtest/search-grouped',
                       params={'q': '绝不存在的词zzz'})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d['total_docs'] == 0
        assert d.get('coverage'), d
        assert d['coverage']['docs_total'] == 2
        assert d['coverage']['docs_no_text'] == 1
        r2 = client.get('/collections/covtest/search',
                        params={'q': '绝不存在的词zzz'})
        assert r2.status_code == 200
        assert r2.json().get('coverage', {}).get('docs_total') == 2


def test_reindex_meta():
    from xsf.db import _write_index_meta
    conn = get_conn('covtest')
    _write_index_meta(conn, force=True)
    meta = dict(conn.execute("SELECT key, value FROM index_meta"))
    assert meta.get('docs_total') == '2', meta
    assert meta.get('docs_no_text') == '1', meta
    assert 'enhancement' in meta
    conn.close()


if __name__ == '__main__':
    test_fields()
    test_cache()
    test_zero_hit_api()
    test_reindex_meta()
    print('coverage 自测: 全部通过 ✅')