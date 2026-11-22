"""tutor —— 回答问题、讲解、类比。

硬规则：不规划路径（那是 planner 的活）。
三种模式显式切换，不靠模型猜：快问 / 深讲 / 出题（文档 7.3）。

小黄鸭不是独立角色，是 tutor 的一个"只问不答"模式。
"""

from __future__ import annotations

from typing import Any

from ..llm import prompts
from ..retrieval import hybrid
from .base import Agent

MODE_PROMPT = {
    "quick": "P4_quick",
    "deep": "P3_deep",
    "quiz": "P4_quick",
    "strict": "P3_strict",  # 学习舱：只输出资料内容或一步推断
}

# E0 降级：学习舱选了严格模式，但当前主题一份资料都没有 ——
# 此时拒绝回答（"资料里没有"）等于把刚建好主题的用户关在门外。
# 按设计文档 7.9 的状态表：没有资料就先用模型知识讲，标 E0。
E0_PROMPT = {
    "quick": "P4_e0_quick",
    "deep": "P3_e0",
}

# 通用对话（/chat）用的系统提示：正常大模型对话，不使用资料、不套引用约束。
# 快问 / 深讲是两种不同的回答模式，必须在这里就分开 —— 否则 mode 只是存了个字段，
# 两个模式输出长度一样，用户看不出区别（这正是之前"快问不快"的根因）。
GENERAL_SYSTEM = (
    "你是一个通用的 AI 助手，和正常的大模型对话一样与我交流。"
    "可以回答各类问题、写作、分析、写代码、解释概念，使用你自己的知识即可。"
    "回答要清晰、直接、有条理；不确定的地方如实说明，不要编造事实。"
)

GENERAL_QUICK_SYSTEM = (
    "你是快问快答模式的助手。硬约束（无论用户问什么、无论问题本身要求多复杂）："
    "全部回答不超过 3 句、总共不超过 120 字；第一句直接给结论；"
    "不铺垫、不复述问题、不列大纲、不写\"首先/其次/总之\"；不要用长列表。"
    "即使用户要求\"讲一下某术语\"，也只给 3 句精华版，"
    "结尾可以补一句\"要展开讲可以说『展开』\"。"
)

# 四档自报 → 学习舱的讲法。没有这段，四档就只是个标签：0 和 1 讲出来的东西
# 一模一样，用户等于白报。（文档 6.2 的"补丁 / primer / 深讲 / 直接检验"）
SELF_STATE_STYLE = {
    0: (
        "\n\n【讲法：补丁】对方自报「没听过」这个词，这次是给他补前置缺口，不是开一门课。"
        "要求：第一句先说他为什么需要知道它（解决什么问题）；"
        "然后只给最小可用版本——一句直觉定义 + 一个日常类比 + 一个具体例子；"
        "不展开推导、不铺开多个流派、不讲应用边界。"
        "全文控制在 350 字以内，结尾只问一句「到这儿能跟上吗」，不要一口气讲完。"
    ),
    1: (
        "\n\n【讲法：primer】对方自报「听过，但讲不清」，说明有印象但没有骨架。"
        "要求：先用九十秒能读完的一小段给直觉（它到底是什么、平时容易被当成什么）；"
        "再给正式定义和一条最小机制链（A 导致 B，B 决定 C）；"
        "最后点明最容易混淆的那个邻近概念，以及一句话区别。"
        "不要从头科普背景，也不要展开长推导。"
    ),
    2: (
        "\n\n【讲法：深讲】对方自报「能讲清」，基础定义不用再解释。"
        "要求：直接进机制、边界和反例——讲清「为什么会这样」「什么条件下不成立」；"
        "给一个能检验是否真懂的小问题，不要替他回答。"
    ),
    3: (
        "\n\n【讲法：直接检验】对方自报「能应用」，不要再讲课。"
        "如果【前文】里已经有他对案例的回答，就按「对在哪、漏了哪、错在哪」点评，并给出更优判断；"
        "否则直接给一道有真实决策点的案例题（背景 + 两个可选方案 + 让他说明理由），"
        "只说清「一句话回答你选哪个、为什么」，不给答案，也不提示思路。"
    ),
}

GENERAL_DEEP_SYSTEM = (
    "你是深讲模式的导师。回答用 Markdown 排版，结构固定：\n"
    "## 一句话结论\n"
    "## 机制\n（为什么会这样，用 - 列表分点）\n"
    "## 关键证据或数字\n"
    "## 边界与反例\n（什么情况下不成立）\n"
    "## 类比\n（必要时）\n"
    "## 检验理解\n（结尾留一个小问题）\n"
    "排版要求：小标题用 ## ；要点一律用 - 列表，不要写成长段落；"
    "关键术语用 **加粗**；公式、参数名、代码用 `code`。"
    "不确定的地方如实说明，不要编造事实；不写\"综上所述\"这类空话。"
)


class TutorAgent(Agent):
    name = "tutor"
    display = "导师"
    duty = "回答问题、讲解、类比；不规划路径"

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.answer(
            question=payload.get("question", ""),
            topic_id=payload.get("topic_id"),
            mode=payload.get("mode", "deep"),
            background=payload.get("background", ""),
        )

    def build_prompt(
        self,
        question: str,
        topic_id: str | None = None,
        mode: str = "deep",
        background: str = "",
        history: list[dict[str, str]] | None = None,
        strict: bool = False,
    ) -> dict[str, Any]:
        """检索 + 构建提示词。answer() 走一次性 complete，流式端点拿 prompt 自己 stream。

        strict=True（学习舱）：只用 P3_strict + 严格尾巴，回答被限制在资料内，
        资料没有就明确说"资料里没有"，禁止引入资料外知识。

        history 是 [{"role": "user"|"assistant", "content": str}] 的最近若干轮，
        拼在问题前面作为「对话历史」。模型层面仍是单条 user message，
        但语义上能接上前文——这样不用改 prompt 模板也能多轮。
        """
        asked = question
        if history:
            lines = []
            for m in history[-8:]:
                who = "用户" if m.get("role") == "user" else "导师"
                text = (m.get("content") or "").strip()
                if text:
                    lines.append(f"{who}：{text[:600]}")
            if lines:
                asked = "【前文】\n" + "\n".join(lines) + "\n\n【本轮问题】\n" + question

        with self.session() as s:
            # 检索限定当前主题：别的主题的资料不许混进来当证据
            hits = hybrid.search(s, question, topic_id=topic_id, limit=8)
            id_map = {f"S{i + 1}": h["passage_id"] for i, h in enumerate(hits)}
            context = "\n\n".join(
                f"[{sid}] ({h['locator']}) {h['text'][:900]}" for sid, h in zip(id_map, hits)
            ) or "（资料库为空或没检索到内容）"

            if strict and not hits:
                # E0 降级：主题还没资料，用模型知识讲并标注，别让新用户吃闭门羹
                tmpl = E0_PROMPT.get(mode, "P3_e0")
                prompt = prompts.build(
                    tmpl,
                    question=asked,
                    background=background or "未填写",
                )
                uncertainties = [
                    "本主题还没有资料，本次回答基于模型通用知识（E0）。",
                    "想有据可依：去「资料库」上传 .txt / .md 资料，之后回答会自动切换为资料引用模式。",
                ]
            elif strict:
                tmpl = "P4_strict_quick" if mode == "quick" else "P3_strict"
                prompt = prompts.build(
                    tmpl,
                    question=asked,
                    context=context,
                    background=background or "未填写",
                    tail=prompts.TAIL_STRICT,
                )
                uncertainties = []
            else:
                tmpl = MODE_PROMPT.get(mode, "P3_deep")
                prompt = prompts.build(
                    tmpl,
                    question=asked,
                    context=context,
                    background=background or "未填写",
                )
                uncertainties = (
                    ["资料库为空，结论来自模型先验（E0）"] if not hits else []
                )

        claims = [
            {
                "text": h["text"][:200],
                "citations": [h["passage_id"]],
                "confidence": "observed",
                "tag": sid,
                "source_id": h["source_id"],
                "locator": h["locator"],
                "score": h["score"],
            }
            for sid, h in zip(id_map, hits)
        ]
        return {
            "prompt": prompt,
            "claims": claims,
            "citation_map": id_map,
            "uncertainties": uncertainties,
        }

    def general_messages(
        self,
        question: str,
        history: list[dict[str, str]] | None = None,
        mode: str = "deep",
    ) -> list[dict[str, str]]:
        """通用对话的 messages（/chat 用）：system + 多轮历史 + 本轮问题。

        这里不走检索、不注入资料、不加引用约束——就是正常大模型对话，
        历史以真实 user/assistant 角色传入，所以能记住很长的上下文。
        mode 决定 system 提示：quick 限 3 句 120 字，deep 走结构化深讲。
        """
        system = {
            "quick": GENERAL_QUICK_SYSTEM,
            "deep": GENERAL_DEEP_SYSTEM,
        }.get(mode, GENERAL_SYSTEM)
        msgs: list[dict[str, str]] = [{"role": "system", "content": system}]
        for m in history or []:
            role = m.get("role")
            text = (m.get("content") or "").strip()
            if role in ("user", "assistant") and text:
                msgs.append({"role": role, "content": text})
        msgs.append({"role": "user", "content": question})
        return msgs

    def answer_general(
        self,
        question: str,
        history: list[dict[str, str]] | None = None,
        mode: str = "deep",
    ) -> str:
        """通用对话的一次性回答（非流式）。"""
        llm = self.require_llm()
        return llm.chat(self.general_messages(question, history, mode))

    def _material_context(self, question: str, topic_id: str, limit: int = 6) -> str:
        """检索本主题资料里与提问相关的原文，拼成能直接塞进 prompt 的片段。

        没有资料或检索失败就返回空串 —— 学习舱退回到模型自身知识，不能因为检索挂了就答不上话。
        """
        try:
            with self.session() as s:
                hits = hybrid.search(s, question, topic_id=topic_id, limit=limit)
        except Exception:  # noqa: BLE001
            return ""
        if not hits:
            return ""
        return "\n\n".join(
            f"[S{i}] ({h.get('locator') or ''}) {h.get('text', '')[:900]}"
            for i, h in enumerate(hits, start=1)
        )

    def study_messages(
        self,
        question: str,
        history: list[dict[str, str]] | None = None,
        mode: str = "deep",
        topic_name: str = "",
        topic_id: str | None = None,
        self_state: int | None = None,
    ) -> list[dict[str, str]]:
        """学习舱的 messages。

        传了 topic_id 就带上资料库里的相关原文：之前这里完全不检索，导致"上传了资料"
        对学习舱的回答毫无影响 —— 那条断了很久的线在这里接回来。
        主题名只作为上下文注入，让回答始终围绕当前学习对象。

        self_state 是当前术语的自报档位（0-3）。给了就换讲法，
        让「没听过 / 听过讲不清 / 能讲清 / 能应用」真的讲出四样东西。
        """
        system = {
            "quick": GENERAL_QUICK_SYSTEM,
            "deep": GENERAL_DEEP_SYSTEM,
        }.get(mode, GENERAL_SYSTEM)
        if topic_name:
            system += (
                f"\n当前学习主题是「{topic_name}」。回答围绕这个主题展开；"
                "对方是正在系统学习这个领域的人，遇到专业术语要顺手解释清楚。"
            )
        if self_state in SELF_STATE_STYLE:
            system += SELF_STATE_STYLE[int(self_state)]
        if topic_id:
            material = self._material_context(question, topic_id)
            if material:
                system += (
                    "\n\n下面是资料库里与这次提问相关的原文（优先依据它回答，引用处标 [S1] 这样的编号；"
                    "资料没覆盖到的部分再用你自己的知识补充，并说明那是你的补充）：\n" + material
                )
        msgs: list[dict[str, str]] = [{"role": "system", "content": system}]
        for m in history or []:
            role = m.get("role")
            text = (m.get("content") or "").strip()
            if role in ("user", "assistant") and text:
                msgs.append({"role": role, "content": text})
        msgs.append({"role": "user", "content": question})
        return msgs

    def answer(
        self,
        question: str,
        topic_id: str | None = None,
        mode: str = "deep",
        background: str = "",
        history: list[dict[str, str]] | None = None,
        strict: bool = False,
    ) -> dict[str, Any]:
        """同步回答，供 /api/chat 直接调用（对话不走后台队列）。

        strict=True 时走严格资料问答（学习舱），答案被限制在资料内。
        """
        if not question.strip():
            return {"ok": False, "error": "问题为空"}
        llm = self.require_llm()
        built = self.build_prompt(question, topic_id, mode, background, history, strict=strict)
        answer = llm.complete(built["prompt"])
        self.log(f"{mode} 回答 · 命中 {len(built['claims'])} 段", topic_id=topic_id)
        return {
            "ok": True,
            "mode": mode,
            "answer": answer,
            "claims": built["claims"],
            "citation_map": built["citation_map"],
            "uncertainties": built["uncertainties"],
            "follow_up_questions": [],
        }

    def teachback(self, concept: str, answer: str, context: str = "") -> dict[str, Any]:
        """复述批改（P6）：对的 / 漏的 / 错的 + 一个追问。"""
        llm = self.require_llm()
        prompt = prompts.build(
            "P6_teachback",
            concept=concept,
            answer=answer,
        )
        return {
            "ok": True,
            "feedback": llm.complete(prompt),
            "concept": concept,
        }
