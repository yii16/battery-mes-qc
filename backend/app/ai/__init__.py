"""AI 质量简报子包：与数据库无关的纯逻辑。

分层约定（与设计文档 §4 一致）：
- 采集 SQL 在 app/services/quality_analysis_service.py（只读 Vastbase / MongoDB）；
- 编排、缓存、限流与落库在 app/services/ai_brief_service.py；
- 本包只做纯计算与文本处理，便于用 unittest 直接覆盖：
  analysis.py        诊断算法（显著性、趋势、相关性、严重度、发现编号）
  prompts.py         系统提示词、上下文布局、提示词版本
  suggest_library.py 建议动作库（提示词与规则版降级共用）
  llm_client.py      OpenAI 兼容协议客户端、配置自检
  validator.py       LLM 输出校验（结构、引用完整性、数字溯源、内容安全）
  fallback.py        规则版简报（LLM 不可用时的降级输出）
"""
