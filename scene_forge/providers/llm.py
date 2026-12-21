"""LLM access: Ollama (local) or any OpenAI-compatible chat endpoint (cloud).

The planner asks for JSON; both providers can drift, so parsing is defensive and
always falls back to a deterministic heuristic instead of failing the pipeline.
"""
from __future__ import annotations

import json
import re
from typing import Any

import requests

MAX_TOKENS = 4096


class LLMError(RuntimeError):
    pass


def _strip_json(text: str) -> str:
    text = (text or "").strip()
    # Strip <think>...</think> reasoning blocks emitted by thinking models
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I).strip()
    text = re.sub(r"^\x60{3}(?:json)?\s*", "", text)
    text = re.sub(r"\s*\x60{3}$", "", text)
    obj_s, obj_e = text.find("{"), text.rfind("}")
    arr_s, arr_e = text.find("["), text.rfind("]")
    # Pick whichever outermost JSON structure begins first (preserves top-level arrays)
    candidates = []
    if obj_s >= 0 and obj_e > obj_s:
        candidates.append((obj_s, obj_e))
    if arr_s >= 0 and arr_e > arr_s:
        candidates.append((arr_s, arr_e))
    if candidates:
        s, e = min(candidates, key=lambda pair: pair[0])
        return text[s : e + 1]
    return text


def parse_json(text: str) -> Any:
    raw = _strip_json(text)
    try:
        return json.loads(raw)
    except Exception:
        fixed = re.sub(r",\s*([}\]])", r"\1", raw)
        return json.loads(fixed)


class LLMClient:
    def __init__(self, settings: dict, provider: str, model: str = ""):
        self.settings = settings
        self.provider = (provider or "ollama").lower()
        self.model = model or ""
        self.last_error = ""

    def _ollama(self, messages: list[dict], json_mode: bool) -> str:
        url = (self.settings["env"].get("ollama_url") or "").rstrip("/")
        if not url:
            raise LLMError("未配置 Ollama 地址")
        model = self.model or self.settings["providers"].get("ollama", {}).get("model") or "qwen3-4b-nothink:latest"
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "keep_alive": 0,
            "options": {"temperature": 0.65, "num_predict": MAX_TOKENS},
        }
        if json_mode:
            payload["format"] = "json"
        r = requests.post(url + "/api/chat", json=payload, timeout=240)
        r.raise_for_status()
        data = r.json()
        return (data.get("message") or {}).get("content", "")

    def _chat_cfg(self) -> dict:
        key = "vision" if self.provider == "vision" else "openai_chat"
        return self.settings["providers"].get(key, {})

    def _openai(self, messages: list[dict], json_mode: bool) -> str:
        cfg = self._chat_cfg()
        base = (cfg.get("base_url") or "").rstrip("/")
        key = cfg.get("api_key") or ""
        if not base:
            raise LLMError("未配置云端对话 API 地址")
        model = self.model or cfg.get("model") or "gpt-4o-mini"
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = "Bearer " + key
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": 0.65,
            "max_tokens": MAX_TOKENS,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        r = requests.post(base + "/chat/completions", json=body, headers=headers, timeout=240)
        if r.status_code == 400 and json_mode:
            body.pop("response_format", None)
            r = requests.post(base + "/chat/completions", json=body, headers=headers, timeout=240)
        if r.status_code >= 400:
            raise LLMError(f"云端对话接口返回 {r.status_code}: {r.text[:200]}")
        data = r.json()
        msg = (data["choices"][0].get("message") or {})
        return msg.get("content") or msg.get("reasoning_content") or ""

    def chat(self, system: str, user: str, json_mode: bool = True) -> str:
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        try:
            if self.provider in ("openai_chat", "vision"):
                return self._openai(messages, json_mode)
            return self._ollama(messages, json_mode)
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)[:300]
            raise LLMError(self.last_error) from exc

    def ask_json(self, system: str, user: str) -> Any:
        text = self.chat(system, user, json_mode=True)
        return parse_json(text)

    @property
    def name(self) -> str:
        return f"{self.provider}:{self.model or '-'}"


def make_client(settings: dict, step_cfg: dict) -> LLMClient:
    provider = str((step_cfg or {}).get("provider") or "ollama").lower()
    if provider in ("none", "external", "heuristic"):
        raise LLMError("当前规划器设为不使用内置大模型（" + provider + "）")
    if provider in ("openai_chat", "vision"):
        return LLMClient(settings, provider, step_cfg.get("model") or "")
    return LLMClient(settings, "ollama", step_cfg.get("model") or "")


def llm_ready(settings: dict, provider: str) -> tuple[bool, str]:
    prov = str(provider or "").lower()
    if prov in ("none", "external", "heuristic"):
        return True, ""
    if prov in ("openai_chat", "vision"):
        cfg = settings["providers"].get(prov, {})
        base = (cfg.get("base_url") or "").strip()
        if not base:
            return False, "云端对话 API 地址为空"
        is_local = any(h in base.lower() for h in ("127.0.0.1", "localhost", "0.0.0.0"))
        if not is_local and not (cfg.get("api_key") or "").strip():
            return False, "云端对话 API Key 为空"
        return True, ""
    url = (settings["env"].get("ollama_url") or "").rstrip("/")
    if not url:
        return False, "Ollama 地址为空"
    try:
        requests.get(url + "/api/tags", timeout=2.5).raise_for_status()
        return True, ""
    except Exception:
        return False, "Ollama 未响应"
