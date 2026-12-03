# 老站架构逆向分析报告：舆情写作 2.0（通义灵码生成）

> 分析对象：`D:/灵码/news_summary_system2.0/`
> 分析方式：只读逆向（未修改任何文件）
> 目的：为"重开"高校毕业生就业舆情写作系统（前端网页 + Python 后端 FastAPI + 通义千问 + 真实联网抓取 + 双分类报道/评述 + 毛玻璃风格）吸收"能跑通"的部分。

---

## 1. 技术栈与目录结构（含网站入口定位）

### 1.1 真正的网站入口
- **入口文件：`app.py`**（约 1545 行，Streamlit 应用）。
- **启动命令**：`run.bat` 中 `streamlit run app.py`（默认 `http://localhost:8501`）。
- **关键结论：这不是"前端 HTML + 后端 API"分离的网站**。整个系统是一个 **Streamlit 单页应用**：前端 UI 与后端逻辑都在 `app.py` 一个进程内，所有业务模块作为同进程 Python 导入被调用。不存在 `index.html`、不存在独立后端服务进程、不存在 REST 接口。这与新系统规划的"前端网页 + Python 后端 FastAPI"是两种架构范式，迁移时需要做"前后端拆分"。

### 1.2 技术栈
| 层 | 技术 | 证据 |
|---|---|---|
| 前端 UI | Streamlit（`streamlit==1.32.0`） | `requirements.txt`、`./run.bat` |
| AI 大模型 | 通义千问 `dashscope==1.14.1`，模型 `qwen-max` | `api_client.py:5-6`、`:189`、`:495` |
| 文档导出 | `python-docx==1.11.0`（`.docx`） | `requirements.txt`、`docx_generator.py` |
| 网页爬虫 | `requests` + `beautifulsoup4` + `lxml` | `api_client.py:892`、`enhanced_scraper.py` |
| 浏览器降级 | `selenium`、`playwright` | `requirements.txt`、`enhanced_scraper.py:_fetch_with_playwright` |
| 中文分词 | `jieba`（可选，缺失时降级为正则） | `keyword_extractor.py:10-14` |
| RSS | `feedparser` | `enhanced_scraper.py:361` |
| 配置/密钥 | `.env` + `python-dotenv` | `config.py:7` |

### 1.3 目录结构（顶层）
```
news_summary_system2.0/
├── app.py                      # 网站入口（Streamlit 主程序，含三步流程+反馈编辑器）
├── api_client.py               # 千问客户端：范文风格分析/原文抽取/摘要生成/媒体识别
├── feedback_learner.py         # 记忆学习模块：用户修改 → 规则抽取
├── cache_manager.py            # 缓存 + 反馈持久化（JSON 文件）
├── news_search.py              # 新闻检索：百度/头条/主流媒体/RSS 关键词爬虫
├── enhanced_scraper.py         # 增强爬虫：UA池/重试/RSS/Playwright/快照 多级降级
├── web_scraper.py              # 头条专用爬取
├── keyword_extractor.py        # 智能关键词体系（领域映射/实体/时间/查询生成）
├── example_loader.py           # 范文加载（docx/txt/md，多范文解析）
├── docx_generator.py           # DOCX 导出（宋体小四、首行缩进、标题加粗）
├── theme_manager.py            # 4 套主题（dark/light/多巴胺/莫兰迪）CSS
├── video_processor.py          # 视频平台（YouTube/Bilibili/优酷/爱奇艺）转写
├── rss_parser.py / rss_sources.py   # RSS 源解析
├── news_api_client.py / aliyun_market_api.py  # 免费新闻API/阿里云市场API（多为桩）
├── config.py                   # 路径与密钥配置
├── feedback_dashboard.html     # 反馈仪表板（注入 JSON 后用 streamlit components 显示）
├── examples/                   # 41 份范文 docx（高校毕业生就业舆情简报）
├── cache/                      # style_analysis_cache.json、feedback_history.json
├── output/                     # 生成的舆情报告 docx
├── .env                        # DASHSCOPE_API_KEY、NEWS_API_TYPE 等（已脱敏查看）
└── *.md                        # 大量中文说明文档（功能更新/反馈学习/使用指南等）
```

> 注：`examples/` 与创作说明文档（`./舆情写作2.0_创作说明文档.docx`、`./高校毕业生就业舆情写作系统_创作说明文档.docx`）是**素材与文档**，不是代码入口。代码入口就是 `app.py` + 上述 `.py` 模块。

---

## 2. 架构与数据流（ASCII 图）

系统是一个**线性三步流水线 + 一个反馈闭环**，全部在 Streamlit 单进程内完成：

```
┌──────────────────────────────────────────────────────────────────────────┐
│                        Streamlit 单进程 (app.py)                           │
│                                                                            │
│  STEP1 加载范文        STEP2 采集素材            STEP3 导出                │
│  ┌──────────┐        ┌────────────────┐       ┌──────────────┐           │
│  │ExampleLoader│       │NewsSearcher    │       │DocxGenerator  │           │
│  │.load_examples│─────▶│.search_news    │       │.create_docx   │──▶ .docx   │
│  └────┬─────┘        │(百度/头条/媒体/ │       └──────────────┘           │
│       │              │ RSS 关键词爬虫)  │                                 │
│       ▼              └───────┬────────┘                                    │
│  ┌──────────────┐            │ 选中URL                                     │
│  │QwenClient     │            ▼                                            │
│  │.analyze_writing│    ┌──────────────┐                                    │
│  │_style()       │    │QwenClient     │  ◀── feedback_rules                │
│  │ (qwen-max)    │    │.extract_article│      (来自 feedback_history.json)  │
│  └──────┬───────┘    │_content()      │                                    │
│         │  style_    │ (enhanced_     │                                    │
│         │  analysis  │  scraper 多级) │                                    │
│         ▼            └──────┬───────┘                                    │
│  cache/style_      ┌────────▼───────┐                                    │
│  analysis_cache ──▶│QwenClient       │                                    │
│         │          │.generate_summary│                                    │
│         │          │ (qwen-max,      │                                    │
│         │          │  注入 style+rule)│                                   │
│         │          └──────┬─────────┘                                    │
│         │                 ▼ 生成摘要                                       │
│         │          ┌──────────────┐                                       │
│         │          │用户编辑摘要   │                                       │
│         │          │(反馈编辑器)   │                                       │
│         │          └──────┬───────┘                                       │
│         │                 ▼                                               │
│         │          ┌──────────────┐     ┌──────────────────────┐         │
│         │          │FeedbackLearner│     │ cache/feedback_       │         │
│         │          │.analyze_feedback│──▶│ history.json          │         │
│         │          │(规则启发式抽取)│     │ (rules 累积)          │         │
│         │          └──────────────┘     └──────────┬───────────┘         │
│         │                                           │ load_feedback_rules  │
│         └───────────────────────────────────────────┘ (下次生成时回灌)     │
└──────────────────────────────────────────────────────────────────────────┘
```

**数据流关键事实**：
- 范文内容 → `analyze_writing_style` → 文本型 `style_analysis`（**不是向量、不是结构化 JSON**，是一段 LLM 生成的中文分析报告，存为字符串）。
- 新闻 URL → `extract_article_content` → `{content, source, title}` 字典 → `generate_summary` → `{title, summary, full_text}`。
- 反馈 → `FeedbackLearner.analyze_feedback` → `rules`（**字符串列表**）→ 存 JSON → 下次生成时拼接进 prompt。
- **全程没有向量数据库、没有 embedding、没有语义检索索引**。所有"理解"都在 qwen-max 调用时发生。

---

## 3. 原文检索拆分 / 语义理解 / 内容生成 实现机制（深挖）

### 3.1 "原文的检索拆分（chunking 策略）"——必须澄清的两件事

经核查，本系统**没有传统 RAG 意义上的原文 chunking / 向量检索**。所谓"拆分"只出现在两个地方：

**(A) 范文风格分析的分块（`api_client.py:24-62`，`_split_text_into_chunks`）**
```python
def _split_text_into_chunks(self, text, max_chunk_size=None):
    max_chunk_size = max_chunk_size or self.MAX_CHUNK_SIZE   # = 25000
    if len(text) <= max_chunk_size:
        return [text]
    chunks = []
    paragraphs = text.split('\n')        # ← 按"行/段"切分
    current_chunk = ""
    for para in paragraphs:
        if len(current_chunk) + len(para) + 1 <= max_chunk_size:
            current_chunk = (current_chunk + '\n' + para) if current_chunk else para
        else:
            chunks.append(current_chunk)
            current_chunk = para
    if current_chunk:
        chunks.append(current_chunk)
    return chunks
```
- 触发点：`analyze_writing_style`（`api_client.py:174-206`）。当所有范文拼成的文本超过 25000 字符时，按 `\n` 切段，每段 ≤25000 字符，分别调用 qwen-max，最后 `_merge_analysis_results` 拼成"综合分析报告"。
- 特点：**纯按换行符切，无语义边界保护、无重叠（overlap）、无 embedding**。只对"喂给模型的范文"做长度拆分，目的是不超模型上下文。

**(B) 新闻原文在生成时的处理——直接截断，未分块**
- 在 `generate_summary`（`api_client.py:405`）中，原文是这样进模型的：
  ```python
  {article_content[:3000]}
  ```
- **结论：新闻原文根本没做 chunking，而是硬截断前 3000 字**（`article_content[:3000]`）。`extract_article_content`/增强爬虫取回的是全文（`enhanced_scraper.py:_parse_content` 取全部 `<p>`），但生成时只取前 3000 字符。
- 这就是"能跑通"的务实取舍：保证 prompt 不超 token 上限、成本可控、速度可接受。代价是**长文尾部信息丢失**（见第 7 节风险）。

**(C) 新闻检索本身（用户说的"检索拆分"更准确的落点）**
- 检索在 `news_search.py`，是**关键词/正则爬虫**，不是语义检索：
  - `search_news`（`news_search.py:96`）按 `api_type` 分发到 `search_with_baidu` / `search_with_toutiao` / `search_mainstream_sites` / `search_all_sources`。
  - 关键词来源：手工输入，或 `KeywordExtractor.build_keyword_system`（`keyword_extractor.py:89`）从范文自动构建"关键词体系"（jieba 分词→词频→领域映射→实体/时间抽取→查询生成 `generate_search_queries`）。
  - 结果全部用 `_is_within_24h`（`news_search.py:122`，正则解析"X小时前/今天/昨天"等）过滤到 24 小时内，再按 URL 去重。
- "拆分"体现在：每个源先多抓 `num_results*3` 条再过滤（`news_search.py:255`），主流媒体按站点轮询、每站 `per_site` 条（`news_search.py:522`）。**没有语义相关性排序**，只按"中央媒体优先 → 财经 → 地方"的站点权重。

### 3.2 语义理解是怎么做的

**系统没有独立的"语义理解"组件。** 语义理解内隐地发生在两次 qwen-max 调用中：

1. **风格理解**：`analyze_writing_style`（`api_client.py:93-229`）把范文 + 一段极长的结构化提示词（标题格式/行文结构/语言风格/内容重点/格式规范/字数，`api_client.py:104-168`）一起发给 qwen-max，由 LLM 自己归纳出行文规律，输出一段自然语言 `style_analysis`。
2. **内容理解 + 生成**：`generate_summary`（`api_client.py:293-611`）把"风格分析 + 反馈规则 + 原文(前3000字) + 文章类型判定 + 标题格式硬规则"整体交给 qwen-max，由 LLM 一次性生成标题+摘要。

判定文章类型的启发式（`api_client.py:334-353`）是"类语义"逻辑里唯一非 LLM 的部分：
```python
is_commentary = any(k in article_title for k in ['评论','评述','观点','社论','时评','观察'])
is_paper_article = '刊文' in article_title
is_social_media = news_source.startswith('头条号') or '微博' in news_source ...
```
→ 据此把文章分为「评论类-报刊 / 评论类-社交媒体 / 事件类」，并强制套用对应的标题格式（如 `【XX刊文：…】` vs `【XX评述：…】`）。

> **未定位到具体实现，推测**：用户以为的"语义理解/检索拆分"可能指 (A) 范文分块分析，或 (B) 关键词体系驱动的检索。二者均已 above 定位。系统**没有** embedding/向量语义检索，也没有对原文做语义切片——若新系统需要真正的"语义检索/双分类语义判别"，这部分要从零做（建议用通义千问 embedding + 向量库，或用 LLM 做文章类型/报道vs评述的判别）。

### 3.3 内容生成是怎么做的（核心"能跑通"机制）

生成的核心在 `api_client.py:generate_summary`（`api_client.py:293-611`），其"能跑通"的关键在于**极致的提示词工程 + 反馈规则注入 + 大量正则后处理**：

**1) 动态字数（与原文长度正相关，`api_client.py:317-332`）**
```python
if original_length < 500:   target_length="150-250字"; max_length=300
elif original_length < 1000: ...
elif original_length < 2000: ...
else: target_length="300-400字"; max_length=450
```

**2) 反馈规则注入（`api_client.py:357-389`）**
把累积的反馈规则按"内容/结构/格式"三类拼进 prompt，并加"最高优先级"强调。这是记忆学习回灌的落点（见第 4 节）。

**3) 标题/来源硬规则（`api_client.py:417-484`）**——这是格式稳定的关键
- 地方新闻：`【省级行政区：…】`；部委/机构：`【主体：…】`
- 评论类报刊：`【媒体刊文：核心观点】` + "刊文称"
- 评论类社交媒体：`【媒体评述：核心观点】` + "发表评论性文章称"
- 强制"报道"整篇只出现 1 次、摘要一段式、标题 20-35 字。

**4) 结构化输出（`api_client.py:486-492`）**：要求模型严格返回 JSON `{title, summary}`。

**5) 正则后处理（保证格式不崩，`api_client.py:522-598`）**
- 摘要强制去换行（一段式）。
- 清理标题双重 `【【】】`、摘要开头的冗余 `【】`。
- 用正则清理重复来源标记（`据XX报道`/`XX刊文称`/`发表评论性文章称`），并兜底把多余的"报道"删除。
- 末尾完整性检查：若最后不是标点，回退到最近句号截断（保证句子完整）。

**6) 回退解析（`api_client.py:613-661`，`_fallback_parse`）**：JSON 解析失败时，按"标题/摘要"关键字行解析，保证不空跑。

> 这就是它"能跑通"的本质：**把风格与格式规则全部编码进 prompt + 用正则兜底模型漂移**。可移植性极高（纯 prompt + 后处理），是新系统最值得直接复用的部分。

---

## 4. 记忆学习功能实现机制（深挖）

用户点名"feedback learning / 用户修改后系统学习"是做得好的两块之一。经核实，**它确实实现了"闭环学习"，但实现方式是"规则启发式抽取 + prompt 注入"，并非 LLM 理解式学习**。

### 4.1 数据结构（持久化在 `cache/feedback_history.json`）

每次反馈存一条记录（`cache_manager.py:182-188` + `app.py:1256-1266`）：
```json
{
  "cache_key": "<范文集MD5>",
  "feedbacks": [
    {
      "timestamp": "2026-...",
      "original_title": "...", "revised_title": "...",
      "original_summary": "...", "revised_summary": "...",
      "optimization_rules": ["[词句使用] 优先使用正式、专业的词汇表达", "...", ...],
      "article_source": "...", "article_topic": "..."
    }
  ],
  "updated_at": "..."
}
```
- 缓存键 `_generate_cache_key`（`cache_manager.py:21-37`）由范文集内容 MD5 生成——**反馈与"当前范文集"绑定**，换范文集后历史反馈不加载（这是合理隔离，也是限制）。

### 4.2 学习流程（三步）

```
用户编辑摘要（app.py:render_full_feedback_editor）
   │  submit_feedback_with_editor(app.py:1231)
   ▼
FeedbackLearner.analyze_feedback(original, revised, source, topic)   # 纯规则启发式
   │  返回 rules: List[str]
   ▼
CacheManager.save_feedback(feedback_data, examples)   # 追加进 feedback_history.json
   │
   ▼ （下次生成时）
CacheManager.load_feedback_rules(examples)  # 聚合所有 feedbacks 的 rules，去重
   │  返回 {title_rules, summary_rules, style_rules, ...}
   ▼
app.py:generate_summaries_for_selected  →  client.generate_summary(feedback_rules=...)
   │  generate_summary 把 rules 拼进 prompt（api_client.py:357-389）
   ▼
模型下次生成时"遵循"这些规则
```

### 4.3 规则是怎么"学"出来的（`feedback_learner.py`）

`analyze_feedback`（`feedback_learner.py:38-159`）**不调用任何 LLM**，而是对"原文 vs 修改后"做 12 个维度的**正则/词表对比**，命中预设模式就生成一条规则字符串：

| 维度 | 方法（行号） | 机制 |
|---|---|---|
| 词句使用 | `_analyze_vocabulary_usage` (163) | 停用词过滤后对比增删词（`_extract_meaningful_words`）、程度副词计数、四字短语集合差、术语正则 `[XX机制/体系/政策]`、`_analyze_conciseness` 句长 |
| 语言逻辑 | `_analyze_language_logic` (224) | 统计因果/递进/转折等连接词（`self.connectors` 词表，:19）增减 |
| 语法应用 | `_analyze_grammar_application` (271) | 被动语态词、语气词（`self.modal_words`）、问号/叹号计数 |
| 句式结构 | `_analyze_sentence_structure` (315) | 平均句长变化、开篇句变化 |
| 信息组织 | `_analyze_information_organization` (350) | 首句字符集对称差、强调点（`重要/关键/核心`等） |
| 段落结构 | `_analyze_paragraph_structure` (691) | `\n\n` 分段数 |
| 行文语气 | `_analyze_writing_tone` (703) | formal/neutral/casual 词表比率 |
| 标题修改 | `_analyze_title_changes` (386) | 长度增减、关键词增减 |
| 格式 | `_analyze_format_changes` (417) | 长度、压缩/扩展比、段落重构 |
| 字数区间 | `_analyze_word_count_range` (738) | 修改后长度 → 目标区间 `rev_len*0.9~1.1` |
| 开篇句式 | `_analyze_opening_pattern` (764) | 来源/事件/主题/结果 开头词表 |
| 信息取舍 | `_analyze_information_selection` (796) | 数据/时间/地点/职务 正则计数增减 |

最终 `_generate_prioritized_rules`（:446-560）按 **内容 > 结构 > 格式** 优先级拼成规则字符串列表，如：
```
[词句使用] 优先使用正式、专业的词汇表达
[语言逻辑] 加强因果关系的表达，使逻辑更清晰
[标题格式] 标题应更简洁，建议减少3个字符左右
[摘要字数] 控制在原文80%左右，目标区间XXX-YYY字
```

### 4.4 如何"应用回生成"
- 加载：`CacheManager.load_feedback_rules`（`cache_manager.py:257-300`）遍历所有 feedbacks，把每条 `optimization_rules` 按"标题/结构/其他"粗略分类、去重，拼成 `title_rules/summary_rules/style_rules`。
- 注入：`app.py:932-939` 加载 → `generate_summary(feedback_rules=...)` → `api_client.py:357-389` 把规则按三类写进 prompt 并标"最高优先级"。
- 结果：**学习 = 把历史规则字符串全部拼进下一次生成的 prompt**（prompt augmentation）。没有微调、没有权重、没有向量。

### 4.5 该机制的"能跑通"点与硬伤
- ✅ 闭环真实存在：改一次 → 记一条 → 下次生成真的会带上。
- ✅ 规则人类可读、可解释、可审计（`feedback_dashboard.html` 还能可视化）。
- ❌ **规则质量依赖硬编码词表**（`self.connectors`/`modal_words` 等）。若用户风格不在词表里，学不到规则；且只捕捉"表层用词/句长"，不理解"为什么这么改"。
- ❌ **规则无衰减、无冲突消解、无频率加权**：每次生成把**全部历史规则**原样拼进 prompt（`app.py:935-939` 直接 `+=` 拼接）。反馈到几十条后 prompt 膨胀、规则互相矛盾（如既"加长"又"精简"），模型无所适从。
- ❌ `FeedbackLearner.apply_feedback_rules`（`feedback_learner.py:834-880`）是**死代码**——它本可把规则固化进 `style_analysis` 缓存，但 `app.py` 从未调用。所以"每 50 条提醒重新分析范文"（`cache_manager.py:193`、`app.py:185`）只是重新跑一遍风格分析，**并不会把反馈规则并入缓存风格**，等于没整合。
- ❌ 反馈与范文集绑定（MD5 key），多用户/多主题混用会串。

---

## 5. 其他已实现功能清单

| 功能 | 位置 | 说明 |
|---|---|---|
| 范文加载（docx/txt/md，多范文解析） | `example_loader.py` | 支持扁平/子目录结构；按 URL 或空行把单 docx 拆成多篇（`_parse_multiple_examples_from_text` :201） |
| 关键词体系 / 查询生成 | `keyword_extractor.py` | jieba 分词→词频→领域映射（教育/就业/经济…）→实体/时间→生成搜索 queries |
| 百度/头条/主流媒体/RSS 检索 | `news_search.py` | 真实联网（非模拟），24h 过滤，站点优先级，URL 去重 |
| 增强爬虫（多级降级） | `enhanced_scraper.py` | UA 池轮换、Referer 池、`403/401` 放弃、`429/503` 退避、Playwright/快照兜底 |
| 头条专用爬取 | `web_scraper.py`（`scrape_toutiao`） | 针对今日头条反爬 |
| 媒体来源识别（100+ 媒体） | `api_client.py:_detect_media_source` (:663) | 中央/行业/地方/财经/其他 媒体域名表 + 头条号提取 |
| 视频转写 | `video_processor.py` | YouTube/Bilibili/优酷/爱奇艺（`detect_video_url`/`process_video`） |
| DOCX 导出 | `docx_generator.py` | 宋体小四、首行缩进2字符、1.5倍行距、标题 `【】` 加粗、来源表述智能选择 |
| 主题切换（4 套） | `theme_manager.py` | dark/light/多巴胺/莫兰迪，纯 CSS 注入 Streamlit |
| 反馈仪表板 | `feedback_dashboard.html` + `app.py:290-347` | 把 `feedback_history.json` 注入 HTML，用 `streamlit.components` 的 iframe 显示 |
| 缓存 | `cache_manager.py` | 风格分析缓存（7 天提示重分析）、反馈历史、统计 |
| API/桩模块 | `news_api_client.py`、`aliyun_market_api.py` | 免费新闻 API / 阿里云市场 API——**多为桩或未被主流程使用**（见风险） |

> 注：`QwenClient.search_related_news`（`api_client.py:231-291`）是一个**返回模拟数据的废弃方法**（注释明说"我无法直接访问实时网络，请生成合理的模拟数据"），主流程未调用，真实检索走 `news_search.py`。

---

## 6. 可借鉴点（具体、可落地，附路径/函数/片段）

> 以下都是"能跑通"且迁移成本低的部分，建议新系统直接复用或平移。

1. **生成提示词模板（最高价值）** —— `api_client.py:390-492`（`generate_summary` 的 prompt）。
   - 标题四类格式规则（地方/评述-报刊/评述-社媒/部委）、一段式要求、"报道仅一次"、动态字数，全部是成品规则，可直接平移成 FastAPI 的生成 prompt。
   - 双分类（报道 vs 评述）的判定与格式强制逻辑（`api_client.py:334-353`、`:411-414`）正是新系统"双分类报道/评述"需求的**现成实现**，建议原样迁移。

2. **正则后处理兜底** —— `api_client.py:522-598`。
   - 清理双重 `【】`、去换行、去重来源标记、末尾完整性截断。模型易漂移，这套兜底让格式稳定，**强烈建议照搬到新后端**。

3. **动态字数策略** —— `api_client.py:317-332`（按原文长度定 `target_length/max_length`）。可复用。

4. **媒体来源识别词表** —— `api_client.py:_detect_media_source`（:663-833）。100+ 媒体的域名→名称映射，新系统做"来源归属/来源表述"时直接复用，省去重新整理。

5. **真实联网检索骨架** —— `news_search.py`（`search_with_baidu`/`search_with_toutiao`/`search_mainstream_sites`）+ `enhanced_scraper.py`（UA 池、重试分级、RSS 优先、Playwright/快照降级）。
   - 这是老站"能跑通"的抓取层，**新系统"真实联网抓取"需求可直接复用这整套逻辑**（作为后端的一个 `crawler` 模块），比从零写可靠得多。
   - 24h 时间过滤 `_is_within_24h`（:122）和 URL 去重也可复用。

6. **范文加载与多范文解析** —— `example_loader.py`（尤其 `_parse_multiple_examples_from_text` :201，按 URL/空行拆多篇）。新系统若仍用 docx 范文，直接复用。

7. **关键词体系** —— `keyword_extractor.py`（`build_keyword_system` + `generate_search_queries`）。自动从范文产出检索词，可对接新系统的检索模块。

8. **DOCX 导出格式** —— `docx_generator.py:_add_summary_item`（:64-157）。标题 `【】`加粗、来源表述智能选"报道/刊文称/发表评论性文章称"、宋体小四、首行缩进——可直接平移为新后端的导出服务，保证老站既有 docx 视觉风格延续。

9. **反馈规则"注入 prompt"的核心思路** —— 把"用户偏好"以显式规则字符串形式拼进生成 prompt（`api_client.py:357-389`）。这个**架构思路**值得保留（轻量、可解释、零训练成本），但实现要升级（见第 8 节）。

10. **feedback_dashboard 的数据结构** —— `cache/feedback_history.json` 的 schema 可作为新系统反馈表的参考（加 `user_id`、`topic` 字段即可）。

---

## 7. 不足与风险

### 技术债 / 设计缺陷
1. **长文信息丢失**：`article_content[:3000]`（`api_client.py:405`）硬截断，原文 >3000 字时尾部尽失。舆情长文（政策全文、深度报道）会丢关键信息。
2. **无语义检索/无向量库**：纯关键词爬虫，无法按语义相关性召回；"双分类报道/评述"目前靠标题关键词硬判（`api_client.py:335`），误判率高（标题没写"评论"但实为评论时归为事件类）。
3. **反馈规则无治理**：全部历史规则无衰减/权重/冲突消解地拼进 prompt（第 4.5 节），反馈多后 prompt 膨胀且自相矛盾；`apply_feedback_rules` 死代码导致"50 条重分析"形同虚设。
4. **规则学习是表层正则**：依赖硬编码词表，学不到"为什么改"，也学不到词表外风格。
5. **单进程 Streamlit**：无并发、无队列、无鉴权；多人同时用会互相踩 `st.session_state`；不适合做"前端网页 + 后端"产品化。
6. **废弃/桩代码**：
   - `QwenClient.search_related_news`（模拟数据，未使用）。
   - `QwenClient._extract_content_via_api`（:1032-1163）在 `return None`（:1102）之后有约 60 行**永远不可达代码**。
   - `aliyun_market_api.py` 的"内容提取"是空桩（`api_client.py:1001-1015` 注释说"当前仅支持新闻搜索"）。
   - `news_api_client.py` 多数路径未被主流程调用。

### 可靠性 / 运维风险
7. **抓取可靠性脆弱**：依赖百度/头条页面 HTML 结构与 CSS 选择器（`news_search.py:253,334` 等 `[class*="result"]`），**网站改版即崩**；无结构化数据源兜底。
8. **SSL 校验被关闭**：`enhanced_scraper.py` 多处 `verify=False`、`api_client.py:914` 同理——中间人攻击风险，生产环境应移除。
9. **硬编码媒体/域名表会腐化**：`api_client.py` 与 `enhanced_scraper.py` 的 `MEDIA_CONFIG` 域名写死，新增媒体要改代码。
10. **限流是单进程内存级**：`enhanced_scraper.py:_check_rate_limit`（:215）用 `defaultdict`，多实例/多worker 不共享，易触发目标站封禁。
11. **无持久化数据库**：反馈/缓存都是 JSON 文件，并发写会丢数据；不适合多用户。
12. **密钥管理**：`.env` + 前端 `st.session_state` 临时输入（`app.py:101-110`），生产应走后端统一注入，前端不碰明文 key。

### 合规 / 伦理风险
13. **爬虫合规**：批量抓取新闻站点存在版权与 robots.txt 合规风险（`enhanced_scraper.py` 虽有 `robots_cache` 占位但**未实际校验 robots.txt**）；新系统做"真实联网抓取"需补 robots 检查与速率合规。
14. **内容真实性**：系统直接生成"据XX报道"式陈述，若抓取原文错误会产出虚假出处，需加来源可追溯与校验。

---

## 8. 对新系统（前端网页 + FastAPI + 通义千问 + 真实联网 + 双分类 + 毛玻璃）的适配建议

### 8.1 整体架构映射
| 老站（Streamlit 单进程） | 新系统（前后端分离） | 动作 |
|---|---|---|
| `app.py` UI 逻辑 | 前端网页（毛玻璃风格） | **重写**：用原生 HTML/CSS/JS 或框架实现三步 UI + 反馈编辑器；毛玻璃用 `backdrop-filter: blur()` 实现 |
| `app.py` 编排 + 各 `.py` 模块 | FastAPI 后端 | **平移**：把 `api_client/news_search/enhanced_scraper/feedback_learner/cache_manager/docx_generator` 封装成后端 service/router |
| `st.session_state` | 前端 state + 后端 DB/会话 | **重写**：状态放前端，持久数据放 DB |
| `cache/*.json` | 数据库（SQLite/Postgres） | **重写**：范文分析、反馈历史、用户表落库；保留 JSON schema 思路 |

### 8.2 直接移植（几乎不改）
- **生成 prompt + 正则后处理**（`api_client.py:390-598`）→ 后端 `services/generator.py`。这是"能跑通"的灵魂，原样搬。
- **双分类判定与格式强制**（`api_client.py:334-414`）→ 直接支撑"双分类报道/评述"需求。
- **媒体来源识别词表**（`api_client.py:663-833`）→ `services/source_resolver.py`。
- **真实联网抓取层**（`news_search.py` + `enhanced_scraper.py`）→ 后端 `services/crawler/`，作为独立模块，配异步（`httpx`/`asyncio`）+ 重试。
- **范文加载 / 关键词体系 / DOCX 导出** → 对应 service，原样复用。
- **反馈 JSON schema** → 落库表结构参考。

### 8.3 必须重写 / 升级
1. **原文处理：用"真 chunking + 摘要合并"替代 `[:3000]` 截断**
   - 后端按段落/语义切分长文（可借鉴 `_split_text_into_chunks` 的按段思路，但加 overlap 与长度自适应），先让 qwen-max 对每块出要点，再汇总生成最终摘要，避免尾部信息丢失。
   - 或：对长文先做一次"要点抽取"再生成。

2. **语义检索与双分类判别：引入 embedding / 用 LLM 判别**
   - 老站无向量检索。新系统若要做"语义检索 + 报道/评述语义判别"，建议：用通义千问 embedding 建向量库（范文/新闻入库），检索走语义相似度；文章类型用 LLM 判定（比 `api_client.py:335` 的标题关键词硬判稳得多）。
   - 注意：通义千问 `text-embedding-v2/v3` 可用，老的 `dashscope` 调用方式需确认与新 SDK 兼容。

3. **记忆学习：从"正则规则"升级为"LLM 抽取结构化偏好"**
   - 保留"规则注入 prompt"的轻量思路，但把 `FeedbackLearner.analyze_feedback` 的**正则词表对比**换成**让 qwen-max 对比 original/revised 并产出结构化偏好**（如 `{"tone":"更正式","length":280,"title_style":"【省级行政区：】"}`）。
   - 后端对规则做**频率统计 + 衰减 + 冲突消解**（如多数表决最近 N 条），再注入 prompt，避免老站"全量拼接自相矛盾"的问题。
   - 把规则**持久化进用户画像/风格档案**（而非每次重新拼全部历史），实现真正的"长期记忆"。

4. **前后端契约**
   - 定义 REST：`POST /analyze-style`、`POST /search`、`POST /generate`、`POST /feedback`、`GET /feedback/history`、`POST /export/docx`。
   - 加 CORS（`fastapi.middleware.cors`）——老站是 Streamlit 无跨域问题，新系统前端独立部署必须处理。
   - 密钥只在后端 `.env`/密钥管理，前端永不接触 `DASHSCOPE_API_KEY`。

5. **工程化加固**
   - 移除所有 `verify=False`；加 robots.txt 校验与合规限速（分布式限速器，如 Redis）。
   - 抓取选择器外置为配置/规则，避免写死代码；对主流媒体优先用官方 RSS/API 而非 HTML 爬虫（最稳）。
   - 用异步任务队列（如 Celery/ARQ）处理"抓取+生成"长耗时，前端轮询/WebSocket。
   - 多用户：反馈与用户/主题绑定，解决老站"反馈按范文集 MD5 隔离、易串"的问题。

### 8.4 一句话总结
> 老站最值钱的是 **`api_client.py` 里的生成提示词 + 正则兜底 + 双分类格式强制**，以及 **`news_search.py`/`enhanced_scraper.py` 的真实联网抓取层**——这两块直接平移即可让新系统"开箱能跑"。需要重写的是：**长文 chunking（去 `[:3000]` 截断）、语义检索/双分类判别（补 embedding/LLM 判别）、记忆学习（正则词表 → LLM 结构化偏好 + 衰减治理）、以及整体前后端分离与工程化加固**。毛玻璃前端与 Streamlit 无关，从零写即可，但 `theme_manager.py` 的配色思路可参考。

---

*（本报告仅基于源码静态逆向，未执行任何文件写入/修改操作。）*
