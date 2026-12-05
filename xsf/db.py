import json
import sqlite3
from .config import get_db_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cite_key TEXT,
    title TEXT,
    author TEXT,
    filename TEXT NOT NULL,
    page_count INTEGER,
    doc_type TEXT DEFAULT 'born-digital',
    is_primary BOOLEAN DEFAULT 1,
    is_secondary BOOLEAN DEFAULT 0,
    is_reference BOOLEAN DEFAULT 0,
    source_tags TEXT DEFAULT '["primary"]',
    bib_type TEXT DEFAULT NULL,
    bib_data TEXT DEFAULT NULL,
    linked_pdf TEXT DEFAULT NULL,
    lang TEXT DEFAULT 'zh',
    tri_rows INTEGER DEFAULT NULL,
    page_map TEXT DEFAULT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    UNIQUE(filename)
);

CREATE TABLE IF NOT EXISTS lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_num INTEGER NOT NULL,
    block_num INTEGER NOT NULL,
    line_num INTEGER NOT NULL,
    text TEXT NOT NULL,
    bbox TEXT,
    block_label TEXT,
    page_w INTEGER,
    page_h INTEGER,
    gloss TEXT,
    trans TEXT,
    translit TEXT,
    draft_flags TEXT
);

CREATE INDEX IF NOT EXISTS idx_lines_doc_page
    ON lines(doc_id, page_num);
CREATE INDEX IF NOT EXISTS idx_lines_doc_block
    ON lines(doc_id, page_num, block_num);

CREATE TABLE IF NOT EXISTS ocr_page_state (
    doc_id INTEGER NOT NULL,
    page_num INTEGER NOT NULL,
    status TEXT NOT NULL,          -- done | error
    error TEXT,
    updated_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (doc_id, page_num)
);

CREATE VIRTUAL TABLE IF NOT EXISTS blocks_fts USING fts5(
    doc_id UNINDEXED,
    page_num UNINDEXED,
    block_num UNINDEXED,
    text,        -- jieba 切词串 (词面检索)
    trans,       -- 译文
    raw,         -- 原文 (去 HTML 标签; 短语检索, 2026-12-02 召回契约步5)
    translit,    -- 拉丁转写 (满文/蒙文等)
    tokenize='trigram'
);
CREATE VIRTUAL TABLE IF NOT EXISTS cards_fts USING fts5(
    card_id UNINDEXED,
    kind UNINDEXED,
    doc_id UNINDEXED,
    title UNINDEXED,
    text,
    tokenize='trigram'
);

CREATE TABLE IF NOT EXISTS page_regions (
    doc_id INTEGER NOT NULL,
    page_num INTEGER NOT NULL,
    region_idx INTEGER NOT NULL,          -- 阅读顺序 (1 起)
    bbox TEXT NOT NULL,                   -- [x0,y0,x1,y1] 150dpi 坐标空间
    direction TEXT NOT NULL DEFAULT 'h',  -- h 横排 | v_rtl 竖右起 | v_ltr 竖左起
    created_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (doc_id, page_num, region_idx)
);
"""


def get_conn(collection: str, create: bool = False) -> sqlite3.Connection:
    """打开书架 DB. 默认 mode=rw 禁止 sqlite 静默创建新文件:
    查询已删除书架时应报错, 而不是悄悄造出一个空壳 xsf.db 让书架「复活」.
    create=True 仅用于 init_db 建库."""
    path = get_db_path(collection)
    mode = 'rwc' if create else 'rw'
    if mode == 'rw':
        if not path.exists():
            raise sqlite3.OperationalError(f'书架 DB 不存在: {path}')
        if path.stat().st_size == 0:
            raise sqlite3.OperationalError(f'书架 DB 为空壳 (0 字节): {path}')
    conn = sqlite3.connect(path.as_uri() + f'?mode={mode}', uri=True, timeout=30)
    conn.execute('PRAGMA foreign_keys = ON')
    conn.row_factory = sqlite3.Row
    return conn


def rebuild_entity_names(conn) -> int:
    """B2 (2026-11-07): entities → entity_names 拆表全量重建.

    canonical + aliases(JSON 数组) 全部展开成一行一名; aliases JSON
    解析在 Python 侧 (脏数据只跳过该实体, 不炸 SQL json_each)。
    全量重建幂等, 实体量级书架内数百, 代价可忽略。返回写入行数。
    调用时机: entities/aliases 的任何写点之后 + 迁移回填。
    自愈: 表不存在时现建 (CLI/直连 get_conn 不走 lifespan 迁移也能用)。
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entity_names (
            entity_id INTEGER NOT NULL,
            name TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_entity_names_entity
            ON entity_names(entity_id)
    """)
    names: list[tuple[int, str]] = []
    for eid, canonical, aliases in conn.execute(
            "SELECT id, canonical, aliases FROM entities"):
        seen: set[str] = set()
        cand = [canonical]
        try:
            arr = json.loads(aliases) if aliases else []
            if isinstance(arr, list):
                cand.extend(a for a in arr if isinstance(a, str))
        except (ValueError, TypeError):
            pass
        for raw in cand:
            n = (raw or '').strip()
            if n and n not in seen:
                seen.add(n)
                names.append((eid, n))
    conn.execute("DELETE FROM entity_names")
    conn.executemany(
        "INSERT INTO entity_names(entity_id, name) VALUES (?, ?)", names)
    return len(names)


def _migrate(conn):
    """给旧 DB 补列: lines 表 bbox/block_label (P1); documents 表 source_type (P2);
    lines.suspect + ocr_page_state (P3, 2026-09-06)."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(lines)")}
    if "bbox" not in cols:
        conn.execute("ALTER TABLE lines ADD COLUMN bbox TEXT")
    if "block_label" not in cols:
        conn.execute("ALTER TABLE lines ADD COLUMN block_label TEXT")
    if "page_w" not in cols:
        conn.execute("ALTER TABLE lines ADD COLUMN page_w INTEGER")
    if "page_h" not in cols:
        conn.execute("ALTER TABLE lines ADD COLUMN page_h INTEGER")
    if "suspect" not in cols:
        conn.execute("ALTER TABLE lines ADD COLUMN suspect TEXT")
    # 两制转录 (P2, 2026-10-17): 非中文语种 OCR 直接产出拉丁化文本 (text 列),
    # 词对照/流畅译文为可空平行层; documents.lang 驱动工位页单行/三行渲染
    # 设计: mem 小书房/design/完善路线图.md P2 (用户裁定: 拉丁化原文复用 text 列)
    if "gloss" not in cols:
        conn.execute("ALTER TABLE lines ADD COLUMN gloss TEXT")
    if "trans" not in cols:
        conn.execute("ALTER TABLE lines ADD COLUMN trans TEXT")
    if "translit" not in cols:
        conn.execute("ALTER TABLE lines ADD COLUMN translit TEXT")
    # P2c AI 草稿标记 (2026-10-17): JSON {"gloss":"ai",...} — autofill 写入打标,
    # 人工修订该列 (值变) 后自动清除; 未变列的标记跨保存保留
    if "draft_flags" not in cols:
        conn.execute("ALTER TABLE lines ADD COLUMN draft_flags TEXT")
    doc_cols2 = {row[1] for row in conn.execute("PRAGMA table_info(documents)")}
    if "lang" not in doc_cols2:
        conn.execute("ALTER TABLE documents ADD COLUMN lang TEXT DEFAULT 'zh'")
    if "tri_rows" not in doc_cols2:
        conn.execute("ALTER TABLE documents ADD COLUMN tri_rows INTEGER DEFAULT NULL")
    if "page_map" not in doc_cols2:
        conn.execute("ALTER TABLE documents ADD COLUMN page_map TEXT DEFAULT NULL")
    # 语料包台账 (P3, 2026-10-17): .sqpkg 导出记录 (导出中心数据源)
    # 受控词表 (P4 渐进, 2026-10-18 实体类别先行): kind='entity_category' 等
    conn.execute("""
        CREATE TABLE IF NOT EXISTS vocabs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            term TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(kind, term)
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS export_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exported_at TEXT DEFAULT (datetime('now')),
            pkg_type TEXT NOT NULL,
            doc_ids TEXT NOT NULL,
            filename TEXT NOT NULL,
            edits_count INTEGER DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ocr_page_state (
            doc_id INTEGER NOT NULL,
            page_num INTEGER NOT NULL,
            status TEXT NOT NULL,
            error TEXT,
            updated_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (doc_id, page_num)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS page_regions (
            doc_id INTEGER NOT NULL,
            page_num INTEGER NOT NULL,
            region_idx INTEGER NOT NULL,
            bbox TEXT NOT NULL,
            direction TEXT NOT NULL DEFAULT 'h',
            created_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (doc_id, page_num, region_idx)
        )
    """)

    doc_cols = {row[1] for row in conn.execute("PRAGMA table_info(documents)")}
    if "is_primary" not in doc_cols:
        conn.execute("ALTER TABLE documents ADD COLUMN is_primary BOOLEAN DEFAULT 1")
    if "is_secondary" not in doc_cols:
        conn.execute("ALTER TABLE documents ADD COLUMN is_secondary BOOLEAN DEFAULT 0")
    if "is_reference" not in doc_cols:
        conn.execute("ALTER TABLE documents ADD COLUMN is_reference BOOLEAN DEFAULT 0")

    if "source_tags" not in doc_cols:
        conn.execute(
            "ALTER TABLE documents ADD COLUMN source_tags TEXT DEFAULT '[\"primary\"]'"
        )
        rows = conn.execute(
            "SELECT id, is_primary, is_secondary, is_reference FROM documents"
        ).fetchall()
        for r in rows:
            tags = []
            if r["is_primary"]:
                tags.append("primary")
            if r["is_secondary"]:
                tags.append("secondary")
            if r["is_reference"]:
                tags.append("reference")
            if not tags:
                tags = ["primary"]
            conn.execute(
                "UPDATE documents SET source_tags = ? WHERE id = ?",
                (json.dumps(tags), r["id"]),
            )

    if "bib_type" not in doc_cols:
        conn.execute("ALTER TABLE documents ADD COLUMN bib_type TEXT DEFAULT NULL")
    if "bib_data" not in doc_cols:
        conn.execute("ALTER TABLE documents ADD COLUMN bib_data TEXT DEFAULT NULL")
    if "linked_pdf" not in doc_cols:
        conn.execute("ALTER TABLE documents ADD COLUMN linked_pdf TEXT DEFAULT NULL")
    # 2026-10-28 原件统一模型: linked_pdf 字段语义改为「原件路径」(
    # files/<id>/original.<ext>, 相对书架目录); 本列为 1 表示允许无原件的
    # 虚拟文档 (bib-only, 如 autofill 测试批量), 不在原件体检中报错。
    # 设计: mem 小书房/完善路线图 (2026-10-28 用户裁定, 废除 linked_pdf
    # 旧「关联快照」逻辑, 统一「左原件右解析」)
    if "original_virtual" not in doc_cols:
        conn.execute("ALTER TABLE documents ADD COLUMN original_virtual INTEGER DEFAULT 0")

    # 轻量修订史 (P1, 2026-10-17): 人工文本修订逐块留痕, 依据最终必填
    # (空 basis=待补, 导出变更包时拒绝), 入包勾选供语料包变更通道
    # 设计: mem 小书房/design/完善路线图.md P1
    conn.execute("""
        CREATE TABLE IF NOT EXISTS revision_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            page_num INTEGER NOT NULL,
            block_num INTEGER NOT NULL,
            old_value TEXT,
            new_value TEXT,
            basis TEXT DEFAULT '',
            in_pkg INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_revlog_doc
            ON revision_log(doc_id, created_at)
    """)

    # 卡片资产层 (P4, 2026-10-17): 文献卡片 (元数据/目录/摘要) + 候选队列
    # (目录节点/实体提及), draft→reviewed 生命周期, reviewed 卡进检索路
    # 词表按用户裁定延后——category 为自由标签起步
    # 设计: mem 小书房/design/完善路线图.md P4 + 石渠 20 号稿
    conn.execute("""
        CREATE TABLE IF NOT EXISTS doc_cards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            content TEXT NOT NULL DEFAULT '{}',
            status TEXT DEFAULT 'draft',
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT,
            UNIQUE(doc_id, kind)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS card_candidates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            ctype TEXT NOT NULL,
            label TEXT NOT NULL,
            category TEXT,
            confidence REAL,
            page_num INTEGER,
            block_num INTEGER,
            status TEXT DEFAULT 'pending',
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_cards_doc
            ON doc_cards(doc_id, kind)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_cand_doc
            ON card_candidates(doc_id, status)
    """)

    # ── 目录树索引 (2026-12-02 PageIndex 思路 P1) ──
    # 每篇文献一棵目录树: 目录卡 + PDF 内嵌书签统一到一张表。
    # page_kind 区分页码语义: pdf = PDF 页 (书签), printed = 原书页 (目录卡)。
    # 范围加权只对 pdf 语义直接生效; printed 需 page_map 校准 (search 层处理)。
    conn.execute("""
        CREATE TABLE IF NOT EXISTS doc_toc_nodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            parent_id INTEGER,
            label TEXT NOT NULL,
            category TEXT,
            path TEXT,
            start_page INTEGER,
            end_page INTEGER,
            page_kind TEXT DEFAULT 'pdf',
            depth INTEGER DEFAULT 0,
            source TEXT,
            status TEXT DEFAULT 'reviewed',
            seq INTEGER DEFAULT 0,
            summary TEXT,
            embedding BLOB,
            embed_model TEXT,
            UNIQUE(doc_id, source, seq)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_toc_doc
            ON doc_toc_nodes(doc_id, seq)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_toc_page
            ON doc_toc_nodes(doc_id, page_kind, start_page, end_page)
    """)
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS doc_toc_fts USING fts5(
            node_id UNINDEXED,
            doc_id UNINDEXED,
            label,
            path,
            summary,
            tokenize='trigram'
        )
    """)

    # 智能校对 (P4, 2026-09-19): 候选缓存 + 人工录入 + 页映射
    # 设计: pqa design/client/19-smart-proofread.md
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ocr_candidates (
            id INTEGER PRIMARY KEY,
            doc_id INTEGER NOT NULL,
            page_num INTEGER NOT NULL,
            provider TEXT NOT NULL,
            model_ver TEXT,
            text TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(doc_id, page_num, provider)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS manual_transcripts (
            id INTEGER PRIMARY KEY,
            doc_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            text TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS transcript_pages (
            id INTEGER PRIMARY KEY,
            transcript_id INTEGER NOT NULL REFERENCES manual_transcripts(id),
            page_num INTEGER NOT NULL,
            char_start INTEGER,
            char_end INTEGER,
            confidence REAL,
            confirmed INTEGER DEFAULT 0,
            UNIQUE(transcript_id, page_num)
        )
    """)

    # ── 实体图层 (P8, 2026-10-18): 书架级编译产物 (ontology RAG 底座) ──
    # 原则: 文献是事实源(资产层), 实体/提及/关系是编译层(可再生, 不入修订史, 不进语料包)。
    # entities=登记簿(归一后的实体), entity_mentions=签到簿(文献中的出现+锚点),
    # entity_links=关系簿(M1 空表定型/M2 填数据), entity_additions=人工 patch 层(重编不丢)。
    # ext_ids 开放字典: {"cbdb":12345,...} —— 跨书架确定性合并的钥匙 (namespace 可插拔)。
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            canonical TEXT NOT NULL,
            category TEXT,
            aliases TEXT DEFAULT '[]',
            ext_ids TEXT DEFAULT '{}',
            props TEXT DEFAULT '{}',
            origin TEXT DEFAULT 'ai',
            compiled_at TEXT,
            UNIQUE(canonical)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entity_names (
            entity_id INTEGER NOT NULL,
            name TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_entity_names_entity
            ON entity_names(entity_id)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entity_mentions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_id INTEGER NOT NULL,
            doc_id INTEGER NOT NULL,
            page_num INTEGER,
            block_num INTEGER,
            surface TEXT,
            valid INTEGER DEFAULT 1,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(entity_id, doc_id, page_num, block_num, surface)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entity_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            src_id INTEGER NOT NULL,
            dst_id INTEGER NOT NULL,
            rel TEXT,
            evidence TEXT,
            origin TEXT DEFAULT 'ai',
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(src_id, dst_id, rel)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entity_additions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            value TEXT NOT NULL,
            evidence TEXT,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entity_status (
            collection TEXT PRIMARY KEY,
            status TEXT DEFAULT 'none',
            base_edits INTEGER DEFAULT 0,
            generated_at TEXT
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_mentions_entity
            ON entity_mentions(entity_id)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_mentions_doc
            ON entity_mentions(doc_id)
    """)
    # 检索未命中轨迹 (C1): 零命中查询沉淀 → 人工提炼为 alias/constraint 补丁。
    # 实体错误反馈 (C4): 消费侧(检索/引文核对/人工)发现归一错误 → 报告 → 巡查处置。
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entity_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_id INTEGER,
            kind TEXT DEFAULT 'other',
            note TEXT,
            doc_id INTEGER,
            page_num INTEGER,
            mention_id INTEGER,
            source TEXT DEFAULT 'web',
            resolved INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS search_misses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            query TEXT NOT NULL UNIQUE,
            hits INTEGER DEFAULT 1,
            source TEXT DEFAULT 'web',
            note TEXT,
            resolved INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now')),
            last_seen TEXT DEFAULT (datetime('now'))
        )
    """)

    # ── 检索效用度量 (帮忙率) ──
    conn.execute("""
        CREATE TABLE IF NOT EXISTS search_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            query TEXT NOT NULL,
            total_docs INTEGER NOT NULL DEFAULT 0,
            entity_hits INTEGER NOT NULL DEFAULT 0,
            wiki_hits INTEGER NOT NULL DEFAULT 0,
            card_hits INTEGER NOT NULL DEFAULT 0,
            expanded INTEGER NOT NULL DEFAULT 0,
            clicked INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_search_events_time "
                 "ON search_events(created_at)")

    # ── blocks_fts trigram 化 (2026-10-19): unicode61 整串 CJK 单 token,
    # 子串命不中 → 重建为 trigram (≥3 字子串匹配)。
    # 2026-10-19 二改: 加 trans 列 (多语种译文进索引, 中文可搜外文文献);
    # 检测条件: 无 trigram 或无 trans 列均触发重建。一次性, 幂等。──
    try:
        row = conn.execute(
            "SELECT sql FROM sqlite_master "
            "WHERE type='table' AND name='blocks_fts'").fetchone()
        if row and ('trigram' not in (row["sql"] or "")
                    or 'trans' not in (row["sql"] or '')):
            conn.execute("DROP TABLE IF EXISTS blocks_fts_old")
            conn.execute("ALTER TABLE blocks_fts RENAME TO blocks_fts_old")
            conn.execute("""
                CREATE VIRTUAL TABLE blocks_fts USING fts5(
                    doc_id UNINDEXED,
                    page_num UNINDEXED,
                    block_num UNINDEXED,
                    text,
                    trans,
                    tokenize='trigram'
                )
            """)
            # 回填: 行级 trans 拼接进块级索引 (多行块 group_concat)
            conn.execute(
                "INSERT INTO blocks_fts(doc_id, page_num, block_num, text, trans) "
                "SELECT b.doc_id, b.page_num, b.block_num, b.text, "
                "  (SELECT group_concat(t, ' ') FROM ("
                "     SELECT l.trans AS t FROM lines l "
                "     WHERE l.doc_id = b.doc_id AND l.page_num = b.page_num "
                "       AND l.block_num = b.block_num "
                "       AND l.trans IS NOT NULL AND l.trans != '')) "
                "FROM blocks_fts_old b")
            conn.execute("DROP TABLE blocks_fts_old")
    except Exception:
        pass   # 重建失败保持旧表 (检索仍可用, 只是子串受限)

    # ── 卡片 FTS 回填 (2026-10-19): reviewed 的 toc/entity 卡进 cards_fts ──
    # 幂等: 仅当 cards_fts 为空且 doc_cards 有 reviewed 卡时回填一次;
    # 之后由 api 的 _card_fts_sync 在保存/状态切换/采纳时维护。
    try:
        n_fts = conn.execute("SELECT COUNT(*) FROM cards_fts").fetchone()[0]
        if n_fts == 0:
            rows = conn.execute(
                "SELECT dc.id, dc.doc_id, dc.kind, dc.content, d.title "
                "FROM doc_cards dc JOIN documents d ON d.id = dc.doc_id "
                "WHERE dc.status = 'reviewed' "
                "  AND dc.kind IN ('toc', 'entity')").fetchall()
            for r in rows:
                flat = _card_flat_text(r["kind"], r["content"])
                if flat:
                    conn.execute(
                        "INSERT INTO cards_fts(card_id, kind, doc_id, title, text) "
                        "VALUES(?,?,?,?,?)",
                        (r["id"], r["kind"], r["doc_id"],
                         r["title"] or "", flat))
    except Exception:
        pass   # 旧库无表/结构差异 → 跳过, _card_hits 有空兜底

    # ── 实体候选存量清理 (2026-11-07): gen cards entities 目标移除,
    # 实体仅经依据卡人工来源编译——扫正文产生的候选一律清除 (幂等) ──
    try:
        conn.execute("DELETE FROM card_candidates WHERE ctype = 'entity'")
    except Exception:
        pass

    # ── entity_names 回填 (B2, 2026-11-07): 拆表空而实体非空 → 一次重建;
    # 之后由各实体写点调 rebuild_entity_names 维护 ──
    try:
        n_names = conn.execute(
            "SELECT COUNT(*) FROM entity_names").fetchone()[0]
        n_ents = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
        if n_ents and not n_names:
            rebuild_entity_names(conn)
    except Exception:
        pass   # 旧库无实体表 → 跳过


    # ── 索引重建 (召回契约步5, 2026-12-02): blocks_fts 加 raw/translit ──
    try:
        _migrate_blocks_fts(conn)
        _write_index_meta(conn)
    except Exception:
        pass   # 迁移失败不阻断建库; 下次 init_db 重试

    # ── 目录树向量列 (PageIndex P2, 2026-12-02) ──
    for col, decl in (('embedding', 'BLOB'), ('embed_model', 'TEXT')):
        try:
            cols = [r[1] for r in conn.execute(
                "PRAGMA table_info(doc_toc_nodes)")]
        except sqlite3.OperationalError:
            break
        if cols and col not in cols:
            try:
                conn.execute(
                    f"ALTER TABLE doc_toc_nodes ADD COLUMN {col} {decl}")
            except sqlite3.OperationalError:
                pass


# ── 索引重建 (召回契约步5, 2026-12-02) ─────────────────

_HTML_TAG_RE = None


def _strip_html(s: str) -> str:
    """去索引原文里的 HTML 标签 (<u> 等, anydoc 表格产物)。"""
    global _HTML_TAG_RE
    if not s:
        return s
    if _HTML_TAG_RE is None:
        import re as _re
        _HTML_TAG_RE = _re.compile(r'<[a-zA-Z/][^<>]{0,200}>')
    return _HTML_TAG_RE.sub('', s)


def rebuild_blocks_fts(conn, clean: bool = True):
    """v3 (X-10, 2026-12-05): 以 lines 为事实源按【块级】重建 blocks_fts。

    旧行为: 沿旧 blocks_fts 行逐行 JOIN lines 取 raw —— 在「页级行」书架
    (blocks_fts 每页 block 0 一行, lines 为块级 1..N, 如两岸三交架)
    JOIN 落空 → raw 全空 (X-10: 93% 空, verify 通道在该架失效)。

    本版:
    - lines 按 (doc_id,page_num,block_num≥1) 分组 → 块级行
      (raw = 行文本连接 [clean 去HTML], text = ingest._tokenize 重算,
       trans/translit 聚合)
    - block_num 0/NULL 的行 → 页级兜底行 (block 0, 纯整页扫描来源)
    - 旧表行中 lines 未覆盖的 (doc_id,page_num,block_num) → 原样保留
      (防丢: 无 lines 的文档/页不丢文本)
    幂等; 索引内容以 lines 为事实源。
    """
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(blocks_fts)")]
    except sqlite3.OperationalError:
        return 0
    if not cols:
        return 0
    from .ingest import _tokenize  # 运行时导入 (ingest 已加载, 避免循环)

    conn.execute("DROP TABLE IF EXISTS blocks_fts_new")  # 上次中断残留防护
    conn.execute("""CREATE VIRTUAL TABLE blocks_fts_new USING fts5(
        doc_id UNINDEXED, page_num UNINDEXED, block_num UNINDEXED,
        text, trans, raw, translit, tokenize='trigram')""")
    cur = conn.execute("""
        SELECT g.doc_id, g.page_num, g.bnum,
          (SELECT GROUP_CONCAT(x, ' ') FROM (
             SELECT l2.text AS x FROM lines l2
             WHERE l2.doc_id = g.doc_id AND l2.page_num = g.page_num
               AND COALESCE(l2.block_num, 0) = g.bnum
             ORDER BY l2.line_num)) AS raw_full,
          (SELECT GROUP_CONCAT(x, ' ') FROM (
             SELECT l2.trans AS x FROM lines l2
             WHERE l2.doc_id = g.doc_id AND l2.page_num = g.page_num
               AND COALESCE(l2.block_num, 0) = g.bnum
               AND l2.trans IS NOT NULL AND l2.trans != ''
             ORDER BY l2.line_num)) AS trans,
          (SELECT MAX(l3.translit) FROM lines l3
           WHERE l3.doc_id = g.doc_id AND l3.page_num = g.page_num
             AND COALESCE(l3.block_num, 0) = g.bnum) AS translit
        FROM (
          SELECT doc_id, page_num,
                 CASE WHEN block_num IS NULL THEN 0 ELSE block_num END AS bnum,
                 MIN(line_num) AS minln
          FROM lines
          WHERE text IS NOT NULL AND text != ''
          GROUP BY doc_id, page_num,
                   CASE WHEN block_num IS NULL THEN 0 ELSE block_num END
        ) AS g ORDER BY g.doc_id, g.page_num, g.bnum""")
    n = 0
    batch = []
    covered = set()
    covered_pages = set()
    for r in cur:
        doc_id, page_num, bnum = r[0], r[1], r[2]
        raw_full = r[3] or ''
        raw = _strip_html(raw_full) if clean and raw_full else raw_full
        text = _tokenize(raw)
        batch.append((doc_id, page_num, bnum, text, r[4] or None,
                      raw, r[5]))
        covered.add((doc_id, page_num, bnum))
        covered_pages.add((doc_id, page_num))
        if len(batch) >= 5000:
            conn.executemany(
                "INSERT INTO blocks_fts_new "
                "(doc_id,page_num,block_num,text,trans,raw,translit) "
                "VALUES (?,?,?,?,?,?,?)", batch)
            n += len(batch)
            batch = []
    if batch:
        conn.executemany(
            "INSERT INTO blocks_fts_new "
            "(doc_id,page_num,block_num,text,trans,raw,translit) "
            "VALUES (?,?,?,?,?,?,?)", batch)
        n += len(batch)
    # 兜底①: lines 覆盖不到的旧表行 (无 lines 的文档/页) 原样保留
    # 判定粒度 = (doc_id,page_num): 页已有块行则旧行是重复内容, 不携带
    for orow in conn.execute(
            "SELECT doc_id, page_num, block_num, text, trans FROM blocks_fts"):
        if (orow[0], orow[1]) not in covered_pages:
            conn.execute(
                "INSERT INTO blocks_fts_new "
                "(doc_id,page_num,block_num,text,trans,raw,translit) "
                "VALUES (?,?,?,?,NULL,?,NULL)",
                (orow[0], orow[1], orow[2], orow[3], orow[4]))
            covered.add((orow[0], orow[1], orow[2]))
            n += 1
    conn.execute("DROP TABLE blocks_fts")
    conn.execute("ALTER TABLE blocks_fts_new RENAME TO blocks_fts")
    conn.commit()
    return n


def _migrate_blocks_fts(conn):
    """blocks_fts 加 raw/translit 列 (召回契约步5)。

    FTS5 不支持 ADD COLUMN → 整表重建。幂等: raw 列已存在即跳过。
    """
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(blocks_fts)")]
    except sqlite3.OperationalError:
        return
    if not cols or 'raw' in cols:
        return
    rebuild_blocks_fts(conn, clean=True)


def backfill_blocks_raw(conn, doc_ids=None, clean: bool = False):
    """给 blocks_fts 补 raw/translit (导入/转移后的旧数据, 2026-12-02)。

    raw 取 lines 原文; clean=True 时去 HTML 标签 (reindex 用)。
    doc_ids 给定则只补这些, 否则全库; 以 lines 为事实源覆盖 raw/translit。
    """
    where = " WHERE (f.raw IS NULL OR f.raw = '')"
    params = []
    if doc_ids:
        ph = ','.join('?' * len(doc_ids))
        where += f' AND f.doc_id IN ({ph})'
        params = list(doc_ids)
    rows = conn.execute("""
        SELECT f.doc_id, f.page_num, f.block_num,
               (SELECT GROUP_CONCAT(x, ' ') FROM (
                   SELECT l2.text AS x FROM lines l2
                   WHERE l2.doc_id = f.doc_id AND l2.page_num = f.page_num
                     AND l2.block_num = f.block_num
                   ORDER BY l2.line_num)) AS raw,
               (SELECT MAX(l3.translit) FROM lines l3
                WHERE l3.doc_id = f.doc_id AND l3.page_num = f.page_num
                  AND l3.block_num = f.block_num) AS translit
        FROM blocks_fts f""" + where, params).fetchall()
    upd = [(_strip_html(r[3]) if clean and r[3] else r[3], r[4],
            r[0], r[1], r[2]) for r in rows
           if r[3] is not None or r[4] is not None]
    if upd:
        conn.executemany(
            "UPDATE blocks_fts SET raw = ?, translit = ? "
            "WHERE doc_id = ? AND page_num = ? AND block_num = ?", upd)
    conn.commit()


def _write_index_meta(conn, force: bool = False):
    """记录索引构建参数 + 覆盖率先验 (召回契约 §5 / 步7)。

    force=True (reindex) 重算 docs_no_text 等计数; init_db 调用走
    复用路径 (篇数未变则跳过全库 NOT EXISTS, 避免每次启动扫 60 万块)。
    """
    import time as _time
    conn.execute("""CREATE TABLE IF NOT EXISTS index_meta (
        key TEXT PRIMARY KEY, value TEXT)""")
    try:
        import jieba
        jieba_ver = getattr(jieba, '__version__', 'unknown')
    except Exception:
        jieba_ver = 'unknown'
    total = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    kv = {k: v for k, v in conn.execute(
        "SELECT key, value FROM index_meta")}
    no_text = None
    if not force:
        try:
            if int(kv.get('docs_total')) == total:
                no_text = int(kv.get('docs_no_text'))
        except (TypeError, ValueError):
            no_text = None
    if no_text is None:
        # blocks_fts.doc_id 是 UNINDEXED 列, 逐篇 NOT EXISTS 会全扫 N 次;
        # 一次 COUNT(DISTINCT doc_id) 再相减 (60 万块约 0.3s)。
        have = conn.execute(
            "SELECT COUNT(DISTINCT doc_id) FROM blocks_fts").fetchone()[0]
        no_text = max(0, total - have)

    def _cnt(table, where=''):
        try:
            sql = f"SELECT COUNT(*) FROM {table}"
            if where:
                sql += f" WHERE {where}"
            return conn.execute(sql).fetchone()[0]
        except sqlite3.OperationalError:
            return 0
    enh = {'entities': _cnt('entities'),
           'doc_cards_reviewed': _cnt(
               'doc_cards', "kind = 'entity' AND status = 'reviewed'"),
           'annotations': _cnt('annotations'),
           'toc_nodes': _cnt('doc_toc_nodes')}
    for k, v in (('schema', '4'),
                 ('built_at', _time.strftime('%Y-%m-%d %H:%M:%S')),
                 ('jieba', str(jieba_ver)),
                 ('docs_total', str(total)),
                 ('docs_no_text', str(no_text)),
                 ('enhancement', __import__('json').dumps(
                     enh, ensure_ascii=False))):
        conn.execute(
            "INSERT INTO index_meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (k, v))
    conn.commit()

def _card_flat_text(kind: str, content_json: str) -> str:
    """卡片内容扁平化为可检索文本 (只取人读字段, 不含 JSON 键名).

    toc: 递归 tree/nodes 取 label+category; entity: items 取 label+category。
    """
    import json as _json
    try:
        c = _json.loads(content_json or '{}') if content_json else {}
    except (ValueError, TypeError):
        return ''
    parts: list[str] = []

    if kind == 'toc':
        def _walk(nodes):
            for n in nodes if isinstance(nodes, list) else []:
                if not isinstance(n, dict):
                    continue
                lbl = str(n.get('label') or '').strip()
                if lbl:
                    parts.append(lbl)
                cat = str(n.get('category') or '').strip()
                if cat:
                    parts.append(cat)
                _walk(n.get('children') or [])
        _walk(c.get('tree') or c.get('nodes') or [])
    elif kind == 'entity':
        for it in c.get('items') or []:
            if not isinstance(it, dict):
                continue
            lbl = str(it.get('label') or '').strip()
            if lbl:
                parts.append(lbl)
            cat = str(it.get('category') or '').strip()
            if cat:
                parts.append(cat)
    return ' '.join(parts)


def init_db(collection: str):
    """初始化单个 collection 的 DB（建表 + 迁移）"""
    get_db_path(collection).parent.mkdir(parents=True, exist_ok=True)
    conn = get_conn(collection, create=True)
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()
    conn.close()
