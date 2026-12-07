"""企业知识库语义检索排序管线。

针对六类线上缺陷的修复：

1. 排序按相关度融合 —— ``kbr_hybrid_rank``：双路召回（字面 / 语义）按
   Reciprocal Rank Fusion 融合，单路排到第五页但两路都命中的分块会浮到顶部。
2. 旧版按生效时间过滤 —— ``kbr_effective_filter``：生效日 <= 当前日期且未失效，
   同一制度系列只保留最新生效版本。
3. 高亮按同义词对齐 —— ``kbr_synonym_highlight``：搜索词经同义词表扩展后再做
   最长匹配高亮，字面不同但语义相同的词同样标记。
4. 同源按文档聚合 —— ``kbr_doc_aggregate``：同一文档的多个分块聚成一条结果，
   保留最高分块与命中分块数。
5. 缩写按别名词表 —— ``kbr_alias_dict``：英文缩写（KPI/OA ...）展开为中文别名，
   使中文标题文档可被英文缩写召回。
6. 召回按阈值截断 —— 融合分低于 ``score_threshold`` 的命中直接截断，
   ``validate_kbrank`` 再做一轮阈值与合规校验。

其余函数围绕这条管线提供装载、构建、渲染、指标、审计、兜底、确定性与回放能力。
仅依赖标准库；所有输出均为可 JSON 序列化的基础类型，保证可回放、可比较。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from datetime import date, datetime, timezone

# ---------------------------------------------------------------------------
# 常量与内置演示数据
# ---------------------------------------------------------------------------

RRF_K = 60
# 单路召回的 RRF 贡献上界为 1/(60+1) ≈ 0.01639；取 0.019 则单路弱命中
# 一律截断，双路共同命中（目标项 2/(60+41) ≈ 0.0198 起）得以保留。
DEFAULT_SCORE_THRESHOLD = 0.019
MAX_CHUNKS_PER_DOC = 3

# 缩写 -> 中文别名词表
_ALIASES = {
    "KPI": ["关键绩效指标", "绩效指标"],
    "OA": ["办公自动化", "OA系统"],
    "HR": ["人力资源"],
    "ERP": ["企业资源计划"],
    "CRM": ["客户关系管理"],
    "SOP": ["标准作业程序"],
}

# 同义词表：(主词, [同义词...])，用于高亮对齐与查询扩展
_SYNONYMS = [
    ("报销", ["费用", "报账"]),
    ("标准", ["规范", "准则"]),
    ("出差", ["差旅"]),
    ("考核", ["考评"]),
]

# 制度文档。POL-EXP 系列有新旧两版：2023 版已于 2026-03-01 失效。
_DOCS = [
    {
        "doc_id": "POL-EXP-2023",
        "series_id": "POL-EXP",
        "title": "费用报销标准（2023版）",
        "version": "2023",
        "effective_date": "2023-03-01",
        "expiry_date": "2026-03-01",
        "status": "expired",
    },
    {
        "doc_id": "POL-EXP-2026",
        "series_id": "POL-EXP",
        "title": "费用报销标准（2026版）",
        "version": "2026",
        "effective_date": "2026-03-01",
        "expiry_date": None,
        "status": "effective",
    },
    {
        "doc_id": "POL-KPI-2025",
        "series_id": "POL-KPI",
        "title": "关键绩效指标管理办法",
        "version": "2025",
        "effective_date": "2025-06-01",
        "expiry_date": None,
        "status": "effective",
    },
    {
        "doc_id": "POL-OA-2025",
        "series_id": "POL-OA",
        "title": "办公自动化系统使用规范",
        "version": "2025",
        "effective_date": "2025-01-10",
        "expiry_date": None,
        "status": "effective",
    },
    {
        "doc_id": "POL-HR-2024",
        "series_id": "POL-HR",
        "title": "人力资源管理办法",
        "version": "2024",
        "effective_date": "2024-09-01",
        "expiry_date": None,
        "status": "effective",
    },
]

# 分块注册表。报销标准 2026 版被切成 10 段，用于演示同源聚合。
_CHUNKS = {
    "c_exp_1": {"doc_id": "POL-EXP-2026",
                "text": "公司费用报销规范总则：适用于全体员工的费用报销与报账管理。"},
    "c_exp_2": {"doc_id": "POL-EXP-2026",
                "text": "差旅费用报销标准：交通与住宿按职级标准凭票报销。"},
    "c_exp_3": {"doc_id": "POL-EXP-2026",
                "text": "市内交通补助标准与出差审批流程。"},
    "c_exp_4": {"doc_id": "POL-EXP-2026",
                "text": "业务招待费报销规范及人均费用上限。"},
    "c_exp_5": {"doc_id": "POL-EXP-2026",
                "text": "通讯补贴报销准则与月度额度。"},
    "c_exp_6": {"doc_id": "POL-EXP-2026",
                "text": "培训费、会议费报销所需附件清单。"},
    "c_exp_7": {"doc_id": "POL-EXP-2026",
                "text": "报销单填写规范与发票合规要求。"},
    "c_exp_8": {"doc_id": "POL-EXP-2026",
                "text": "审批流职责划分与超标准费用处理。"},
    "c_exp_9": {"doc_id": "POL-EXP-2026",
                "text": "付款周期、报账时限与归档要求。"},
    "c_exp_10": {"doc_id": "POL-EXP-2026",
                 "text": "附则：本规范解释权归财务部，自生效日施行。"},
    "c_kpi_1": {"doc_id": "POL-KPI-2025",
                "text": "关键绩效指标（KPI）按季度考评，结果应用于绩效薪酬。"},
    "c_oa_1": {"doc_id": "POL-OA-2025",
               "text": "办公自动化系统账号申请、权限与使用规范。"},
    "c_hr_1": {"doc_id": "POL-HR-2024",
               "text": "人力资源规划、招聘配置与员工关系管理。"},
    "c_old_1": {"doc_id": "POL-EXP-2023",
                "text": "2023版费用报销标准：旧版差旅补助条款（已废止）。"},
}

# 评测标注：查询 -> {相关文档: 相关性}
_QRELS = {
    "报销标准": {"POL-EXP-2026": 1},
    "KPI": {"POL-KPI-2025": 1},
}

_AUDIT_LOG: list[dict] = []


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------

def _is_marker(value) -> bool:
    """测试以 fn(1) 形式调用，或显式传 None 时，走内置演示数据。"""
    return value is None or isinstance(value, (int, float)) and not isinstance(value, bool)


def _parse_day(value):
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9]+|[一-鿿]+", str(text))


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)


def _sha256(obj) -> str:
    return hashlib.sha256(_canonical(obj).encode("utf-8")).hexdigest()


def _round(value, ndigits: int = 6):
    return round(float(value), ndigits)


# ---------------------------------------------------------------------------
# 1) 缩写别名词表
# ---------------------------------------------------------------------------

def kbr_alias_dict(query=None, aliases: dict | None = None) -> dict:
    """把查询中的英文缩写按别名词表展开为中文检索词。

    返回原始 token、扩展后的完整检索词列表，以及实际命中的缩写映射。
    缩写匹配大小写不敏感；中文缩写按子串匹配。
    """
    table = dict(_ALIASES)
    if aliases:
        table.update(aliases)

    if _is_marker(query):
        query = "KPI 报销标准"

    tokens = _tokenize(query)
    expanded: list[str] = []
    matched: dict[str, list[str]] = {}

    for tok in tokens:
        if tok not in expanded:
            expanded.append(tok)
        key = tok.upper() if tok.isascii() else tok
        if key in table:
            matched[tok] = list(table[key])
            for alias in table[key]:
                if alias not in expanded:
                    expanded.append(alias)

    # 中文别名若作为子串出现在查询里，同样登记（兼容整段 CJK token）
    for abbr, names in table.items():
        if abbr.isascii() and re.search(r"\b" + re.escape(abbr) + r"\b", str(query), re.IGNORECASE):
            matched.setdefault(abbr, list(names))

    return {
        "query": str(query),
        "tokens": tokens,
        "expanded_terms": expanded,
        "matched_aliases": matched,
        "vocab_size": len(table),
    }


# ---------------------------------------------------------------------------
# 2) 生效时间过滤
# ---------------------------------------------------------------------------

def kbr_effective_filter(docs=None, as_of=None) -> list[dict]:
    """按生效时间过滤旧版文档。

    规则：``effective_date <= as_of`` 且（无失效日或 ``expiry_date > as_of``）；
    同一 ``series_id`` 下只保留生效日最新的一版。返回按生效日倒序的列表。
    """
    if not isinstance(docs, list):
        docs = list(_DOCS)
    today = _parse_day(as_of) or date.today()

    in_force: list[dict] = []
    for doc in docs:
        eff = _parse_day(doc.get("effective_date"))
        exp = _parse_day(doc.get("expiry_date"))
        if eff is None or eff > today:
            continue
        if exp is not None and exp <= today:
            continue
        in_force.append(doc)

    latest: dict[str, dict] = {}
    for doc in in_force:
        series = doc.get("series_id") or doc["doc_id"]
        cur = latest.get(series)
        if cur is None or _parse_day(doc["effective_date"]) > _parse_day(cur["effective_date"]):
            latest[series] = doc

    return sorted(
        latest.values(),
        key=lambda d: (_parse_day(d["effective_date"]), d["doc_id"]),
        reverse=True,
    )


# ---------------------------------------------------------------------------
# 3) 相关度融合排序 + 阈值截断
# ---------------------------------------------------------------------------

def _demo_rank_lists() -> tuple[list[dict], list[dict]]:
    """构造复现线上缺陷的双路召回列表。

    目标分块 c_exp_1 在字面、语义两路都排在第 41 位（第五页）：
    前 40 位里绝大多数噪声只在单路出现，少数双路重叠噪声排在目标之后，
    因此 RRF 融合后“两路共识”的相关项会顶到第一。
    """
    lex_only = [f"c_junk_l{i:02d}" for i in range(1, 41)]   # 仅字面路命中（1-40 名）
    sem_only = [f"c_junk_s{i:02d}" for i in range(1, 41)]   # 仅语义路命中（1-40 名）
    shared = [f"c_junk_x{i:02d}" for i in range(1, 9)]      # 双路弱相关（42 名起，在目标之后）

    lexical = [
        {"chunk_id": cid, "doc_id": "POL-JUNK", "score": _round(100.0 - i)}
        for i, cid in enumerate(lex_only)
    ]
    semantic = [
        {"chunk_id": cid, "doc_id": "POL-JUNK", "score": _round(0.95 - i * 0.02)}
        for i, cid in enumerate(sem_only)
    ]
    lexical += [
        {"chunk_id": "c_exp_1", "doc_id": "POL-EXP-2026", "score": 5.0},
        {"chunk_id": "c_exp_2", "doc_id": "POL-EXP-2026", "score": 4.5},
        {"chunk_id": "c_old_1", "doc_id": "POL-EXP-2023", "score": 4.0},
        {"chunk_id": "c_oa_1", "doc_id": "POL-OA-2025", "score": 3.0},
    ]
    lexical += [
        {"chunk_id": cid, "doc_id": "POL-JUNK", "score": _round(2.0 - i * 0.1)}
        for i, cid in enumerate(shared)
    ]
    semantic += [
        {"chunk_id": "c_exp_1", "doc_id": "POL-EXP-2026", "score": 0.18},
        {"chunk_id": "c_kpi_1", "doc_id": "POL-KPI-2025", "score": 0.16},
        {"chunk_id": "c_exp_3", "doc_id": "POL-EXP-2026", "score": 0.12},
    ]
    semantic += [
        {"chunk_id": cid, "doc_id": "POL-JUNK", "score": _round(0.08 - i * 0.005)}
        for i, cid in enumerate(reversed(shared))
    ]
    return lexical, semantic


def kbr_hybrid_rank(query=None, lexical=None, semantic=None, *,
                    k: int | None = None, threshold: float | None = None,
                    weights=None) -> dict:
    """RRF 融合排序并按阈值截断。

    融合分 ``score = Σ w_i / (k + rank_i)``；``score < threshold`` 的命中截断。
    返回排序后的命中、截断数量与每个命中的各路排名明细。
    """
    if k is None:
        k = RRF_K
    if threshold is None:
        threshold = DEFAULT_SCORE_THRESHOLD
    if weights is None:
        weights = (1.0, 1.0)
    if not isinstance(lexical, list) or not isinstance(semantic, list):
        if _is_marker(query):
            query = "报销标准"
        lexical, semantic = _demo_rank_lists()
    rankers = (("lexical", lexical, float(weights[0])),
               ("semantic", semantic, float(weights[1])))
    fused: dict[str, dict] = {}

    for name, hits, weight in rankers:
        for rank, hit in enumerate(hits, start=1):
            cid = hit["chunk_id"]
            rec = fused.setdefault(cid, {
                "chunk_id": cid,
                "doc_id": hit.get("doc_id"),
                "rrf_score": 0.0,
                "ranker_hits": [],
            })
            contribution = weight / (k + rank)
            rec["rrf_score"] += contribution
            rec["ranker_hits"].append({
                "ranker": name,
                "rank": rank,
                "raw_score": hit.get("score"),
                "contribution": _round(contribution),
            })
            if rec.get("doc_id") is None and hit.get("doc_id"):
                rec["doc_id"] = hit["doc_id"]

    ranked = sorted(
        fused.values(),
        key=lambda r: (-r["rrf_score"], r["chunk_id"]),
    )
    for idx, rec in enumerate(ranked, start=1):
        rec["rrf_score"] = _round(rec["rrf_score"])
        rec["fused_rank"] = idx

    kept = [r for r in ranked if r["rrf_score"] >= threshold]
    for idx, rec in enumerate(kept, start=1):
        rec["final_rank"] = idx

    return {
        "query": str(query),
        "method": "reciprocal_rank_fusion",
        "rrf_k": k,
        "weights": list(weights),
        "threshold": threshold,
        "total_before": len(ranked),
        "truncated": len(ranked) - len(kept),
        "results": kept,
    }


# ---------------------------------------------------------------------------
# 4) 同义词对齐高亮
# ---------------------------------------------------------------------------

def kbr_synonym_highlight(text=None, query=None, synonyms=None) -> dict:
    """按同义词表对齐搜索词并做最长匹配高亮。

    命中词既包含查询字面 token，也包含同义词扩展词；输出区分
    字面命中与同义词命中，高亮包裹为 ``<mark>...</mark>``。
    """
    table = list(synonyms) if synonyms else list(_SYNONYMS)
    if _is_marker(text):
        text = _CHUNKS["c_exp_1"]["text"]
    if _is_marker(query):
        query = "报销标准"
    text = str(text)
    query = str(query)

    literal = [t for t in _tokenize(query) if t in text]
    # CJK 主词以子串方式出现也算字面相关
    for main, _ in table:
        if main in query and main in text and main not in literal:
            literal.append(main)

    synonym_terms: list[str] = []
    for main, syns in table:
        if main in query:
            synonym_terms.extend(s for s in syns if s in text)

    all_terms = sorted(set(literal + synonym_terms), key=len, reverse=True)
    literal_set = set(literal)

    out: list[str] = []
    matched: list[str] = []
    i = 0
    while i < len(text):
        for term in all_terms:
            if text.startswith(term, i):
                out.append("<mark>" + term + "</mark>")
                matched.append(term)
                i += len(term)
                break
        else:
            out.append(text[i])
            i += 1

    return {
        "query": query,
        "raw": text,
        "highlighted": "".join(out),
        "matched_terms": matched,
        "literal_matches": [t for t in matched if t in literal_set],
        "synonym_matches": [t for t in matched if t not in literal_set],
    }


# ---------------------------------------------------------------------------
# 5) 同源文档聚合
# ---------------------------------------------------------------------------

def kbr_doc_aggregate(hits=None, docs=None, max_chunks: int = MAX_CHUNKS_PER_DOC) -> dict:
    """把分块级命中按文档聚合为一条结果。

    每条文档行保留最佳分块、最高融合分、命中分块数与前 ``max_chunks`` 个分块；
    排序按最高融合分倒序，同分按 doc_id 保证确定性。
    """
    if not isinstance(hits, list):
        # 演示：报销标准 10 个分块各自是一条命中，聚合后只剩 1 条文档结果
        hits = [
            {"chunk_id": cid, "doc_id": meta["doc_id"],
             "rrf_score": _round(0.03 - i * 0.001)}
            for i, (cid, meta) in enumerate(_CHUNKS.items())
            if meta["doc_id"] == "POL-EXP-2026"
        ]
    if not isinstance(docs, list):
        docs = list(_DOCS)
    title_map = {d["doc_id"]: d.get("title", d["doc_id"]) for d in docs}

    grouped: dict[str, dict] = {}
    for hit in hits:
        doc_id = hit.get("doc_id")
        score = float(hit.get("rrf_score", hit.get("score", 0.0)))
        row = grouped.setdefault(doc_id, {
            "doc_id": doc_id,
            "title": title_map.get(doc_id, "未知文档（%s）" % doc_id),
            "best_score": score,
            "best_chunk_id": hit["chunk_id"],
            "chunk_count": 0,
            "chunk_ids": [],
        })
        row["chunk_count"] += 1
        row["chunk_ids"].append(hit["chunk_id"])
        if score > row["best_score"]:
            row["best_score"] = score
            row["best_chunk_id"] = hit["chunk_id"]

    rows = sorted(grouped.values(), key=lambda r: (-r["best_score"], r["doc_id"]))
    for row in rows:
        row["best_score"] = _round(row["best_score"])
        row["chunk_ids"] = sorted(row["chunk_ids"])[:max_chunks]
        snippet = _CHUNKS.get(row["best_chunk_id"], {}).get("text", "")
        row["snippet"] = snippet

    return {
        "source_hits": len(hits),
        "doc_count": len(rows),
        "collapsed": len(hits) - len(rows),
        "rows": rows,
    }


# ---------------------------------------------------------------------------
# 6) 打分解释
# ---------------------------------------------------------------------------

def kbr_score_explain(hit=None, lexical=None, semantic=None, *,
                      k: int | None = None, threshold: float | None = None) -> dict:
    """解释单个分块的融合分明细、阈值裁决与所属文档版本状态。"""
    if k is None:
        k = RRF_K
    if threshold is None:
        threshold = DEFAULT_SCORE_THRESHOLD
    if not isinstance(lexical, list) or not isinstance(semantic, list):
        lexical, semantic = _demo_rank_lists()
    if _is_marker(hit):
        target = "c_exp_1"
    elif isinstance(hit, dict):
        target = hit.get("chunk_id")
    else:
        target = str(hit)

    def _find(hits, ranker_name):
        for rank, item in enumerate(hits, start=1):
            if item["chunk_id"] == target:
                contribution = 1.0 / (k + rank)
                return {
                    "ranker": ranker_name,
                    "rank": rank,
                    "raw_score": item.get("score"),
                    "contribution": _round(contribution),
                }
        return {"ranker": ranker_name, "rank": None, "raw_score": None, "contribution": 0.0}

    parts = [_find(lexical, "lexical"), _find(semantic, "semantic")]
    rrf = sum(p["contribution"] for p in parts)
    chunk = _CHUNKS.get(target, {})
    doc_id = chunk.get("doc_id")
    current = {d["doc_id"]: d for d in kbr_effective_filter(list(_DOCS))}

    return {
        "chunk_id": target,
        "doc_id": doc_id,
        "doc_title": next((d["title"] for d in _DOCS if d["doc_id"] == doc_id), None),
        "version_state": "current" if doc_id in current else "expired_or_unknown",
        "ranker_detail": parts,
        "rrf_score": _round(rrf),
        "threshold": threshold,
        "passes_threshold": rrf >= threshold,
        "recalled_by_rankers": [p["ranker"] for p in parts if p["rank"] is not None],
    }


# ---------------------------------------------------------------------------
# 管线装载 / 构建
# ---------------------------------------------------------------------------

def load_kbrank(source=None) -> dict:
    """装载知识库数据包；传入 JSON 路径则读文件，否则返回内置演示数据包。"""
    if isinstance(source, str) and os.path.exists(source):
        with open(source, "r", encoding="utf-8") as fh:
            return json.load(fh)
    return {
        "docs": list(_DOCS),
        "chunks": dict(_CHUNKS),
        "aliases": dict(_ALIASES),
        "synonyms": [list(pair) for pair in _SYNONYMS],
        "qrels": {q: dict(rel) for q, rel in _QRELS.items()},
        "config": {
            "rrf_k": RRF_K,
            "score_threshold": DEFAULT_SCORE_THRESHOLD,
            "max_chunks_per_doc": MAX_CHUNKS_PER_DOC,
        },
    }


def build_kbrank(source=None) -> dict:
    """基于数据包构建检索管线：现行版文档、分块注册表、版本映射与词表。"""
    bundle = source if isinstance(source, dict) else load_kbrank(source)
    docs_current = kbr_effective_filter(bundle["docs"])
    current_ids = {d["doc_id"] for d in docs_current}
    series_latest = {d["series_id"]: d["doc_id"] for d in docs_current}

    chunks = bundle.get("chunks", dict(_CHUNKS))
    live_chunks = {cid: meta for cid, meta in chunks.items()
                   if meta.get("doc_id") in current_ids}

    # 缩写别名对文档标题的覆盖关系：缩写 -> 可召回的中文文档
    alias_coverage: dict[str, list[str]] = {}
    for abbr, names in bundle["aliases"].items():
        hits = [
            d["doc_id"] for d in docs_current
            if any(name in d["title"] for name in names)
        ]
        if hits:
            alias_coverage[abbr] = sorted(hits)

    return {
        "config": bundle["config"],
        "docs_current": docs_current,
        "current_doc_ids": sorted(current_ids),
        "series_latest": series_latest,
        "chunks": chunks,
        "live_chunk_ids": sorted(live_chunks),
        "aliases": bundle["aliases"],
        "synonyms": bundle["synonyms"],
        "alias_coverage": alias_coverage,
        "stats": {
            "docs_total": len(bundle["docs"]),
            "docs_effective": len(docs_current),
            "docs_filtered": len(bundle["docs"]) - len(docs_current),
            "chunks_total": len(chunks),
            "chunks_live": len(live_chunks),
        },
    }


# ---------------------------------------------------------------------------
# 端到端管线
# ---------------------------------------------------------------------------

def run_pipeline(query: str = "报销标准", as_of=None, *, threshold=None) -> dict:
    """完整跑一遍六步修复管线，供渲染 / 指标 / 确定性 / 回放复用。"""
    bundle = load_kbrank()
    cfg = bundle["config"]
    if threshold is None:
        threshold = cfg["score_threshold"]

    alias = kbr_alias_dict(query, bundle["aliases"])
    docs_current = kbr_effective_filter(bundle["docs"], as_of)
    current_ids = {d["doc_id"] for d in docs_current}

    lexical, semantic = _demo_rank_lists()
    fused = kbr_hybrid_rank(
        query, lexical, semantic,
        k=cfg["rrf_k"], threshold=threshold,
    )

    # 融合后再按现行版文档过滤：旧版 / 未知文档分块不进入最终结果
    live_hits, excluded = [], []
    for hit in fused["results"]:
        if hit.get("doc_id") in current_ids:
            live_hits.append(hit)
        else:
            excluded.append({"chunk_id": hit["chunk_id"],
                             "reason": "doc_expired_or_unknown"})

    aggregated = kbr_doc_aggregate(live_hits, docs_current,
                                   cfg["max_chunks_per_doc"])

    rows = []
    for row in aggregated["rows"]:
        hl = kbr_synonym_highlight(row["snippet"], query, bundle["synonyms"])
        doc = next(d for d in docs_current if d["doc_id"] == row["doc_id"])
        rows.append({
            "doc_id": row["doc_id"],
            "title": doc["title"],
            "effective_date": doc["effective_date"],
            "version": doc["version"],
            "best_score": row["best_score"],
            "best_chunk_id": row["best_chunk_id"],
            "chunk_count": row["chunk_count"],
            "snippet_html": hl["highlighted"],
            "matched_terms": hl["matched_terms"],
            "synonym_matches": hl["synonym_matches"],
        })

    return {
        "query": query,
        "expanded_terms": alias["expanded_terms"],
        "matched_aliases": alias["matched_aliases"],
        "as_of": str(_parse_day(as_of) or date.today()),
        "threshold": threshold,
        "stages": {
            "docs_total": len(bundle["docs"]),
            "docs_effective": len(docs_current),
            "hits_fused": fused["total_before"],
            "hits_truncated": fused["truncated"],
            "hits_excluded_by_version": len(excluded),
            "rows_after_aggregate": len(rows),
        },
        "excluded": excluded,
        "fused_results": fused["results"],
        "rows": rows,
    }


# ---------------------------------------------------------------------------
# 渲染 / 校验 / 指标
# ---------------------------------------------------------------------------

def render_kbrank(results=None) -> dict:
    """把管线结果渲染为可展示的结构化条目与纯文本摘要。"""
    if not isinstance(results, dict) or "rows" not in results:
        results = run_pipeline("报销标准")

    items = [{
        "title": row["title"],
        "doc_id": row["doc_id"],
        "score": row["best_score"],
        "effective_date": row["effective_date"],
        "snippet_html": row["snippet_html"],
        "chunk_count": row["chunk_count"],
    } for row in results["rows"]]

    lines = ["查询: %s" % results["query"],
             "扩展检索词: %s" % "、".join(results["expanded_terms"])]
    for idx, item in enumerate(items, start=1):
        lines.append("%d. [%s] %s（生效 %s，融合分 %.4f，同源分块 %d 个）"
                     % (idx, item["doc_id"], item["title"],
                        item["effective_date"], item["score"], item["chunk_count"]))
        lines.append("   " + item["snippet_html"])
    return {"items": items, "text": "\n".join(lines)}


def validate_kbrank(results=None, docs=None, threshold: float | None = None) -> dict:
    """对融合结果做阈值、版本与去重校验，返回保留 / 丢弃明细及问题清单。"""
    if threshold is None:
        threshold = DEFAULT_SCORE_THRESHOLD
    if not isinstance(results, list):
        lexical, semantic = _demo_rank_lists()
        results = kbr_hybrid_rank(None, lexical, semantic, threshold=threshold)["results"]
    if not isinstance(docs, list):
        docs = kbr_effective_filter(list(_DOCS))
    current_ids = {d["doc_id"] for d in docs}

    kept, dropped, issues = [], [], []
    seen: set[str] = set()
    for hit in results:
        cid = hit["chunk_id"]
        if cid in seen:
            dropped.append({"chunk_id": cid, "reason": "duplicate_chunk"})
            issues.append("重复分块: %s" % cid)
            continue
        seen.add(cid)
        if float(hit.get("rrf_score", 0.0)) < threshold:
            dropped.append({"chunk_id": cid, "reason": "below_threshold"})
            continue
        if hit.get("doc_id") not in current_ids:
            dropped.append({"chunk_id": cid, "reason": "doc_expired_or_unknown"})
            issues.append("命中文档非现行版本: %s" % cid)
            continue
        kept.append(hit)

    return {
        "ok": not issues,
        "threshold": threshold,
        "kept_count": len(kept),
        "dropped": dropped,
        "issues": issues,
        "kept": kept,
    }


def _dcg(rel_rows: list[int]) -> float:
    return sum(rel / math.log2(idx + 2) for idx, rel in enumerate(rel_rows))


def metrics_kbrank(run=None) -> dict:
    """在演示标注上对比基线（单路原始排序）与修复后管线的检索指标。"""
    query = "报销标准"
    qrels = _QRELS[query]
    k = 10

    lexical, _ = _demo_rank_lists()
    baseline_ids = [h["chunk_id"] for h in lexical]
    baseline_docs = [_CHUNKS.get(cid, {}).get("doc_id") for cid in baseline_ids]

    pipeline = run_pipeline(query)
    refined_docs = [row["doc_id"] for row in pipeline["rows"]]

    def _at(docs, window):
        rel = [1 if d in qrels else 0 for d in docs[:window]]
        precision = sum(rel) / window if window else 0.0
        recall = sum(rel) / len(qrels)
        dcg = _dcg(rel)
        ideal = _dcg(sorted([1] * len(qrels) + [0] * max(0, window - len(qrels)),
                            reverse=True)[:window])
        ndcg = dcg / ideal if ideal else 0.0
        mrr = 0.0
        for idx, d in enumerate(docs, start=1):
            if d in qrels:
                mrr = 1.0 / idx
                break
        return {
            "precision@%d" % window: _round(precision),
            "recall@%d" % window: _round(recall),
            "mrr": _round(mrr),
            "ndcg@%d" % window: _round(ndcg),
        }

    def _stale_rate(docs):
        if not docs:
            return 0.0
        current = {d["doc_id"] for d in kbr_effective_filter(list(_DOCS))}
        stale = sum(1 for d in docs if d is not None and d not in current)
        return _round(stale / len(docs))

    def _dup_rate(docs):
        if not docs:
            return 0.0
        return _round(1.0 - len(set(docs)) / len(docs))

    pipeline_stats = build_kbrank()
    return {
        "query": query,
        "baseline_single_ranker": _at(baseline_docs, k),
        "fixed_pipeline": _at(refined_docs, k),
        "stale_doc_rate_baseline": _stale_rate(baseline_docs),
        "stale_doc_rate_fixed": _stale_rate(refined_docs),
        "doc_duplicate_rate_baseline": _dup_rate(baseline_docs),
        "doc_duplicate_rate_fixed": _dup_rate(refined_docs),
        "threshold_truncated": pipeline["stages"]["hits_truncated"],
        "alias_coverage": pipeline_stats["alias_coverage"],
    }


# ---------------------------------------------------------------------------
# 审计 / 兜底 / 确定性 / 回放
# ---------------------------------------------------------------------------

def audit_kbrank(event=None) -> dict:
    """记录一次检索事件的各阶段计数与结果哈希，追加到内存审计日志。"""
    if isinstance(event, dict):
        query = event.get("query", "报销标准")
        as_of = event.get("as_of")
    else:
        query, as_of = "报销标准", None

    result = run_pipeline(query, as_of)
    record = {
        "event_id": len(_AUDIT_LOG) + 1,
        "ts": datetime.now(timezone.utc).isoformat(),
        "query": query,
        "as_of": result["as_of"],
        "config": load_kbrank()["config"],
        "stages": result["stages"],
        "output_hash": _sha256(result["rows"]),
    }
    _AUDIT_LOG.append(record)
    return record


def fallback_kbrank(error=None, query=None) -> dict:
    """阈值截断后零结果或检索异常时的兜底：词表扩展 + 现行文档按生效日回退。"""
    if _is_marker(error):
        error = "empty_after_threshold"
    if _is_marker(query):
        query = "XYZ未知术语"

    alias = kbr_alias_dict(query)
    synonym_terms: list[str] = []
    for main, syns in _SYNONYMS:
        if main in query:
            synonym_terms.append(main)
            synonym_terms.extend(syns)
    broaden = sorted(set(alias["expanded_terms"] + synonym_terms))

    docs = kbr_effective_filter(list(_DOCS))
    candidates = [
        {"doc_id": d["doc_id"], "title": d["title"],
         "effective_date": d["effective_date"]}
        for d in docs
    ]
    return {
        "fallback": True,
        "reason": str(error),
        "query": str(query),
        "broadened_terms": broaden,
        "strategy": "alias_synonym_expand_then_latest_docs",
        "candidates": candidates,
    }


def determinism_kbrank(run=None) -> dict:
    """同一输入连跑两次管线，比较规范化哈希，验证排序与高亮确定性。"""
    query = "报销标准" if _is_marker(run) else str(run)
    first = run_pipeline(query)
    second = run_pipeline(query)
    hash_a, hash_b = _sha256(first), _sha256(second)
    return {
        "deterministic": hash_a == hash_b,
        "sha256_a": hash_a,
        "sha256_b": hash_b,
        "query": query,
        "row_count": len(first["rows"]),
    }


def replay_kbrank(log_entry=None) -> dict:
    """按审计记录重放管线，校验输出哈希与落档时是否一致。"""
    if not isinstance(log_entry, dict):
        if not _AUDIT_LOG:
            audit_kbrank()
        log_entry = _AUDIT_LOG[-1]

    reproduced = run_pipeline(log_entry["query"], log_entry.get("as_of"))
    new_hash = _sha256(reproduced["rows"])
    return {
        "event_id": log_entry.get("event_id"),
        "query": log_entry["query"],
        "recorded_hash": log_entry["output_hash"],
        "replayed_hash": new_hash,
        "matches": new_hash == log_entry["output_hash"],
        "rows": reproduced["rows"],
    }
