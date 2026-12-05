"""
媒体来源识别模块
复用老站 api_client.py::_detect_media_source 的 100+ 媒体域名→名称映射表，
并新增「头条号→真实媒体」映射（依据创作说明文档 2.3 节）。
提供：
  - detect_media_source(url, soup)：根据 URL 识别媒体名
  - resolve_toutiao_media(account)：把头条号名解析为转发媒体名
  - classify_source_type(name)：判断该媒体倾向「报道类/评述类/综合」
"""
import logging
import re
from urllib.parse import urlparse

logger = logging.getLogger(__name__)


# ============ 电子报域名（识别优先级最高）============
EPAPER_DOMAINS = {
    # 2026-12-03 修：全部去掉「电子报」后缀。
    # 依据：编辑摘要正文里「电子报」出现 **0 次**（2274 条统计），
    # 编辑一律写「据光明日报刊文称」，不写「据光明日报电子报刊文称」。
    # 实测 v4-083 系统写「据光明日报电子报刊文称」——多三个字，读着别扭。
    # 注意：是否用「刊文」体裁另有判断（见 generator 的 _EPAPER_NAMES / 刊文规则），
    # 不依赖这个名字里带「电子报」。
    'paper.people.com.cn': '人民日报',
    'epaper.gmw.cn': '光明日报',
    'epaper.jjrb.cn': '经济日报',
    'digitalpaper.stdaily.com': '科技日报',
    'epaper.cyol.com': '中国青年报',
    'paper.jyb.cn': '中国教育报',
    'paper.ce.cn': '经济日报',
}

# 报纸电子版的**路径级**映射（2026-12-03 新增）。
# 为什么需要：中工网 workercn.cn 既发自己的原创稿，也托管《工人日报》电子版，
# 两者同域不同路径，只按域名判断会把「工人日报」误标成「中工网」。
# 实测 4 条（v4-038/076/080/081）全是 `workercn.cn/papers/grrb/`，
# 原文首行都写着「工人日报」和「《工人日报》（2026年X月X日 0X版）」，
# 编辑标准摘要也写「据工人日报刊文称」，而系统记成了「中工网」→ 信源错、体裁也错
#（"刊文"被改成"发表评论性文章"）。
EPAPER_PATH_RULES = [
    # (域名片段, 路径片段, 媒体名)
    ('workercn.cn', '/papers/grrb/', '工人日报'),
    # 内蒙古日报数字报（2026-12-03 修）。实测 v4-026：
    # URL szb.northnews.cn/nmgrb/...，原文首行「内蒙古日报数字报」，
    # 但域名没配置 → 模糊匹配命中 "news" → 误标成「新华网」。编辑写的是「内蒙古日报」。
    ('northnews.cn', '/nmgrb/', '内蒙古日报'),
    # ⚠️ 不要加 ('workercn.cn', '/papers/', ...) 这种宽兜底：
    #    实测会把中工网自己的原创稿（非 papers 目录）也误标。
    #    中工网其它报纸的 papers 路径按需逐条加，宁可漏标不可错标。
]

# ============ 中央级权威媒体 ============
CENTRAL_MEDIA = {
    'people.com.cn': '人民网', 'www.people.com.cn': '人民网',
    'xinhuanet.com': '新华社', 'news.cn': '新华网', 'h.xinhuaxmt.com': '新华社',
    'cctv.com': '央视网', 'cntv.cn': '央视网', 'news.cctv.com': '央视网', 'local.cctv.com': '央视网',
    'guangming.org': '光明日报', 'gmw.cn': '光明网',
    'jyb.cn': '中国教育报', 'cyd.cyol.com': '中国青年报', 'news.cyol.com': '中国青年报', 'zqb.cyol.com': '中国青年报',
    'youth.cn': '中国青年网', 't.m.youth.cn': '中国青年网',
    # 2026-12-03 修：workercn.cn 原映射成「工人日报」是错的。
    # workercn.cn 是中工网（中国工人网）自己的站，原创稿应标「中工网」；
    # 只有 /papers/grrb/ 目录（《工人日报》电子版）才是工人日报，
    # 那条已由 EPAPER_PATH_RULES 在函数最前面优先命中。
    'workerdaily.cn': '工人日报', 'workercn.cn': '中工网',
    # 2026-12-03 补：中国日报网原来完全没配，detect 返回裸域名 →
    # 上游回退 meta author，把记者名「蔡东海」当成了媒体名。
    # 实测 v4-074：编辑写「据中国日报网发表评论性文章称」，
    # 系统写成「据蔡东海发表评论性文章称」——记者名当媒体名，是硬伤。
    # 2026-12-05 加：中国青年报（中青在线）域名。
    # 实测踩坑：语料库 7 条 source_raw 存成了作者名（「潘圆,宁迪,王国强」），
    # URL 全是 s.cyol.com，但域名表没配，detect 返回裸域名，导致修复被跳过。
    'cyol.com': '中国青年报', 's.cyol.com': '中国青年报', 'zqb.cyol.com': '中国青年报',
    'chinadaily.com.cn': '中国日报网', 'cn.chinadaily.com.cn': '中国日报网',
    'chinadaily.com': '中国日报网', 'global.chinadaily.com.cn': '中国日报网',
    'economicdaily.cn': '经济日报', 'ce.cn': '中国经济网', 'jjckb.cn': '经济参考报',
    'chinanews.com': '中国新闻网', 'chinanews.com.cn': '中国新闻网',
    'cnr.cn': '央广网', 'china.com.cn': '中国网',
    'ifeng.com': '凤凰网', 'thepaper.cn': '澎湃新闻',
}

# ============ 全国性行业 / 垂直媒体 ============
INDUSTRY_MEDIA = {
    'acftu.org': '中工网', 'legaldaily.com.cn': '法治日报', 'creonline.org.cn': '中国报道',
    'yicai.com': '第一财经', 'cls.cn': '财联社', 'nbd.com.cn': '每日经济新闻',
    'jiemian.com': '界面新闻', 'huanqiu.com': '环球网', '21jingji.com': '21世纪经济报道',
    '21jingji.com.cn': '21世纪经济报道', 'cbgc.scol.com.cn': '四川日报',
    'jxnews.com.cn': '江西日报', 'epaper.ynet.com': '北京青年报', 'ynet.com': '北京青年报',
    'futurechina.com': '未来网',
}

# ============ 头部地方主流媒体 ============
LOCAL_MEDIA = {
    'rednet.cn': '红网', 'bjd.com.cn': '北京日报', 'bbtnews.com.cn': '北京商报',
    'nddaily.com': '南方都市报', 'hxnews.com': '红星新闻', 'qlwb.com.cn': '齐鲁晚报',
    'ycwb.com': '羊城晚报', 'gzdaily.cn': '广州日报', 'neweekly.com.cn': '新周刊',
    'voc.com.cn': '华声在线', 'dahe.cn': '大河网', 'xdkb.net': '现代快报',
    'jimutimes.cn': '极目新闻', 'cqnews.net': '上游新闻', 'thecover.cn': '封面新闻',
    'sx.chinanews.com': '中国新闻网',
}

# ============ 头部财经 / 资讯 / 社交平台 ============
FINANCE_MEDIA = {
    'toutiao.com': '今日头条', 'm.toutiao.com': '今日头条',
    'finance.sina.com.cn': '新浪财经', 'news.sina.com.cn': '新浪新闻', 'sina.com.cn': '新浪新闻',
    'sohu.com': '搜狐新闻', 'news.qq.com': '腾讯新闻', 'qq.com': '腾讯新闻',
    '163.com': '网易新闻', 'zhihu.com': '知乎', 'weibo.com': '微博',
    'zhaopin.com': '智联招聘', '51job.com': '前程无忧', 'bosszhipin.com': 'BOSS直聘',
    'douyin.com': '抖音', 'mp.weixin.qq.com': '微信公众号', 'baidu.com': '百度',
}

# 其他常见媒体
OTHER_MEDIA = {
    'gov.cn': '中国政府网', 'ce.cn': '中国经济网', 'ifeng.com': '凤凰网',
    'thepaper.cn': '澎湃新闻', 'caixin.com': '财新网', 'weibo.com': '微博',
}

# ============ 省级日报 / 都市报 / 行业报 的新媒体端域名（2026-11-30 补）============
# 背景：语料里有 107 条来源直接写成了裸域名（如 zjrb.zjol.com.cn），
#       旧逻辑查不到映射就把域名原样透传，正文出现「据zjrb。zjol。com。cn发表评论性文章称」
#       ——网址被当成媒体名。这里按语料实际出现的域名补全。
SITE_MEDIA = {
    # 省级日报
    'zjrb.zjol.com.cn': '浙江日报', 'xh.xhby.net': '新华日报',
    'gansu.gansudaily.com.cn': '甘肃日报', 'topic.gansudaily.com.cn': '甘肃日报',
    'cqrb.cn': '重庆日报', 'wap.cqrb.cn': '重庆日报',
    'm.dezhoudaily.com': '德州日报', 'i.fjsen.com': '东南网',
    'jyrb.jynews.net': '简阳日报', 'www.jynews.net': '宜春新闻网',
    # 都市报 / 晚报
    'm.bjnews.com.cn': '新京报', 'gzdaily.dayoo.com': '广州日报',
    'huacheng.gz-cmc.com': '广州日报', 'www.xepaper.com': '新民晚报',
    'news.iqilu.com': '齐鲁网', 'www.sxworker.com': '山西晚报',
    'newsghexport.shobserver.cn': '上观新闻', 'comment.scol.com.cn': '四川在线',
    # 2026-12-01 修：原误映射为「中安在线」，导致正文来源张冠李戴（标题=中新经纬、正文=中安在线）
    'scnews.newssc.org': '四川新闻网', 'www.jwview.com': '中新经纬',
    # 行业报 / 专业媒体
    'www.clssn.com': '中国劳动保障报', 'www.51ldb.com': '劳动日报',
    'app.grrb.com.cn': '工人日报', 'www.cnwomen.com.cn': '中国妇女报',
    'www.cs.com.cn': '中国证券报', 'www.ctnews.com.cn': '中国旅游报',
    'www.financialnews.com.cn': '中国金融新闻网', 'www.gscn.com.cn': '甘肃商报',
    'gansu.gscn.com.cn': '甘肃商报', 'www.chinaqw.com': '中国侨网',
    'www.chinaxinjiang.cn': '中国新疆网', 'paper.studytimes.cn': '学习时报',
    'health.hsw.cn': '华声在线', 'm.gxfin.com': '广西金融投资报',
    'www.aksxw.com': '阿克苏新闻网', 'www.ncnews.com.cn': '南昌新闻网',
    'www.ylxw.com.cn': '玉林新闻网', 'm.tech.china.com': '中华网科技',
    # 通讯社 / 观察系 / 其他
    'news.cri.cn': '国际在线', 'js.cri.cn': '国际在线', 'ln.cri.cn': '国际在线',
    'sd.cri.cn': '国际在线', 'hb.cri.cn': '国际在线', 'gx.cri.cn': '国际在线',
    'fj.cri.cn': '国际在线', 'www.peopleapp.com': '人民日报',
    'm.guancha.cn': '观察者网', 'user.guancha.cn': '观察者网',
    'www.zaobao.com': '联合早报',
    'www.jiangsu.xinhua.org': '新华网江苏频道', 'www.zj.xinhua.org': '新华网浙江频道',
    'xhpfmapi.xinhuaxmt.com': '新华每日电讯',
}

# ============ 头条号 → 真实媒体 映射（依据创作说明文档 2.3）============
# 系统识别「据头条号"XX"报道」时，将头条号名翻译为转发媒体名
TOUTIAO_TO_MEDIA = {
    '中国新闻网': '中国新闻网', '九派新闻': '九派新闻', '中国青年报': '中国青年报',
    '金台资讯': '人民日报', '中工网': '中工网', '澎湃新闻': '澎湃新闻',
    '中国教育新闻网': '中国教育报', '北京日报': '北京日报', '上观新闻': '上观新闻',
    '第一财经': '第一财经', '红星新闻': '红星新闻', '界面快讯': '界面新闻',
    '红网·红视频': '红网', '新京报': '新京报', '光明网': '光明网',
    '南方都市报': '南方都市报', '封面新闻': '封面新闻', '央广网': '央广网',
    '金融界': '金融界', '京报网': '京报网', '极目新闻': '极目新闻',
    '齐鲁壹点': '齐鲁晚报', '潇湘晨报·晨视频': '潇湘晨报', '北青网': '北京青年报',
    '大河网': '大河网', '界面新闻': '界面新闻', '浙江日报': '浙江日报',
    '新华社': '新华社', '海峡网': '海峡网', '川观新闻': '四川日报',
}

# 汇总所有域名映射
MEDIA_DOMAINS = {}
for _d in (CENTRAL_MEDIA, INDUSTRY_MEDIA, LOCAL_MEDIA, FINANCE_MEDIA, OTHER_MEDIA, SITE_MEDIA):
    MEDIA_DOMAINS.update(_d)

# 媒体倾向（报道类 / 评述类 / 综合）——依据创作说明文档 2.2
COMMENT_LEANING_MEDIA = {
    '光明日报', '光明网', '中国教育报', '经济日报', '中国经济网', '经济参考报',
    '第一财经', '中国青年报', '红网', '封面新闻', '界面新闻', '中国青年报',
}
REPORT_LEANING_MEDIA = {
    '央视网', '新华社', '新华网', '人民网', '人民日报', '中国新闻网', '央广网',
    '工人日报', '中工网', '中国网', '凤凰网', '澎湃新闻', '北京青年报', '四川日报',
    '江西日报', '法治日报', '未来网',
}


def detect_media_source(url: str, soup=None) -> str:
    """根据 URL 识别媒体来源名（复用老站逻辑）"""
    try:
        parsed = urlparse(url)
        domain = parsed.netloc.lower()
        # 去掉 www. 前缀便于匹配
        bare = domain[4:] if domain.startswith('www.') else domain

        if domain in EPAPER_DOMAINS:
            return EPAPER_DOMAINS[domain]
        if bare in EPAPER_DOMAINS:
            return EPAPER_DOMAINS[bare]

        # 报纸电子版路径优先（2026-12-03）：同域名下 papers 目录是报纸原发，不是站点名。
        # 例：workercn.cn/papers/grrb/ → 工人日报（不是中工网）
        path_low = (parsed.path or '').lower()
        for dom_key, path_key, name in EPAPER_PATH_RULES:
            if dom_key in domain and path_key in path_low:
                return name

        # 微信公众号特殊处理：提取公众号名称（如「微言教育」），返回 微信公众号"XX"
        # 与头条号"XX"一个套路，保证生成层能写出「据微信公众号"XX"报道」而不是光秃秃"微信公众号"
        if 'weixin.qq.com' in domain:
            if soup:
                name = ''
                js = soup.find(attrs={'id': 'js_name'})
                if js and js.get_text(strip=True):
                    name = js.get_text(strip=True)
                if not name:
                    acc = soup.find(class_='account_nickname')
                    if acc and acc.get_text(strip=True):
                        name = acc.get_text(strip=True)
                if not name:
                    prof = soup.find(class_='profile_nickname')
                    if prof and prof.get_text(strip=True):
                        name = prof.get_text(strip=True)
                if not name:
                    m = soup.find('meta', attrs={'property': 'og:article:author'})
                    if m and m.get('content'):
                        name = m.get('content').strip()
                if not name:
                    m = soup.find('meta', attrs={'name': 'author'})
                    if m and m.get('content'):
                        name = m.get('content').strip()
                if name:
                    return f'微信公众号"{name}"'
            return '微信公众号'

        # 精确匹配
        for table in (MEDIA_DOMAINS,):
            if domain in table:
                return table[domain]
            if bare in table:
                return table[bare]

        # 模糊匹配（域名包含关键词）
        # 2026-12-03 修：宽泛后缀不能参与模糊匹配。
        # 实测 v4-070：url = edu.sc.gov.cn（四川省教育厅），
        # 因为 MEDIA_DOMAINS 里有 'gov.cn': '中国政府网'，
        # `'gov.cn' in 'edu.sc.gov.cn'` 成立 → 被误标成「中国政府网」。
        # 编辑写的是「据四川省教育厅门户网站报道」，系统写「据中国政府网报道」
        # —— 省级厅局的门户稿被安到中央网站上，是硬伤。
        # 处理：这类"公共后缀"只在**精确等于**时才算（已在上面精确匹配段处理），
        # 模糊匹配一律跳过；同时域名按「.」切段做**真正的后缀匹配**，
        # 避免 'chinanews.com' 命中 'notchinanews.com.cn' 这类假匹配。
        _BROAD_SUFFIXES = ('gov.cn', 'edu.cn', 'org.cn', 'com.cn', 'ac.cn',
                           'net.cn', 'gov', 'com', 'cn', 'org')
        for key, name in MEDIA_DOMAINS.items():
            if key in _BROAD_SUFFIXES:
                continue
            # 精确段后缀：domain == key 或 domain 以 '.' + key 结尾
            if domain == key or domain.endswith('.' + key):
                return name

        # 头条号特殊处理
        if 'toutiao.com' in domain:
            if soup:
                author_tag = soup.find('meta', attrs={'name': 'author'})
                if author_tag and author_tag.get('content'):
                    return f'头条号"{author_tag.get("content")}"'
                for sel in ['.author-name', '.user-name', '.source-content', '.article-author']:
                    el = soup.select_one(sel)
                    if el and el.get_text(strip=True):
                        return f'头条号"{el.get_text(strip=True)}"'
            # 未拿到真实作者/媒体：降级为空（不把平台名"今日头条"当媒体透传），
            # 交由上游（crawler 头条号处理分支 / API 路径）识别具体账号或落"未知来源"。
            return ''

        return domain or '未知来源'
    except Exception:
        return '未知来源'


# ============ 「来源表述」权威清单（2026-11-30 统一）============
# 背景：这套表述原本在 format_validator / fewshot / example_loader 各写一份，
# 且内容不一致——format_validator 不认「发文称」，fewshot 认。实测同一句
# 「据头条号X发文称…」在两处结论相反（一处判缺来源骨架、一处判格式合规）。
# 语料里「发文称」有 59 条是合法表述，故以全集为准，三处统一引用本常量。
#
# 取值依据：corpus.json 2278 条带原文条目的实测统计
#   报道 1788 / 发表评论性文章称 301 / 刊文称 85 / 发文称 59 / 消息 3 / 评述 1
SOURCE_LEAD_WORDS = ('报道', '发表评论性文章称', '刊文称', '发文称', '消息', '评述')

# 不带首锚定：用于 findall 统计出现次数（如"多条文拼合"检测）。
# 需要"必须在开头"的地方自行加 r'^' 前缀。
SOURCE_LEAD_RE = re.compile(
    r'据[^，。\n]{1,30}?(?:' + '|'.join(SOURCE_LEAD_WORDS) + r')')

# 必须在正文开头的版本（校验"摘要是否以规范来源表述起首"）
SOURCE_LEAD_RE_AT_START = re.compile(
    r'^据[^，。]{1,30}?(?:' + '|'.join(SOURCE_LEAD_WORDS) + r')')


def resolve_toutiao_media(account: str) -> str:
    """把头条号名解析为真实转发媒体名；命中映射则返回，否则保留头条号表达"""
    account = (account or '').strip().strip('"').strip("'")
    if account in TOUTIAO_TO_MEDIA:
        return TOUTIAO_TO_MEDIA[account]
    return f'头条号"{account}"'


# 裸域名/网址形态判定（来源写成 URL 时必须归一，不能当媒体名透传）
_URLISH_RE = re.compile(r'^(?:https?://)?[\w-]+(?:\.[\w-]+)+(?::\d+)?/?$')


def is_url_like(s: str) -> bool:
    """判断来源字段是否是裸域名/网址形态。"""
    s = (s or '').strip()
    if not s:
        return False
    if s.startswith('http://') or s.startswith('https://'):
        return True
    if ' ' in s or '"' in s or '“' in s:
        return False
    return bool(_URLISH_RE.match(s)) and '.' in s


# 从原文头部抽媒体名（报纸版面转出来的网页，首行常是「浙江日报 数字报纸」）
_MEDIA_NAME_RE = re.compile(
    r'([一-龥]{2,8}?(?:日报|晚报|时报|都市报|新闻网|新闻|周刊|广播|电视台|通讯社|日报社))'
)


def extract_media_from_content(content: str, limit: int = 300) -> str:
    """从原文开头抽媒体名。

    为什么需要：语料里大量来源是裸域名，域名表查不到时（如小众地方报网站），
    但原文开头通常就写着报纸名（实测 zjrb.zjol.com.cn 那条原文开头即「浙江日报」）。
    只看开头 limit 字，避免把正文里提到的"人民日报"当成来源。
    """
    head = (content or '')[:limit]
    if not head:
        return ''
    # 优先取最靠前的媒体名
    best = ''
    best_pos = 10 ** 9
    for m in _MEDIA_NAME_RE.finditer(head):
        pos = m.start()
        name = m.group(1)
        # 排除明显是句中片段的（前面紧邻汉字且不是行首）
        if pos > 0 and not re.search(r'[\s\n，,。:：、）)]', head[max(0, pos - 1):pos]):
            continue
        if pos < best_pos:
            best, best_pos = name, pos
    return best


# ============ 伪来源清洗（2026-12-01 修）============
# 抓报纸/网站正文时，首行的"来源"常是记者署名而非媒体名：
#   '工人日报-中工网记者'、'新华社记者 陈柱佐'、'本报记者 张三'
# 旧逻辑对非网址形态**原样透传**，于是正文写出「据工人日报-中工网记者报道」
# 「据本报记者 张三报道」——这是格式硬伤，且「本报」完全没有指向。
# 判据都是字面事实（有没有"-记者/通讯员/发自"、是不是"本报"），可以硬修。
_SIGN_RE = re.compile(
    r'(?:记者|通讯员|编辑|校对|摄影|发自|本报|本网|客户端)')
# 复合署名分隔：'工人日报-中工网' 取前一个（主办报为主）
_SEP_RE = re.compile(r'[-—－_/|]')
# 这些词单独出现时无法确定媒体，交给调用方兜底
_UNKNOWN_SRC = {'本报', '本网', '记者', '通讯员', '编辑', '本报记者', '综合'}


def clean_pseudo_source(source: str) -> str:
    """把「记者署名型来源」还原成媒体名；无法还原时返回空串。

    '工人日报-中工网记者'   → '工人日报'
    '新华社记者 陈柱佐'      → '新华社'
    '本报记者 张三'          → ''（无法确定，交给调用方兜底）
    '中国教育报'             → '中国教育报'（正常媒体名，原样返回）
    """
    s = (source or '').strip()
    if not s:
        return ''
    # 含署名/时间/位置信息 → 是伪来源，剥掉
    if _SIGN_RE.search(s):
        if 'http' in s:
            # 网址里带 'client'/'api' 之类字样，别误当署名
            return s
        s = re.split(r'记者|通讯员|编辑|校对|摄影|发自', s)[0].strip()
        s = s.rstrip('，,。、：: -—')
    # 复合署名：'工人日报-中工网' → '工人日报'（取主报）
    # 2026-12-02 修回归：'头条号"新重庆-重庆日报"' 被拆成 '头条号"新重庆'（引号没闭合，来源失真）。
    # 平台前缀形态（头条号"…" / 微信公众号"…"）里的名字是账号全名，**不能拆**。
    if _SEP_RE.search(s) and not re.match(r'^(?:头条号|微信公众号|网易号|企鹅号)["“]', s):
        s = _SEP_RE.split(s)[0].strip()
    if not s or s in _UNKNOWN_SRC or len(s) < 2:
        return ''
    return s


def normalize_source(source: str, url: str = '', content: str = '', title: str = '') -> str:
    """把任意形态的来源归一成规范媒体名（不带平台前缀）。

    形态 → 归一：
      · 裸域名/网址 → 域名表命中 → 该媒体名；未命中 → 从原文开头抽媒体名；
                      仍拿不到 → 返回空串（由调用方兜底，避免把网址当媒体名）
      · 头条号"XX" / 微信公众号"XX" → 保留原样（标题层用 _clean_media_name 去前缀）
      · 已是媒体名 → 原样返回
    """
    s = (source or '').strip()
    if not s:
        return ''
    if not is_url_like(s):
        # 先清洗「记者署名型来源」——否则正文会写出「据工人日报-中工网记者报道」
        _clean = clean_pseudo_source(s)
        if _clean != s and _clean:
            logger.info("[伪来源清洗] %r → %r", s, _clean)
        return _clean
    # 网址形态：先查域名表
    raw = s.split('://', 1)[-1].split('/')[0].lower()
    for cand in (raw, raw.replace('www.', ''), raw[3:] if raw.startswith('www.') else raw):
        if cand in MEDIA_DOMAINS:
            return MEDIA_DOMAINS[cand]
    for key, name in MEDIA_DOMAINS.items():
        if key in raw:
            return name
    # 域名表没有 → 从原文抽
    from_content = extract_media_from_content(content)
    if from_content:
        return from_content
    # 高校官网（.edu.cn）：域名表与媒体名正则都匹不到，一路落到「未知来源」。
    # 2026-12-02 修：v3-04 来源 www.ahu.edu.cn，编辑写的是「据安徽大学门户网报道」，
    # 系统写成「据未知来源报道」——硬伤。原文开头只有"外语学院"（二级学院），
    # 主办方校名在 **title** 里（"安徽大学：家校协同促就业…"）。所以优先看 title。
    # 优先"大学"而非"学院"：媒体名应取主办校，不是二级学院。
    if 'edu.cn' in raw:
        for src in (title, (content or '')[:300]):
            if not src:
                continue
            m2 = re.search(r'([\u4e00-\u9fa5]{2,10}?大学)', src)
            if m2:
                return m2.group(1)
        m2 = re.search(r'([\u4e00-\u9fa5]{2,10}?学院)', title or '')
        if m2:
            return m2.group(1)
    # 仍拿不到：返回空（调用方会退回「未知来源」或用域名主干）
    return ''


def classify_source_type(media_name: str) -> str:
    """根据媒体名判断倾向类别，用于辅助双分类"""
    name = media_name or ''
    if any(k in name for k in ['刊文', '电子报']):
        return '评述类'
    if name in COMMENT_LEANING_MEDIA:
        return '评述类'
    if name in REPORT_LEANING_MEDIA:
        return '报道类'
    return '综合'
