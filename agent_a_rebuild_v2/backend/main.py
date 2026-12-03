"""
FastAPI 后端主程序
前后端分离架构：本文件提供 REST API，前端通过 HTTP 调用（跨域由后端 CORS 解决）。
挂载 /api 路由，并把 frontend 目录作为静态资源，打开服务根路径即可访问玻璃拟态界面。
"""
import logging
import os
import re
from typing import List, Optional
from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from backend.config import BASE_DIR, OUTPUT_DIR, is_qwen_available
from backend.example_loader import (extract_examples, build_style_profiles, get_examples,
                            get_overview_stats, load_style)
from backend.search import search_news
from backend.crawler import fetch_article, is_valid_url, is_video_url

# ── 入料不全时跳过生成（2026-12-03）──
# 全库 2274 条里 137 条（6.0%）入料是坏的（合并稿只抓到第一篇 127 条 + 壳页/付费墙 10 条）。
# 这类条目就算调 LLM 也写不出完整摘要（正文里根本没有那条新闻），白花一次调用还产出半条稿。
# 故：入料体检不合格 → 直接返回「素材不全」占位，不调 LLM。
# 总开关：默认开启；设环境变量 INFLOW_SKIP=0 可立即关闭（万一判定误伤，用户能继续跑，不卡死）。
_ENABLE_INFLOW_SKIP = True


def _inflow_skip_enabled() -> bool:
    """入料不全是否短路跳过（2026-12-03）。"""
    return _ENABLE_INFLOW_SKIP and os.environ.get('INFLOW_SKIP', '1') not in ('0', 'false', 'False')

# 抓取体检：标题核心词（引号词 + 非媒体实体）是否落在正文（疑似抓空 / 串文）
_QUOTES_MAIN = '"\'“”‘’「」『』'
_QUOTE_RE_MAIN = re.compile(r'[' + re.escape(_QUOTES_MAIN) + r']([^'
                           + re.escape(_QUOTES_MAIN) + r']{2,16})['
                           + re.escape(_QUOTES_MAIN) + r']')
# 实体后缀：保留「计划/工程/局/部」等事件相关，排除「日报/晚报/时报/新闻网/电视台/报/通讯社/出版社」等
# 来源媒体（正文通常不重复媒体名，否则「新京报」会被误判为抓空）
_ENTITY_RE_MAIN = re.compile(
    r'[\u4e00-\u9fa5]{2,5}(?:计划|工程|论坛|协会|大学|学院|学校|研究院|研究所|局|部|委|'
    r'公司|集团|中心|基地|平台)')
_ENTITY_NOISE_MAIN = re.compile(
    r'(助力|招聘|推动|引发|表示|指出|认为|称|要求|提出|强调|介绍|说明|透露|披露|'
    r'希望|期待|担心|关注|支持|反对|建议|通过|进行|需要|可以|应该|可能|成为|作为|'
    r'关于|对于|由于|因为|所以|但是|然而|并且|如果|那么|这个|那个|这些|那些|就业能力)')


def _title_content_consistency(title: str, content: str) -> str:
    """抓取体检：标题里的引号词 / 非媒体实体是否落在正文。多数缺失则返回告警文案。

    只查「事件主体」而非「来源媒体名」（媒体名在来源字段、正文通常不重复），
    避免「新京报」这类来源被误判为抓空。不依赖 generator，避免循环 import。
    """
    if not title or not content:
        return ""
    core = []
    for m in _QUOTE_RE_MAIN.findall(title):
        w = m.strip()
        if 2 <= len(w) <= 16 and w not in core:
            core.append(w)
    for tok in _ENTITY_RE_MAIN.findall(title):
        if not _ENTITY_NOISE_MAIN.search(tok) and tok not in core:
            core.append(tok)
    if not core:
        return ""
    miss = [w for w in core if w not in content]
    if len(miss) >= max(1, len(core) // 2):
        return "标题关键词在正文未出现，可能抓空或串文，建议重抓或手贴正文"
    return ""
from backend.video import process_video
from backend.classifier import classify_article
from backend.generator import QwenClient
from backend.feedback import (learn_feedback, get_feedback_rules, get_feedback_rules_split,
                             get_feedback_history)
from backend.memory_store import (submit_memory, get_memory, memory_stats, cleanup_memory)
from backend.docx_export import export_docx, export_one_item_docx

app = FastAPI(title="高校毕业生就业舆情写作系统", version="2.0")

# ===== 统一日志（仅配置一次，避免重复 addHandler 刷屏）=====
logger = logging.getLogger(__name__)
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO)


# ===== 全局异常处理器（统一错误结构 + 记录堆栈）=====
@app.exception_handler(HTTPException)
async def _http_exception_handler(request, exc):
    """保留既有 HTTPException 行为（detail 风格），不影响前端既有处理。"""
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request, exc):
    """兜底：未捕获异常转统一 JSON 并记录堆栈，避免 500 裸栈暴露实现细节。"""
    logger.exception("未捕获异常: %s %s", request.method, request.url)
    return JSONResponse(status_code=500, content={"success": False, "error": str(exc)})


def _remember(kind: str, title: str = "", summary: str = "", source: str = "",
              url: str = "", article_type: str = "", topic: str = "高校毕业生就业"):
    """异步写记忆（fire-and-forget）：提交到后台线程，不阻塞生成主流程，避免「生成越多越卡」。"""
    try:
        submit_memory(kind=kind, title=title, summary=summary, source=source,
                      url=url, article_type=article_type, topic=topic)
    except Exception as e:
        logger.warning("记忆提交失败: %s", e)


def _collect_from_url(url: str, timeout: int = 10) -> Optional[dict]:
    """
    统一采集入口：自动识别「视频 / 文章」。
    返回：
      - 文章成功: {title, content, source, url, is_video:False, article_type, confidence}
      - 视频成功: {title, content, source, url, is_video:True,  article_type, confidence}
      - 视频失败: {video_failed:True, message, url}
      - 文章失败: None
    """
    if is_video_url(url):
        d = process_video(url)
        if d.get('success') and d.get('content'):
            cls = classify_article('', d.get('source', '视频'), d['content'])
            return {'title': d.get('source', '视频'), 'content': d['content'],
                    'source': d.get('source', '视频'), 'url': url, 'is_video': True,
                    'article_type': cls['article_type'], 'confidence': cls['confidence']}
        # 视频失败：把提示带回去，前端引导手动粘贴
        return {'video_failed': True, 'message': d.get('message', '视频提取失败'), 'url': url}

    try:
        art = fetch_article(url, timeout=timeout)
    except Exception as e:
        logger.warning("抓取失败 url=%s err=%s", url, e)
        return {"error": True, "stage": "exception", "reason": f"抓取异常：{e}", "url": url}
    # 抓取失败：fetch_article 返回结构化错误字典（含 stage/reason），透传给前端，
    # 让用户一眼知道「没抓到」是卡在哪一环，而不是只看到一句笼统的「抓取失败」。
    if not art or art.get('error'):
        err = art if art else {}
        logger.warning("抓取失败 url=%s stage=%s reason=%s", url, err.get('stage', 'unknown'), err.get('reason', '空响应'))
        return err or {"error": True, "stage": "unknown", "reason": "空响应", "url": url}
    cls = classify_article(art['title'], art['source'], art['content'])
    art['article_type'] = cls['article_type']
    art['confidence'] = cls['confidence']
    art['is_video'] = False
    # C. 抓取体检：标题核心词是否出现在正文，缺失则疑似抓空/串文，前端可提示重抓或手贴
    _warn = _title_content_consistency(art.get('title', ''), art.get('content', ''))
    if _warn:
        art['fetch_warning'] = _warn
        logger.warning("[抓取体检] 疑似抓空/串文 title=%r warn=%s", art.get('title', ''), _warn)
    return art

# ===== CORS（前后端分离跨域）=====
# 仅允许本机同源端口，避免出现 allow_origins=["*"] 与 credentials=True 的不安全组合
_LOCAL_ORIGINS = [
    "http://localhost:8000", "http://localhost:8001", "http://localhost:8002",
    "http://127.0.0.1:8000", "http://127.0.0.1:8001", "http://127.0.0.1:8002",
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_LOCAL_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _request_body_limit(request, call_next):
    """拒绝过大的请求体（默认 10MB），避免大请求占用内存。"""
    MAX_BODY = 10 * 1024 * 1024
    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > MAX_BODY:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=413, content={"success": False, "error": "请求体过大（上限 10MB）"})
    return await call_next(request)


@app.middleware("http")
async def _private_network_cors(request, call_next):
    """允许 HTTPS 云端前端访问本机后端（Private Network Access 预检需要此头）。"""
    resp = await call_next(request)
    resp.headers["Access-Control-Allow-Private-Network"] = "true"
    return resp


@app.middleware("http")
async def _no_cache_static(request, call_next):
    """静态前端资源（HTML/JS/CSS）强制不缓存，保证前端改动即时生效，不会吃到旧 app.js。"""
    resp = await call_next(request)
    if not request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


# ==================== 请求模型 ====================
class LoadRequest(BaseModel):
    force: bool = False


class SearchRequest(BaseModel):
    keywords: str
    num_results: int = 15


class UrlCollectRequest(BaseModel):
    url: str


class UrlBatchRequest(BaseModel):
    urls: List[str]
    concurrency: int = 5
    max_urls: int = 50


class PasteCollectRequest(BaseModel):
    title: str = ""
    content: str
    source: str = "手动粘贴"
    url: str = ""


class VideoRequest(BaseModel):
    url: str


class ArticleItem(BaseModel):
    title: str = ""
    content: str
    source: str = "未知来源"
    url: str = ""
    article_type: Optional[str] = None   # 不传则自动分类


class GenerateRequest(BaseModel):
    articles: List[ArticleItem]
    topic: str = "高校毕业生就业"
    force_type: Optional[str] = None     # 强制全部按某类生成
    exclude_urls: List[str] = []          # few-shot 排除集（评测时传整批URL，防数据泄漏）


class FeedbackRequest(BaseModel):
    original_title: str = ""
    original_summary: str
    revised_title: str = ""
    revised_summary: str
    article_type: str = "报道类"
    source: str = ""
    topic: str = ""


class MemoryAddRequest(BaseModel):
    kind: str = "collect"          # collect / search / generate
    title: str = ""
    summary: str = ""
    source: str = ""
    url: str = ""
    article_type: str = ""
    topic: str = "高校毕业生就业"
    days: int = 7


class ExportItem(BaseModel):
    title: str
    summary: str
    source: str = ""
    url: str = ""
    article_type: str = "报道类"
    repost_count: Optional[int] = None
    # 闸门审核痕迹：随条目导出到 Word，保证「审核所见 = 交付所得」
    fact_warnings: List[str] = []
    format_warning: str = ""
    format_fixed: str = ""
    gate_blocked: bool = False
    gate_released: bool = False


class ExportRequest(BaseModel):
    items: List[ExportItem]
    issue_no: Optional[str] = None
    date: Optional[str] = None
    abstract: Optional[str] = None
    keywords: Optional[str] = None


# ==================== API 路由 ====================
@app.get("/api/health")
def health():
    return {"status": "ok", "qwen_available": is_qwen_available(),
            "template_mode": not is_qwen_available()}


@app.get("/api/overview")
def overview():
    return get_overview_stats()


@app.post("/api/examples/load")
def load_examples(req: LoadRequest):
    stat = extract_examples()
    prof = build_style_profiles(force=req.force)
    return {"extract": stat, "profile": prof}


@app.get("/api/examples")
def list_examples(type: Optional[str] = None, page: int = 1, page_size: int = 20,
                  scope: str = "all"):
    """scope=all 全量语料库（3249 条）；scope=legacy 旧范文库（951 条）。"""
    return get_examples(type, page, page_size, scope=scope)


@app.post("/api/search")
def api_search(req: SearchRequest):
    results, note, stale = search_news(req.keywords, req.num_results)
    for r in results:
        _remember("search", title=r.get("title", ""), summary=r.get("snippet", ""),
                  source=r.get("source", ""), url=r.get("url", ""),
                  article_type=r.get("article_type", ""))
    return {"results": results, "note": note, "stale": stale, "count": len(results)}


@app.post("/api/collect/url")
def api_collect_url(req: UrlCollectRequest):
    if not is_valid_url(req.url):
        raise HTTPException(status_code=400, detail="URL 格式无效")
    res = _collect_from_url(req.url)
    if res is None:
        return {"success": False,
                "message": "抓取失败（网站反爬较强或当前环境无外网），建议改用「手动粘贴」。"}
    if res.get('error'):
        return {"success": False, "video": False,
                "message": f"抓取失败（{res.get('stage', 'unknown')}）：{res.get('reason', '')}",
                "stage": res.get('stage'), "reason": res.get('reason')}
    if res.get('video_failed'):
        return {"success": False, "video": True, "message": res.get('message', '')}
    _remember("collect", title=res.get("title", ""), summary=res.get("content", ""),
              source=res.get("source", ""), url=req.url, article_type=res['article_type'])
    return {"success": True, "article": res}


@app.post("/api/collect/urls")
def api_collect_urls(req: UrlBatchRequest):
    """批量抓取：每行/逗号/分号拆出链接，自动识别视频或文章，并发抓取并分类写记忆。"""
    # 1) 清洗输入：按行/逗号/分号/空白拆分，去重，过滤无效 URL
    seen, urls = set(), []
    for u in req.urls:
        for part in re.split(r'[\s,，;；]+', u or ''):
            part = part.strip()
            if part and is_valid_url(part) and part not in seen:
                seen.add(part)
                urls.append(part)
    urls = urls[: req.max_urls]
    if not urls:
        raise HTTPException(status_code=400, detail="没有有效的 URL（需以 http:// 或 https:// 开头）")

    def _worker(url: str) -> dict:
        try:
            res = _collect_from_url(url, timeout=10)
            if not res:
                return {"url": url, "ok": False, "stage": "unknown",
                        "reason": "抓取失败（反爬较强 / 当前环境无外网 / 正文解析失败）"}
            if res.get('error'):
                # 单独带出 stage，前端才能显示「卡在哪一级」，不再只给一句笼统原因
                return {"url": url, "ok": False, "stage": res.get('stage', 'unknown'),
                        "reason": res.get('reason', '')}
            if res.get('video_failed'):
                return {"url": url, "ok": False, "reason": res.get('message', '视频提取失败')}
            _remember("collect", title=res.get("title", ""), summary=res.get("content", ""),
                      source=res.get("source", ""), url=url, article_type=res['article_type'])
            return {"url": url, "ok": True, "article": res}
        except Exception as e:
            return {"url": url, "ok": False, "reason": str(e)[:200]}

    # 2) 并发抓取（上限 10，避免打爆目标站或被本机拖垮）
    concurrency = max(1, min(req.concurrency, 10))
    results = []
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(_worker, urls))

    ok = [r for r in results if r["ok"]]
    failed = [{"url": r["url"], "reason": r.get("reason", "")} for r in results if not r["ok"]]
    return {
        "success": True,
        "total": len(urls),
        "ok_count": len(ok),
        "fail_count": len(failed),
        "articles": [r["article"] for r in ok],
        "failed": failed,
    }


@app.post("/api/collect/paste")
def api_collect_paste(req: PasteCollectRequest):
    if len(req.content.strip()) < 20:
        raise HTTPException(status_code=400, detail="正文过短")
    cls = classify_article(req.title, req.source, req.content)
    _remember("collect", title=req.title, summary=req.content, source=req.source,
              url=req.url, article_type=cls['article_type'])
    return {"success": True, "article": {
        "title": req.title, "content": req.content, "source": req.source,
        "url": req.url, "article_type": cls['article_type'], "confidence": cls['confidence'],
    }}


@app.post("/api/collect/video")
def api_collect_video(req: VideoRequest):
    """视频抓取：与批量/单条入口共用同一识别逻辑（已合并到「链接/视频」栏）。"""
    res = _collect_from_url(req.url)
    if res is None or res.get('error'):
        msg = (res.get('reason', '视频提取失败（反爬较强或当前环境无外网）')
               if res else '视频提取失败（反爬较强或当前环境无外网）')
        return {"success": False, "content": "", "message": msg}
    if res.get('video_failed'):
        return {"success": False, "content": "", "message": res.get('message', '')}
    _remember("collect", title=res.get("title", ""), summary=res.get("content", ""),
              source=res.get("source", ""), url=req.url, article_type=res['article_type'])
    return {"success": True, "content": res['content'], "source": res['source'],
            "article_type": res['article_type'], "message": "已提取视频内容"}


def _gen_one(art, client, topic: str, force_type: Optional[str],
             exclude_urls: set = None):
    """单篇生成（供线程池并发调用）。返回结果 dict；异常时返回安全占位，不影响其它篇。"""
    try:
        # 决定文章类型
        if force_type in ('报道类', '评述类'):
            atype = force_type
            conf = 1.0
        elif art.article_type in ('报道类', '评述类'):
            atype = art.article_type
            conf = 1.0
        else:
            cls = classify_article(art.title, art.source, art.content)
            atype = cls['article_type']
            conf = cls['confidence']

        style = load_style(atype)
        # 反馈规则按维度分组：摘要规则进摘要，标题规则只用于标题（2026-11-30）
        _sum_rules, _tit_rules = get_feedback_rules_split(atype)
        rules = list(_sum_rules) + list(_tit_rules)

        # —— 信源归一（2026-11-30 建，2026-12-01 扩大适用范围）——
        # 原来只在 `is_url_like(_src)` 时才调归一，于是**记者署名型来源被原样透传**：
        # 正文写出「据工人日报-中工网记者 郜亚章刊文称」「据新华社记者 陈柱佐报道」
        # 「据本报记者 张三报道」。这类不是网址、但也不是媒体名，同样必须归一。
        # 现在无条件调 normalize_source（它内部自行区分网址/普通名/伪来源）。
        _src = art.source
        try:
            from backend.source_resolver import normalize_source
            _n = normalize_source(_src, art.url, art.content, art.title)
            if _n:
                if _n != _src:
                    logger.info("[信源归一] %r → %r", _src, _n)
                _src = _n
            else:
                # 归一后为空（如「本报记者」这种无法确定媒体的）→ 兜底。
                # 用「相关媒体」而不是「未知来源」：后者写进正文会变成
                # 「据未知来源报道」，读起来像程序报错；「据相关媒体报道」通顺且诚实。
                _src = '相关媒体'
        except Exception:
            pass

        # ── 入料体检（2026-12-03）：放在生成前，两类都靠纯字符串判 ──
        # 为什么必须在这里判：① 合并稿只抓到第一篇（标题列两条、正文只有一条）、
        # ② 付费墙/壳页（正文 127 字，全是「微信扫一扫…使用完整服务」）——
        # 这两种情况下写作层再怎么写也写不出完整摘要，只能提示编辑回原链接重抓/补录。
        # 零 LLM、不阻断、不改写，仅透出字段给前端提示。
        _inflow = {'ok': True, 'kind': '', 'detail': '', 'missing': [], 'words': []}
        try:
            from backend.inflow_check import check_inflow
            _inflow = check_inflow(art.title, art.content)
            if not _inflow['ok']:
                logger.warning("[入料异常] kind=%s title=%r detail=%s",
                               _inflow['kind'], art.title, _inflow['detail'][:120])
        except Exception as _ie:
            # 提示类检测绝不能影响主流程
            logger.warning("[入料体检异常] title=%r err=%s",
                           getattr(art, 'title', ''), str(_ie)[:120])
        # ── 入料不全 → 短路，不调 LLM（2026-12-03）──
        # 返回结构与正常结果兼容（前端只多认 skipped / skip_reason 两个字段），
        # 且 degraded=False —— 这是"有意跳过"，不是调用失败降级，两者不能混。
        if not _inflow['ok'] and _inflow_skip_enabled():
            logger.warning("[入料不全-跳过生成] kind=%s title=%r 原因=%s",
                           _inflow['kind'], art.title, _inflow['detail'][:100])
            return {
                'title': art.title or '',
                'summary': '',
                'full_text': '',
                'article_type': atype,
                'confidence': conf,
                'source': _src,
                'url': art.url,
                'skipped': True,
                'skip_reason': _inflow['kind'],
                'inflow_issue': _inflow['kind'],
                'inflow_detail': _inflow['detail'],
                'inflow_incomplete': (_inflow['kind'] == 'merge_partial'),
                'inflow_missing': _inflow['missing'],
                'inflow_missing_words': _inflow['words'],
                'degraded': False,
            }
        article_data = {
            'content': art.content, 'source': _src,
            'title': art.title, 'url': art.url,
        }
        result = client.generate_summary(article_data, style, topic, rules, atype,
                                         exclude_urls=set(exclude_urls or []))
        # C/E. 生成侧体检：标题与正文可能不符时记录告警并透传前端
        _warn = _title_content_consistency(art.title, art.content)
        if _warn:
            result['fetch_warning'] = _warn
            logger.warning("[生成体检] 标题与正文可能不符 title=%r", art.title)
        # 入料体检结果透出（2026-12-03）：inflow_issue 为 '' 表示正常；
        # 'shell_page'=壳页/付费墙，'merge_partial'=合并稿只抓到第一篇。
        result['inflow_issue'] = _inflow['kind']
        result['inflow_detail'] = _inflow['detail']
        result['inflow_incomplete'] = (_inflow['kind'] == 'merge_partial')
        result['inflow_missing'] = _inflow['missing']
        result['inflow_missing_words'] = _inflow['words']
        result['article_type'] = atype
        result['confidence'] = conf
        result['source'] = _src
        # 评述类的标题类别词（刊文/评述）由后端一次算定，前端只渲染不重算——
        # 避免前后端各维护一份 _MEDIA_CATEGORY 导致不一致（2026-11-30 元规则3）。
        if atype == '评述类':
            try:
                from backend.generator import _pick_category, _clean_media_name
                result['title_kind'] = _pick_category(
                    _clean_media_name(_src), art.title or '', raw_source=_src)
            except Exception:
                result['title_kind'] = ''
        #    透传 generator 返回的来源链接 url；若 generator 未返回则回退到采集时的 url
        result['url'] = result.get("url") or art.url
        # 闸门拦截日志：数字要素对不上原文时留下痕迹，便于回溯是哪一条被放行过
        if result.get('gate_blocked'):
            logger.warning("[闸门拦截] 数字溯源未通过 title=%r 告警=%s",
                           result.get('title', ''), result.get('fact_warnings', []))
        _remember("generate", title=result.get("title", ""), summary=result.get("summary", ""),
                  source=art.source,  url=art.url, article_type=atype)
        return result
    except Exception as e:
        logger.exception("[生成单篇失败] title=%r err=%s", getattr(art, 'title', ''), e)
        # ⚠️ 必须标 degraded：否则「生成失败占位」会被当成正常输出，
        # 评测时统计出「零降级」而误判数据有效（2026-11-30 又踩了一次）。
        return {'title': getattr(art, 'title', '') or '生成失败',
                'summary': f"⚠️ 本条生成失败：{str(e)[:200]}",
                'full_text': '⚠️ 本条生成失败，请重试或改用「手动粘贴」方式。',
                'article_type': getattr(art, 'article_type', '') or '报道类',
                'url': getattr(art, 'url', ''), 'error': True,
                'degraded': True, 'degrade_reason': f'生成异常: {str(e)[:120]}'}


@app.post("/api/generate")
def api_generate(req: GenerateRequest):
    client = QwenClient()
    articles = list(req.articles)
    n = len(articles)
    # 多篇时并发生成：单篇耗时不变，N 篇总时间≈单篇，避免「数量越多越久」的串行累加。
    # 并发上限保守（qwen-max 有 QPS 限制），超限自动退化为串行（workers=1）。
    # 并发上限从 6 降到 4：批量评测时 LLM 瞬时并发过高容易撞限流，
    # 且失败会整批静默降级为模板模式（2026-11-30 实测）。
    workers = min(max(1, n), 4)
    _ex = set(req.exclude_urls or [])
    if workers <= 1:
        outputs = [_gen_one(a, client, req.topic, req.force_type, _ex) for a in articles]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            outputs = list(pool.map(
                lambda a: _gen_one(a, client, req.topic, req.force_type, _ex), articles))
    # 降级统计（2026-11-30 新增）：LLM 调用失败会逐条降级为模板模式，
    # 必须让调用方看得见——否则会把模板输出误当成 AI 输出（本次评测就踩了这个坑）。
    _deg = [o for o in outputs if o.get('degraded')]
    _reasons = {}
    for o in _deg:
        _r = (o.get('degrade_reason') or '未知原因')[:120]
        _reasons[_r] = _reasons.get(_r, 0) + 1
    out = {"results": outputs, "template_mode": client.template_mode,
           "count": len(outputs),
           "degraded_count": len(_deg), "degrade_reasons": _reasons}
    # 入料不全被跳过的统计（2026-12-03）：与 degraded_count 并列——
    # 二者性质不同：degraded 是"调了但失败"，skipped 是"没调、有意跳过"。
    _skip = [o for o in outputs if o.get('skipped')]
    _sreasons = {}
    for o in _skip:
        _k = o.get('skip_reason') or 'unknown'
        _sreasons[_k] = _sreasons.get(_k, 0) + 1
    out['skipped_count'] = len(_skip)
    out['skipped_reasons'] = _sreasons
    if _skip:
        logger.warning("[入料不全-已跳过] %d/%d 条未调 LLM（%s）",
                       len(_skip), len(outputs), list(_sreasons.items())[:3])
    if _deg:
        logger.error("[生成降级] %d/%d 条降级为模板模式：%s",
                     len(_deg), len(outputs), list(_reasons.items())[:3])
    return out


@app.post("/api/feedback")
def api_feedback(req: FeedbackRequest):
    return learn_feedback(
        req.original_title, req.original_summary, req.revised_title,
        req.revised_summary, req.article_type, req.source, req.topic,
    )


@app.get("/api/feedback")
def api_feedback_list(type: Optional[str] = None, limit: int = 50):
    return {"history": get_feedback_history(type, limit)}


# ==================== 记忆（近一周）====================
@app.post("/api/memory/add")
def api_memory_add(req: MemoryAddRequest):
    return add_memory(
        kind=req.kind, title=req.title, summary=req.summary, source=req.source,
        url=req.url, article_type=req.article_type, topic=req.topic, days=req.days,
    )


@app.get("/api/memory")
def api_memory(days: int = 7, type: Optional[str] = None, keyword: Optional[str] = None):
    return get_memory(days=days, article_type=type, keyword=keyword)


@app.get("/api/memory/stats")
def api_memory_stats(days: int = 7):
    return memory_stats(days=days)


@app.post("/api/memory/cleanup")
def api_memory_cleanup(days: int = 7):
    return cleanup_memory(days=days)


@app.post("/api/export/docx")
def api_export_docx(req: ExportRequest):
    items = [it.dict() for it in req.items]
    if not items:
        raise HTTPException(status_code=400, detail="导出内容为空")
    meta = {
        "issue_no": req.issue_no, "date": req.date,
        "abstract": req.abstract, "keywords": req.keywords,
    }
    path = export_docx(items, meta)
    return {"success": True, "filename": path.name, "url": f"/api/files/{path.name}"}


@app.post("/api/export/item")
def api_export_one_item(item: ExportItem):
    """导出单条一段式舆情条目（参照文档 5.3 节条目格式）"""
    if not item.title and not item.summary:
        raise HTTPException(status_code=400, detail="标题和正文至少要有一个")
    path = export_one_item_docx(item.dict())
    return {"success": True, "filename": path.name, "url": f"/api/files/{path.name}"}


@app.get("/api/files/{filename}")
def api_file(filename: str):
    base = OUTPUT_DIR.resolve()
    p = (base / filename).resolve()
    # 路径穿越校验：filename 含 ".."、绝对路径或越界时一律按 404 处理，不暴露内部结构
    if p != base and base not in p.parents:
        raise HTTPException(status_code=404, detail="文件不存在")
    if not p.exists():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(str(p), filename=filename,
                        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")


# ==================== 前端静态资源 ====================
FRONTEND_DIR = BASE_DIR / "frontend"

class NoCacheStaticFiles(StaticFiles):
    """静态资源强制不缓存，保证前端 JS/CSS 改动即时生效（避免浏览器吃到旧 app.js）。"""
    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        return response

if FRONTEND_DIR.exists():
    app.mount("/", NoCacheStaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
