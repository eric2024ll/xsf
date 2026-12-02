"""目录树/向量后台同步 (2026-12-02)。

入库完成、保存目录卡后自动建树并补向量, 不依赖外部 timer 或手动命令。

设计:
- 单 worker 串行消费, 每任务独立连接 (WAL 并发写安全)
- 幂等: 建树整篇替换; 向量只补 embedding IS NULL
- 失败: 节点保持 NULL, 下次入库/保存/启动自愈时再补
- 启动自愈: 有节点但无向量的文献入队 (进程重启后补齐)
- 内存状态表: 供文献列表显示「处理中/待嵌/失败」
"""

import logging
import queue
import threading
import time

logger = logging.getLogger(__name__)

_QUEUE = queue.Queue()
_WORKER = None
_LOCK = threading.Lock()
_STATE = {}          # {(collection, doc_id): {'status','error','ts'}}


def _set_state(collection: str, doc_id: int, status: str, **kw) -> None:
    with _LOCK:
        st = _STATE.setdefault((collection, int(doc_id)), {})
        st.update(status=status, ts=time.time(), **kw)


def state_of(collection: str, doc_id: int) -> dict:
    """当前进程内的同步状态; 无任务返回 None。"""
    with _LOCK:
        st = _STATE.get((collection, int(doc_id)))
        return dict(st) if st else None


def schedule_doc(collection: str, doc_id: int,
                 rebuild_vec: bool = False, delay: float = 0) -> None:
    """排队建树 (+ 可选清空向量重嵌)。重复调度会合并。"""
    key = (collection, int(doc_id))
    with _LOCK:
        st = _STATE.get(key)
        if st and st.get('status') in ('pending', 'running'):
            if rebuild_vec:
                st['rebuild_vec'] = True
            return
        _STATE[key] = {'status': 'pending', 'rebuild_vec': bool(rebuild_vec),
                       'ts': time.time()}
    _QUEUE.put((collection, int(doc_id), bool(rebuild_vec), delay))
    _ensure_worker()


def _ensure_worker():
    global _WORKER
    with _LOCK:
        if _WORKER is not None and _WORKER.is_alive():
            return
        _WORKER = threading.Thread(
            target=_loop, name='toc-sync', daemon=True)
        _WORKER.start()


def _loop():
    while True:
        coll, doc_id, rebuild_vec, delay = _QUEUE.get()
        try:
            if delay:
                time.sleep(delay)
            _run(coll, doc_id, rebuild_vec)
        except Exception as e:      # 单任务失败不杀 worker
            logger.warning('toc sync 失败 coll=%s doc=%s: %s',
                           coll, doc_id, str(e)[:200])
        finally:
            _QUEUE.task_done()


def _run(collection: str, doc_id: int, rebuild_vec: bool) -> None:
    from .db import get_conn
    from .toc import index_doc
    from .toc_embed import embed_pending

    _set_state(collection, doc_id, 'running')
    conn = get_conn(collection)
    try:
        index_doc(conn, collection, doc_id)
        conn.commit()      # 树先落盘: 向量失败不回滚结构
        if rebuild_vec:
            conn.execute(
                "UPDATE doc_toc_nodes SET embedding = NULL, embed_model = NULL "
                "WHERE doc_id = ?", (doc_id,))
            conn.commit()
        st = embed_pending(conn, doc_id=doc_id, logger=logger.info)
        _set_state(collection, doc_id, 'done',
                   embedded=st.get('done', 0), failed=st.get('failed', 0))
        if st.get('failed'):
            _set_state(collection, doc_id, 'error',
                       error=f"{st['failed']} 节点嵌入失败, 下次自动重试")
    finally:
        conn.close()


def _warmup(delay: float = 5.0) -> None:
    """启动自愈: 所有书架里「有节点无向量」的文献入队。"""
    time.sleep(delay)
    try:
        from .config import list_collections
        from .db import get_conn
    except Exception:
        return
    for coll in list_collections():
        try:
            conn = get_conn(coll)
            try:
                rows = conn.execute(
                    "SELECT DISTINCT doc_id FROM doc_toc_nodes "
                    "WHERE embedding IS NULL").fetchall()
            finally:
                conn.close()
        except Exception:
            continue
        for r in rows:
            schedule_doc(coll, r['doc_id'])
        if rows:
            logger.info('toc 自愈入队 coll=%s: %s 篇', coll, len(rows))


def start() -> None:
    """服务启动时调用: 拉起 worker + 延迟自愈。"""
    _ensure_worker()
    threading.Thread(target=_warmup, name='toc-warmup', daemon=True).start()