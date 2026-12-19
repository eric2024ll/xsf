"""小书房书目扩展字段注册表 (Phase 1, 2026-12-20).

唯一词表源: 字段键 -> 中文标签 -> 文献档(profile) -> 类型/枚举 -> 标准映射(Phase 2 投影用).
无第三方依赖; bib_utils / api 导入本模块, 前端经 api 模板注入 (window.BIB_METAFIELDS).

键空间三分法:
  - 标准 BibTeX 键: author/title/year/... 原义不动 (在本模块之外)
  - 扩展键 xsf_* : 古籍/档案字段, 标量字符串; 默认不进 .bib / md 导出
  - 内部键 _*    : _profile / _prov_*, 永不导出, 表单不渲染 (前端 collectData 原样保留)

设计: mem 小书房/design/元数据改造方案.md
      mem 小书房/design/元数据改造-Phase1-步骤拆解.md (§11 补丁 P1-P5)
"""

# 文献档: 码 -> 中文标签 (缺省 modern)
PROFILES = {
    "modern": "今人论著",
    "guji": "古籍",
    "gazetteer": "方志/乡土志",
    "archive": "档案",
}

# 档继承: 方志继承古籍字段 (fields_by_profile 展开)
PROFILE_INHERIT = {"gazetteer": "guji"}

# ── 扩展字段 (16 个, Phase 1 初版) ──────────────────────────
# key/label/profiles/type/group/values(仅 enum); dc/bf/guji/da18 为 Phase 2 投影映射,
# 本期只登记不消费.
EXTENSION_FIELDS = [
    # ── 古籍 ──
    {
        "key": "xsf_version_type", "label": "版本类型（古籍）",
        "profiles": ["guji"], "type": "enum", "group": "古籍·版本",
        "values": ["稿本", "抄本", "写本", "刻本", "活字本", "套印本",
                   "石印本", "铅印本", "影印本", "钤印本", "其他"],
        "dc": "description", "bf": "edition", "guji": "版本类型", "da18": None,
    },
    {
        "key": "xsf_juan", "label": "卷数",
        "profiles": ["guji"], "type": "scalar", "group": "古籍·题名",
        "dc": "description", "bf": "extent", "guji": "题名·卷数", "da18": None,
    },
    {
        "key": "xsf_dynasty", "label": "责任者朝代",
        "profiles": ["guji"], "type": "scalar", "group": "古籍·责任者",
        "dc": "creator", "bf": "contribution", "guji": "主要责任者·责任者说明",
        "da18": "背景·责任者",
    },
    {
        "key": "xsf_responsibility", "label": "责任方式",
        "profiles": ["guji"], "type": "enum", "group": "古籍·责任者",
        "values": ["撰", "编", "辑", "注", "疏", "校", "译", "绘", "纂", "修", "其他"],
        "dc": "creator", "bf": "contribution(role)", "guji": "主要责任者·责任方式",
        "da18": None,
    },
    {
        "key": "xsf_era_year", "label": "年号纪年",
        "profiles": ["guji"], "type": "scalar", "group": "古籍·日期",
        "dc": "date", "bf": "date", "guji": "日期·年号纪年", "da18": "背景·时间",
    },
    {
        "key": "xsf_class_fdc", "label": "四部分类法",
        "profiles": ["guji"], "type": "scalar", "group": "古籍·分类",
        "dc": "subject", "bf": "subject", "guji": "主题·FDC", "da18": None,
    },
    {
        "key": "xsf_binding", "label": "装帧形式",
        "profiles": ["guji"], "type": "enum", "group": "古籍·载体",
        "values": ["线装", "包背装", "蝴蝶装", "经折装", "册页", "其他"],
        "dc": "format", "bf": "extent", "guji": "载体形态·装帧形式",
        "da18": "背景·载体形态",
    },
    {
        "key": "xsf_volumes", "label": "册数（纸本）",
        "profiles": ["guji"], "type": "scalar", "group": "古籍·载体",
        "dc": "extent", "bf": "extent", "guji": "载体形态·数量",
        "da18": "背景·载体形态",
    },
    {
        "key": "xsf_frame", "label": "版框/行款",
        "profiles": ["guji"], "type": "scalar", "group": "古籍·载体",
        "dc": "description", "bf": "note", "guji": "附注·版框/版式", "da18": "附注",
    },
    {
        "key": "xsf_seals", "label": "藏印",
        "profiles": ["guji"], "type": "scalar", "group": "古籍·收藏",
        "dc": "description", "bf": "note", "guji": "收藏历史·藏印", "da18": None,
    },
    {
        "key": "xsf_tiba", "label": "批校题跋",
        "profiles": ["guji"], "type": "scalar", "group": "古籍·收藏",
        "dc": "description", "bf": "note", "guji": "收藏历史·批校题跋", "da18": None,
    },
    {
        "key": "xsf_holdings", "label": "馆藏信息",
        "profiles": ["guji", "gazetteer"], "type": "scalar", "group": "古籍·馆藏",
        "dc": "identifier", "bf": "Item(heldBy)", "guji": "馆藏信息", "da18": "标识",
    },
    # ── 档案 ──
    {
        "key": "xsf_fonds", "label": "全宗/档号",
        "profiles": ["archive"], "type": "scalar", "group": "档案",
        "dc": "identifier", "bf": "Item(identifier)", "guji": None, "da18": "标识·档号",
    },
    {
        "key": "xsf_archive_no", "label": "案卷/件号",
        "profiles": ["archive"], "type": "scalar", "group": "档案",
        "dc": "identifier", "bf": "Item(identifier)", "guji": None, "da18": "标识",
    },
    {
        "key": "xsf_wenzhong", "label": "文种",
        "profiles": ["archive"], "type": "scalar", "group": "档案",
        "dc": "language", "bf": "language", "guji": None, "da18": "背景·文种",
    },
    # ── 通用 ──
    {
        "key": "xsf_class_clc", "label": "中图法分类号",
        "profiles": ["modern", "guji", "gazetteer", "archive"],
        "type": "scalar", "group": "通用·分类",
        "dc": "subject", "bf": "subject", "guji": "主题·CCT", "da18": None,
    },
]

# ── 内部字段 (4 个; 永不导出, 表单不渲染) ────────────────────
INTERNAL_FIELDS = [
    {
        "key": "_profile", "label": "文献档", "profiles": ["*"],
        "type": "enum", "values": list(PROFILES), "group": "内部",
    },
    {
        "key": "_prov_by", "label": "元数据来源方", "profiles": ["*"],
        "type": "enum", "values": ["human", "llm", "bib_import"], "group": "内部",
    },
    {"key": "_prov_tool", "label": "来源工具", "profiles": ["*"],
     "type": "scalar", "group": "内部"},
    {"key": "_prov_date", "label": "来源日期", "profiles": ["*"],
     "type": "scalar", "group": "内部"},
]

_ALL = EXTENSION_FIELDS + INTERNAL_FIELDS
_BY_KEY = {f["key"]: f for f in _ALL}
REGISTRY_KEYS = frozenset(_BY_KEY)
EXTENSION_KEYS = frozenset(f["key"] for f in EXTENSION_FIELDS)
INTERNAL_KEYS = frozenset(f["key"] for f in INTERNAL_FIELDS)


def is_registry_key(key: str) -> bool:
    """该键是否由注册表管理 (扩展键或内部键)."""
    return key in REGISTRY_KEYS


def labels() -> dict:
    """全部注册表字段 key -> 中文标签 (并入 BIB_FIELD_LABELS 用)."""
    return {f["key"]: f["label"] for f in _ALL}


def enums() -> dict:
    """enum 字段 key -> 合法值列表 (前端渲染下拉用)."""
    return {f["key"]: list(f["values"]) for f in _ALL
            if f.get("type") == "enum" and f.get("values")}


def fields_by_profile() -> dict:
    """每个文献档可见的扩展键列表 (已展开 PROFILE_INHERIT 继承)."""
    out = {}
    for prof in PROFILES:
        keys = []
        srcs = {prof}
        for child, parent in PROFILE_INHERIT.items():
            if child == prof:
                srcs.add(parent)
        for f in EXTENSION_FIELDS:
            if any(src in f["profiles"] for src in srcs):
                keys.append(f["key"])
        out[prof] = keys
    return out


def frontend_payload() -> dict:
    """模板注入 window.BIB_METAFIELDS 的载荷."""
    return {
        "profiles": dict(PROFILES),
        "labels": labels(),
        "fields_by_profile": fields_by_profile(),
        "enums": enums(),
    }


def exportable_fields(d: dict, extended: bool = False) -> dict:
    """导出 (to_bibtex / md frontmatter) 的字段过滤.

    永远跳过 `_` 前缀内部键; `xsf_` 前缀仅 extended=True 保留; 空值跳过.
    其余 (标准键 + 用户自定义无前缀键) 原样保留 (与旧行为一致).
    """
    out = {}
    if not isinstance(d, dict):
        return out
    for k, v in d.items():
        if not isinstance(k, str) or k.startswith("_"):
            continue
        if k.startswith("xsf_") and not extended:
            continue
        if v:
            out[k] = v
    return out


def validate_bib_data(d, existing: dict = None) -> list:
    """校验 bib_data dict, 返回错误消息列表 (空=通过).

    规则:
      1. bib_data 必须是 dict.
      2. 注册表 enum 字段 (含 _profile) 值非空时必须在 values 内;
         例外: 与存量 existing 中该键相同的值放行 (G1 存量非标准值保存回显不丢).
      3. xsf_* 与 _* 键的值必须为字符串 (或 None) — 标量约束.
      4. 未登记的 xsf_* 键允许 (前瞻兼容), 但值仍须为字符串.
    """
    errs = []
    if not isinstance(d, dict):
        return ["bib_data 必须为 JSON 对象"]
    existing = existing if isinstance(existing, dict) else {}

    for f in _ALL:
        k = f["key"]
        if k not in d or d[k] is None:
            continue
        v = d[k]
        if not isinstance(v, str):
            errs.append(f"{k} 值必须为字符串")
            continue
        if f.get("type") == "enum" and v:
            allowed = f.get("values") or []
            if v not in allowed and existing.get(k) != v:
                errs.append(
                    f"{k} 的值不在可选范围内: {v}（可选: {'/'.join(allowed)}）")

    # 未登记 xsf_ 键: 只校验标量类型
    for k, v in d.items():
        if (isinstance(k, str) and k.startswith("xsf_")
                and k not in _BY_KEY and v is not None and not isinstance(v, str)):
            errs.append(f"{k} 值必须为字符串")
    return errs
