# 教育分类与题目元数据规范（Taxonomy）

> 模块实现：`app/etaxonomy.py`；知识点别名表：`app/taxonomy_aliases.json`。
> 本规范是题库、资源、计划等业务线共用的元数据口径，目标是消除历史数据里
> 学段 / 年级 / 学科 / 教材版本 / 题型 / 难度 / 来源 / 授权写法不一致，
> 让知识点别名可以命中、跨教材章节可以对齐。

## 1. 字段规范

| 字段 | 类型 | 必填 | 说明 / 取值 |
| --- | --- | --- | --- |
| `id` | str | 是 | 题目唯一标识 |
| `stage` | enum | 是 | 学段：小学 / 初中 / 高中 / 大学 / 考研 / 考公考编 / 职业资格 / 成人教育 / 通用 |
| `grade` | int | 否 | 年级编号：1–6 小学，7–9 初中，10–12 高中，13–16 大学；0 表示不限/未知 |
| `subject` | enum | 是 | 学科规范名（数学、语文、英语、物理、化学、生物、历史、地理、道德与法治、思想政治、科学、编程、人工智能素养、政治、行测、申论、职测、公基、公文写作、面试、考研英语等） |
| `region` | str | 否 | 地区 / 考试地区（国家 / 省 / 市） |
| `publisher` | enum | 否 | 教材出版社：人教版 / 北师大版 / 华师大版 / 苏教版 / 苏科版 / 沪教版 / 冀教版 / 湘教版 / 鲁教版 / 教科版 / 外研版 / 译林版 / 语文版 / 青岛版 / 西师大版 |
| `edition` | str | 否 | 教材版本 / 修订批次 / 出版年份 |
| `semester` | enum | 否 | 学期：上 / 下 / 全 |
| `chapter` | str | 否 | 章节路径（单元 / 章 / 节） |
| `knowledge` | str | 否 | 规范知识点名称（经别名表归并后的规范名） |
| `type` | enum | 是 | 题型：单选题 / 多选题 / 判断题 / 填空题 / 选择题 / 计算题 / 简答题 / 解答题 / 论述题 / 作文题 / 实验题 / 阅读理解 / 完形填空 |
| `difficulty` | int | 是 | 难度：1 基础 / 2 提高 / 3 拓展 |
| `source` | str | 否 | 来源名称 |
| `source_kind` | enum | 是 | 内容形态：官方真题 / 官方公开题 / 开源题库原题 / 资料改编题 / AI原创模拟题 / 模拟原创题 / 用户自定义 |
| `license` | enum | 否 | 授权归类：MIT / CC BY-NC 4.0 / CC BY 4.0 / CC BY-SA 4.0 / CC BY-NC-SA 4.0 / 试题自由使用 / 仅个人学习 / 自定义非商业许可 / 未知 |
| `review_state` | enum | 是 | 审核状态：待审核 / 已审核 / 已纠错 / 已下线 |
| `question` | str | 是 | 题干 |
| `options` | list | 否 | 选项列表 |
| `answer` | str | 否 | 答案 |
| `explanation` | str | 否 | 解析 |

## 2. 来源形态与真实性约束

- 题目必须标注 `source_kind`；**AI 生成题一律为 `AI原创模拟题`，不得在来源中自称真题**。
- 标记为官方真题但尚未审核的记录，校验会给出提示。
- 第三方开源题库、教材、开放数据的实际许可证以各自原始声明与 `CREDITS.md` / `PROVENANCE.md` 为准；本规范的 `license` 字段仅做归类，不替代原许可证条款。

## 3. 知识点别名 / 同义词

- 内置别名映射写在 `etaxonomy._BUILTIN_ALIASES`；可被 `app/taxonomy_aliases.json` 扩展。
- 加载时机：`QuestionBank` 初始化时读取 `app_dir/taxonomy_aliases.json`（文件缺失不影响运行）。
- 查询接口：
  - `resolve_knowledge(name)` → `{canonical, aliases, found}`：未命中时 `canonical` 为去空白后的原值。
  - `knowledge_synonyms(name)` → 规范名 + 全部同义词列表。
- 检索时别名先归并到规范名再聚合计数，避免同一知识点因叫法不同被拆成多个条目。

## 4. 教材章节映射

- `map_chapter(publisher, edition, semester, raw_chapter)` 返回规整后的
  `{publisher, edition, semester, chapter, path}`，`path` 为非空层级拼接的可读路径。
- 当前 K12 数据（`app/data_k12/`）来自 `cn-math-taxonomy`（CC BY-NC 4.0），
  其章节 / 学期 / 年级字段经本模块归一化后进入统一题库。

## 5. 校验

- `build_record(question, is_ai=False)`：把任意来源题目规整为规范记录，保留业务扩展字段。
- `validate_record(record)`：按字段规范校验，返回问题清单（空列表表示通过）。
- 规范字段清单同时可作为 API 契约参考：`etaxonomy.TAXONOMY_SPEC`。

## 6. 数据来源与边界

- 内置题库（`app/data_bank/`）与 K12 图谱题库（`app/data_k12/`）的来源、许可证见
  `CREDITS.md`、`PROVENANCE.md` 与 `app/data_k12/DATA-SOURCE.md`。
- 本规范不引入新的付费依赖；所有归一化与别名查询均为纯标准库离线计算。
- 题库实际覆盖率（各年级 / 版本 / 章节是否有足够题目）需另行统计，不能用总题量代替。
