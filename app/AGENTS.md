# 737 FIM 排故程序检索

- 手册目录 `../客户化手册/` 只读，不要修改（初版测试手册的原件；应用实际使用的是 `manuals_store/` 里的副本）。
- **多版本手册**：`data/editions.json` 是版本注册表；每个版本的数据在 `data/editions/<key>/`（fim.db / vectors / parse_report / amm_tasks.json），手册副本在 `manuals_store/<key>/`，key 形如 `D633A103-JOY@86`（编号@修订版）。
  - 支持五类手册，按类型各有一个“现行”版本：**FIM**（全量解析+向量）、**AMM 程序分册**（任务索引，`fim_search/amm_index.py`）、**SSM** 和 **WDM**（图号索引，`fim_search/diagram_index.py`）、**FRM**（机组故障报告对照，`fim_search/frm_parser.py`）；AMM 的 SDS 分册拒绝导入
  - 导入/切换/删除通过网页“手册”按钮操作；`fim_search/editions.py` 是注册表和导入流水线
  - FIM 任务详情里的 AMM 引用由后端 `resolve_amm_refs`、SSM/WDM 图号由 `resolve_doc_refs` 解析成 `/pdf/<类型>/<file>#page=N` 链接（附英文标题和中文粗译）
  - 服务重启会把中断的导入标记为失败，需重新导入
- 环境：`uv`（Python 3.12），在 `app/` 下运行命令。
- 重建**现行版本**的数据库：`uv run python -m fim_search.build_db`（约 20 秒；正常维护请用网页导入功能）
  - 输出到 `data/editions/<key>/fim.db`（SQLite：tasks / index_entries / aircraft / tasks_fts）和 parse_report.md
- 重建向量：`uv run python -m fim_search.build_vectors`（bge-m3 约 6 分钟，输出到版本数据目录）
  - 模型在 `models/<模型名>/onnx/`（已下载，运行时完全离线）；向量按任务号存储，重建数据库后向量仍然有效
  - 模型 bge-m3（multilingual-e5-small 实测无效已弃用）；模型或向量文件缺失时自动退回纯关键词检索
- 网页应用：`uv run python -m fim_search.server [--port 7370] [--no-browser]`，或双击 `../启动排故检索.command`
  - 只监听 127.0.0.1；默认端口 7370（被占用时自动顺延，已在运行时直接打开浏览器）；PDF 仅允许访问 FIM 目录下的 PDF 文件
  - 用户数据（不随重建数据库丢失，全部在项目根的 `../用户数据/`，该目录是 git 仓库，每次写入自动提交快照）：`用户数据/user_glossary.csv`（补充词条）、`用户数据/task_titles_zh.csv`（校对中文标题）、`用户数据/feedback.csv`（“这是正确答案”记录，格式同评估集，可直接 `evaluate ../用户数据/feedback.csv`）；服务启动时也会补一次提交，捕获 Excel 等外部编辑
- 命令行检索：`uv run python -m fim_search.cli "查询内容" [-a B-208V] [-n 10]`
- 检索评估：`uv run python -m fim_search.evaluate tests/eval_queries.csv tests/eval_holdout.csv tests/eval_oov.csv`（输出 Top1/Top3/Top10 命中率和失败用例）
- 测试：`uv run pytest -q`（检索用例依赖 `data/fim.db`，修改解析或检索逻辑后都要跑）
- 约束：完全离线，不使用生成式大模型；向量模型只做语义排序，不生成文字。

## 代码结构
- `fim_search/fim_parser.py`：PDF 解析（书签切分任务、索引表、有效飞机）
- `fim_search/build_db.py`：建库 + 质量报告
- `fim_search/search.py`：查询识别（各类代码）+ FTS5 多路检索 + RRF 融合 + 有效性过滤
- `fim_search/glossary.py`：中文切词（词典正向最大匹配）+ 中→英术语映射
- `fim_search/embedder.py` / `build_vectors.py`：本地 ONNX 向量模型 + 任务向量（标题、Description、各条索引描述）
- `fim_search/evaluate.py`：检索评估
- 评估集：`eval_queries`（词典调优集）、`eval_holdout`（后补的新说法）、`eval_oov`（词典外说法，**不要为它往词典里加词**）
- `fim_search/translate.py`：英→中术语粗译（词典反向，用户词典优先）
- `fim_search/userdata.py`：校对标题 / 补充词条 / 正确答案反馈的读写
- `fim_search/editions.py`：手册版本注册表、PTP 包元数据（index.html JSON-LD）校验、导入流水线（复制→解析→向量/索引）
- `fim_search/amm_index.py`：AMM 任务索引（扫描 PDF 书签，约 2 秒，7466 个任务）
- `fim_search/diagram_index.py`：SSM/WDM 图号索引（书签图号 → 文件/页码，SSM 551 图 / WDM 554 图）
- `fim_search/frm_parser.py`：FRM 解析（正文表格按 x0 缩进拼层级，2710 条机组报告→8 位故障代码）+ 条目向量（bge-m3）
- FRM 检索设计（`search.py` 的 `frm_matches`）：**只标注不参与排序**——机组报告→故障代码→FIM 任务的桥接作为命中理由和“检索理解”栏的提示芯片展示；曾尝试注入排序（RRF 权重 0.6/0.8、阈值 0.5/0.6），三个评估集全部退化（如 holdout Top1 82→71），已回退，不要恢复
- `fim_search/server.py` + `fim_search/web/`：FastAPI 后端 + 纯 HTML/JS 前端（无构建步骤）
- 反馈闭环（`search.py` 的 `set_feedback`/`_feedback_scores`）：feedback.csv 里确认过的答案，在相同或语义相似（bge-m3 sim ≥ 0.75）的查询再次出现时直接加分提升，标注“以往答案”；评估脚本 evaluate.py 用裸 Searcher 不加载反馈，保证基线纯粹
- 补词典建议（`/api/suggest_term`）：取向量检索 top 命中的标题挖 1-3 词 n-gram，用 zh↔en 语义相似度排序给出候选手册写法
- 统计面板（`/api/feedback_stats`）：按 feedback.csv mtime 缓存，回放评估确认过的答案当前排名；面板里可删除误点的反馈（`DELETE /api/feedback?query=`）
- 任务号点击复制：命中卡片和详情页的 ref 带 .copyable，捕获阶段拦截点击复制到剪贴板（clipboard API 被拒时回退 execCommand）
- 手册导入候选扫描（`/api/editions/candidates`）：扫 ~/Downloads 和 ~/Desktop 一层内含 index.html 的文件夹，前端只显示未导入的
- 前端静态文件带 cache-control: no-cache——改 app.js 后浏览器必须拿到新版，不要再靠 URL 参数手动清缓存
- `fim_search/cli.py`：命令行入口

## 术语词典
- `glossary/base_glossary.csv`：基础词典；`../用户数据/user_glossary.csv`：用户补充（同名中文词覆盖基础词典）
- 格式：`zh,en,category`，同义词用 `|` 分隔；文件为 UTF-8 带 BOM（Excel 可直接打开）
- category：system/component/indication/state 为必选词；location/generic/phase 为可选词（只加分不强制）；ignore 为忽略词
- 英文写法必须用手册原文措辞（先用 sqlite3 查 tasks.title / index_entries.description 确认），否则检索不到
- 改词典后跑 `evaluate` 确认两个评估集不退化
