"""LLM provider 抽象。

只依赖标准库（urllib），不装 openai / httpx。
兼容一切 OpenAI 协议的端点：OpenAI、DeepSeek、Moonshot、vLLM、Ollama、本地网关。

没配 key 时自动落到 EchoClient —— 返回结构化占位，全链路照样跑得通。
"""

from __future__ import annotations

import contextlib
import contextvars
import ipaddress
import json
import os
import random
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any, Callable
from urllib.parse import urlparse

from ..config import LLMConfig


class LLMError(RuntimeError):
    pass


class RateLimitError(LLMError):
    """网关限流（HTTP 429）：并发或频率超限，不是用户操作错误。

    单独成类是为了让 Web 层能给前端一个可识别的标记，弹出「稍后再试 /
    自行部署」的提示，而不是只显示一行红色报错。
    """

    code = 429


class BudgetExceeded(LLMError):
    """账号的累计模型字符预算已用完（见 web/__init__ 的 char_budget 熔断）。"""


# ---------------------------------------------------------------- 调用账本
# llm 层不依赖 Flask / ORM：归属由调用链用 ContextVar 绑定，落库函数由装配层注入。
# 只要走 OpenAICompatClient 的真实调用（含后台任务）都会记一笔，避免各端点漏记。
_USAGE_CONTEXT: contextvars.ContextVar[dict[str, str]] = contextvars.ContextVar(
    "ilearn_llm_usage_context", default={}
)
_USAGE_RECORDER: Callable[[dict[str, Any]], None] | None = None


def set_usage_context(**values: str) -> None:
    """绑定本次调用链的归属：user_id / profile / kind（端点路径或后台任务类型）。"""
    cur = dict(_USAGE_CONTEXT.get() or {})
    cur.update({k: str(v or "") for k, v in values.items()})
    _USAGE_CONTEXT.set(cur)


def bind_usage_recorder(fn: Callable[[dict[str, Any]], None] | None) -> None:
    """装配层注入写库函数；未注入时记账自动降级为 no-op。"""
    global _USAGE_RECORDER
    _USAGE_RECORDER = fn


def _is_background_call() -> bool:
    """当前调用链是否来自后台任务（runtime 把 kind 记成 "work/<任务>"）。"""
    return str((_USAGE_CONTEXT.get() or {}).get("kind") or "").startswith("work/")


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        value = int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        value = default
    return max(lo, min(value, hi))


# 后台任务的进程级并发闸门。建图会给每个主题开 6 路并发，多个主题同时跑
# 很容易击穿网关的并发上限（429 gateway_concurrency_limit）。
# 这里只约束后台任务：交互式对话/流式讲解不排队，用户不会被建图卡住。
# 默认 6：比原来的 3 快一倍，同时仍给前台和网关留出余量；
# 网关套餐更高时可用 ILEARN_LLM_WORK_CONCURRENCY 继续调大。
_WORK_CONCURRENCY = _env_int("ILEARN_LLM_WORK_CONCURRENCY", 6, 1, 32)
_WORK_SEM = threading.BoundedSemaphore(_WORK_CONCURRENCY)


@contextlib.contextmanager
def _work_slot() -> Iterator[None]:
    """后台调用先拿槽位；槽位满了就在这里等，而不是把请求打到 429。"""
    if not _is_background_call():
        yield
        return
    _WORK_SEM.acquire()
    try:
        yield
    finally:
        _WORK_SEM.release()


def _retry_delay(exc: urllib.error.HTTPError | None, attempt: int) -> float:
    """429/5xx 退避：优先听 Retry-After，否则按 2/4/8… 秒退避并加抖动。"""
    retry_after = ""
    try:
        retry_after = (exc.headers.get("Retry-After") if exc and exc.headers else "") or ""
    except Exception:  # noqa: BLE001 - 响应头异常不能影响重试
        retry_after = ""
    if retry_after.strip().isdigit():
        return float(min(int(retry_after.strip()), 60))
    return min(2.0 * (2**attempt) + random.uniform(0, 0.8), 30.0)


_USAGE_CHECKER: Callable[[str], str | None] | None = None


def bind_usage_checker(fn: Callable[[str], str | None] | None) -> None:
    """装配层注入「调用前预算检查」：入参 uid，超预算返回错误文案，否则 None。

    和记账一样放在装配层注入，llm 层不依赖 Flask / ORM。
    """
    global _USAGE_CHECKER
    _USAGE_CHECKER = fn


# 预算并发预留：调用前按 prompt 大小原子预留，调用结束按实际用量释放。
# 这是为了堵住「检查-记账」之间的并发窗口（8 路流同时通过检查再记账，会多倍超发）。
_BUDGET_RESERVER: Callable[[str, int], None] | None = None
_BUDGET_RELEASER: Callable[[str, int], None] | None = None


def bind_budget_reserver(
    reserve: Callable[[str, int], None] | None,
    release: Callable[[str, int], None] | None,
) -> None:
    global _BUDGET_RESERVER, _BUDGET_RELEASER
    _BUDGET_RESERVER = reserve
    _BUDGET_RELEASER = release


def _enforce_budget(prompt_chars: int = 0) -> None:
    """每次真实模型调用前预留并检查预算；超了抛 BudgetExceeded。

    prompt_chars 是本次 prompt 的估算大小，用于原子预留，避免多路并发在
    「检查通过但尚未记账」的窗口里一起越过 char_budget。
    """
    fn = _USAGE_CHECKER
    if fn is None:
        return
    uid = (_USAGE_CONTEXT.get() or {}).get("user_id") or ""
    if not uid:
        return
    if _BUDGET_RESERVER is not None:
        try:
            _BUDGET_RESERVER(uid, prompt_chars)
        except Exception:  # noqa: BLE001 - 预留失败不能挡住调用
            pass
    try:
        msg = fn(uid)
    except Exception:  # noqa: BLE001 - 检查失败不能挡住正常调用
        return
    if msg:
        # 超限：释放刚预留的量，再抛错
        if _BUDGET_RELEASER is not None:
            try:
                _BUDGET_RELEASER(uid, prompt_chars)
            except Exception:  # noqa: BLE001
                pass
        raise BudgetExceeded(msg)


def _record_usage(
    client: Any,
    *,
    prompt_chars: int,
    reply_chars: int,
    started: float,
    ok: bool,
) -> None:
    # 先释放并发预留（_enforce_budget 里按 prompt 大小预留的），再记账实际用量；
    # 预留与记账成对，避免预留量永远挂账、把用户预算提前耗尽。
    uid = (_USAGE_CONTEXT.get() or {}).get("user_id") or ""
    if _BUDGET_RELEASER is not None and uid:
        try:
            _BUDGET_RELEASER(uid, prompt_chars)
        except Exception:  # noqa: BLE001 - 释放失败不能挡住记账
            pass
    fn = _USAGE_RECORDER
    if fn is None:
        return
    ctx = _USAGE_CONTEXT.get() or {}
    cfg = getattr(client, "cfg", None)
    row = {
        "model": str(getattr(client, "model", "") or ""),
        "kind": ctx.get("kind") or "chat",
        "user_id": ctx.get("user_id") or "",
        "profile": ctx.get("profile") or "",
        "reasoning_effort": str(getattr(cfg, "reasoning_effort", "") or ""),
        "latency_ms": int((time.time() - started) * 1000),
        "prompt_chars": int(prompt_chars),
        "reply_chars": int(reply_chars),
        "ok": 1 if ok else 0,
    }
    try:
        fn(row)
    except Exception:  # noqa: BLE001 - 记账失败绝不能影响模型调用
        pass


def _allow_private_llm() -> bool:
    """自托管把模型放在内网时，显式设 ILEARN_ALLOW_PRIVATE_LLM=1 才放行。"""
    return os.environ.get("ILEARN_ALLOW_PRIVATE_LLM", "").strip().lower() in ("1", "true", "yes")


def is_public_base_url(base_url: str, *, resolve_dns: bool = True) -> bool:
    """外部可控的 LLM 端点必须指向公网：否则「自带 base_url」就是打内网的跳板。

    域名也解析一次再判，避免用 DNS 把 127.0.0.1 / 169.254.169.254 包起来。
    只做请求发起前的检查，不保证抵御恶意 DNS rebinding；需要内网端点时走上面的开关。
    """
    if _allow_private_llm():
        return True
    parsed = urlparse(base_url or "")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if parsed.scheme not in ("http", "https") or not host:
        return False
    if host in {"localhost", "metadata", "metadata.google.internal"} or host.endswith(
        (".localhost", ".local", ".internal")
    ):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        pass
    if not resolve_dns:
        # 保存配置等离线场景：字面 IP 已判完，域名无法离线断定时放行，
        # 避免 DNS 暂时故障把正常配置挡在门外；真正发请求时仍会完整校验
        return True
    try:
        addrs = [i[4][0] for i in socket.getaddrinfo(host, None)]
    except OSError:
        return False
    if not addrs:
        return False
    try:
        return all(ipaddress.ip_address(a).is_global for a in addrs)
    except ValueError:
        return False


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """LLM 端点的 30x 不能把请求带到内网/元数据地址。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_public_base_url(newurl):
            raise urllib.error.HTTPError(
                newurl, code, "LLM 端点重定向到了不允许的地址", headers, fp
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_LLM_OPENER = urllib.request.build_opener(_SafeRedirectHandler())


class LLMClient:
    name = "base"
    available = True

    def complete(
        self,
        user: str,
        system: str | None = None,
        *,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        raise NotImplementedError

    def stream(
        self,
        user: str,
        system: str | None = None,
        max_tokens: int | None = None,
        *,
        json_mode: bool = False,
        temperature: float | None = None,
    ) -> Iterator[str]:
        """逐段产出文本。不支持流式的实现可以整体吐出。"""
        yield self.complete(
            user,
            system,
            json_mode=json_mode,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        """多轮对话。messages 已是 [{"role": "system"|"user"|"assistant", "content": str}]。

        不支持多轮协议的实现兜底成单条：把历史拼进 user，system 单独留。
        """
        system = ""
        parts: list[str] = []
        for m in messages:
            role = m.get("role") or "user"
            text = m.get("content") or ""
            if role == "system":
                system = text
            else:
                parts.append(f"{role}: {text}")
        return self.complete(
            "\n".join(parts), system or None, temperature=temperature, max_tokens=max_tokens
        )

    def stream_chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Iterator[str]:
        yield self.chat(messages, temperature=temperature, max_tokens=max_tokens)

    def complete_json(
        self,
        user: str,
        system: str | None = None,
        default: Any = None,
        temperature: float | None = None,
    ) -> Any:
        raw = self.complete(user, system, json_mode=True, temperature=temperature)
        try:
            return json.loads(_strip_fence(raw))
        except (json.JSONDecodeError, TypeError):
            return default


def _add_effort(payload: dict, cfg: LLMConfig) -> None:
    """带上推理强度：把思考 token 压下来（默认 low）。

    推理型模型默认会输出大量 reasoning token，同一个问题实测 90 token 里 65 个
    是思考过程。设 low 后降到 25 个 —— 省的不只是钱，还有延迟。
    配置成 none/空 时不发送该参数（端点不认识它就会 400）。
    """
    effort = (getattr(cfg, "reasoning_effort", "") or "").strip().lower()
    if effort and effort not in ("none", "off", "default"):
        payload["reasoning_effort"] = effort


def _error_body(exc: urllib.error.HTTPError) -> str:
    """把网关的错误体带进异常文案，界面上才看得到「到底哪里不对」。"""
    try:
        raw = exc.read().decode("utf-8", errors="replace").strip()
    except Exception:  # noqa: BLE001
        return ""
    return f" {raw[:300]}" if raw else ""


def _strip_fence(text: str) -> str:
    """模型爱给 ```json ... ```，剥掉。"""
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1]
        if t.endswith("```"):
            t = t[: -3]
    return t.strip()


class EchoClient(LLMClient):
    """离线兜底：不发网络请求，返回可解析的占位结果。

    用途：没配 key / 演示 / 冒烟测试时，页面和闭环仍然能走完。
    """

    name = "echo"
    available = True

    def complete(
        self,
        user: str,
        system: str | None = None,
        *,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        if json_mode:
            return json.dumps(
                {
                    "answer": "[Echo] 未配置 LLM，这是占位回答。",
                    "claims": [],
                    "uncertainties": ["当前使用 EchoClient，没有真实模型输出"],
                    "follow_up_questions": [],
                    "_echo": True,
                },
                ensure_ascii=False,
            )
        return (
            "[Echo] 未配置 LLM（provider=echo）。\n\n"
            "你的问题：\n"
            f"{user[:500]}\n\n"
            "在系统设置里填上 base_url / api_key / model 即可切换为真实模型。"
        )

    def stream(
        self,
        user: str,
        system: str | None = None,
        max_tokens: int | None = None,
        *,
        json_mode: bool = False,
        temperature: float | None = None,
    ) -> Iterator[str]:
        for chunk in ("[Echo] ", "未配置 LLM，", "这是占位回答。"):
            yield chunk


class OpenAICompatClient(LLMClient):
    """OpenAI 协议 /chat/completions，支持 SSE 流式。"""

    name = "openai"

    def __init__(self, cfg: LLMConfig) -> None:
        self.cfg = cfg
        self.base_url = cfg.base_url.rstrip("/")
        self.model = cfg.model

    @property
    def available(self) -> bool:
        return bool(self.cfg.api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.cfg.api_key}",
        }

    def _body(
        self,
        user: str,
        system: str | None,
        stream: bool,
        json_mode: bool,
        temperature: float | None,
        max_tokens: int | None,
    ) -> bytes:
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "temperature": self.cfg.temperature if temperature is None else temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if max_tokens:
            payload["max_tokens"] = max_tokens
        _add_effort(payload, self.cfg)
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def _request(self, body: bytes, stream: bool):
        # 请求发起前再校验一次 base_url：解析 header 时的校验与真正建立连接之间
        # 存在 DNS rebinding 时间窗，这里重新解析一次，把内网/元数据地址挡在
        # 出站之前（仍不承诺抵御任意时刻的恶意 rebinding，见 is_public_base_url）。
        if not is_public_base_url(self.base_url):
            raise LLMError("LLM base_url 指向了不允许的内网地址")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers=self._headers(),
            method="POST",
        )
        attempts = max(1, self.cfg.max_retries + 1)
        last: Exception | None = None
        for attempt in range(attempts):
            try:
                return _LLM_OPENER.open(req, timeout=self.cfg.timeout)
            except urllib.error.HTTPError as exc:
                # HTTPError 是 URLError 的子类，必须放在前面接。
                # 429 是并发/限流，等一等再试；5xx 也值得重试；其它 4xx
                # （key 错、模型名错）重试多少次都一样，直接报错。
                last = exc
                if exc.code != 429 and not (500 <= exc.code < 600):
                    raise LLMError(
                        f"LLM 请求失败：HTTP {exc.code} {_error_body(exc)}"
                    ) from exc
                if attempt + 1 < attempts:
                    time.sleep(_retry_delay(exc, attempt))
            except (urllib.error.URLError, TimeoutError) as exc:  # noqa: PERF203
                last = exc
                if attempt + 1 < attempts:
                    time.sleep(_retry_delay(None, attempt))
        if isinstance(last, urllib.error.HTTPError) and last.code == 429:
            raise RateLimitError(f"模型服务繁忙（HTTP 429 限流）：{_error_body(last)}")
        raise LLMError(f"LLM 请求失败：{last}")

    def complete(
        self,
        user: str,
        system: str | None = None,
        *,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        if not self.available:
            raise LLMError("未配置 api_key")
        prompt_chars = len(user or "") + len(system or "")
        _enforce_budget(prompt_chars)
        started = time.time()
        body = self._body(user, system, False, json_mode, temperature, max_tokens)
        try:
            with _work_slot():
                started = time.time()  # 排队等待不算进模型延迟
                with self._request(body, stream=False) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError) as exc:
            _record_usage(self, prompt_chars=prompt_chars, reply_chars=0,
                          started=started, ok=False)
            raise LLMError(f"响应格式异常：{str(data)[:300]}") from exc
        except Exception:
            _record_usage(self, prompt_chars=prompt_chars, reply_chars=0,
                          started=started, ok=False)
            raise
        _record_usage(self, prompt_chars=prompt_chars, reply_chars=len(text),
                      started=started, ok=True)
        return text

    def stream(
        self,
        user: str,
        system: str | None = None,
        max_tokens: int | None = None,
        *,
        json_mode: bool = False,
        temperature: float | None = None,
    ) -> Iterator[str]:
        if not self.available:
            raise LLMError("未配置 api_key")
        prompt_chars = len(user or "") + len(system or "")
        _enforce_budget(prompt_chars)
        started = time.time()
        reply_chars = 0
        ok = True
        body = self._body(user, system, True, json_mode, temperature, max_tokens)
        try:
            with _work_slot():
                started = time.time()  # 排队等待不算进模型延迟
                with self._request(body, stream=True) as resp:
                    for raw in resp:
                        line = raw.decode("utf-8", errors="replace").strip()
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if payload in ("[DONE]", "DONE"):
                            break
                        try:
                            delta = json.loads(payload)["choices"][0]["delta"]
                        except (json.JSONDecodeError, KeyError, IndexError):
                            continue
                        piece = delta.get("content")
                        if piece:
                            reply_chars += len(piece)
                            yield piece
        except GeneratorExit:
            ok = False  # 客户端断开：只记账清理，绝不在 finally 里 yield
            raise
        except Exception:
            ok = False
            raise
        finally:
            _record_usage(self, prompt_chars=prompt_chars, reply_chars=reply_chars,
                          started=started, ok=ok)

    def _body_chat(
        self,
        messages: list[dict[str, str]],
        stream: bool,
        temperature: float | None,
        max_tokens: int | None,
    ) -> bytes:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "temperature": self.cfg.temperature if temperature is None else temperature,
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens
        _add_effort(payload, self.cfg)
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        """真正的多轮：messages 原样发给 /chat/completions。"""
        if not self.available:
            raise LLMError("未配置 api_key")
        prompt_chars = sum(len(m.get("content") or "") for m in messages)
        _enforce_budget(prompt_chars)
        started = time.time()
        body = self._body_chat(messages, False, temperature, max_tokens)
        try:
            with _work_slot():
                started = time.time()  # 排队等待不算进模型延迟
                with self._request(body, stream=False) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError) as exc:
            _record_usage(self, prompt_chars=prompt_chars, reply_chars=0,
                          started=started, ok=False)
            raise LLMError(f"响应格式异常：{str(data)[:300]}") from exc
        except Exception:
            _record_usage(self, prompt_chars=prompt_chars, reply_chars=0,
                          started=started, ok=False)
            raise
        _record_usage(self, prompt_chars=prompt_chars, reply_chars=len(text),
                      started=started, ok=True)
        return text

    def stream_chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Iterator[str]:
        if not self.available:
            raise LLMError("未配置 api_key")
        prompt_chars = sum(len(m.get("content") or "") for m in messages)
        _enforce_budget(prompt_chars)
        started = time.time()
        reply_chars = 0
        ok = True
        body = self._body_chat(messages, True, temperature, max_tokens)
        try:
            with _work_slot():
                started = time.time()  # 排队等待不算进模型延迟
                with self._request(body, stream=True) as resp:
                    for raw in resp:
                        line = raw.decode("utf-8", errors="replace").strip()
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if payload in ("[DONE]", "DONE"):
                            break
                        try:
                            delta = json.loads(payload)["choices"][0]["delta"]
                        except (json.JSONDecodeError, KeyError, IndexError):
                            continue
                        piece = delta.get("content")
                        if piece:
                            reply_chars += len(piece)
                            yield piece
        except GeneratorExit:
            ok = False
            raise
        except Exception:
            ok = False
            raise
        finally:
            _record_usage(self, prompt_chars=prompt_chars, reply_chars=reply_chars,
                          started=started, ok=ok)


def build_llm(cfg: LLMConfig) -> LLMClient:
    """按配置选 provider；配了 key 才走真实模型，否则 Echo。"""
    if cfg.provider == "openai" and cfg.api_key:
        return OpenAICompatClient(cfg)
    if cfg.provider == "openai" and not cfg.api_key:
        return EchoClient()
    return EchoClient()
