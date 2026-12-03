"""
联网搜索模块
依据创作说明文档 4.7：优先 DuckDuckGo（免费无需密钥），不可用时回退 Bing 公开页面。
设计：duckduckgo-search 库可用则用库；否则用 DuckDuckGo HTML 接口；再不行回退 Bing HTML。
沙箱无外网时所有请求会失败，此时优雅返回空结果并附提示，不反复重试。
返回结果自动调用 classifier 判报道/评述类。
"""
import re
import os
import json
import threading
import html
import logging
import time
from datetime import datetime, timedelta
from urllib.parse import urlparse
import requests
from bs4 import BeautifulSoup
from typing import Tuple, List, Dict

from backend.classifier import classify_article
from backend.crawler import _random_headers
from backend.source_resolver import (detect_media_source, EPAPER_DOMAINS,
                                     CENTRAL_MEDIA, INDUSTRY_MEDIA, LOCAL_MEDIA,
                                     TOUTIAO_TO_MEDIA)
from backend.config import EXAMPLES_CACHE
from backend.stores import load_json

logger = logging.getLogger(__name__)

try:
    from duckduckgo_search import DDGS
    _HAS_DDGS = True
except Exception:
    _HAS_DDGS = False


def _classify_results(results: List[Dict]) -> List[Dict]:
    """给每条结果打上双分类标签"""
    for r in results:
        cls = classify_article(title=r.get('title', ''), source=r.get('source', ''),
                               content=r.get('snippet', ''))
        r['article_type'] = cls['article_type']
        r['confidence'] = cls['confidence']
    return results


# ============ 检索闸（信源闸门）：用户指定的 4 类可放行信源 ============
#   第1类 主流媒体（官网/客户端）——由 source_resolver 权威域名表 + _CORE_NAMES 覆盖
#   第2类 头条上的主流媒体——头条号"X"，X 须为下方主流媒体名
#   第3类 微信公众号上的主流媒体——微信公众号"X"/公众号"X"，X 须为下方主流媒体名
#   第4类 影响力较大的自媒体（用户可在此自由追加）——如 野马财经、熊丙奇
# 任何不在上述范围、且带平台账号前缀的来源（培训机构号/个人号/营销号等）一律拦截，
# 杜绝「王氏教育2D插画原画」「灵活就业干货铺」这类垃圾自媒体漏闸。
_CORE_NAMES = ('今日头条', '人民日报', '中国青年报', '中工网', '中国教育报', '工人日报', '中国青年网')
_TRUSTED_CACHE = None
# 可信源集合缓存锁（2026-11-30）：并发搜索时会同时构建（内含读 examples_cache 文件），
# 加锁做双重检查，避免重复构建。（对齐 fewshot._INDEX_LOCK）
_TRUSTED_LOCK = threading.Lock()

# ---- 第2/3类识别集：主流媒体名（用于判定头条号/公众号内层账号是否为主流媒体）----
# 基础 = source_resolver 各权威表名 + 用户核心媒体；再补全头条/微信上常见的主流媒体账号简称。
_MAINSTREAM_NAMES = set()
for _tbl in (EPAPER_DOMAINS, CENTRAL_MEDIA, INDUSTRY_MEDIA, LOCAL_MEDIA):
    for _dom, _nm in _tbl.items():
        _MAINSTREAM_NAMES.add(_nm)
for _n in _CORE_NAMES:
    _MAINSTREAM_NAMES.add(_n)
_MAINSTREAM_NAMES.update({
    # 央媒 / 重点新闻网站
    '人民日报', '人民网', '新华社', '新华网', '新华视点', '央视网', '央视新闻', '央视财经',
    '光明日报', '光明网', '中国青年报', '中国青年网', '中青网', '中青在线', '中国教育报',
    '中国教育新闻网', '工人日报', '中工网', '经济日报', '中国经济网', '经济参考报',
    '央广网', '中国广播网', '中国新闻网', '中国网', '中国日报', '中国日报网', '法治日报',
    '法制日报', '未来网', '半月谈', '求是网', '学习时报', '农民日报', '科技日报',
    '中国科技网', '中国妇女报', '中国妇女网', '解放军报', '人民政协报', '中国报道',
    '国际在线', '中国劳动保障报', '中国组织人事报', '中国就业', '中国大学生就业',
    # 地方 / 行业主流
    '北京日报', '北京青年报', '上观新闻', '南方都市报', '红星新闻', '封面新闻', '极目新闻',
    '上游新闻', '新京报', '九派新闻', '齐鲁壹点', '北青网', '大河网', '红网', '四川日报',
    '浙江日报', '江西日报', '川观新闻', '天眼新闻', '澎湃', '澎湃新闻', '界面新闻',
    '第一财经', '财联社', '每日经济新闻', '21世纪经济报道', '21财经', '新浪财经', '新浪新闻',
    '腾讯新闻', '腾讯网', '网易新闻', '网易', '搜狐新闻', '搜狐', '凤凰网', '凤凰资讯',
    '环球网', '环球时报', '中国政府网', '教育部', '教育部新闻办', '微言教育',
    # 头条常见主流账号简称
    '金台资讯', '钧浩', '长安街知事', '政知见', '政事儿', '海运仓内参', '侠客岛',
    '学习大国', '人民论坛网', '人民号', '新华号', '央视号', '中国经济周刊', '中国新闻周刊',
})

# ---- 第4类：影响力较大的自媒体 / 行业 KOL（用户可在此自由追加）----
# 命名以「头条号/公众号内层账号名」为准；仅此表中的自媒体放行，其余自媒体一律拦截。
_INFLUENTIAL_SELF_MEDIA = {
    # 教育 / 就业领域 KOL（用户点名）
    '熊丙奇', '储朝晖', '21世纪教育研究院', '芥末堆', '中国教育在线', '芥末堆看教育',
    # 财经 / 商业领域影响力自媒体
    '野马财经', '蓝鲸财经', '叶檀财经', '吴晓波频道', '秦朔朋友圈', '智谷趋势',
    '远川研究所', '财经无忌', '正解局', '功夫财经', '市值观察', '金融八卦女',
    '饭统戴老板', '兽爷', '巨潮财经', '市界', '华商韬略', '冯站长之家',
}

# 媒体识别特征词：用于从范文中筛选「像媒体」的名称，剔除培训机构/个人号等噪声
_MEDIA_TOKENS = ('网', '报', '新闻', '日报', '电视台', '通讯社', '客户端', '周刊',
                 '杂志', '社', '视点', '在线', '观察', '评论', '时报', '广播',
                 '融媒', '传媒', '号', '研究所', '研究院')


def _looks_like_media(name: str) -> bool:
    """粗判 name 是否像一家媒体（含媒体特征词且不过长）；用于净化范白皮书名白名单。"""
    if not name or len(name) > 14:
        return False
    return any(tok in name for tok in _MEDIA_TOKENS)


def _is_mainstream_name(name: str) -> bool:
    """name 是否命中主流媒体名（含头条号→媒体映射）。"""
    if not name:
        return False
    if name in _MAINSTREAM_NAMES:
        return True
    # 头条号"金台资讯"→人民日报 这类映射
    resolved = TOUTIAO_TO_MEDIA.get(name)
    if resolved and (resolved in _MAINSTREAM_NAMES or resolved in _INFLUENTIAL_SELF_MEDIA):
        return True
    return False


def _get_trusted_sources():
    """返回 (可信媒体名集合, 可信域名集合)。
    来源：① 用户指定的核心媒体；② source_resolver 中的权威/主流媒体；
    ③ 范文中提到的所有媒体（动态读取 examples_cache.json）。结果缓存。"""
    global _TRUSTED_CACHE
    if _TRUSTED_CACHE is not None:
        return _TRUSTED_CACHE
    with _TRUSTED_LOCK:
        if _TRUSTED_CACHE is not None:   # 双重检查：可能已被其他线程构建好
            return _TRUSTED_CACHE
        names, domains = set(), set()
        for n in _CORE_NAMES:
            names.add(n)
        for tbl in (EPAPER_DOMAINS, CENTRAL_MEDIA, INDUSTRY_MEDIA, LOCAL_MEDIA):
            for dom, name in tbl.items():
                domains.add(dom)
                names.add(name)
        # 范文中提到的媒体（动态）：仅纳入「像媒体」的名称，过滤培训机构/个人号等噪声
        try:
            cache = load_json(EXAMPLES_CACHE, default={})
            for e in cache.get('entries', []):
                s = (e.get('source') or '').strip()
                if not s or '未知' in s:
                    continue
                # 头条号"央视财经" → 提取内层「央视财经」纳入白名单（含主流媒体在头条的账号）
                inner_hits = re.findall(r'[""“]([^""“]+?)[""”]', s)
                for inner in inner_hits:
                    inner = inner.strip()
                    if inner and '头条号' not in inner and _looks_like_media(inner):
                        names.add(inner)
                if '头条号' not in s and _looks_like_media(s):
                    names.add(s)
        except Exception:
            pass
        _TRUSTED_CACHE = (names, domains)
    return _TRUSTED_CACHE


def _is_trusted(r: dict, names: set, domains: set) -> bool:
    """判断一条搜索结果是否来自可信信源（信源准确）"""
    src = (r.get('source') or '').strip()
    url = r.get('url') or ''
    # 1) 来源名命中（双向子串，兼容「人民日报电子报」等）
    for n in names:
        if n and n in src:
            return True
    # 2) 域名命中
    try:
        host = urlparse(url).netloc.lower()
        bare = host[4:] if host.startswith('www.') else host
    except Exception:
        host = bare = ''
    if host in domains or bare in domains:
        return True
    # 3) 用 url 重新识别媒体名再比
    detected = detect_media_source(url)
    for n in names:
        if n and n in detected:
            return True
    return False


# ============ 不可信信源黑名单（软优先级策略：只剔这些）============
# 社交平台 / 纯自媒体账号 / UGC 社区——不可控、难以核实，作为新闻信源剔除。
# 保留说明（用户硬性要求「联网搜索限制在主流媒体 + 头条号 + 微信公众号主流媒体」）：
#   - 头条号保留；微信公众号保留，但仅为「命中主流媒体白名单的公众号」（个人号由
#     _pass_source_filter 把关剔除），故微信/公众号不在此黑名单；
#   - 仅剔微博/抖音/快手/小红书/知乎/贴吧/豆瓣/B站/百家号/企鹅号等纯自媒体平台。
_BLOCKED_NAMES = ('微博', '抖音', '快手', '小红书', '知乎', '贴吧', '豆瓣', '哔哩哔哩', '西瓜视频',
                  '百家号', '企鹅号', '网易号', '搜狐号', '一点号', '大鱼号', '东方号', '新浪看点',
                  '澎湃号', '网易订阅', '搜狐订阅')
_BLOCKED_DOMAINS = ('weibo.com', 'douyin.com', 'kuaishou.com', 'xiaohongshu.com', 'zhihu.com',
                    'tieba.baidu.com', 'douban.com', 'bilibili.com', 'ixigua.com')


def _is_blocked(r: dict) -> bool:
    """是否为不可信信源（社交/自媒体/社区），应直接剔除。"""
    src = (r.get('source') or '').strip()
    url = r.get('url') or ''
    for b in _BLOCKED_NAMES:
        if b and b in src:
            return True
    try:
        host = urlparse(url).netloc.lower()
        bare = host[4:] if host.startswith('www.') else host
    except Exception:
        host = bare = ''
    if host in _BLOCKED_DOMAINS or bare in _BLOCKED_DOMAINS:
        return True
    return False


def _src_rank(r: dict, names: set, domains: set) -> int:
    """信源优先级：核心白名单=3；其他可信源（政府/教育门户/行业网等）=2；黑名单=-1。"""
    if _is_blocked(r):
        return -1
    if _is_trusted(r, names, domains):
        return 3
    return 2


def _time_rank(r: dict) -> float:
    """时间排序辅助：越近越大（取「-小时数」，负得越少越近）。
    无法判定给极小值，沉到同档最底（避免未知时间反而压过真近期新闻）。"""
    dt = _parse_pub_time(r.get('publish_time') or '')
    if dt is None:
        return -1e9
    hours = (datetime.now() - dt).total_seconds() / 3600.0
    return max(-48.0, -hours)


# 搜索首页 / 导航聚合页（非具体新闻文章），应作为素材剔除
_NAV_TITLES = ('大家都在搜', '相关搜索', '大家都在看', '热门搜索')
def _is_nav_link(r: dict) -> bool:
    u = r.get('url', '')
    if re.search(r'(so\.toutiao\.com/search\?|www\.sogou\.com\?|www\.baidu\.com\?|cn\.bing\.com/search\?)', u):
        return True
    if (r.get('title') or '') in _NAV_TITLES:
        return True
    return False


def _parse_pub_time(s):
    """解析发布时间为 datetime；无法解析返回 None。
    支持：刚刚/今天/昨天、相对（x分钟前/x小时前/x天前）、
    绝对『x月x日』（补当前年，若晚于今天则视为去年）、『YYYY-MM-DD / YYYY年M月D日』。"""
    if not s:
        return None
    s = s.strip()
    now = datetime.now()
    if re.search(r'刚刚', s):
        return now
    if re.search(r'今天', s):
        return now
    if re.search(r'昨天', s):
        return now - timedelta(days=1)
    pats = [
        (r'(\d+)\s*分钟前', 'minutes'),
        (r'(\d+)\s*小时前', 'hours'),
        (r'(\d+)\s*天前', 'days'),
        (r'(\d+)\s*minutes?\s*ago', 'minutes'),
        (r'(\d+)\s*hours?\s*ago', 'hours'),
        (r'(\d+)\s*days?\s*ago', 'days'),
    ]
    for pat, unit in pats:
        m = re.search(pat, s, re.I)
        if m:
            return now - timedelta(**{unit: int(m.group(1))})
    m = re.search(r'(\d{1,2})月(\d{1,2})日', s)
    if m:
        mo, da = int(m.group(1)), int(m.group(2))
        dt = datetime(now.year, mo, da)
        if dt > now:
            dt = datetime(now.year - 1, mo, da)
        return dt
    m = re.search(r'(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})', s)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except Exception:
            return None
    return None


# 时间窗口（小时）：仅保留近 N 小时内的新闻。默认 72（原 24 过紧，会腰斩常青话题召回）；
# 可用环境变量 SEARCH_TIME_WINDOW_HOURS 覆盖（如 168=一周）。
_TIME_WINDOW_HOURS = int(os.getenv('SEARCH_TIME_WINDOW_HOURS', '72'))

# 兜底搜索引擎开关：本环境 DuckDuckGo 被墙、搜狗反爬、Bing 忽略 site: 且常不可达，
# 且用户要求「仅限主流媒体 + 头条号」，搜狗/Bing 结果多为非头条普通网页、不符合约束。
# 故默认关闭；若需在自有网络环境启用，置为 True 即可。
_ENABLE_FALLBACK = False


def _within_24h(r: dict) -> bool:
    """严格时间过滤：仅保留近 _TIME_WINDOW_HOURS 小时内的新闻。
    - 能解析出时间且超过窗口 → 剔除（根治旧闻/2021年文章漏网）；
    - 无法解析时间 → 反向年份检测命中旧年份则剔除；仍无法判定时，
      头条站内来源（默认偏新）保留，其他来源剔除，确保不混入旧闻。"""
    dt = _parse_pub_time(r.get('publish_time') or '')
    if dt is not None:
        return (datetime.now() - dt) <= timedelta(hours=_TIME_WINDOW_HOURS)
    text = (r.get('title', '') + ' ' + r.get('snippet', '') + ' ' + (r.get('url') or ''))
    if _has_old_year(text):
        return False
    url = r.get('url') or ''
    if 'toutiao.com' in url or 'so.toutiao.com' in url or '头条号' in (r.get('source') or ''):
        return True
    return False


def _has_old_year(text: str) -> bool:
    """反向检测：标题/摘要/URL 含明确早于今年的『20xx年』（排除『xx届』）→ 判为旧闻。"""
    this_year = datetime.now().year
    for m in re.finditer(r'(\d{4})年', text or ''):
        y = int(m.group(1))
        before = text[max(0, m.start() - 1):m.start()]
        if before == '届':
            continue
        if y < this_year:
            return True
    return False


def _append_time_hint(keywords: str) -> str:
    """若关键词未带4位年份，则追加当前『年+月』，引导头条返回近期内容
    （头条综合搜索按热度排序、无时间参数，追加年月可显著偏向本月资讯）。"""
    if re.search(r'\d{4}', keywords or ''):
        return keywords
    now = datetime.now()
    return f"{keywords} {now.year}年{now.month}月"


def _pass_source_filter(r: dict) -> bool:
    """检索闸：仅放行用户指定的 4 类信源，其余（培训机构号/个人号/营销号等）一律拦截。
    第1类 主流媒体官网/客户端：真实媒体域名命中；
    第2类 头条上的主流媒体：头条号"X"，X 命中主流媒体名；
    第3类 微信公众号上的主流媒体：微信公众号"X"/公众号"X"，X 命中主流媒体名；
    第4类 影响力较大的自媒体：X 命中 _INFLUENTIAL_SELF_MEDIA（如 野马财经、熊丙奇）。
    平台账号（带前缀）必须内层名命中「主流媒体名 ∪ 影响力自媒体」才放行，否则直接拦截——
    旧逻辑「带前缀即放行」正是垃圾自媒体（王氏教育/灵活就业干货铺）漏闸的根因。"""
    src = (r.get('source') or '').strip()
    url = r.get('url') or ''
    # 第4类优先：裸名直接命中影响力自媒体（如头条 l-source-text 直接显示「野马财经」）
    if src in _INFLUENTIAL_SELF_MEDIA:
        return True
    # 平台账号：头条号"X" / 微信公众号"X" / 公众号"X"
    for pat in ('头条号', '微信公众号', '公众号'):
        if pat in src:
            inner = re.findall(r'[""“]([^""“]+?)[""”]', src)
            name = (inner[-1] if inner else '').strip()
            # 内层名须为主流媒体或影响力自媒体，否则一律拦截（根治垃圾自媒体漏闸）
            if name and (_is_mainstream_name(name) or name in _INFLUENTIAL_SELF_MEDIA):
                return True
            return False
    names, domains = _get_trusted_sources()
    # 第1类：主流媒体名命中（白名单，已净化）
    for n in names:
        if n and n in src:
            return True
    # 第1类：真实媒体域名命中（排除 toutiao 平台自身）
    try:
        host = urlparse(url).netloc.lower()
        bare = host[4:] if host.startswith('www.') else host
    except Exception:
        bare = ''
    if bare and 'toutiao.com' not in bare and bare in domains:
        return True
    return False


def _extract_source_from_lsource(lsrc_text: str) -> str:
    """从 l-source 合并文本（如『人民日报权威发布 | 6月14日』『央广网6月13日』）
    提取媒体名。"""
    t = (lsrc_text or '').replace('权威发布', '').replace('|', '').replace('｜', '').strip()
    m = re.match(r'^(.+?)(\d+月\d+日|$)', t)
    if m and m.group(1).strip():
        return m.group(1).strip()
    return (lsrc_text or '').strip()


# 兜底源（搜狗/Bing）相关性过滤：要求标题/摘要含关键词片段，
# 避免「全国高等学校名单」「中国大学排名」等离题通用页污染素材池
def _kw_tokens(keywords: str) -> List[str]:
    """提取关键词片段：连续中文(≥2字) 与 英文词(≥2字母)。"""
    return re.findall(r'[\u4e00-\u9fa5]{2,}|[A-Za-z]{2,}', keywords or '')


def _is_relevant(r: dict, tokens: List[str]) -> bool:
    if not tokens:
        return True
    text = (r.get('title', '') or '') + ' ' + (r.get('snippet', '') or '')
    return any(t in text for t in tokens)


def _search_ddgs(keywords: str, num_results: int) -> List[Dict]:
    """方式一：duckduckgo-search 库"""
    out = []
    with DDGS() as ddgs:
        for item in ddgs.news(keywords, region="cn-zh", max_results=num_results) or []:
            out.append({
                'title': item.get('title', ''),
                'url': item.get('url', ''),
                'source': item.get('source', '') or detect_media_source(item.get('url', '')),
                'snippet': item.get('body', '') or '',
                'publish_time': item.get('date', '') or '',
            })
    return out


def _search_ddg_html(keywords: str, num_results: int) -> List[Dict]:
    """方式二：DuckDuckGo HTML 接口（无需密钥）"""
    out = []
    url = "https://html.duckduckgo.com/html/"
    resp = requests.post(url, data={'q': keywords}, headers=_random_headers(),
                         timeout=10)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, 'html.parser')
    for node in soup.select('.result')[:num_results]:
        a = node.select_one('a.result__a')
        if not a:
            continue
        title = a.get_text(strip=True)
        link = a.get('href', '')
        # DDG 跳转链接中提取真实 url
        m = re.search(r'uddg=([^&]+)', link)
        if m:
            import urllib.parse as up
            link = up.unquote(m.group(1))
        snippet = node.select_one('.result__snippet')
        snippet = snippet.get_text(strip=True) if snippet else ''
        ts = node.select_one('.result__timestamp')
        ts = ts.get_text(strip=True) if ts else ''
        if title and link:
            out.append({
                'title': title, 'url': link,
                'source': detect_media_source(link),
                'snippet': snippet, 'publish_time': ts,
            })
    return out


def _decode_bing_url(link: str) -> str:
    """Bing 结果链接是 /ck/a?u=a1... 中转链接，尝试还原真实 URL；失败回退原链接。"""
    import base64, re as _re
    m = _re.search(r'[?&]u=a1([^&]+)', link)
    if not m:
        return link
    s = m.group(1).split('&')[0].replace('-', '+').replace('_', '/')
    s += '=' * (-len(s) % 4)
    try:
        dec = base64.b64decode(s).decode('utf-8', 'ignore')
        mm = _re.search(r'https?://[^\x00-\x1f\s]+', dec)
        if mm:
            return mm.group(0)
    except Exception:
        pass
    return link


def _search_bing_html(keywords: str, num_results: int) -> List[Dict]:
    """方式三：Bing 公开搜索页面回退"""
    out = []
    url = "https://cn.bing.com/search"
    resp = requests.get(url, params={'q': keywords}, headers=_random_headers(), timeout=10)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, 'html.parser')
    for node in soup.select('li.b_algo')[:num_results]:
        h2 = node.select_one('h2')
        if not h2:
            continue
        a = h2.find('a', href=True)
        if not a:
            continue
        # 标题：去掉 cite（域名/面包屑）污染，只留纯标题
        cite_in_title = a.find('cite')
        if cite_in_title:
            cite_in_title.extract()
        title = a.get_text(strip=True)
        link = _decode_bing_url(a.get('href', ''))
        # 来源：优先用真实 link 识别，失败再用 b_attribution 中的 cite 域名兜底
        cite_node = node.select_one('.b_attribution cite') or node.select_one('cite')
        src_dom = cite_node.get_text(strip=True) if cite_node else ''
        source = detect_media_source(link)
        if not source or source == '未知来源' or source.startswith('http'):
            if src_dom:
                sd = src_dom if src_dom.startswith('http') else 'https://' + src_dom
                s2 = detect_media_source(sd)
                if s2 and s2 != '未知来源' and not s2.startswith('http'):
                    source = s2
        snippet = node.select_one('.b_caption p') or node.select_one('p')
        snippet = snippet.get_text(strip=True) if snippet else ''
        ts = node.select_one('.tptt') or node.select_one('.b_factrow')
        ts = ts.get_text(strip=True) if ts else ''
        if title and link.startswith('http'):
            out.append({
                'title': title, 'url': link,
                'source': source,
                'snippet': snippet, 'publish_time': ts,
            })
    return out


def _search_sogou_html(keywords: str, num_results: int) -> List[Dict]:
    """方式四（补充）：搜狗公开搜索——中文权威媒体召回率高于 Bing，更易命中人民日报/中青报等。"""
    out = []
    url = "https://www.sogou.com/web"
    resp = requests.get(url, params={'query': keywords}, headers=_random_headers(), timeout=12)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, 'html.parser')
    nodes = soup.select('.vrwrap, .rb, .results > .rb, .list-news, .news-box .rb')
    for node in nodes[:num_results]:
        a = node.find('a', href=True)
        if not a:
            continue
        title = a.get_text(strip=True)
        link = a.get('href', '')
        # 搜狗跳转链接：优先 data-url/data-link 真实地址；否则解 /link?url= 或补 host
        real = a.get('data-url') or a.get('data-link')
        if real and str(real).startswith('http'):
            link = real
        elif link.startswith('/link'):
            m = re.search(r'[?&]url=([^&]+)', link)
            if m:
                import base64 as _b64
                s = m.group(1).split('&')[0].replace('-', '+').replace('_', '/')
                s += '=' * (-len(s) % 4)
                try:
                    dec = _b64.b64decode(s).decode('utf-8', 'ignore')
                    mm = re.search(r'https?://[^\x00-\x1f\s]+', dec)
                    if mm:
                        link = mm.group(0)
                except Exception:
                    pass
            if not link.startswith('http'):
                link = 'https://www.sogou.com' + link
        elif not link.startswith('http'):
            link = 'https://www.sogou.com' + link
        # 搜狗中转链接：若 base64 解码未得到真实地址，跟随跳转拿到最终文章 URL
        # （否则链接是 sogou.com/link 中转页，信源无法识别、定向域名校验也会丢弃）
        if 'sogou.com/link' in link:
            try:
                r2 = requests.get(link, headers=_random_headers(), timeout=8,
                                  allow_redirects=True)
                if r2.url and r2.url.startswith('http') and 'sogou.com/link' not in r2.url:
                    link = r2.url
            except Exception:
                pass
        # 尝试从来源位提取媒体名（搜狗在结果中标注站点）
        src_name = ''
        src_node = node.select_one('.citeurl, .source-link, .lb, .str-source, .text-title-log')
        if src_node:
            src_name = src_node.get_text(strip=True)
        else:
            # 标题后缀「_来源站」也可能是媒体名（如「人民日报评…_人民网」）
            m2 = re.search(r'_([^_]+)$', title)
            if m2 and len(m2.group(1)) <= 8:
                cand_name = m2.group(1)
                if detect_media_source('https://' + cand_name) not in ('未知来源', '') or \
                   any(k in cand_name for k in ('网', '报', '新闻', '日报', '电视台')):
                    src_name = cand_name
        snippet = node.select_one('.text-layout, .str-info, .fz-mid, .about-info, p')
        snippet = snippet.get_text(strip=True) if snippet else ''
        # 时间：抓节点内包含「x前/日期」的文本
        ts = ''
        for cand in node.select('.fz-mid, .str-info, .date, .about-info'):
            t = cand.get_text(strip=True)
            if re.search(r'(\d+)\s*(分钟|小时|天)前|\d{4}[-/年.]\d', t):
                ts = t
                break
        if title and link:
            out.append({
                'title': title, 'url': link,
                'source': src_name or detect_media_source(link),
                'snippet': snippet, 'publish_time': ts,
            })
    return out


def _toutiao_parse(keywords: str, num_results: int) -> List[Dict]:
    """头条站内搜索单次抓取+解析（不含重试）。"""
    out = []
    url = "https://so.toutiao.com/search"
    resp = requests.get(url, params={'keyword': keywords, 'pd': 'synthesis'},
                        headers=_random_headers(), timeout=12)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, 'html.parser')
    for node in soup.select('.result-content')[:num_results]:
        # 卡片元数据（含 title 与 gid）在 cr-params 属性里（可能被 HTML 实体转义）
        meta = {}
        cr = node.get('cr-params') or '{}'
        try:
            meta = json.loads(html.unescape(cr))
        except Exception:
            pass
        title = (meta.get('title') or '').strip()
        gid = str(meta.get('gid') or '')
        # 媒体名：DOM 中的 .l-source-text（如「人民日报」）；为空时从 l-source 文本提取
        src_el = node.select_one('.l-source-text')
        if src_el:
            source = src_el.get_text(strip=True)
        else:
            lsrc_all = ' | '.join(t.get_text(strip=True) for t in node.select('.l-source'))
            source = _extract_source_from_lsource(lsrc_all)
        # 真实链接：优先用 gid 构造头条文章页；否则找卡片内真实文章 a（排除搜索页占位）
        link = ''
        if gid:
            link = f"https://www.toutiao.com/article/{gid}/"
        else:
            for a in node.find_all('a', href=True):
                h = a['href']
                if 'so.toutiao.com/search/jump' in h:
                    continue
                if h.startswith('http'):
                    link = h
                    break
                if h.startswith('/'):
                    link = 'https://so.toutiao.com' + h
                    break
        # 兜底标题（cr-params 解析失败时）
        if not title:
            t = node.select_one('.l-card-title')
            title = t.get_text(strip=True) if t else ''
        # 摘要 + 时间
        sum_el = node.select_one('.l-paragraph')
        snippet = sum_el.get_text(strip=True) if sum_el else ''
        ts = ''
        for f in node.select('.l-source'):
            t = f.get_text(strip=True)
            if re.search(r'(\d+)\s*(分钟|小时|天)前|\d{4}', t):
                ts = t
                break
        if title and link.startswith('http') and 'so.toutiao.com/search/jump' not in link:
            out.append({
                'title': title, 'url': link,
                'source': source or detect_media_source(link),
                'snippet': snippet, 'publish_time': ts,
            })
    return out


# ---- 头条空结果兜底缓存：限流瞬间复用 6h 内最近一次同关键词成功结果 ----
_SEARCH_CACHE_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                                  'data', 'cache', 'search_cache.json')
_SEARCH_CACHE_TTL_HOURS = 6


def _load_search_cache() -> dict:
    try:
        with open(_SEARCH_CACHE_PATH, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def _save_search_cache(cache: dict) -> None:
    try:
        os.makedirs(os.path.dirname(_SEARCH_CACHE_PATH), exist_ok=True)
        with open(_SEARCH_CACHE_PATH, 'w', encoding='utf-8') as f:
            json.dump(cache, f, ensure_ascii=False)
    except Exception:
        pass


def _get_cached_results(keyword: str):
    """返回同关键词 6h 内的缓存结果；过期/无则 None。"""
    entry = _load_search_cache().get(keyword)
    if not entry:
        return None
    age_h = (time.time() - entry.get('ts', 0)) / 3600.0
    if age_h > _SEARCH_CACHE_TTL_HOURS:
        return None
    return entry.get('results', [])


def _search_toutiao(keywords: str, num_results: int) -> List[Dict]:
    """方式五：今日头条站内搜索——直接返回每条的媒体名(media_name)，能精准命中
    用户指定的核心媒体（人民日报/中青报等）。头条是本环境唯一稳定且带真实来源的结果源。
    韧性增强：指数退避重试（1s→2s，共 3 次，每次换随机 UA）；成功后写入 6h 缓存；
    三轮全空（临时限流/拦截页）时复用同关键词最近一次成功缓存（标记 _stale 并在前端提示），
    避免限流瞬间全盘空、用户被迫改用手动粘贴。"""
    for attempt in range(3):
        try:
            out = _toutiao_parse(keywords, num_results)
        except Exception:
            out = []
        if out:
            try:
                cache = _load_search_cache()
                cache[keywords] = {'ts': time.time(), 'results': out}
                _save_search_cache(cache)
            except Exception:
                pass
            return out
        if attempt < 2:
            time.sleep(2 ** attempt)  # 1s, 2s
    # 三轮全空：尝试复用同关键词 6h 内缓存
    cached = _get_cached_results(keywords)
    if cached:
        logger.warning("[搜索] 头条三轮空结果，复用 %d 条 6h 内同关键词缓存（关键词=%s）",
                       len(cached), keywords)
        return [dict(r, _stale=True) for r in cached]
    logger.warning("[搜索] 头条三轮空结果且无缓存（关键词=%s）", keywords)
    return []


def _search_media_toutiao(keywords: str, num_results: int) -> List[Dict]:
    """核心媒体定向：在头条站内搜关键词，只保留真实来自 7 家指定媒体的文章。

    为何用头条而非 site: 或直连官网：本环境实测——
      · DuckDuckGo 被墙；搜狗频繁反爬拦截；Bing 直接忽略 `site:` 操作符（返回通用结果）；
      · 7 家媒体的官网搜索/RSS 端点 504/404/DNS 失败/JS 渲染（HTML 无文章链接）。
    唯独 so.toutiao.com 稳定可用，且每条结果自带真实媒体来源（.l-source-text）。
    因此「主要来源于指定媒体」在本环境只能用「头条站内检索 + 信源过滤」实现。"""
    out = []
    try:
        for it in _search_toutiao(keywords, max(num_results * 3, 50)):
            if it.get('source') in _CORE_NAMES:
                out.append(it)
    except Exception:
        pass
    return out


def search_news(keywords: str, num_results: int = 15) -> Tuple[List[Dict], str, bool]:
    """
    联网搜索。返回 (结果列表, 状态说明)。
    信源策略（软优先级）：核心白名单媒体（用户指定 + 范文提及 + 主流权威）排最前；
    其他可信源（政府网/教育门户/行业网等）也保留但排后；仅剔除社交/自媒体黑名单。
    同时仅保留近 72 小时内的新闻（可用环境变量 SEARCH_TIME_WINDOW_HOURS 覆盖）。
    多源聚合后按优先级+时间排序截断。
    """
    note = ""
    keywords = _append_time_hint(keywords)
    fetch_n = max(num_results * 3, 30)
    names, domains = _get_trusted_sources()

    # 第一优先：头条站内搜索（本环境唯一稳定、带真实媒体来源、相关度高的源）
    gathered: List[Dict] = []
    used_srcs: List[str] = []
    try:
        r = _search_toutiao(keywords, fetch_n)
        if r:
            gathered += r
            used_srcs.append('头条')
    except Exception:
        pass
    # 核心媒体定向：头条内筛 7 家指定媒体
    try:
        r = _search_media_toutiao(keywords, num_results)
        if r:
            gathered += r
            if '头条核心定向' not in used_srcs:
                used_srcs.append('头条核心定向')
    except Exception:
        pass

    logger.info("[搜索] 头条聚合阶段 gathered=%d 条（来源=%s）关键词=%s",
                len(gathered), '+'.join(used_srcs) or '无', keywords)
    # 头条不足时才用搜狗/Bing 兜底（噪声大，逐条相关性过滤，避免离题通用页污染素材池）
    # 默认关闭：本环境不可达，且用户要求仅限主流媒体+头条号（搜狗/Bing 结果多不满足）
    tokens = _kw_tokens(keywords)
    if _ENABLE_FALLBACK and len(gathered) < fetch_n:
        for fn, label in ((_search_sogou_html, '搜狗'), (_search_bing_html, 'Bing')):
            if len(gathered) >= fetch_n:
                break
            try:
                for it in fn(keywords, fetch_n):
                    if _is_relevant(it, tokens):
                        gathered.append(it)
                used_srcs.append(label)
            except Exception:
                pass

    if not gathered:
        logger.warning("[搜索] 聚合结果为空（头条未返回任何条目），回退提示用户改用 URL/手动。关键词=%s", keywords)
        note = "联网搜索暂不可用（无外网或未安装搜索依赖），请改用「URL 抓取」或「手动粘贴」。"
        return [], note

    note = ('+'.join(used_srcs) if used_srcs else '搜索') + '聚合'

    # 去重
    seen = set()
    unique = []
    for it in gathered:
        if it.get('url') and it['url'] not in seen:
            seen.add(it['url'])
            unique.append(it)

    # 0) 剔除搜索首页 / 导航聚合页（非具体新闻文章，如「大家都在搜」「相关搜索」）
    unique = [x for x in unique if not _is_nav_link(x)]

    # 0.5) 剔除无法解析的搜索引擎中转链接（如 sogou.com/link 为 JS 跳转，拿不到真实地址
    #      与来源，还会绕过黑名单/信源识别）——本环境无法解析的一律丢弃，保证素材可点击、可溯源
    unique = [x for x in unique if 'sogou.com/link' not in (x.get('url') or '')]

    # 1) 媒体硬过滤：仅保留 主流媒体 或 头条号（用户硬性要求，非主流/非头条号一律剔除）
    before_src = len(unique)
    unique = [x for x in unique if _pass_source_filter(x)]
    src_dropped = before_src - len(unique)

    # 1.5) 剔除不可信黑名单信源（社交/纯自媒体，作为二次兜底）
    before_block = len(unique)
    unique = [x for x in unique if not _is_blocked(x)]
    blocked_dropped = before_block - len(unique)

    # 2) 优先级 + 时间排序：核心媒体优先，同档内时间近的优先
    unique.sort(key=lambda x: (_src_rank(x, names, domains), _time_rank(x)), reverse=True)

    # 3) 严格时间窗过滤（默认 72 小时，含旧年份反向检测，根治旧闻漏网）
    before_time = len(unique)
    unique = [x for x in unique if _within_24h(x)]
    time_dropped = before_time - len(unique)

    unique = unique[:num_results]

    extra = []
    if src_dropped:
        extra.append(f"剔除非主流/非头条号 {src_dropped} 条")
    if blocked_dropped:
        extra.append(f"剔除不可信源 {blocked_dropped} 条")
    if time_dropped:
        extra.append(f"剔除超24h/旧闻 {time_dropped} 条")
    if extra:
        note += "（" + "；".join(extra) + "）"

    # 若含限流期间复用的缓存结果，提示可能非最新（并清除内部标记字段）
    stale = any(x.get('_stale') for x in unique)
    if stale:
        note += "（含头条限流期间复用的缓存结果，可能非最新，请核对时间）"
    for x in unique:
        x.pop('_stale', None)

    return _classify_results(unique), note, stale
