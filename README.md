# 737 FIM 排故程序检索

面向波音 737 机务排故的**完全离线**检索工具：用中文口语、英文原文、故障代码、维护信息号、任务号或跳开关号，直接定位 FIM（Fault Isolation Manual）排故程序，并一键跳转到关联的 AMM 程序页和 SSM/WDM 图纸页。

不使用任何生成式大模型，不联网，不上传任何数据。语义检索由本地运行的 bge-m3 向量模型完成（只做相似度排序，不生成文字）。

![检索界面：中文口语查询，结果带命中原因和中文粗译，右侧详情含可能原因、故障代码、图纸跳转](screenshots/search.png)

![手册版本管理：五类手册各自独立导入和切换现行版本](screenshots/manuals.png)

## 重要声明：手册版权

**本仓库不包含任何波音手册内容。** 波音 FIM/AMM/SSM/WDM/FRM 手册是波音公司的版权资料，通过授权渠道（如波音 PTP/MyBoeingFleet）分发。使用本工具前，你必须通过所在单位的合法授权获得手册，并在网页界面中自行导入。请确保手册的使用范围符合授权协议。

## 功能

- **一个搜索框通吃**：
  - 故障代码 `212 090 00`、客舱故障代码 `D24 29`
  - 维护信息号 `21-51018` 或信息原文
  - FIM 任务号 `21-27 TASK 806`、AMM 任务号、跳开关号 `C01433`
  - 中文口语：`左再循环风扇不转`、`APU启动不了`、`雨刮器停不下来`
  - 英文原文：`STAB OUT OF TRIM light`
- **跨手册跳转**：FIM 任务详情里，引用的 AMM 任务、SSM/WDM 图号直接列出英文标题和中文粗译，点击打开对应手册的对应页
- **机组报告对照**（FRM）：检索时自动显示匹配的机组故障报告描述和对应故障代码，作为排故方向佐证
- **越用越准**：
  - 点“✓ 这是正确答案”后，相同/相似查询会优先显示确认过的任务
  - 遇到词典没收录的说法，一键补充词典（自动推测手册英文写法）
  - 常用任务可校对中文标题，校对结果参与检索
  - 所有积累数据本地 git 自动版本管理，误删可恢复
- **手册版本管理**：支持 FIM/AMM/SSM/WDM/FRM 五类手册多版本导入，各自独立切换现行版本；新修订版下发后网页里导入即可，无需命令行
- **有效性过滤**：按机号过滤不适用本机的任务

## 运行环境

- macOS / Linux / Windows（开发和测试在 macOS 上进行；双击启动脚本仅限 macOS，其他平台用命令行启动）
- Python 3.12+，通过 [uv](https://docs.astral.sh/uv/) 管理依赖
- 内存约 2 GB（向量模型常驻），首次下载模型约 2.1 GB，每套手册数据约 100–200 MB

## 安装

```bash
git clone https://github.com/mabingbing2023/737-fim-search.git
cd 737-fim-search/app

# 1. 安装依赖（uv 自动创建虚拟环境）
uv sync

# 2. 下载语义向量模型（约 2.1 GB，只需一次；之后完全离线）
uv run python -m fim_search.download_model

# 3. 启动
uv run python -m fim_search.server
# macOS 也可以双击项目根目录的 启动排故检索.command
```

启动后浏览器打开 `http://127.0.0.1:7370`。此时还没有手册，按下一步导入。

## 导入手册

1. 从波音授权渠道下载手册 PTP 包并解压（解压后的文件夹内含 `index.html` 和各章节 PDF）。
2. 点页面左上角“手册”按钮，程序会自动扫描“下载/桌面”里的手册包；也可以手动粘贴文件夹路径。
3. 确认识别出的手册类型、版本、适用机队后开始导入。FIM 首次导入约需几分钟（解析 + 生成向量），期间不影响已激活版本的使用。
4. 五类手册各自独立管理现行版本：FIM 必需，AMM/SSM/WDM/FRM 建议导入以获得完整跳转链路。

支持的手册类型：

| 类型 | 说明 | 用途 |
|---|---|---|
| FIM | Fault Isolation Manual | 排故程序主体，必需 |
| AMM | Aircraft Maintenance Manual（程序分册） | 拆装/测试程序跳转 |
| SSM | System Schematic Manual | 系统原理图跳转 |
| WDM | Wiring Diagram Manual | 线路图跳转 |
| FRM | Fault Reporting Manual | 机组报告→故障代码对照 |

注意：AMM 的 SDS 分册（System Description Section）不是程序手册，会被拒绝导入；请使用 AMM 程序分册。

## 使用建议

- **多用“✓ 这是正确答案”**：确认过的答案会提升后续相同/相似查询的排名，积累在 `用户数据/feedback.csv`
- **补词典时以手册原文为准**：系统会自动推测候选英文写法，点击即可填入
- 积累数据在项目根目录 `用户数据/`，自带 git 版本管理；换电脑只需拷走这个文件夹
- 检索结果仅用于定位手册程序，**请以手册原文为准**

## 技术架构

```
fim_search/
  fim_parser.py    FIM PDF 解析（书签切分任务、索引表、有效飞机）
  search.py        查询识别 + FTS5 全文检索 + bge-m3 语义检索 + RRF 融合
  glossary.py      中文术语词典切词（正向最大匹配）+ 中→英映射
  embedder.py      本地 ONNX 向量推理（CPU，无 PyTorch 依赖）
  frm_index.py     FRM 机组报告解析（缩进层级表格）与向量化
  amm_index.py     AMM 任务书签索引
  diagram_index.py SSM/WDM 图号索引
  editions.py      五类手册的版本注册表与导入流水线
  server.py + web/ FastAPI 后端 + 纯 HTML/JS 前端（无构建步骤）
```

- 全文检索：SQLite FTS5，按手册列权重排序
- 语义检索：bge-m3（MIT 许可，官方 ONNX），向量在导入手册时预计算
- 融合：倒数排名融合（RRF），词典覆盖率越低越倚重语义检索
- 完全离线：除首次下载模型外无任何网络请求；服务只监听 127.0.0.1

## 开发与测试

```bash
cd app
uv run pytest -q                          # 测试（依赖已激活手册的数据库）
uv run python -m fim_search.evaluate tests/eval_queries.csv   # 检索准确率评估
uv run python -m fim_search.cli "左发反推收不回"              # 命令行检索
```

评估基准（在主测试手册上）：Top1 命中率 94% / 82% / 67%（三个评估集：调优集/验证集/词典外说法）。

## 许可证

代码以 GPL-3.0 发布，详见 LICENSE。bge-m3 模型本身采用 MIT 许可（© BAAI，见其 HuggingFace 仓库）。波音手册内容的授权与本项目无关，请遵守你所在单位的授权协议。
