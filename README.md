# SWRS Requirement Extractor

从需求文档 PDF 中自动提取所有 SWRS 需求，输出为结构化 Excel 表格。

## 功能特性

- **自动检测目录** — AI 自动识别 PDF 中的需求列表页，无需手动指定页码
- **完整内容提取** — 逐条提取需求的 Purpose、Verification Method、完整描述
- **表格格式化** — 需求中的表格以固定宽度 ASCII 表格呈现，等宽字体对齐
- **图片提取** — 自动提取需求配图，智能过滤 logo/色块等非内容图片
- **图片关联** — 描述中 `[IMAGE N]` 编号与图片链接列一一对应
- **多图子文件夹** — 含多张图片的需求自动建子文件夹，文件名带描述
- **并发加速** — 多线程并发调用 AI，5-10 倍速度提升
- **失败容错** — 单条失败不影响整体，自动重试，失败条目标记在 Excel 中

## 环境要求

- Python 3.9+
- 依赖库见 `requirements.txt`

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

### 2. 配置 AI

复制配置模板并填写你的 AI API 信息：

```bash
cp config.yaml.example config.yaml
```

编辑 `config.yaml`，填入 API Key、Base URL、Model 等。支持任何兼容 OpenAI API 格式的服务（OpenAI / Claude / Qwen / 本地模型）。

### 3. 运行

```bash
# 全自动（推荐）— AI 自动检测目录，提取所有需求
python main.py your_document.pdf

# 只提取前 10 条，快速验证效果
python main.py your_document.pdf --limit 10

# 10 线程并发加速
python main.py your_document.pdf --workers 10

# 手动指定目录页码（如果自动检测不准）
python main.py your_document.pdf --toc-start 3 --toc-end 7
```

## 命令行参数

| 参数 | 默认值 | 说明 |
|---|---|---|
| `pdf` | (必填) | PDF 文件路径 |
| `--toc-start` | 0 (自动) | 目录起始页码，0 = 自动检测 |
| `--toc-end` | 0 (自动) | 目录结束页码，0 = 自动检测 |
| `--config` | config.yaml | AI 配置文件路径 |
| `--output-dir` | ./output | 输出目录 |
| `--output-name` | SWRS_Requirements.xlsx | 输出文件名 |
| `--workers` | 5 | 并发线程数 |
| `--rate-limit` | 0.2 | API 调用间隔（秒） |
| `--max-retries` | 3 | 失败重试次数 |
| `--limit` | 0 (全部) | 只处理前 N 条需求 |
| `--debug-toc` | - | 调试模式：只检测并打印目录，不提取 |

## 输出文件结构

```
output/
├── SWRS_Requirements.xlsx          # 需求总表
└── SWRS_Images/
    ├── 77612.png                   # 单图需求 — 直接放根目录
    ├── 987786.png
    └── 175595/                     # 多图需求 — 独立子文件夹
        ├── IMAGE_1_Overview.png
        ├── IMAGE_2_Angle_range.png
        └── IMAGE_3_Sensor_mapping.png
```

## Excel 表格列说明

| 列 | 说明 |
|---|---|
| 序号 | 顺序编号 |
| 需求编号 (Req ID) | 需求唯一标识 |
| 版本 (Version) | 如 v1, v2, v11 |
| 需求名称 (Req Name) | 完整标题 |
| 所在页码 (Page) | PDF 中的页码范围 |
| Purpose | 需求目的 |
| Verification Method | 验证方式 (Test / Analysis AND Test) |
| 需求描述 | 完整描述，含 ASCII 表格、伪代码、`[IMAGE N]` 占位 |
| 图片链接 | 可点击，单图直接打开文件，多图打开子文件夹 |
| 备注 | Legacy ID、Change Log 等补充信息 |

## 调试指南

### 自动检测不准？

```bash
# 查看检测结果和解析出的需求列表
python main.py your_document.pdf --debug-toc

# 手动指定正确的目录页码
python main.py your_document.pdf --toc-start 3 --toc-end 7
```

### 目录格式不同？

编辑 `pdf_parser.py` 中的 `_parse_toc_text()` 方法：
- `head_pattern`：调整需求头行的正则表达式

### API 报 429 (Rate Limit)？

```bash
# 降低并发数和增加间隔
python main.py your_document.pdf --workers 3 --rate-limit 1.0
```

### 需求描述不完整？

编辑 `ai_extractor.py` 中的 `SYSTEM_PROMPT`，根据文档风格微调提示词。

## 项目文件说明

| 文件 | 说明 |
|---|---|
| `main.py` | 入口文件，命令行参数解析 |
| `pipeline.py` | 主控流水线，串联各模块，支持并发 |
| `pdf_parser.py` | PDF 解析器：目录检测、文字/表格/图片提取 |
| `ai_extractor.py` | AI 结构化引擎：调用 LLM 提取需求字段 |
| `excel_generator.py` | Excel 生成器：格式化输出、图片链接、交替行色 |
| `config.yaml` | AI 配置（API Key、Model 等） |
| `requirements.txt` | Python 依赖 |
