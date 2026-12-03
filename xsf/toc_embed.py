"""目录树节点向量 (PageIndex 思路 P2, 2026-12-02)。

节点文本 = label + 祖先路径 (+ summary, 有则加), 用 OpenAI 兼容 embedding
模型生成 1024 维向量, 存 doc_toc_nodes.embedding (float32 BLOB)。

检索: 查询向量 → 全库节点 cosine → top-k → 并入 _toc_hits 的语义路。
节点数万级, 矩阵常驻内存 (约 120MB), 不需要向量数据库。
"""

import hashlib

from .config import get_embed_provider_cfg
from .embed import embed_texts

_BATCH = 20          # 千问 embedding 单请求上限 20 行
_CACHE = {}          # {(db_path, model, count): (ids, mat)}
_Q_CACHE = {}        # {query: vector}  (在线查询复用, 上限 128)


def _np():
    try:
        import numpy
        return numpy
    except ImportError:
        return None


def _db_path(conn) -> str:
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        return row[3] if row and len(row) > 3 else ''
    except Exception:
        return ''


def node_text(label: str, path: str, summary: str = '') -> str:
    """节点嵌入文本: 路径优先 (含祖先), 摘要补充语义。"""
    parts = []
    p = (path or '').strip()
    l = (label or '').strip()
    if p:
        parts.append(p)
    elif l:
        parts.append(l)
    if l and l not in p:
        parts.append(l)
    if summary:
        parts.append(str(summary).strip())
    return ' / '.join(x for x in parts if x)[:2000]


def embed_pending(conn, provider_id: str = None, limit: int = None,
                  batch: int = _BATCH, rebuild: bool = False,
                  doc_id: int = None, logger=None) -> dict:
    """给待嵌入节点生成向量 (幂等; rebuild=True 全部重算)。

    返回 {'model': str, 'done': n, 'failed': n, 'skipped': n}。
    """
    np = _np()
    if np is None:
        raise RuntimeError('缺少 numpy: pip install numpy')
    cfg = get_embed_provider_cfg(provider_id)
    model = cfg.get('model') or 'qwen3.7-text-embedding-flash'

    conds = []
    if not rebuild:
        conds.append("embedding IS NULL")
    if doc_id is not None:
        conds.append(f"doc_id = {int(doc_id)}")
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    rows = conn.execute(
        f"SELECT id, label, path, summary, embed_model FROM doc_toc_nodes "
        f"{where} ORDER BY doc_id, seq").fetchall()
    if limit:
        rows = rows[:limit]
    total = len(rows)
    done = failed = skipped = 0
    for i in range(0, total, batch):
        chunk = rows[i:i + batch]
        texts = [node_text(r['label'], r['path'], r['summary'])
                 for r in chunk]
        try:
            vecs = embed_texts(texts, cfg=cfg)
        except Exception as e:
            failed += len(chunk)
            if logger:
                logger(f'  批 {i // batch + 1} 失败: {str(e)[:160]}')
            continue
        upd = []
        for r, v in zip(chunk, vecs):
            arr = np.asarray(v, dtype='float32')
            if arr.size == 0:
                skipped += 1
                continue
            # 单位化存储: 检索时点积即 cosine
            n = float(np.linalg.norm(arr))
            if n > 0:
                arr = arr / n
            upd.append((arr.tobytes(), model, r['id']))
        if upd:
            conn.executemany(
                "UPDATE doc_toc_nodes SET embedding = ?, embed_model = ? "
                "WHERE id = ?", upd)
            conn.commit()
            done += len(upd)
        if logger and (i // batch + 1) % 10 == 0:
            logger(f'  {min(i + batch, total)}/{total} 节点已嵌入')
    _CACHE.clear()
    return {'model': model, 'done': done, 'failed': failed,
            'skipped': skipped, 'total': total}


def _load_matrix(conn):
    """加载已归一化向量矩阵; 无向量/无 numpy 返回 None。"""
    np = _np()
    if np is None:
        return None
    row = conn.execute(
        "SELECT COUNT(*), MAX(embed_model) FROM doc_toc_nodes "
        "WHERE embedding IS NOT NULL").fetchone()
    count, model = row[0], row[1]
    if not count:
        return None
    key = (_db_path(conn), model, count)
    hit = _CACHE.get(key)
    if hit is not None:
        return hit
    ids, vecs, dim = [], [], None
    for r in conn.execute(
            "SELECT id, embedding FROM doc_toc_nodes "
            "WHERE embedding IS NOT NULL"):
        arr = np.frombuffer(r['embedding'], dtype='float32')
        if dim is None:
            dim = arr.size
        if arr.size != dim:
            continue
        ids.append(r['id'])
        vecs.append(arr)
    if not ids:
        return None
    mat = np.vstack(vecs)
    out = (np.asarray(ids, dtype='int64'), mat, model)
    _CACHE.clear()
    _CACHE[key] = out
    return out


def semantic_node_ids(conn, query: str, topk: int = 20,
                      min_score: float = 0.35,
                      provider_id: str = None,
                      model: str = None) -> list:
    """查询向量 → 节点 top-k; 返回 [node_id...] (按相似度降序)。

    模型不一致 (换了 embedding 模型未重建) 时返回 [], 静默回退词面路。
    """
    np = _np()
    if np is None or not (query or '').strip():
        return []
    loaded = _load_matrix(conn)
    if loaded is None:
        return []
    ids, mat, stored_model = loaded
    # 模型一致性: 转移/导入的向量可能来自另一模型, 维度相同也语义不兼容
    if model is None:
        try:
            model = get_embed_provider_cfg(provider_id).get('model')
        except Exception:
            model = None
    if model and stored_model and model != stored_model:
        return []
    qk = (provider_id or '', query)
    qv = _Q_CACHE.get(qk)
    if qv is None:
        try:
            qv = embed_texts([query], provider_id=provider_id)[0]
        except Exception:
            return []
        if len(_Q_CACHE) >= 128:
            _Q_CACHE.clear()
        _Q_CACHE[qk] = qv
    q = np.asarray(qv, dtype='float32')
    if q.size != mat.shape[1]:
        return []
    qn = float(np.linalg.norm(q))
    if qn <= 0:
        return []
    scores = mat @ (q / qn)
    k = min(max(1, topk), scores.size)
    idx = np.argpartition(-scores, k - 1)[:k]
    idx = idx[np.argsort(-scores[idx])]
    return [int(ids[i]) for i in idx if scores[i] >= min_score]


def vector_stats(conn) -> dict:
    """向量覆盖统计 (供 CLI/端点展示)。"""
    row = conn.execute(
        "SELECT COUNT(*), COUNT(embedding), MAX(embed_model), "
        "COUNT(DISTINCT CASE WHEN embedding IS NOT NULL THEN doc_id END) "
        "FROM doc_toc_nodes").fetchone()
    return {'nodes': row[0], 'embedded': row[1], 'model': row[2],
            'docs': row[3],
            'coverage': (row[1] / row[0]) if row[0] else 0}