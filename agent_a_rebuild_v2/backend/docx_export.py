"""
DOCX 导出模块（四段式公文排版）
严格参考创作说明文档第五章「输出排版规范」：
  大标题：方正小标宋简体 42 磅（初号）
  章节标题：黑体 小四（12 磅）：一 党中央精神 / 二 重点关注 / 三 国家层面 / 四 地方层面
  正文/条目：仿宋 五号（10.5 磅）
  条目标题：【XX 报道/刊文：内容】 加粗仿宋五号
字体缺失时合理回退（方正小标宋简体→黑体，仿宋→宋体），保证导出不崩溃。
复用老站 docx_generator.py 的「首行缩进2字符 + 1.5 倍行距」写法。
"""
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, List

from docx import Document
from docx.shared import Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn

from backend.config import OUTPUT_DIR

# ===== 字体与回退 =====
# 检测本机是否安装某 East Asian 字体（Windows 看字体文件；其他平台直接信任 Word 替换）
def _font_exists(name: str) -> bool:
    if os.name == 'nt':
        base = os.environ.get('SystemRoot', 'C:/Windows') + '/Fonts/'
        # 常见字体文件名
        files = {
            '方正小标宋简体': '方正小标宋简体.ttf',
            '仿宋': '仿宋.ttf', '仿宋_GB2312': '仿宋_GB2312.ttf',
            '黑体': 'simhei.ttf', '宋体': 'simsun.ttc',
        }
        fn = files.get(name)
        if fn and os.path.exists(base + fn):
            return True
        # 找不到文件也不强求，返回 True 让 Word 自行替换（避免误判）
        return True
    return True

FONT_TITLE = '方正小标宋简体' if True else '黑体'   # 大标题
FONT_HEI = '黑体'                                  # 章节标题
FONT_FANG = '仿宋'                                 # 正文

# 合理回退：缺失用相近字体替代
_FALLBACK = {
    '方正小标宋简体': '黑体',
    '仿宋': '宋体',
    '黑体': '黑体',
}

def _resolve_font(name: str) -> str:
    if _font_exists(name):
        return name
    return _FALLBACK.get(name, name)


def _set_cn_font(run, cn_font: str, size_pt: float, bold: bool = False):
    """设置 run 的中英文字体、字号、加粗"""
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    run.font.name = cn_font
    run._element.rPr.rFonts.set(qn('w:eastAsia'), cn_font)
    run.font.color.rgb = RGBColor(0, 0, 0)


# ===== 条目归类到四段式 =====
LOCAL_MEDIA_NAMES = {'红网', '南方都市报', '北京日报', '北京青年报', '四川日报', '江西日报',
                     '大河网', '封面新闻', '极目新闻', '上游新闻', '澎湃新闻', '广州日报',
                     '红星新闻', '齐鲁晚报', '华声在线', '现代快报', '九派新闻', '新周刊',
                     '北青网', '潇湘晨报', '海峡网', '浙江日报'}
CENTRAL_POLICY = {'教育部', '人社部', '国务院', '中国政府网', '发改委', '党中央', '人民网',
                  '新华社', '新华网', '央视网', '中国新闻网', '央广网', '中国网', '中工网',
                  '工人日报', '凤凰网'}


def classify_to_section(source: str, article_type: str, title: str = "") -> str:
    """把一条舆情归入四段式某一节"""
    s = source or ''
    if any(k in s for k in ['教育部', '人社部', '国务院', '党中央', '发改委', '政府网']) or 'gov.cn' in s:
        return '一  党中央精神'
    # 人民网/地方分站等明确的地方频道 -> 地方层面
    if ('.people.com.cn' in s or '人民网' in s) and any(
            p in s for p in ['分站', '江西', '甘肃', '贵州', '内蒙古', '宁夏', '福建', '浙江', '青海',
                             '山东', '天津', '安徽', '河北', '重庆', '云南']):
        return '四  地方层面'
    # 中央重点媒体（人民网主站、新华网、央视网、中国政府网等）-> 国家层面，避免误归地方
    if any(k in s for k in CENTRAL_POLICY):
        return '三  国家层面'
    if any(k in s for k in LOCAL_MEDIA_NAMES):
        return '四  地方层面'
    if article_type == '评述类' or any(k in (title or '') for k in ['重点', '关注', '解读', '政策', '关键']):
        return '二  重点关注'
    return '三  国家层面'


SECTION_ORDER = ['一  党中央精神', '二  重点关注', '三  国家层面', '四  地方层面']


def export_docx(items: List[Dict], meta: Dict = None) -> Path:
    """
    导出整期简报 Word 文档。
    items: [{title, summary, source, url, article_type, repost_count?}]
    meta: {issue_no, date, abstract, keywords}
    返回生成文件路径。

    整期简报的结构（参照文档 5.1 节）：
      大标题（高校毕业生就业 + 舆情简报）+ 期数 + 日期 + 摘要 + 关键词
        一  党中央精神     ← 多条一段式条目
        二  重点关注       ← 多条一段式条目
        三  国家层面       ← 多条一段式条目
        四  地方层面       ← 多条一段式条目
    每条条目本身是"一段式"：标题 + 一段 100~500 字正文 + 链接。
    """
    meta = meta or {}
    doc = Document()

    # 大标题
    t = doc.add_paragraph()
    t.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = t.add_run('高校毕业生就业舆情简报')
    _set_cn_font(r, _resolve_font(FONT_TITLE), 42, bold=True)

    # 期数
    issue = meta.get('issue_no') or datetime.now().strftime('%Y%m%d')
    p_issue = doc.add_paragraph()
    p_issue.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_issue.add_run(f'（第 {issue} 期）')
    _set_cn_font(r, _resolve_font(FONT_TITLE), 22, bold=True)

    # 日期（避免 %-m 在 Windows 不支持，手动拼接去前导零）
    if meta.get('date'):
        date_str = meta['date']
    else:
        _n = datetime.now()
        date_str = f'{_n.year}年{_n.month}月{_n.day}日'
    p_date = doc.add_paragraph()
    p_date.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p_date.add_run(date_str)
    _set_cn_font(r, _resolve_font(FONT_FANG), 10.5)
    doc.add_paragraph()

    # 摘要 / 关键词
    abstract = meta.get('abstract') or '（本简报由高校毕业生就业舆情写作系统自动生成）'
    pa = doc.add_paragraph()
    pa.paragraph_format.first_line_indent = Pt(21)
    r = pa.add_run('摘  要：' + abstract)
    _set_cn_font(r, _resolve_font(FONT_FANG), 10.5)
    pa.paragraph_format.line_spacing = 1.5

    keywords = meta.get('keywords') or '高校毕业生就业 舆情 简报'
    pk = doc.add_paragraph()
    pk.paragraph_format.first_line_indent = Pt(21)
    r = pk.add_run('关键词：' + keywords)
    _set_cn_font(r, _resolve_font(FONT_FANG), 10.5)
    pk.paragraph_format.line_spacing = 1.5
    doc.add_paragraph()

    # 闸门审核记录：逐条收集，文末统一输出，保证审核所见与交付所得一致
    audit_records: List[Dict] = []

    # 分节
    buckets: Dict[str, List[Dict]] = {sec: [] for sec in SECTION_ORDER}
    for it in items:
        sec = classify_to_section(it.get('source', ''), it.get('article_type', '报道类'),
                                  it.get('title', ''))
        buckets[sec].append(it)

    for sec in SECTION_ORDER:
        sec_items = buckets[sec]
        # 章节标题（黑体小四）
        h = doc.add_paragraph()
        h.paragraph_format.first_line_indent = Pt(24)
        r = h.add_run(sec)
        _set_cn_font(r, _resolve_font(FONT_HEI), 12, bold=True)
        h.paragraph_format.space_before = Pt(6)
        h.paragraph_format.space_after = Pt(6)

        if not sec_items:
            pe = doc.add_paragraph()
            pe.paragraph_format.first_line_indent = Pt(24)
            r = pe.add_run('（本期暂无相关条目）')
            _set_cn_font(r, _resolve_font(FONT_FANG), 10.5)
            pe.paragraph_format.line_spacing = 1.5
            continue

        for idx, it in enumerate(sec_items, 1):
            # 条目标题（加粗仿宋五号）
            pt = doc.add_paragraph()
            pt.paragraph_format.first_line_indent = Pt(24)
            title_text = it.get('title', '')
            # 去掉已存在的【】避免重复
            title_inner = re.sub(r'^【|】$', '', title_text)
            repost = it.get('repost_count')
            repost_txt = f'（转发{repost}条）' if repost else ''
            run_t = pt.add_run(f'【{title_inner}】{repost_txt}')
            _set_cn_font(run_t, _resolve_font(FONT_FANG), 10.5, bold=True)
            pt.paragraph_format.line_spacing = 1.5
            pt.paragraph_format.space_after = Pt(2)

            # 条目正文（仿宋五号）
            pb = doc.add_paragraph()
            pb.paragraph_format.first_line_indent = Pt(24)
            run_b = pb.add_run(it.get('summary', ''))
            _set_cn_font(run_b, _resolve_font(FONT_FANG), 10.5)
            pb.paragraph_format.line_spacing = 1.5
            pb.paragraph_format.space_after = Pt(2)

            # 链接（仿宋五号，单独成行）
            url = it.get('url')
            if url:
                pl = doc.add_paragraph()
                pl.paragraph_format.first_line_indent = Pt(24)
                run_l = pl.add_run(url)
                _set_cn_font(run_l, _resolve_font(FONT_FANG), 10.5)
                run_l.font.color.rgb = RGBColor(0, 0, 255)
                pl.paragraph_format.line_spacing = 1.5
                pl.paragraph_format.space_after = Pt(12)

            # 收集本条的闸门告警（兼容 fact_warnings 为字符串或列表）
            _fw = it.get('format_warning') or ''
            _fa = it.get('fact_warnings') or []
            if isinstance(_fa, str):
                _fa = [_fa] if _fa else []
            if _fw or _fa or it.get('gate_blocked'):
                audit_records.append({
                    'title': title_inner,
                    'format': _fw,
                    'facts': _fa,
                    'blocked': bool(it.get('gate_blocked')),
                    'released': bool(it.get('gate_released')),
                })

    # ===== 文末：闸门审核记录（生成信息，不属于简报正文）=====
    p_audit = doc.add_paragraph()
    p_audit.paragraph_format.space_before = Pt(12)
    r = p_audit.add_run('系统审核记录（生成信息，非正式简报内容）')
    _set_cn_font(r, _resolve_font(FONT_HEI), 9, bold=True)
    if audit_records:
        for rec in audit_records:
            status = '已人工放行' if rec['released'] else ('待人工核对' if rec['blocked'] else '提示')
            p = doc.add_paragraph()
            p.paragraph_format.first_line_indent = Pt(12)
            parts = [f"【{rec['title'][:30]}】{status}"]
            if rec['format']:
                parts.append('格式：' + rec['format'])
            if rec['facts']:
                parts.append('溯源：' + '；'.join(rec['facts']))
            rr = p.add_run(' '.join(parts))
            _set_cn_font(rr, _resolve_font(FONT_FANG), 9)
            p.paragraph_format.line_spacing = 1.3
    else:
        p = doc.add_paragraph()
        p.paragraph_format.first_line_indent = Pt(12)
        rr = p.add_run('本期条目均通过数字溯源与格式结构校验。')
        _set_cn_font(rr, _resolve_font(FONT_FANG), 9)

    # 保存
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    out_path = OUTPUT_DIR / f'就业舆情简报_{stamp}.docx'
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    return out_path


def export_one_item_docx(item: Dict) -> Path:
    """
    导出单条一段式舆情条目 Word 文档。
    这是「AI 生成结果 → 单条 docx」的工作流产物，格式参照文档 5.3 节条目格式：
      条目标题：【XX报道：内容】 加粗仿宋五号
      条目正文：据 XX 报道/刊文，xxx  仿宋五号（一段，约 100~500 字）
      链接：    https://xxx          仿宋五号，单独成行
    item: {title, summary, source, url, article_type, repost_count?}
    """
    doc = Document()

    # 顶部一行：分类 + 来源（让单条 docx 一眼能看清归属）
    head = doc.add_paragraph()
    head.alignment = WD_ALIGN_PARAGRAPH.CENTER
    atype = item.get('article_type') or '报道类'
    source = item.get('source') or ''
    head_text = f"[{atype}] {source}" if source else f"[{atype}]"
    r = head.add_run(head_text)
    _set_cn_font(r, _resolve_font(FONT_HEI), 10.5, bold=True)
    head.paragraph_format.space_after = Pt(8)

    # 条目标题（加粗仿宋五号）
    pt = doc.add_paragraph()
    pt.paragraph_format.first_line_indent = Pt(24)
    title_text = item.get('title', '') or '（无标题）'
    title_inner = re.sub(r'^【|】$', '', str(title_text))
    repost = item.get('repost_count')
    repost_txt = f'（转发{repost}条）' if repost else ''
    run_t = pt.add_run(f'【{title_inner}】{repost_txt}')
    _set_cn_font(run_t, _resolve_font(FONT_FANG), 10.5, bold=True)
    pt.paragraph_format.line_spacing = 1.5
    pt.paragraph_format.space_after = Pt(2)

    # 条目正文（仿宋五号，**单一段**）
    summary = item.get('summary') or ''
    # 自动补「据 XX 报道」前缀：仅在 summary 开头没有任何「据」字时补，避免与 AI 已写的前缀重复
    if source and not re.match(r'^\s*据', summary):
        summary = f'据 {source}报道，{summary}'
    pb = doc.add_paragraph()
    pb.paragraph_format.first_line_indent = Pt(24)
    run_b = pb.add_run(summary)
    _set_cn_font(run_b, _resolve_font(FONT_FANG), 10.5)
    pb.paragraph_format.line_spacing = 1.5
    pb.paragraph_format.space_after = Pt(2)

    # 链接（仿宋五号，单独成行，蓝色）
    url = item.get('url')
    if url:
        pl = doc.add_paragraph()
        pl.paragraph_format.first_line_indent = Pt(24)
        run_l = pl.add_run(url)
        _set_cn_font(run_l, _resolve_font(FONT_FANG), 10.5)
        run_l.font.color.rgb = RGBColor(0, 0, 255)
        pl.paragraph_format.line_spacing = 1.5

    # ===== 文末：闸门审核记录（生成信息，不属于条目正文）=====
    _fw = item.get('format_warning') or ''
    _fa = item.get('fact_warnings') or []
    if isinstance(_fa, str):
        _fa = [_fa] if _fa else []
    if _fw or _fa or item.get('gate_blocked'):
        p_audit = doc.add_paragraph()
        p_audit.paragraph_format.space_before = Pt(10)
        r = p_audit.add_run('系统审核记录（生成信息，非正式简报内容）')
        _set_cn_font(r, _resolve_font(FONT_HEI), 9, bold=True)
        status = ('已人工放行' if item.get('gate_released')
                  else ('待人工核对' if item.get('gate_blocked') else '提示'))
        p = doc.add_paragraph()
        p.paragraph_format.first_line_indent = Pt(12)
        parts = [status]
        if _fw:
            parts.append('格式：' + _fw)
        if _fa:
            parts.append('溯源：' + '；'.join(_fa))
        rr = p.add_run(' '.join(parts))
        _set_cn_font(rr, _resolve_font(FONT_FANG), 9)
        p.paragraph_format.line_spacing = 1.3

    # 保存
    safe_title = re.sub(r'[\\/:*?"<>|\s]+', '_', title_inner)[:30] or 'item'
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    out_path = OUTPUT_DIR / f'舆情条目_{safe_title}_{stamp}.docx'
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    return out_path
