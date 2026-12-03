#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""动态 few-shot 检索：从全量语料库里找与当前原文最相似的真实简报条目当范例。

为什么要做（2026-11-30）：
  原文 2330 条（原文 → 标准摘要）对已经在库里。标准摘要就是目标产物，
  **直接给模型看同题材的真实范例，比讲一堆抽象规则有效得多**（检索增强 few-shot）。
  固定 3 组范例只能教"大概怎么写"，动态检索能教"这类文章该怎么写"。

实现要点（零三方依赖，纯标准库）：
  · 中文按 2-gram 切、英文数字按词切 → 词袋
  · 每篇文档只保留 TF×IDF 权重最高的若干词（压缩索引体积）
  · 倒排索引 word → [(doc_id, weight)]
  · 查询时按余弦相似度近似打分，同类型优先、不足再跨类型补

索引缓存：data/corpus/fewshot_index.json（首次构建约几秒，之后直接读）
"""
import json
import math
import re
import threading
from collections import Counter, defaultdict
from typing import Dict, List

from backend.config import CORPUS_FILE, FEWSHOT_INDEX

# 每篇文档保留的高权重词数（控制索引体积 + 检索精度）
_TOP_TERMS = 40
# 检索返回的范例条数
DEFAULT_TOP_K = 3

_CJK = r'一-鿿'


def _tokenize(text: str) -> List[str]:
    """中文 2-gram + 英文/数字词。"""
    if not text:
        return []
    tokens: List[str] = []
    # 英文与数字
    for w in re.findall(r'[A-Za-z]{2,}|\d+(?:\.\d+)?', text):
        tokens.append(w.lower())
    # 中文连续段做 2-gram
    for seg in re.findall(r'[' + _CJK + r']+', text):
        if len(seg) == 1:
            tokens.append(seg)
            continue
        for i in range(len(seg) - 1):
            tokens.append(seg[i:i + 2])
    return tokens


def _clean_excerpt(content: str, limit: int = 260) -> str:
    """取原文开头一段做范例节选，压掉空白。"""
    s = re.sub(r'\s+', ' ', (content or '')).strip()
    return s[:limit]


def align_excerpt(content: str, summary: str, window: int = 220) -> str:
    """截取原文中**与标准摘要最对应**的那一段。

    为什么不用开头：标准摘要写的是原文的核心段落，直接给开头 260 字，
    模型看不到「原文这段 → 摘要这样」的对应关系，范例教学价值打折。
    这里按词重合度滑窗，找出与摘要重合最高的窗口（正文核心段）。
    """
    s = re.sub(r'\s+', ' ', (content or '')).strip()
    if not s or not summary:
        return s[:window]
    if len(s) <= window:
        return s
    sum_tokens = set(_tokenize(summary[:400]))
    if not sum_tokens:
        return s[:window]
    best_pos, best_score = 0, -1.0
    step = max(window // 3, 60)
    for pos in range(0, max(len(s) - window, 1), step):
        seg = s[pos:pos + window]
        toks = set(_tokenize(seg))
        if not toks:
            continue
        score = len(toks & sum_tokens) / (len(toks) ** 0.5)
        if score > best_score:
            best_score, best_pos = score, pos
    return s[best_pos:best_pos + window]


def build_index(force: bool = False) -> Dict:
    """构建（或读取）检索索引。"""
    if not force and FEWSHOT_INDEX.exists():
        try:
            return json.loads(FEWSHOT_INDEX.read_text(encoding='utf-8'))
        except Exception:
            pass
    if not CORPUS_FILE.exists():
        return {'docs': [], 'postings': {}, 'df': {}}

    corpus = json.loads(CORPUS_FILE.read_text(encoding='utf-8'))
    docs = []
    for e in corpus.get('entries', []):
        if not e.get('has_content') or not (e.get('content') or '').strip():
            continue
        docs.append({
            'id': e['id'],
            'title': e.get('title', ''),
            'summary': e.get('summary', ''),
            'source': e.get('source', ''),
            'article_type': e.get('article_type', '报道类'),
            'url': e.get('url', ''),
            'content': e['content'],
        })

    # 文档频率
    df = Counter()
    doc_tokens = []
    for d in docs:
        toks = set(_tokenize(d['title'] + ' ' + d['content'][:1500]))
        doc_tokens.append(toks)
        for t in toks:
            df[t] += 1

    n = max(len(docs), 1)
    postings = defaultdict(list)
    for i, toks in enumerate(doc_tokens):
        if not toks:
            continue
        tf = Counter(_tokenize(docs[i]['title'] + ' ' + docs[i]['content'][:1500]))
        total = sum(tf.values()) or 1
        scored = []
        for t, c in tf.items():
            idf = math.log((n + 1) / (df.get(t, 0) + 1)) + 1.0
            w = (c / total) * idf
            if w > 0:
                scored.append((t, w))
        scored.sort(key=lambda x: -x[1])
        for t, w in scored[:_TOP_TERMS]:
            postings[t].append([i, round(w, 5)])

    index = {
        # 保留原文：范例需要展示「原文关键段 → 标准摘要」的对照关系
        'docs': docs,
        'postings': {k: v for k, v in postings.items()},
        'df': dict(df),
        'n': len(docs),
    }
    try:
        FEWSHOT_INDEX.parent.mkdir(parents=True, exist_ok=True)
        FEWSHOT_INDEX.write_text(json.dumps(index, ensure_ascii=False), encoding='utf-8')
    except Exception:
        pass
    return index


_INDEX_CACHE = None
# 索引构建锁（2026-11-30）：批量生成是 4 并发，第一批请求会让多个线程同时
# 发现缓存为空 → 各自构建一次索引（每次读 12MB + 2.5s）、并同时写同一个
# fewshot_index.json（可能留下半个文件）。memory_store 早就用单线程串行写规避了
# 这个问题，这里用双重检查 + 锁对齐。
_INDEX_LOCK = threading.Lock()


# ===== 范例质量闸门（2026-11-30 · 用户两次纠正后定稿）=====
# 用户原话要点：
#   ① "格式规范不代表内容相似，不代表文章结构相似" —— 格式合规只是最低门槛；
#   ② "few-shot 多半只能当个参考，他要写还是得按规则写" —— **规则是主干，范例只是参照**；
#   ③ "你定了硬规矩，就有可能有漏洞……肯定会有错呀" —— 硬规则必有漏洞。
# 结论（也是本实现的取舍）：
#   · few-shot 既然只是参考，就**不必用过滤器把风险掐死**——规则主干会兜底；
#   · 因此只挡**无争议的硬伤**：类型完全错（评述类拿报道类范例，会把"写评论"教成"写报道"）、
#     脏数据（乱码/URL残留/拼接条目）；
#   · **不做主观的结构/篇幅判定**——那类阈值必有边界错误，且范例本身是"具体的一篇"，
#     个体偏好不该被当成标准；范例与规则冲突时一律按规则写。
#   · 宁缺毋滥：实在没有合格范例就不注入（规则照样能写）。

# 来源表述统一引用 source_resolver 的权威清单（2026-11-30），避免多处各写一份。
from backend.source_resolver import SOURCE_LEAD_WORDS as _VALID_LEADS
from backend.source_resolver import SOURCE_LEAD_RE_AT_START as _LEAD_RE
# 转发标记只认开头括号形式——不能用「转?发」宽匹配，那会把「印发」「发布」里的"发"也命中
_REPOST_RE = re.compile(r'^（(?:相关)?转发[^）]{0,12}条）')
_NOISE_MARK = ('数字报纸', '数字报', '视频加载中', '点击查看', '扫描二维码',
               '责任编辑', '本文来自', '免责声明')


def _split_sentences(summary: str) -> List[str]:
    s = re.sub(r'^（(?:相关)?转发[^）]{0,12}条）', '', (summary or '').strip())
    return [x.strip() for x in re.split(r'[。！？!?]', s) if x.strip()]


def _is_clean_example(summary: str) -> bool:
    """① 只挡硬伤：脏数据、格式明显不对、跨来源拼接。

    ⚠️ 刻意**不做**的判定（会有边界错误，且范例只是参考）：
      · 不按篇幅过滤（写得精炼的好范例会被误杀）
      · 不按句数过滤
      · 不判"结构形态像不像该类文体"（主观且必有边界错）
    """
    s = (summary or '').strip()
    if not s:
        return False
    if not _LEAD_RE.match(s):
        return False
    if _REPOST_RE.match(s):
        return False
    if re.search(r'https?://', s):
        return False
    for m in _NOISE_MARK:
        if m in s:
            return False
    # 多个来源表述 = 跨来源拼接（一条摘要讲两件事），不是单条范例
    if len(re.findall(r'据[^，。]{1,30}?(?:' + '|'.join(_VALID_LEADS) + r')', s)) > 1:
        return False
    return True


def get_index() -> Dict:
    global _INDEX_CACHE
    if _INDEX_CACHE is not None:          # 快路径：已构建，不争锁
        return _INDEX_CACHE
    with _INDEX_LOCK:
        if _INDEX_CACHE is None:          # 双重检查：可能已被其他线程构建好
            _INDEX_CACHE = build_index()
    return _INDEX_CACHE


def retrieve(content: str, article_type: str = '报道类',
             top_k: int = DEFAULT_TOP_K, title: str = '',
             exclude_urls: set = None, exclude_titles: set = None) -> List[Dict]:
    """检索最相似的真实简报条目。

    返回 [{title, summary, source, article_type, content_excerpt}, ...]
    同类型优先（占 top_k-1 个），不足再用另一类型补齐。

    ⚠️ exclude_urls/exclude_titles：评测时必须传入评测集自身的 URL/标题，
    否则会检索到「这一条自己」或同源条目 —— 拿标准答案当范例，评测结果虚高。
    """
    idx = get_index()
    docs = idx.get('docs') or []
    postings = idx.get('postings') or {}
    if not docs:
        return []

    ex_urls = exclude_urls or set()
    ex_titles = exclude_titles or set()

    q_tokens = _tokenize((title or '') + ' ' + (content or '')[:1500])
    if not q_tokens:
        return []
    q_tf = Counter(q_tokens)
    q_total = sum(q_tf.values()) or 1
    n = max(idx.get('n', len(docs)), 1)
    df = idx.get('df') or {}

    scores = defaultdict(float)
    for t, c in q_tf.items():
        plist = postings.get(t)
        if not plist:
            continue
        idf = math.log((n + 1) / (df.get(t, 0) + 1)) + 1.0
        qw = (c / q_total) * idf
        for did, dw in plist:
            scores[did] += qw * dw

    if not scores:
        return []

    # 归一化（按 doc 词数近似，避免长文天然得分高）
    norm = math.sqrt(q_total) or 1.0
    ranked = sorted(scores.items(), key=lambda x: -x[1])

    # —— 质量闸门（2026-11-30 用户要求："每次抓取都必须是我们要求的格式"）——
    # few-shot 范例是被当作**目标形态**交给模型的，抓错一次就是在教模型学错。
    # 因此：不合格的范例直接丢弃并继续往后找；同类型收不够也不拿另一类型凑数
    # （跨类型范例会把「评述类要写评论」教成「写报道」）——宁可少给，宁缺毋滥。
    same, cross = [], []
    for did, sc in ranked:
        d = docs[did]
        # 排除评测集自身条目（数据泄漏）
        if d.get('url') in ex_urls or d.get('title') in ex_titles:
            continue
        summ = d.get('summary', '')
        if not _is_clean_example(summ):
            continue
        item = {
            'title': d.get('title', ''),
            'summary': summ,
            'source': d.get('source', ''),
            'article_type': d.get('article_type', '报道类'),
            'content_excerpt': align_excerpt(d.get('content', ''), summ),
            'score': round(sc / norm, 4),
        }
        if d.get('article_type') == article_type:
            if len(same) < top_k:
                same.append(item)
        else:
            if len(cross) < 1:      # 跨类型最多补 1 条，且排在同类型之后
                cross.append(item)
        if len(same) >= top_k:
            break

    # 同类型优先，跨类型最多补 1 条（保底：让模型知道两种文体长什么样，但别喧宾夺主）
    out = same[:top_k]
    if len(out) < top_k and cross:
        out = out + cross[:top_k - len(out)]
    return out


def format_fewshot_block(examples: List[Dict], limit_summary: int = 260) -> str:
    """把检索到的范例格式化成可注入提示词的文本块。"""
    if not examples:
        return ''
    lines = ['【真实简报范例（同题材，参照其取舍与文风，不要照抄其内容）】']
    for i, ex in enumerate(examples, 1):
        s = (ex.get('summary') or '').strip()
        if len(s) > limit_summary:
            s = s[:limit_summary] + '…'
        lines.append(f'范例{i}（{ex.get("article_type","")}）：')
        lines.append(f'  原文节选：{ex.get("content_excerpt","")}')
        lines.append(f'  标准摘要：{s}')
    return '\n'.join(lines)
