import json
import sqlite3
import time
from itertools import product
from pathlib import Path

import jieba
from opencc import OpenCC

from .db import get_conn

_s2t = OpenCC('s2t')
_t2s = OpenCC('t2s')


# ── B1: OCR 形近混淆变体表 (2026-11-07) ─────────────────
# 数据文件 xsf/data/ocr_confusions.tsv (带 provenance, 人工审核增删);
# 双向 map: 查正字命中错字语料, 反之亦然。扩展策略 = 对繁简变体做
# 「单位置替换」(线性量, 不做笛卡尔积防爆表)。
def _load_confusions() -> dict[str, set[str]]:
    path = Path(__file__).parent / 'data' / 'ocr_confusions.tsv'
    m: dict[str, set[str]] = {}
    try:
        for line in path.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            parts = line.split('\t')
            if len(parts) < 2:
                continue
            a, b = parts[0].strip(), parts[1].strip()
            if len(a) != 1 or len(b) != 1 or a == b:
                continue
            m.setdefault(a, set()).add(b)
            m.setdefault(b, set()).add(a)
    except OSError:
        pass
    return m


_CONFUSIONS = _load_confusions()


# 查询脚手架停用词表 (X-6, 2026-12-03): 数据文件 xsf/data/query_stopwords.tsv
# (带 provenance, 同 ocr_confusions 纪律)。自然语言句的脚手架词/单字虚词
# 进 AND 计划会全灭块级通道 (实测: 原句查书院只剩 toc 10 篇; 剔除后
# block_cooc 151 篇)。只在多 token 查询过滤, 单 token 不过滤; 剔除逐词
# 记 relaxation (stopword_dropped), 不静默降级 (不变量 2)。
def _load_query_stopwords() -> frozenset[str]:
    path = Path(__file__).parent / 'data' / 'query_stopwords.tsv'
    words: set[str] = set()
    try:
        for line in path.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            w = line.split('\t')[0].strip()
            if w:
                words.add(w)
    except OSError:
        pass
    return frozenset(words)


_QUERY_STOP = _load_query_stopwords()


def _char_variants(ch: str) -> list[str]:
    """单字的所有繁简变体。"""
    return list({ch, _s2t.convert(ch), _t2s.convert(ch)})


def _all_variants(token: str) -> set[str]:
    """字符级笛卡尔积：生成所有可能的繁简混合形式。"""
    char_options = [_char_variants(ch) for ch in token]
    return {''.join(combo) for combo in product(*char_options) if ''.join(combo)}


def _confusion_variants(token: str, base: list[str]) -> list[str]:
    """B1: 对 base (繁简变体集) 做单位置混淆替换, 去重保序, 不含 base 已有项。"""
    if not _CONFUSIONS:
        return []
    out: list[str] = []
    seen = set(base)
    for v in base:
        for i, ch in enumerate(v):
            for alt in _CONFUSIONS.get(ch, ()):
                cand = v[:i] + alt + v[i + 1:]
                if cand not in seen:
                    seen.add(cand)
                    out.append(cand)
    return out


def _expand_token(token: str) -> str:
    """繁简互转扩展：返回覆盖所有繁简混合形式的 FTS5 OR 表达式。"""
    variants = _all_variants(token)
    if len(variants) <= 1:
        return f'"{token}"'
    return '(' + ' OR '.join(f'"{v}"' for v in sorted(variants)) + ')'


def _fts_query(query: str) -> str:
    """将搜索词转为 FTS5 MATCH 表达式（繁简互转）— 仅 ≥3 字词段 (trigram)."""
    match_expr, _ = _fts_plan(query)
    return match_expr or ''


def _norm_name(s: str) -> str:
    return ''.join((s or '').split())


def _parse_aliases(raw) -> list[str]:
    """aliases 列 (JSON 数组字符串) → 名称列表。"""
    if not raw:
        return []
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return []
    return [str(x).strip() for x in v if str(x).strip()] if isinstance(v, list) else []


def _toc_hits(conn, query: str, limit: int = 50) -> dict:
    """目录节点命中: {doc_id: [节点...]} (2026-12-02 PageIndex 思路 P1)。

    >=3 字走 doc_toc_fts (trigram, 快); 含 2 字词回退繁简变体 LIKE
    (节点表数万行, LIKE 全扫仍可接受)。返回按文档聚合, 带页码范围。
    """
    q = (query or '').strip()
    if len(q) < 2:
        return {}
    tokens = [t for t in (_query_tokens(q) or [q]) if len(t) >= 2]
    long_tokens = [t for t in tokens if len(t) >= 3]
    short_tokens = [t for t in tokens if len(t) < 3]
    ids = []
    try:
        if long_tokens and not short_tokens:
            match = ' AND '.join(
                '(' + ' OR '.join(
                    f'"{v}"' for v in sorted(_all_variants(t))[:32]) + ')'
                for t in long_tokens)
            ids = [r[0] for r in conn.execute(
                "SELECT node_id FROM doc_toc_fts WHERE doc_toc_fts MATCH ? "
                "LIMIT ?", (match, limit))]
    except sqlite3.OperationalError:
        ids = []
    if not ids:
        where, params = like_variant_groups(q, ['n.label', 'n.path'])
        if not where:
            return {}
        try:
            ids = [r[0] for r in conn.execute(
                f"SELECT n.id FROM doc_toc_nodes n WHERE {where} LIMIT ?",
                params + [limit])]
        except sqlite3.OperationalError:
            return {}
    # 语义路 (P2, 2026-12-02): 有向量时按 cosine 补节点, 与词面路并集
    sem = []
    try:
        from .toc_embed import semantic_node_ids
        sem = semantic_node_ids(conn, q, topk=10) or []
    except Exception:
        sem = []
    sem_set = set(sem)
    if sem:
        ids = list(dict.fromkeys(list(ids) + sem))[:limit * 2]
    if not ids:
        return {}
    ph = ','.join('?' * len(ids))
    rows = conn.execute(
        f"""SELECT id, doc_id, label, path, start_page, end_page,
                   page_kind, status, source, depth
            FROM doc_toc_nodes WHERE id IN ({ph})
            ORDER BY depth, start_page""", ids).fetchall()
    out = {}
    for r in rows:
        node = dict(r)
        node['via'] = 'sem' if r['id'] in sem_set else 'lex'
        out.setdefault(r['doc_id'], []).append(node)
    return out


def _section_hits(conn, match_expr, like_terms, toc_hits: dict) -> dict:
    """命中块落在「命中的目录节点」页码范围内的数量 (2026-12-02 P1)。

    只统计 page_kind='pdf' 的节点 (与 blocks_fts.page_num 同域);
    一次 JOIN 完成 (节点 <= 200 时), 逐节点单查会慢一个数量级。
    """
    ids = [n['id'] for nodes in toc_hits.values() for n in nodes
           if n.get('page_kind') == 'pdf' and n.get('start_page')]
    if not ids or (not match_expr and not like_terms) or len(ids) > 200:
        return {}
    fts_where, fts_params = _fts_where(match_expr, like_terms)
    ph = ','.join('?' * len(ids))
    try:
        rows = conn.execute(
            f"""SELECT f.doc_id, COUNT(*) AS c
                FROM blocks_fts f
                JOIN doc_toc_nodes n
                  ON n.doc_id = f.doc_id AND n.id IN ({ph})
                 AND f.page_num BETWEEN n.start_page AND n.end_page
                WHERE {fts_where}
                GROUP BY f.doc_id""", ids + fts_params).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {r['doc_id']: r['c'] for r in rows}


def _entity_expansions(conn, query: str, limit: int = 8) -> dict:
    """整条查询命中实体 (规范名/别名) 时 → {查询词: [该实体其它名称]}。

    用于检索前归一扩展 (异体字/别称/音译变体), 救 miss。
    B2 (2026-11-07): 改查 entity_names 拆表 + 变体组 (繁体查询不再漏)。
    表缺失时返回 {}。
    """
    qn = _norm_name(query)
    if len(qn) < 2:
        return {}
    try:
        where, params = like_variant_groups(qn, ['n.name'])
        if not where:
            return {}
        rows = conn.execute(
            f"SELECT entity_id FROM entity_names n WHERE {where} LIMIT ?",
            params + [limit]).fetchall()
    except sqlite3.OperationalError:
        return {}
    names = []
    for r in rows:
        ent = conn.execute(
            "SELECT canonical, aliases FROM entities WHERE id = ?",
            (r["entity_id"],)).fetchone()
        if not ent:
            continue
        for n in [ent["canonical"]] + _parse_aliases(ent["aliases"]):
            nn = (n or '').strip()
            if nn and _norm_name(nn) != qn and nn not in names:
                names.append(nn)
    return {query: names} if names else {}


# FTS5 MATCH 语法字符: 用户查询里出现会破坏短语引号结构 (如 a"b →
# unterminated string), 一律剔除 — 检索语义不受影响 (这些字符不参与词形)
_FTS_STRIP = set('"()*:^{}[]')


def _query_tokens(query: str) -> list[str]:
    """查询分词：CJK 连续段 jieba 切词，非 CJK 连续段整段保留。

    jieba 会把西里尔查询切成单字（全部 <3 字被丢弃, 只剩 LIKE 兜底且
    匹配不上）——非 CJK 段必须整体作为一个 token (2026-10-26 修)。
    查询先剔除 FTS 语法字符 (批 A1, 2026-11-05): 非词形字符不参与检索。
    """
    from .ingest import _CJK_SEG
    query = ''.join(ch for ch in query if ch not in _FTS_STRIP)
    tokens = []
    for i, p in enumerate(_CJK_SEG.split(query)):
        if not p.strip():
            continue
        if i % 2 == 1:
            tokens.extend(t for t in jieba.cut_for_search(p) if t.strip())
        else:
            tokens.append(p)
    return tokens


# X-8: IDF 自动停用阈值 (双轨停用词的自动层; 人工层 = query_stopwords.tsv)
_IDF_DROP_RATIO = 0.3


def _plan_tokens(query: str) -> list[str]:
    """规划 token 序 (与 _fts_plan_parts 的 parts/like_groups 对齐):
    同一 X-6 停用词过滤口径, 按长度分列。"""
    toks = _query_tokens(query)
    if len(toks) > 1:
        kept = [t for t in toks if t not in _QUERY_STOP]
        if kept:
            toks = kept
    return toks


def _fts_plan_parts(query: str) -> tuple[list[str], list[list[str]], list]:
    """检索计划分解 (2026-12-02 召回契约): 逐 token 的 FTS 段与短词 LIKE 组,
    附变体截断的 relaxation 记录。

    返回 (parts, like_groups, relaxation):
      parts: 每 token 的 OR-of-variants FTS 短语组 — 块级用 AND 连接,
             文档级逐组查询后交集 (双通道共用同一份变体口径)
      like_groups: 1-2 字 token 的变体组 (组内 OR)
      relaxation: [{'step': 'variant_truncated'|'confusion_truncated',
                    'token', 'kept', 'total'}] — 不静默降级 (不变量 2)
    """
    tokens = _query_tokens(query)
    if not tokens:
        return [], [], []
    parts, like_groups, relaxation = [], [], []
    if len(tokens) > 1:  # X-6: 多 token 才过滤, 单 token 查询不受影响
        kept = [t for t in tokens if t not in _QUERY_STOP]
        if kept and len(kept) < len(tokens):
            relaxation.extend({'step': 'stopword_dropped', 'token': t}
                              for t in tokens if t in _QUERY_STOP)
            tokens = kept
    for t in tokens:
        variants = sorted(_all_variants(t))
        if len(variants) > 32:
            relaxation.append({'step': 'variant_truncated', 'token': t,
                               'kept': 1, 'total': len(variants)})
            variants = [t]
        # B1: 词内含混淆表字符才追加单位置替换变体 (无混淆字符的行为零变化)
        if _CONFUSIONS:
            conf = _confusion_variants(t, variants)
            if conf:
                budget = max(0, 48 - len(variants))
                if len(conf) > budget:
                    relaxation.append({'step': 'confusion_truncated',
                                       'token': t, 'kept': budget,
                                       'total': len(conf)})
                variants = variants + conf[:budget]
        if len(t) >= 3:
            parts.append('(' + ' OR '.join(f'"{v}"' for v in variants) + ')')
        else:
            like_groups.append(variants)
    return parts, like_groups, relaxation


def _fts_plan_plain(query: str) -> tuple[str, list[str]]:
    """trigram 检索计划 (无实体扩展): (MATCH 表达式 or '', 短词 LIKE 兜底变体表).

    blocks_fts 为 trigram tokenizer: ≥3 字段走 FTS 短语 (bm25);
    1-2 字段 FTS 命不中, 收集繁简变体交由 LIKE 过滤。
    """
    parts, like_groups, _ = _fts_plan_parts(query)
    return ' AND '.join(parts), like_groups


def _fts_plan_ex(query: str, expansions: dict = None
                ) -> tuple[str, list[str], list]:
    """检索计划 + relaxation (2026-12-02 召回契约 §3)。

    expansions ({词: [实体其它名称]}) 非空时按「名称原子」扩展:
    以整条查询命中实体为前提, 把「查询词 + 该实体全部名称」各作为一个短语,
    整体 OR —— 避免把别名拆成子词后被 AND/LIKE 组合误杀。
    仅取 ≥3 字的名称 (trigram 可匹配)。alias 路径无逐词变体上限,
    relaxation 恒为空 (整条 OR, 不存在截断)。
    """
    names = [query]
    for vs in (expansions or {}).values():
        names.extend(vs)
    names = [n.strip() for n in names if n and n.strip()]
    if expansions and len(names) > 1:
        alias_parts = []
        for n in names:
            vs = [v for v in sorted(_all_variants(n)) if len(v) >= 3]
            if vs:
                alias_parts.append('(' + ' OR '.join(f'"{v}"' for v in vs) + ')')
        if alias_parts:
            return ' OR '.join(alias_parts), [], []
    parts, like_groups, relaxation = _fts_plan_parts(query)
    return ' AND '.join(parts), like_groups, relaxation


def _fts_plan(query: str, expansions: dict = None) -> tuple[str, list[str]]:
    """兼容包装: 返回 (MATCH 表达式, 短词 LIKE 组)。"""
    match_expr, like_terms, _ = _fts_plan_ex(query, expansions)
    return match_expr, like_terms


def _fts_where(match_expr: str, like_groups: list[list[str]],
               alias: str = 'f') -> tuple[str, list]:
    """构造 WHERE 片段 + 参数 (MATCH 与 LIKE 组合; 两者可只有其一).

    like_groups: 每个 token 一组繁简变体——组内 OR (命中任一变体即可),
    组间 AND (多词须都命中)。此前变体展平后彼此 AND, 繁体变体查不到
    会杀掉整条查询 (2026-10-26 修, 暴露于俄文译文检索)。
    """
    conds, params = [], []
    if match_expr:
        conds.append(f'blocks_fts MATCH ?')
        params.append(match_expr)
    if like_groups:
        groups = []
        for variants in like_groups:
            esc = [t.replace('\\', '\\\\').replace('%', r'\%')
                   .replace('_', r'\_') for t in variants]
            # 2026-12-02 步5: LIKE 覆盖 text/trans/raw/translit
            # (2 字词走原文 raw; 拉丁查询走 translit)
            groups.append('(' + ' OR '.join(
                f"({alias}.text LIKE ? ESCAPE '\\' OR "
                f"{alias}.trans LIKE ? ESCAPE '\\' OR "
                f"{alias}.raw LIKE ? ESCAPE '\\' OR "
                f"{alias}.translit LIKE ? ESCAPE '\\')" for _ in esc) + ')')
            params.extend(f'%{e}%' for e in esc for _ in range(4))
        conds.append(' AND '.join(groups))
    return ' AND '.join(conds), params


def like_variant_groups(query: str, col_exprs: list[str]) -> tuple[str, list]:
    """A3/B2b 共用: 分词 + 繁简/混淆变体的 LIKE 条件 (组内 OR 组间 AND).

    col_exprs: 参与 LIKE 的列表达式 (如 ['a.note', 'a.clip_text'])。
    返回 (where, params); 空查询返回 ('', [])。语义与 _fts_where 的
    LIKE 路完全同款 (2026-10-26 修复的繁简误杀在此继承)。
    """
    q = (query or '').strip()
    tokens = _query_tokens(q) or ([q] if q else [])
    conds, params = [], []
    ncol = max(1, len(col_exprs))
    for t in tokens:
        variants = sorted(_all_variants(t))
        if len(variants) > 32:
            variants = [t]
        if _CONFUSIONS:
            conf = _confusion_variants(t, variants)
            if conf:
                variants = variants + conf[:max(0, 48 - len(variants))]
        esc = [v.replace('\\', '\\\\').replace('%', r'\%')
               .replace('_', r'\_') for v in variants]
        grp = ' OR '.join(
            '(' + ' OR '.join(f"{c} LIKE ? ESCAPE '\\'" for c in col_exprs) + ')'
            for _ in esc)
        conds.append(f'({grp})')
        params.extend(f'%{e}%' for e in esc for _ in range(ncol))
    return ' AND '.join(conds), params


def get_highlight_terms(query: str) -> list[str]:
    """生成用于前端高亮的所有繁简/混淆变体（按长度降序）。

    A3+ 起与检索主路同源: 高亮词表 = 检索词表, 错字形态命中的块也能标出。
    """
    tokens = _query_tokens(query)
    if not tokens:
        return []
    all_terms: set[str] = set()
    for token in tokens:
        variants = sorted(_all_variants(token))
        all_terms |= set(variants)
        if _CONFUSIONS:
            all_terms |= set(_confusion_variants(token, variants))
    return sorted(all_terms, key=len, reverse=True)


def _search_filters(source_type: str, doc_id: int, label: str = None,
                    exclude: str = None, year_from=None, year_to=None
                    ) -> tuple[str, list]:
    """构造 source_type / doc_id / 块标签 / 年份过滤 (WHERE 追加段 + 参数).

    label:   逗号分隔白名单 — 只保留这些 block_label 的块 (如 text,vertical_text)
    exclude: 逗号分隔黑名单 — 剔除这些标签 (默认 UI 传 header,page_number,footer,number)
             块标签可能为 NULL (无结构化标签的入库路): NULL 视为非噪声, 不被剔除
    标签过滤走 EXISTS 探 lines (blocks_fts 不存 label), 每命中块一次索引探查
    """
    extra_where = ''
    params = []
    valid_types = {'primary', 'secondary', 'reference'}
    if source_type and source_type in valid_types:
        extra_where += f' AND d.is_{source_type} = 1'
    if doc_id is not None:
        extra_where += ' AND f.doc_id = ?'
        params.append(doc_id)
    labels = None
    if label:
        labels = [s.strip() for s in label.split(',') if s.strip()]
    elif exclude:
        labels = [s.strip() for s in exclude.split(',') if s.strip()]
    if labels:
        ph = ','.join('?' * len(labels))
        if label:
            extra_where += (f' AND EXISTS (SELECT 1 FROM lines l '
                            f'WHERE l.doc_id = f.doc_id '
                            f'AND l.page_num = f.page_num '
                            f'AND l.block_num = f.block_num '
                            f'AND l.block_label IN ({ph}))')
        else:
            extra_where += (f' AND EXISTS (SELECT 1 FROM lines l '
                            f'WHERE l.doc_id = f.doc_id '
                            f'AND l.page_num = f.page_num '
                            f'AND l.block_num = f.block_num '
                            f'AND (l.block_label IS NULL '
                            f'OR l.block_label NOT IN ({ph})))')
        params.extend(labels)
    # 年份: bib_data.$.date 前 4 位, 缺 date 回退 $.year (与 docs/query 口径一致);
    # 未填年份的文献不命中 (显式选用, 不做默认)
    if year_from is not None or year_to is not None:
        yexpr = ("CAST(substr(COALESCE("
                 "NULLIF(json_extract(d.bib_data,'$.date'),''), "
                 "NULLIF(json_extract(d.bib_data,'$.year'),''), "
                 "json_extract(d.bib_data,'$.extra.year')),1,4) AS INTEGER)")
        if year_from is not None:
            extra_where += f' AND {yexpr} >= ?'
            params.append(int(year_from))
        if year_to is not None:
            extra_where += f' AND {yexpr} <= ?'
            params.append(int(year_to))
    return extra_where, params


# ── 检索覆盖率 (判定层先验, 2026-12-03) ────────────────
# 回答「这次检索覆盖了什么分母」: 全库多少篇、多少篇无文本、
# 哪些增强通道为空、哪些过滤器在起作用。零命中时同样返回。

_COV_CACHE = {}      # {(collection, index_version): (ts, data)}
_COV_TTL = 60.0      # 秒; 入库会改 docs_total 但 index_version 不变


def _table_count(conn, table: str, where: str = '') -> int:
    try:
        sql = f"SELECT COUNT(*) FROM {table}"
        if where:
            sql += f" WHERE {where}"
        return conn.execute(sql).fetchone()[0]
    except sqlite3.OperationalError:
        return 0


def shelf_coverage(conn, collection: str, label: str = None,
                   exclude: str = None, year_from=None,
                   year_to=None) -> dict:
    """单书架覆盖率快照 (缓存 60s; reindex 预写的计数优先)。

    docs_no_text: 全库口径 (不随 label/exclude 变) —— 分母要稳定,
    排除效果由 labels_excluded 说明。
    """
    try:
        meta = dict(conn.execute("SELECT key, value FROM index_meta"))
    except sqlite3.OperationalError:
        meta = {}
    version = f"{meta.get('built_at', '')}|{meta.get('schema', '')}"
    key = (collection, version)
    now = time.time()
    hit = _COV_CACHE.get(key)
    if hit and now - hit[0] < _COV_TTL:
        return dict(hit[1])

    total = _table_count(conn, 'documents')
    no_text = None
    try:
        pre = int(meta.get('docs_no_text'))
        pre_total = int(meta.get('docs_total'))
        if pre >= 0 and pre_total == total:
            no_text = pre          # reindex 预写且篇数未变
    except (TypeError, ValueError):
        no_text = None
    if no_text is None:
        # 同上: 一次 DISTINCT 代替逐篇 NOT EXISTS (FTS doc_id 无索引)
        have = conn.execute(
            "SELECT COUNT(DISTINCT doc_id) FROM blocks_fts").fetchone()[0]
        no_text = max(0, total - have)

    ent = _table_count(conn, 'entities')
    cards = _table_count(conn, 'doc_cards',
                         "kind = 'entity' AND status = 'reviewed'")
    ann = _table_count(conn, 'annotations')
    toc = _table_count(conn, 'doc_toc_nodes')
    fields = []
    if toc == 0:
        fields.append('toc')
    if ent == 0:
        fields.append('entities')
    if cards == 0:
        fields.append('doc_cards')
    if ann == 0:
        fields.append('annotations')

    data = {
        'docs_total': total,
        'docs_searchable': total - no_text,
        'docs_no_text': no_text,
        'shelves_searched': [collection],
        'shelves_skipped': [],
        'labels_excluded': {
            'label': label, 'exclude': exclude,
            'year_from': year_from, 'year_to': year_to},
        'fields_not_indexed': fields,
        'enhancement': {'entities': ent, 'doc_cards_reviewed': cards,
                        'annotations': ann, 'toc_nodes': toc},
    }
    _COV_CACHE[key] = (now, data)
    if len(_COV_CACHE) > 64:
        _COV_CACHE.clear()
    return dict(data)



def search_verify(query: str, collection: str,
                  limit: int = 5000, offset: int = 0,
                  max_blocks: int = 100000) -> dict:
    """verify 穷尽通道 (召回契约 §4/§6, X-7, 2026-12-03): 按短语穷尽全部
    出现位置——raw 原文列 trigram 短语检索 + 繁简/OCR 混淆变体 OR,
    游标分页 (limit/offset), 超 max_blocks 标 truncated (不可穷尽)。
    与 discover (search/search_grouped) 的分工: discover 管文档级最大召回,
    verify 管「出现过、在哪」——不排序不筛相关度。

    不变量: 变体截断/混淆截断逐条记 relaxation; 零命中也回 variants
    (「查无」必须带已试通道账, L-5)。"""
    conn = get_conn(collection)
    try:
        phrase = ''.join(ch for ch in query
                         if ch not in _FTS_STRIP).strip()
        if not phrase:
            return {'query': query, 'collection': collection,
                    'total': 0, 'offset': offset, 'limit': limit,
                    'truncated': False, 'has_more': False,
                    'results': [], 'variants': [],
                    'relaxation': [{'step': 'empty_query'}],
                    'coverage': shelf_coverage(conn, collection)}
        variants = sorted(_all_variants(phrase))
        relaxation: list[dict] = []
        if len(variants) > 32:
            relaxation.append({'step': 'variant_truncated', 'token': phrase,
                               'kept': 32, 'total': len(variants)})
            variants = variants[:32]
        if _CONFUSIONS:
            conf = _confusion_variants(phrase, variants)
            budget = max(0, 64 - len(variants))
            if len(conf) > budget:
                relaxation.append({'step': 'confusion_truncated',
                                   'token': phrase, 'kept': budget,
                                   'total': len(conf)})
                conf = conf[:budget]
            variants = variants + conf
        match_expr = ' OR '.join(f'raw:"{v}"' for v in variants)
        total = conn.execute(
            "SELECT COUNT(*) FROM blocks_fts WHERE blocks_fts MATCH ?",
            (match_expr,)).fetchone()[0]
        rows = conn.execute(
            "SELECT doc_id, page_num, block_num, raw FROM blocks_fts "
            "WHERE blocks_fts MATCH ? "
            "ORDER BY doc_id, page_num, block_num LIMIT ? OFFSET ?",
            (match_expr, limit, offset)).fetchall()
        results = []
        for doc_id, page_num, block_num, raw in rows:
            raw = raw or ''
            pos = -1
            for v in variants:
                pos = raw.find(v)
                if pos >= 0:
                    break
            excerpt = (raw[max(0, pos - 60): pos + len(phrase) + 80]
                       if pos >= 0 else raw[:200])
            results.append({'doc_id': doc_id, 'page_num': page_num,
                            'block_num': block_num,
                            'channels': ['verify_phrase'],
                            'excerpt': excerpt})
        return {'query': query, 'collection': collection,
                'total': total, 'offset': offset, 'limit': limit,
                'truncated': total > max_blocks,
                'has_more': offset + len(results) < total,
                'max_blocks': max_blocks,
                'results': results, 'variants': variants[:16],
                'relaxation': relaxation,
                'coverage': shelf_coverage(conn, collection)}
    finally:
        conn.close()


def search(query: str, collection: str,
           limit: int = 20, offset: int = 0,
           source_type: str = None, doc_id: int = None,
           label: str = None, exclude: str = None,
           year_from: int = None, year_to: int = None,
           meta: dict = None) -> list[dict]:
    """全文搜索，返回匹配块列表 (rank 序, 分页).

    source_type: 'primary'/'secondary'/'reference' 之一，用于按来源类型过滤。
    doc_id: 给定时只搜该文档 (用于分组视图展开单篇)。
    label/exclude: 块标签白/黑名单 (逗号分隔), 批 A2 (2026-11-05)。
    year_from/year_to: bib_data 年份范围 (未填日期文献不命中)。
    meta: 传入 dict 时回填 {'relaxation': [...]} (变体截断显式报告,
          召回契约不变量 2; 2026-12-02)。
    """
    conn = get_conn(collection)
    try:
        match_expr, like_terms, relaxation = _fts_plan_ex(
            query, _entity_expansions(conn, query))
        if meta is not None:
            meta['relaxation'] = relaxation
            meta['coverage'] = shelf_coverage(
                conn, collection, label, exclude, year_from, year_to)
        if not match_expr and not like_terms:
            return []

        extra_where, filter_params = _search_filters(
            source_type, doc_id, label, exclude, year_from, year_to)
        fts_where, fts_params = _fts_where(match_expr, like_terms)

        rows = conn.execute(
            f'''SELECT f.doc_id, f.page_num, f.block_num,
                      d.filename, d.title, d.cite_key
                FROM blocks_fts f
                JOIN documents d ON d.id = f.doc_id
                WHERE {fts_where}{extra_where}
                {'ORDER BY rank' if match_expr else 'ORDER BY f.rowid'}
                LIMIT ? OFFSET ?''',
            fts_params + filter_params + [limit, max(0, offset)]
        ).fetchall()
    finally:
        conn.close()

    return [dict(r) for r in rows]


def count_hits(query: str, collection: str,
               source_type: str = None, doc_id: int = None,
               label: str = None, exclude: str = None,
               year_from: int = None, year_to: int = None) -> dict:
    """统计命中规模: 匹配块总数 + 涉及文献数."""
    conn = get_conn(collection)
    try:
        match_expr, like_terms = _fts_plan(query, _entity_expansions(conn, query))
        if not match_expr and not like_terms:
            return {"blocks": 0, "docs": 0}

        extra_where, filter_params = _search_filters(
            source_type, doc_id, label, exclude, year_from, year_to)
        fts_where, fts_params = _fts_where(match_expr, like_terms)

        row = conn.execute(
            f'''SELECT COUNT(*) AS blocks, COUNT(DISTINCT f.doc_id) AS docs
                FROM blocks_fts f
                JOIN documents d ON d.id = f.doc_id
                WHERE {fts_where}{extra_where}''',
            fts_params + filter_params
        ).fetchone()
    finally:
        conn.close()
    return {"blocks": row["blocks"], "docs": row["docs"]}


def _search_grouped_core(query: str, collection: str,
                        source_type: str = None, limit: int = 2000,
                   label: str = None, exclude: str = None,
                   year_from: int = None, year_to: int = None,
                   deep: bool = False, provider_id: str = None) -> dict:
    """按文档聚合命中 (召回契约 2026-12-02 + X-8 弱 AND, 2026-12-03):
    双通道并集 + 通道标注。

    - block_cooc: 块级 AND (词同块共现, 强证据通道, 保留)
    - doc_cooc: 文档级弱 AND (X-8): 逐词文档集**并集**——≥1 词即入池,
      命中词数 tok_n 随行返回供判定层加权; 精度归判定层 (召回导向裁定)
    - IDF 自动停用 (X-8 双轨停用词的自动层): df 占比 > _IDF_DROP_RATIO
      的词不参与并集与计数 (非判别词), 逐词记 relaxation (stopword_idf);
      全部词都被 IDF 剔除时保底取 df 最小的一个。人工层 =
      xsf/data/query_stopwords.tsv (X-6, plan 级过滤)
    排序: block_cooc 在前 (命中块数降序/最佳 rank), doc_cooc 按 tok_n
    降序, 其后 toc/title/transcript。

    返回 {'groups', 'total_docs', 'total_blocks', 'doc_cooc_docs',
          'truncated', 'relaxation', 'coverage'}；groups 截断于 limit,
    总数不受截断影响。"""
    extra_where, filter_params = _search_filters(
        source_type, None, label, exclude, year_from, year_to)

    conn = get_conn(collection)
    try:
        match_expr, like_terms, relaxation = _fts_plan_ex(
            query, _entity_expansions(conn, query))
        cov = shelf_coverage(conn, collection, label, exclude,
                             year_from, year_to)
        empty = {'groups': [], 'total_docs': 0, 'total_blocks': 0,
                 'doc_cooc_docs': 0, 'title_docs': 0, 'transcript_docs': 0,
                 'toc_docs': 0, 'truncated': False, 'relaxation': relaxation,
                 'coverage': cov}
        if not match_expr and not like_terms:
            return empty

        # ① 块级通道 (AND, 词同块共现)
        fts_where, fts_params = _fts_where(match_expr, like_terms)
        rank_sel = ('MIN(f.rank) AS best_rank' if match_expr
                    else 'MIN(f.rowid) AS best_rank')
        rows = conn.execute(
            f'''SELECT f.doc_id, d.filename, d.title, d.cite_key,
                       COUNT(*) AS hit_count, {rank_sel}
                FROM blocks_fts f
                JOIN documents d ON d.id = f.doc_id
                WHERE {fts_where}{extra_where}
                GROUP BY f.doc_id
                ORDER BY hit_count DESC, best_rank ASC''',
            fts_params + filter_params
        ).fetchall()
        block_docs = {r['doc_id']: dict(r) for r in rows}
        total_blocks = sum(r['hit_count'] for r in rows)

        # ② 文档级通道 (X-8 弱 AND): 逐词文档集 → 并集 (≥1 词即入),
        # tok_n = 命中词数; IDF 自动剔除非判别词 (双轨停用词的自动层)。
        # 与 alias 扩展正交; token 序与 _fts_plan_parts 对齐 (同一过滤口径)。
        parts, like_groups, _ = _fts_plan_parts(query)
        tokens = _plan_tokens(query)
        tok_parts = [t for t in tokens if len(t) >= 3]
        tok_likes = [t for t in tokens if len(t) < 3]
        docs_total = max(1, cov.get('docs_searchable') or 1)
        sets: list[tuple[str, set]] = []
        for part, tok in zip(parts, tok_parts):
            sset = {r[0] for r in conn.execute(
                f'SELECT DISTINCT f.doc_id FROM blocks_fts f '
                f'JOIN documents d ON d.id = f.doc_id '
                f'WHERE blocks_fts MATCH ?{extra_where}',
                [part] + filter_params)}
            sets.append((tok, sset))
        for variants, tok in zip(like_groups, tok_likes):
            cond, vparams = _fts_where('', [variants])
            sset = {r[0] for r in conn.execute(
                f'SELECT DISTINCT f.doc_id FROM blocks_fts f '
                f'JOIN documents d ON d.id = f.doc_id '
                f'WHERE {cond}{extra_where}',
                vparams + filter_params)}
            sets.append((tok, sset))
        dropped_idf = []
        kept_sets: list[tuple[str, set]] = []
        for tok, sset in sets:
            if len(sset) / docs_total > _IDF_DROP_RATIO:
                dropped_idf.append((tok, sset))
            else:
                kept_sets.append((tok, sset))
        if dropped_idf:
            if not kept_sets:  # 全是高频词 → 保底取 df 最小的一个
                kept_sets = [min(dropped_idf, key=lambda x: len(x[1]))]
            relaxation.extend(
                {'step': 'stopword_idf', 'token': tok,
                 'df': len(sset), 'ratio': round(len(sset) / docs_total, 3)}
                for tok, sset in dropped_idf
                if (tok, sset) not in kept_sets)
        doc_union: dict[int, int] = {}
        for tok, sset in kept_sets:
            for did in sset:
                doc_union[did] = doc_union.get(did, 0) + 1
        doc_intersect = set(doc_union)  # 兼容并集下游 (toc deep 候选等)

        # ③ 目录树通道 (2026-12-02 PageIndex P1): 节点命中 + 范围内块加权
        toc_hits = _toc_hits(conn, query)
        section_hits = (_section_hits(conn, match_expr, like_terms, toc_hits)
                        if toc_hits else {})
        # ④ 题名 / 转录通道 (2026-12-02 步5): 整句 LIKE, 书目/转录量级小不走 FTS
        probe = ''.join(_query_tokens(query)) or query.strip()
        title_docs, transcript_docs = set(), set()
        if len(probe) >= 2:
            esc = (probe.replace('\\', '\\\\').replace('%', r'\%')
                   .replace('_', r'\_'))
            like = f'%{esc}%'
            try:
                for r in conn.execute(
                        "SELECT id FROM documents WHERE title LIKE ? "
                        "ESCAPE '\\' OR author LIKE ? ESCAPE '\\' "
                        "OR cite_key LIKE ? ESCAPE '\\'",
                        [like, like, like]):
                    title_docs.add(r[0])
            except sqlite3.OperationalError:
                pass
            try:
                for r in conn.execute(
                        "SELECT DISTINCT doc_id FROM manual_transcripts "
                        "WHERE text LIKE ? ESCAPE '\\'", [like]):
                    transcript_docs.add(r[0])
            except sqlite3.OperationalError:
                pass

        deep_docs = set()
        if deep:
            # P3 深度模式: 对已召回文献的目录树做一次 LLM 选节点,
            # 只补结构信号, 不改变全库召回 (不做前置路由)
            cand_ids, seen = [], set()
            for i in (list(block_docs) + list(doc_intersect)
                      + list(title_docs) + list(toc_hits)):
                if i not in seen:
                    seen.add(i)
                    cand_ids.append(i)
            cand_ids = cand_ids[:8]
            cand = [{'doc_id': i,
                     'title': (block_docs.get(i) or {}).get('title') or ''}
                    for i in cand_ids]
            from .toc_deep import deep_pick
            picks = deep_pick(conn, query, cand, provider_id)
            if picks:
                nids = [n for v in picks.values() for n in v]
                ph = ','.join('?' * len(nids))
                for r in conn.execute(
                        f"SELECT id, doc_id, label, path, start_page, "
                        f"end_page, page_kind, status, source, depth "
                        f"FROM doc_toc_nodes WHERE id IN ({ph})", nids):
                    toc_hits.setdefault(r['doc_id'], []).append(dict(r))
                section_hits = _section_hits(
                    conn, match_expr, like_terms, toc_hits)
                deep_docs = set(picks)

        # ⑤ 并集 + 通道标注
        all_ids = (set(block_docs) | doc_intersect | title_docs
                   | transcript_docs | set(toc_hits))
        if not all_ids:
            return empty
        ph = ','.join('?' * len(all_ids))
        meta = {r['id']: r for r in conn.execute(
            f'SELECT id, filename, title, cite_key FROM documents '
            f'WHERE id IN ({ph})', list(all_ids))}
        groups = []
        for did in all_ids:
            m = meta.get(did)
            if m is None:
                continue
            if did in block_docs:
                g = dict(block_docs[did])
                g['channels'] = ['block_cooc']
                # 块级 AND = 全部保留词同块共现 → tok_n = 保留词数
                g['tok_n'] = len(kept_sets)
                if did in toc_hits:
                    g['section_hits'] = section_hits.get(did, 0)
                    g['deep_picked'] = did in deep_docs
                    g['toc_via'] = ('lex' if any(
                        n.get('via') == 'lex' for n in toc_hits[did])
                        else 'sem')
                    g['section_path'] = toc_hits[did][0]['path']
                    g['section_page'] = toc_hits[did][0]['start_page']
                    g['section_kind'] = toc_hits[did][0]['page_kind']
            elif did in toc_hits:
                n0 = toc_hits[did][0]
                g = {'doc_id': did, 'filename': m['filename'],
                     'title': m['title'], 'cite_key': m['cite_key'],
                     'hit_count': 0, 'best_rank': 0,
                     'channels': ['toc'], 'expandable': False,
                     'section_path': n0['path'],
                     'section_page': n0['start_page'],
                     'section_kind': n0['page_kind'],
                     'section_count': len(toc_hits[did]),
                     'toc_via': ('lex' if any(
                         n.get('via') == 'lex' for n in toc_hits[did])
                         else 'sem'),
                     'deep_picked': did in deep_docs}
            elif did in doc_union:
                g = {'doc_id': did, 'filename': m['filename'],
                     'title': m['title'], 'cite_key': m['cite_key'],
                     'hit_count': 0, 'best_rank': 0,
                     'tok_n': doc_union.get(did, 0),
                     'channels': ['doc_cooc']}
            elif did in title_docs:
                g = {'doc_id': did, 'filename': m['filename'],
                     'title': m['title'], 'cite_key': m['cite_key'],
                     'hit_count': 0, 'best_rank': 0,
                     'channels': ['title'], 'expandable': False}
            else:   # transcript
                g = {'doc_id': did, 'filename': m['filename'],
                     'title': m['title'], 'cite_key': m['cite_key'],
                     'hit_count': 0, 'best_rank': 0,
                     'channels': ['transcript'], 'expandable': False}
            groups.append(g)
        # 章节名命中 (toc) 强于跨块共现与书名: 目录是作者给的结构信号
        order = {'block_cooc': 0, 'toc': 1, 'doc_cooc': 2,
                 'title': 3, 'transcript': 4}
        if toc_hits or deep_docs:
            # 有目录命中时按「结构信号」优先: toc 组与范围内占比高的块组
            # 排最前, 其余保持原通道序 (不改变无目录查询的排序)
            def _sk(g):
                hc = g.get('hit_count') or 0
                sh = g.get('section_hits') or 0
                ratio = sh / hc if hc else 0
                structural = (('toc' in g['channels']
                               and g.get('toc_via') == 'lex')
                              or (hc and ratio >= 0.5))
                return (0 if structural else 1,
                        order.get(g['channels'][0], 9),
                        -ratio, -hc, g['best_rank'])
            groups.sort(key=_sk)
        else:
            def _wk(g):
                # doc_cooc (弱 AND) 用命中词数排序, 其余用命中块数
                primary = (-(g.get('tok_n') or 0)
                           if g['channels'][0] == 'doc_cooc'
                           else -g['hit_count'])
                return (order.get(g['channels'][0], 9), primary,
                        g['best_rank'])
            groups.sort(key=_wk)
        return {'groups': groups[:max(1, int(limit))],
                'total_docs': len(groups),
                'total_blocks': total_blocks,
                'doc_cooc_docs': sum(
                    1 for g in groups if g['channels'] == ['doc_cooc']),
                'title_docs': len(title_docs),
                'transcript_docs': len(transcript_docs),
                'toc_docs': len(toc_hits),
                'truncated': len(groups) > max(1, int(limit)),
                'relaxation': relaxation,
                'coverage': cov}
    finally:
        conn.close()


# ── 零命中降级链 (召回契约步 4, 2026-12-02) ─────────────

def _token_term(token: str):
    """单 token 的检索原子: ('fts', expr) 或 ('like', variants)。"""
    variants = sorted(_all_variants(token))
    if not variants:
        return None
    if len(token) >= 3:
        return ('fts', '(' + ' OR '.join(f'"{v}"' for v in variants) + ')')
    return ('like', variants)


def _token_doc_freq(conn, token: str, extra_where: str, params: list) -> int:
    """单 token 的文档频次 (与主路同变体口径), 供「丢稀有词」选择。"""
    term = _token_term(token)
    if term is None:
        return 0
    if term[0] == 'fts':
        return conn.execute(
            f'SELECT COUNT(DISTINCT f.doc_id) FROM blocks_fts f '
            f'JOIN documents d ON d.id = f.doc_id '
            f'WHERE blocks_fts MATCH ?{extra_where}',
            [term[1]] + params).fetchone()[0]
    cond, cparams = _fts_where('', [term[1]])
    return conn.execute(
        f'SELECT COUNT(DISTINCT f.doc_id) FROM blocks_fts f '
        f'JOIN documents d ON d.id = f.doc_id '
        f'WHERE {cond}{extra_where}',
        cparams + params).fetchone()[0]


def _lines_like_groups(collection: str, term: str, source_type: str = None,
                       year_from=None, year_to=None) -> dict:
    """原文子串通道: lines.text LIKE %term% → {doc_id: 命中行数}。

    必须查 lines 原文 —— blocks_fts.text 是 jieba 切词后空格连接的词串,
    跨词边界的子串在里面查不到。标签/排除过滤无块语义, 不适用
    (调用方在 relaxation 记录里注明近似性)。
    """
    conn = get_conn(collection)
    try:
        extra_where, params = _search_filters(
            source_type, None, None, None, year_from, year_to)
        esc = (term.replace('\\', '\\\\').replace('%', r'\%')
               .replace('_', r'\_'))
        rows = conn.execute(
            f'''SELECT l.doc_id, COUNT(*) AS n FROM lines l
                JOIN documents d ON d.id = l.doc_id
                WHERE l.text LIKE ? ESCAPE '\\'{extra_where}
                GROUP BY l.doc_id ORDER BY n DESC''',
            [f'%{esc}%'] + params).fetchall()
        return {r['doc_id']: r['n'] for r in rows}
    finally:
        conn.close()


def _deletion_variants(term: str, cap: int = 3) -> list[str]:
    """1 字删除变体 (治 OCR 多字/衍字), 从前到后, 限 cap 个。"""
    out = []
    for i in range(len(term)):
        v = term[:i] + term[i + 1:]
        if len(v) >= 2 and v not in out:
            out.append(v)
        if len(out) >= cap:
            break
    return out


def _relaxed_groups(collection: str, hits: dict, channel: str) -> list[dict]:
    """lines-LIKE 命中 → 分组结构 (不可块级展开, hit_count=命中行数)。"""
    if not hits:
        return []
    conn = get_conn(collection)
    try:
        ph = ','.join('?' * len(hits))
        meta = {r['id']: r for r in conn.execute(
            f'SELECT id, filename, title, cite_key FROM documents '
            f'WHERE id IN ({ph})', list(hits))}
        groups = []
        for did, n in hits.items():
            m = meta.get(did)
            if m is None:
                continue
            groups.append({'doc_id': did, 'filename': m['filename'],
                           'title': m['title'], 'cite_key': m['cite_key'],
                           'hit_count': n, 'best_rank': 0,
                           'channels': [channel], 'expandable': False})
        groups.sort(key=lambda g: -g['hit_count'])
        return groups
    finally:
        conn.close()


def search_grouped(query: str, collection: str,
                   source_type: str = None, limit: int = 2000,
                   label: str = None, exclude: str = None,
                   year_from: int = None, year_to: int = None,
                   relax: bool = True, deep: bool = False,
                   provider_id: str = None) -> dict:
    """双通道分组检索 + 零命中降级链 (召回契约步 4)。

    零命中时按序尝试 (每次尝试都记入 relaxation):
      ① drop_rare_token: 丢掉文档频次最低的词后重试
      ② substring: 最长词走 lines 原文 LIKE (跨词边界/切词不一致兜底)
      ③ fuzzy: 最长词做 1 字删除变体走 lines 原文 LIKE (OCR 衍字)
    降级结果的 groups 带 expandable=False (无块级定位)；
    drop_rare 成功时带 effective_query 供块级展开复用。
    """
    res = _search_grouped_core(query, collection, source_type, limit,
                               label, exclude, year_from, year_to,
                               deep=deep, provider_id=provider_id)
    if res['total_docs'] or not relax:
        return res

    attempts = []
    tokens = _query_tokens(query)

    # ① 丢稀有词
    if len(tokens) >= 2:
        conn = get_conn(collection)
        try:
            extra_where, filter_params = _search_filters(
                source_type, None, label, exclude, year_from, year_to)
            freqs = [(t, _token_doc_freq(conn, t, extra_where, filter_params))
                     for t in tokens]
        finally:
            conn.close()
        zero = [t for t, n in freqs if n == 0]
        if zero:
            removed = zero
        else:
            removed = [min(freqs, key=lambda x: x[1])[0]]
        new_q = ' '.join(t for t in tokens if t not in removed)
        if new_q:
            r2 = _search_grouped_core(new_q, collection, source_type, limit,
                                      label, exclude, year_from, year_to)
            attempts.append({'step': 'drop_rare_token',
                             'removed': '/'.join(removed),
                             'added_docs': r2['total_docs']})
            if r2['total_docs']:
                r2['relaxation'] = res['relaxation'] + attempts
                r2['effective_query'] = new_q
                r2['relaxed'] = True
                return r2

    term = max(tokens, key=len) if tokens else ''

    # ② 原文子串
    if len(term) >= 2:
        hits = _lines_like_groups(collection, term, source_type,
                                  year_from, year_to)
        attempts.append({'step': 'substring', 'token': term,
                         'added_docs': len(hits)})
        if hits:
            groups = _relaxed_groups(collection, hits, 'substring')
            cap = max(1, int(limit))
            return {'groups': groups[:cap],
                    'total_docs': len(groups),
                    'total_blocks': sum(g['hit_count'] for g in groups),
                    'doc_cooc_docs': 0,
                    'truncated': len(groups) > cap,
                    'relaxation': res['relaxation'] + attempts,
                    'effective_query': term, 'relaxed': True}

    # ③ 模糊: 1 字删除变体
    if len(term) >= 3:
        for var in _deletion_variants(term):
            hits = _lines_like_groups(collection, var, source_type,
                                      year_from, year_to)
            attempts.append({'step': 'fuzzy', 'token': var,
                             'added_docs': len(hits)})
            if hits:
                groups = _relaxed_groups(collection, hits, 'fuzzy')
                cap = max(1, int(limit))
                return {'groups': groups[:cap],
                        'total_docs': len(groups),
                        'total_blocks': sum(g['hit_count'] for g in groups),
                        'doc_cooc_docs': 0,
                        'truncated': len(groups) > cap,
                        'relaxation': res['relaxation'] + attempts,
                        'effective_query': var, 'relaxed': True}

    res['relaxation'] = res['relaxation'] + attempts
    return res


def expansions_for(query: str, collection: str) -> dict:
    """对外: 查询词的实体别名扩展 {词: [变体, ...]} (供检索页提示)."""
    conn = get_conn(collection)
    try:
        return _entity_expansions(conn, query)
    finally:
        conn.close()


def get_block_lines(doc_id: int, page_num: int, block_num: int,
                    collection: str) -> list[str]:
    """取某块的原始文本行"""
    conn = get_conn(collection)
    try:
        rows = conn.execute(
            '''SELECT text FROM lines
               WHERE doc_id = ? AND page_num = ? AND block_num = ?
               ORDER BY line_num''',
            (doc_id, page_num, block_num)
        ).fetchall()
    finally:
        conn.close()
    return [r['text'] for r in rows]


def get_context(doc_id: int, page_num: int, block_num: int,
                radius: int = 1, collection: str = None) -> list[dict]:
    """取命中块周围 ±radius 个块的全部行"""
    conn = get_conn(collection)
    try:
        rows = conn.execute(
            '''SELECT block_num, line_num, text FROM lines
               WHERE doc_id = ? AND page_num = ?
                 AND block_num BETWEEN ? AND ?
               ORDER BY block_num, line_num''',
            (doc_id, page_num,
             block_num - radius, block_num + radius)
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]
