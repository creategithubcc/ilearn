"""角色注册表（文档 4.1 的十二个角色：11 个执行角色 + book 编排者）。

懒加载 + 按上下文缓存，避免启动时把全部模块 import 一遍。
"""

from __future__ import annotations

from .base import Agent, AgentContext


_SPEC: dict[str, tuple[str, str, str]] = {
    # name: (模块, 类名, 唯一职责)
    "mainagent": ("mainagent", "MainAgent", "人机接口、模式路由、写 hint；不亲自研究"),
    "librarian": ("librarian", "LibrarianAgent", "解析、分块、去重、全文完整性检查；不解释内容"),
    "extractor": ("extractor", "ExtractorAgent", "从段落抽 claim + evidence；只写材料里真实出现的"),
    "cartographer": ("cartographer", "CartographerAgent", "聚类概念、建关系、识别路线与争议"),
    "critic": ("critic", "CriticAgent", "审计证据、找矛盾、复核评分；不写讲解"),
    "planner": ("planner", "PlannerAgent", "生成下一轮任务；不回答具体问题"),
    "tutor": ("tutor", "TutorAgent", "回答问题、讲解、类比；不规划路径"),
    "examiner": ("examiner", "ExaminerAgent", "出题、判分、更新掌握度；不讲解"),
    "interviewer": ("interviewer", "InterviewerAgent", "模拟面试提问与追问；不判分、不讲解"),
    "reporter": ("reporter", "ReporterAgent", "生成报告；只基于已有 claim，不新增结论"),
    "termchain": ("termchain", "TermChainAgent", "给定种子术语，挖掘前后向知识谱系，产出有向图"),
    # 编排者：不自己干活，把上面几个角色按六阶段串起来
    "book": ("book", "BookAgent", "上传一份资料后串联解析→抽结论→归纳概念→更新地图→造题库→面试素材"),
}

_CACHE: dict[tuple[int, str], Agent] = {}


def get_agent(name: str, ctx: AgentContext, cache: bool = True) -> Agent:
    """按上下文取角色实例。

    cache=False 用于「每请求临时 ctx」（例如用户自带 API 配置）：这种 ctx 一次性，
    缓存它既会让 _CACHE 无限增长，又可能把上一位用户的 client 复用到下一位身上。
    """
    key = (id(ctx), name)
    if cache:
        hit = _CACHE.get(key)
        if hit is not None:
            return hit
    if name not in _SPEC:
        raise KeyError(f"未知角色：{name}")
    module_name, class_name, _duty = _SPEC[name]
    import importlib

    mod = importlib.import_module(f".{module_name}", package=__package__)
    cls = getattr(mod, class_name)
    agent = cls(ctx)
    if cache:
        _CACHE[key] = agent
    return agent


def clear_cache() -> None:
    _CACHE.clear()
