# 外部知识源地图（AI 新闻摘要 / 内容取舍）

> 检索日期：2026-12-02。star 数与更新时间均取自 GitHub API 实测；未核实的一律标「—」。

## 一、GitHub（可直接读代码）

| 项目 | stars | 最近更新 | 做了什么 | 方法要点 | 我们能用在 |
|---|---|---|---|---|---|
| [Thysrael/Horizon](https://github.com/Thysrael/Horizon) | 15531 | 2026-12-02 | 多源新闻雷达，出中英日报 | profile 打分 rubric + 阈值 + Markdown/JSON 定义摘要产物 + 长度配额 | 借「打分标准可配置 + 输出块定义」骨架；它是多条目短评，不是单篇 200 字，需改造 |
| [KKKKhazix/AIHOT](https://github.com/KKKKhazix/AIHOT) | 11697 | 2026-12-01 | 中文行业热点站框架 | 提示词原文公开在 `industry/prompts/`；同标准两次独立打分；事件聚类 | 中文提示词写法 + 可替换筛选标准，最接近我们场景 |
| [polyrabbit/hacker-news-digest](https://github.com/polyrabbit/hacker-news-digest) | 754 | 2026-12-02 | HN 每条新闻的 AI 摘要 | 正文抽取（ML 打分算法）→ LLM 摘要 → 中英翻译 | 抓正文 + 摘要的最小可用管线 |
| [Alibaba-NLP/CHRONOS](https://github.com/Alibaba-NLP/CHRONOS) | 297 | 2025-08 | NAACL2025 新闻时间线摘要 | 迭代自我提问（发生了什么/为什么）再写 | 「先问后写」可直接当提示词模板 |
| [miso-belica/sumy](https://github.com/miso-belica/sumy) | 3699 | 2026-11 | 抽取式基线库 | Luhn/Edmundson/LSA/LexRank/TextRank/KL-Sum | 用 LexRank/TextRank 给句子做显著性打分，先排出「哪句是实质做法」 |
| [Zzoay/JRE-L](https://github.com/Zzoay/JRE-L) | — | 2025 | 记者-读者-编辑三 agent 循环改写 | 小模型扮「读者」暴露看不懂处 | 治「降级成抽象话」的评审 agent 原型 |
| [ankan2/Spotlight-EMNLP2025](https://github.com/ankan2/Spotlight-EMNLP2025) | — | 2025 | 微调+DPO 挑「最抓人」的内容 | 两阶段：SFT 再 DPO | 若走微调，这是可抄的偏好对齐流程 |
| [vectara/hallucination-leaderboard](https://github.com/vectara/hallucination-leaderboard) | 3335 | 2026-12-01 | 摘要幻觉榜 | 逐句给支撑度 | 现成评测口径 |

## 二、arXiv / 会议论文（方法参考）

| 论文 | 年份 | 核心方法 | 和我们的关系 |
|---|---|---|---|
| [FRAME（EMNLP2025 Findings）](https://aclanthology.org/2025.findings-emnlp.1094) / [arXiv 2509.15901](https://arxiv.org/abs/2509.15901) | 2025 | 抽原子事实 ⟨claim, 最小上下文⟩ → 1–10 显著性打分，≥6 保留 → 主题化提纲 → 只用事实填提纲 → 四维质检回修 | 最贴近。提纲层禁止写空话，直接对治「抄主题句丢做法」 |
| [Principled Content Selection（ACL2025）](https://arxiv.org/abs/2505.21859) | 2025 | 论断「LLM 不擅长选内容」：LLM 抽 atomic key points → DPP 选多样子集 → 重写 | 提供「不要一次生成」的理论依据 |
| [Self-Planning Highlights](https://arxiv.org/abs/2512.17179) | 2025 | D→H→S 两阶段；实测 highlights 保住实体/术语/数字，SummaC 48.0→65.7 | 改动最小的两阶段落地 |
| [What Matters to an LLM?（EACL2026 Findings, 2602.00459）](https://arxiv.org/abs/2602.00459) | 2026 | 同文多次定长摘要，统计每个信息单元被选频率 → 经验重要性分布 | 可做成我们的「漏点诊断器」 |
| [Chain of Density](https://arxiv.org/abs/2309.04269) + [迁移应用 2506.14192](https://arxiv.org/abs/2506.14192) | 2023/2025 | 定长迭代，每轮只补 1–3 个缺失实体并压缩废话 | 信息密度控制的标准做法 |
| [SCURank（ACL2026 Findings）](https://arxiv.org/abs/2604.19185) | 2026 | 用 Summary Content Units 评价/排序候选摘要 | 比 ROUGE 更看信息含量，可作内部评测 |
| [忠实性多 agent 辩论](https://arxiv.org/abs/2502.08514) / [语义忠实度指标](https://arxiv.org/abs/2512.05156) | 2025 | 判「忠实/不忠实/含糊」 | 判「抽象降级」是否可接受 |
| [专家-编辑逐步提问](https://arxiv.org/pdf/2607.10390) / [rubric 评审回修](https://arxiv.org/html/2511.17689) | 2025–2026 | 多轮提问式回修 | 评审 agent 的提问清单可抄 |

## 三、会议 / 榜单（找 SOTA）

- **ACL Anthology** 是最有用入口：直接搜 `news summarization` / `salience`。本次命中 [2025.emnlp-main.1796（Spotlight）](https://aclanthology.org/2025.emnlp-main.1796)、[2025.findings-emnlp.1094（FRAME）](https://aclanthology.org/2025.findings-emnlp.1094)。
- **Papers with Code**：旧站 [document-summarization](https://paperswithcode.com/task/document-summarization) 榜仍停在 2019–2020（BERTSum/PEGASUS），对 LLM 时代无参考价值；重建站 [paperswithcode.co](https://paperswithcode.co/benchmark/xsum) 的 XSum 榜首仍是 PEGASUS 39.6。**结论：经典 ROUGE 榜已失效，改看 SCU / LLM-judge。**
- NAACL2025 有 CHRONOS（代码见上）。

## 四、数据集与模型

- [aligeniewcp22/LCSTS](https://huggingface.co/datasets/aligeniewcp22/LCSTS)、[hugcyp/LCSTS](https://huggingface.co/datasets/hugcyp/LCSTS)：240 万条中文微博短新闻 + 人工 1–5 分，可做「具体信息是否保留」的弱监督。
- 中文抽取工具：TextRank4ZH、PKUSUMSUM（支持中文多文档，见下方 awesome 清单）。
- **没找到**：2025–2026 专门针对「中文单篇新闻 → 200 字舆情简报」的公开数据集或微调模型。这是空白——自建 50–100 条评测集是性价比最高的一步。

## 五、其它资源

- 实战博客《[AI 摘要总漏重点？用这个两段式提示词让省略无所遁形](https://kongchang.com/articles/aizhai-yao-zong-lou-zhong-dian-yong-zhe-ge-liang-duan-shi-ti-shi-ci-rang-sheng-l)》：第一遍逐节「测绘」列出全部条目，第二遍写摘要并对未进入摘要的条目逐条给风险判断。唯一直接讲「删掉例外/硬约束」的实战文。
- awesome 合集：[Lemonnn7/Awesome-Summary-LLM](https://github.com/Lemonnn7/Awesome-Summary-LLM)、[yichern/awesome-summ](https://github.com/yichern/awesome-summ)、[awesome-text-summarization](https://github.com/hunslater-deeplearning/awesome-text-summarization)（含 LCSTS、PKUSUMSUM）。

## 六、按「抄主题句丢具体做法」排序

1. **FRAME 式：事实卡片 → 打分 → 提纲 → 只填事实**。最优——把「主题句」降级成标题，把「具体做法」升级成必填字段，成文时提纲里没有裸标题可抄。
2. **Self-planning 两阶段 D→H→S + 只允许用 highlights 写**。次优，改动最小（一次多调用）。
3. **内容选择解耦（DPP / TextRank 打分）**。解决「选谁」，不解决「怎么写」，适合做第 1 步的替代实现。
4. **多 agent 评审（JRE-L / 专家-编辑 / rubric 回修）**。治「降级成抽象话」：评审项设成「是否含可核查的主体 + 动作 + 数字」。
5. **CoD 定长加密**。能补漏，但压缩逻辑会强化抽象化，必须同时加「数字/动作不得改写」约束，否则加剧卡点 2。
6. **微调 / DPO（Spotlight 路线）**。先用 1–3 步提示词管线验证，别先烧标注。

**如果只能试一条**：抄 FRAME——先把原文拆成「事实卡片」（每条必须写清主体 + 具体动作 + 数字/对象），打分过滤后按提纲成文，正文只允许用卡片里的词。
