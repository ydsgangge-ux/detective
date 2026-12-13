# Detective（侦探）案件分析板

按 `侦探_项目开发文档 (2).md` 实现的**可运行 MVP 纵向切片**：覆盖阶段 0～3 的核心能力、阶段 5 的法律争点骨架与阶段 6 的报告导出，聚焦刑事案卷的侦查/法律双视角分析。

## 快速启动

```bash
cd detective
python -m pip install -r requirements.txt
python scripts/generate_packs.py
python -m uvicorn apps.api.main:app --host 127.0.0.1 --port 8001
```

另开一个终端：

```bash
cd detective/apps/web
npm install
npm run dev
```

打开 http://127.0.0.1:5173 。生产构建：

```bash
cd detective/apps/web
npm run build
```

构建后重启 API，FastAPI 会直接托管 `apps/web/dist`。

## 验证

```bash
cd detective
python -m pytest
python scripts/check_locales.py
python -m eval.runners.run_eval
cd apps/web && npm run build
```

## 界面

默认入口是**圆桌群聊**：

- 左侧会话列表选择案件，右侧是角色群聊
- 角色发言用气泡展示，系统阶段/证据/矛盾/缺口用居中小提示
- 底部输入框支持提问、事实陈述、新假设、新材料
- `auto` / `collab` 模式在欢迎卡或顶部切换
- 案件板退到顶部“案件板”切换页，法律视图、矩阵、报告等仍完整保留
- 新建案件与材料上传收进“案件与材料”抽屉

## 已实现能力

- **案件与材料**：案件卡、文本材料、`txt/md/pdf/docx` 文件上传解析、原文只读 + SHA-256、来源评级、保管链字段、`source_langs/report_langs/ocr_langs`。
- **证据层**：确定性抽取、引用校验（精确 / 归一化 / 模糊；CJK 与英文阈值分离；译文不参与校验）、事实/推断/猜测三分。
- **结构层**：时间线（ISO 8601 + 时区 + 不确定区间）、实体与关系图、时间冲突检测、实体归并接口。
- **分析层**：P0～P10 状态机与门禁、角色配置与 locale 分离、专家审查、≥3 个竞争假设、双评估员 ACH（分歧保留、诊断性由代码计算）、红队具体反例、缺口排序。
- **法律层**：`Issue` 法律争点模型、受控规则库、规则引用存在性校验、争点 API、前端法律视图；未覆盖辖区自动降级为 `fact_only`。
- **模型接入**：P5/P6/P7 会调用席位模型并校验结构化输出；引用、枚举、证据/假设 ID 不合法时回退到确定性结果。默认无需 API Key。
- **圆桌**：SSE 事件流、`auto`/`collab` 两种模式、轮次边界介入、用户输入分类路由（材料/陈述/假设/提问/指令/否决）。
- **报告**：Markdown / PDF / DOCX，含引用索引、法律争点、推翻条件、局限与免责声明；PDF/DOCX 导出需要人工确认。
- **i18n**：zh-CN / en 即时切换；后端错误统一 `code + params`；角色/Playbook/辖区包采用结构 + locale 分离；缺键 CI 检查。
- **安全与预算**：可选 API Key、外部模型/翻译调用脱敏、供应商白名单、案件 token 预算、运行限流、审计日志。
- **评测**：`eval/runners/run_eval.py` 计算引用真实率、矛盾检出率、假设召回、缺口召回、`must_not_claim` 违规。
- **部署**：SQLite 本地模式 + PostgreSQL/pgvector 可选后端 + Docker Compose。

## 环境变量

```bash
# 可选：设置后所有 /api 请求需要 X-API-Key 或 Authorization: Bearer
DETECTIVE_API_KEY=...

# 可选：允许的跨域来源，逗号分隔，默认 *；公网部署建议写成具体域名
DETECTIVE_CORS_ORIGINS=

# 可选：单个上传文件大小上限（MB），默认 20
DETECTIVE_MAX_UPLOAD_MB=

# 可选：PostgreSQL/pgvector
DETECTIVE_DATABASE_URL=postgresql://detective:detective@127.0.0.1:5432/detective

DETECTIVE_MODEL_PROVIDER=openai_compatible
DETECTIVE_MODEL_API_KEY=...
DETECTIVE_MODEL_BASE_URL=https://api.example.com/v1
DETECTIVE_MODEL_NAME=...

DETECTIVE_TRANSLATE_PROVIDER=openai_compatible
DETECTIVE_TRANSLATE_API_KEY=...
DETECTIVE_TRANSLATE_BASE_URL=...
DETECTIVE_TRANSLATE_MODEL=...
```

未配置翻译服务时不会伪造译文，而是保留原文并标记 `translation_unavailable`；未在白名单中的供应商会被拒绝。引用校验始终只使用原文。

## Docker

```bash
cd detective
docker compose up --build
```

前端：http://127.0.0.1:5173 ，API：http://127.0.0.1:8001 。Compose 使用 `pgvector/pgvector:pg16`。

## 目录

```text
detective/
├─ apps/api/            FastAPI 应用
├─ apps/web/            React + TypeScript 案件板
├─ engine/              ingest / deterministic / qc / orchestrator / runtime / report / i18n / legal / security
├─ packs/               roles / squads / playbooks / methods / jurisdictions / schemas
├─ config/              app.yaml / seats.yaml
├─ eval/cases/          评测案例
├─ eval/runners/        评测 runner
├─ tests/               单元与 API 测试
└─ storage/             SQLite 数据库与原始材料（运行后生成）
```

## 当前范围与限制

- 本地版默认 SQLite；PostgreSQL 适配层与 Compose 已提供，但本机没有 Docker/PostgreSQL，未做真实数据库回归。
- 辖区规则库为**结构占位**，`cn_criminal` 标记 `needs_legal_review`，不含经法务审核的条文；法律输出不构成法律意见。
- 默认分析器仍以确定性规则为主；配置模型席位后 LLM 结果会参与 P5/P6/P7，但未做跨厂商质量评测。
- 阶段 7 的跨厂商消融评测、阶段 8 的视觉皮肤/TTS 尚未实现。
