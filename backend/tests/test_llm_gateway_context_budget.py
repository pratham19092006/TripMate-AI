import asyncio
import copy
import json
from typing import Any, Dict, List

import httpx
import pytest

from app.services.llm.base import LLMContextOverflowError
from app.services.llm.context_budget import ContextBudgetConfig, estimate_messages_tokens
from app.services.llm.gateway import LLMGateway


def _parse_json_dict(raw: str) -> Dict[str, Any]:
    return json.loads(raw)


def _env_all_keys() -> Dict[str, str]:
    return {
        "OPENROUTER_API_KEY": "or_test_key",
        "GEMINI_API_KEY": "gem_test_key",
        "GROQ_API_KEY": "groq_test_key",
    }


def _ok_openai_transport(captured: List[Dict[str, Any]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append(body)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"ok": true}'}}]},
        )

    return httpx.MockTransport(handler)


def _ok_gemini_transport(captured: List[Dict[str, Any]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append(body)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": '{"ok": true, "via": "gemini"}'}]}}
                ]
            },
        )

    return httpx.MockTransport(handler)


def test_gateway_sends_normal_prompt_unchanged():
    captured: List[Dict[str, Any]] = []
    msgs = [
        {"role": "system", "content": "Return JSON only."},
        {"role": "user", "content": "Destination: Goa\nDates: 2026-12-20 to 2026-12-22"},
    ]
    gw = LLMGateway(
        transports={"openrouter": _ok_openai_transport(captured)},
        env_override={"OPENROUTER_API_KEY": "or_test_key"},
    )
    parsed, meta = asyncio.run(gw.complete_structured_json(msgs, _parse_json_dict))

    assert parsed == {"ok": True}
    assert meta.provider_id == "openrouter"
    assert meta.context_reduced is False
    assert meta.omitted_content_categories == []
    assert meta.original_estimated_tokens == meta.final_estimated_tokens
    assert captured[0]["messages"] == msgs


def test_gateway_reduces_oversized_prompt_and_preserves_original_messages():
    captured: List[Dict[str, Any]] = []
    msgs = [
        {"role": "system", "content": "Return JSON only."},
        {"role": "user", "content": "Old history turn " * 120},
        {"role": "assistant", "content": "Old reply " * 120},
        {"role": "user", "content": "Destination: Jaipur\nMust-visit places: Hawa Mahal"},
    ]
    snapshot = copy.deepcopy(msgs)
    min_needed = estimate_messages_tokens([msgs[0], msgs[-1]])
    cfg = ContextBudgetConfig(
        provider_context_windows={"openrouter": min_needed + 150},
        max_completion_tokens=50,
        safety_margin_tokens=50,
    )
    gw = LLMGateway(
        transports={"openrouter": _ok_openai_transport(captured)},
        env_override={"OPENROUTER_API_KEY": "or_test_key"},
        context_budget_config=cfg,
    )
    parsed, meta = asyncio.run(
        gw.complete_structured_json(msgs, _parse_json_dict, max_tokens=50)
    )

    assert parsed == {"ok": True}
    assert msgs == snapshot
    assert meta.context_reduced is True
    assert "conversation_history" in meta.omitted_content_categories
    assert meta.final_estimated_tokens is not None
    assert meta.available_input_budget is not None
    assert meta.final_estimated_tokens <= meta.available_input_budget
    assert captured[0]["messages"][-1]["content"] == msgs[-1]["content"]
    assert len(captured[0]["messages"]) < len(msgs)


def test_gateway_skips_overflowed_primary_and_falls_back_to_gemini():
    or_calls = 0
    gem_captured: List[Dict[str, Any]] = []

    def or_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal or_calls
        or_calls += 1
        return httpx.Response(500)

    msgs = [
        {"role": "system", "content": "CRITICAL SYSTEM SCHEMA " * 80},
        {"role": "user", "content": "Destination: Delhi"},
    ]
    cfg = ContextBudgetConfig(
        provider_context_windows={
            "openrouter": 200,
            "gemini": 50_000,
            "groq": 50_000,
        },
        max_completion_tokens=50,
        safety_margin_tokens=50,
    )
    gw = LLMGateway(
        transports={
            "openrouter": httpx.MockTransport(or_handler),
            "gemini": _ok_gemini_transport(gem_captured),
        },
        env_override=_env_all_keys(),
        context_budget_config=cfg,
    )
    parsed, meta = asyncio.run(
        gw.complete_structured_json(msgs, _parse_json_dict, max_tokens=50)
    )

    assert or_calls == 0
    assert parsed["via"] == "gemini"
    assert meta.provider_id == "gemini"
    assert meta.fallback_used is True
    assert meta.attempts[0].provider_id == "openrouter"
    assert meta.attempts[0].status == "skipped"
    assert meta.attempts[0].error_category == "context_overflow"
    assert meta.attempts[1].provider_id == "gemini"
    assert meta.attempts[1].status == "succeeded"


def test_upstream_context_length_error_not_retried_and_falls_back():
    or_calls = 0
    gem_captured: List[Dict[str, Any]] = []

    def or_context_err(_request: httpx.Request) -> httpx.Response:
        nonlocal or_calls
        or_calls += 1
        return httpx.Response(
            400,
            json={"error": {"message": "This model's maximum context length is exceeded (context_length_exceeded)."}},
        )

    gw = LLMGateway(
        transports={
            "openrouter": httpx.MockTransport(or_context_err),
            "gemini": _ok_gemini_transport(gem_captured),
        },
        env_override=_env_all_keys(),
    )
    parsed, meta = asyncio.run(
        gw.complete_structured_json(
            [{"role": "user", "content": "Destination: Goa"}],
            _parse_json_dict,
        )
    )

    assert or_calls == 1
    assert parsed["via"] == "gemini"
    assert meta.attempts[0].status == "failed"
    assert meta.attempts[0].error_category == "context_overflow"
    assert meta.attempts[1].status == "succeeded"


def test_all_providers_overflow_raises_controlled_error_without_http():
    calls = 0

    def fail_if_called(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200)

    cfg = ContextBudgetConfig(
        provider_context_windows={"openrouter": 150, "gemini": 150, "groq": 150},
        max_completion_tokens=50,
        safety_margin_tokens=50,
    )
    gw = LLMGateway(
        transports={
            "openrouter": httpx.MockTransport(fail_if_called),
            "gemini": httpx.MockTransport(fail_if_called),
            "groq": httpx.MockTransport(fail_if_called),
        },
        env_override=_env_all_keys(),
        context_budget_config=cfg,
    )

    with pytest.raises(LLMContextOverflowError) as exc_info:
        asyncio.run(
            gw.complete_structured_json(
                [
                    {"role": "system", "content": "Protected system prompt " * 100},
                    {"role": "user", "content": "Destination: Mumbai"},
                ],
                _parse_json_dict,
                max_tokens=50,
            )
        )
    assert calls == 0
    assert exc_info.value.category == "context_overflow"


def test_concurrent_gateway_requests_remain_isolated():
    captured_small: List[Dict[str, Any]] = []
    captured_large: List[Dict[str, Any]] = []

    small_msgs = [{"role": "user", "content": "Destination: Goa"}]
    large_msgs = [
        {"role": "system", "content": "JSON only."},
        {"role": "user", "content": "History " * 140},
        {"role": "user", "content": "Destination: Leh"},
    ]
    min_needed = estimate_messages_tokens([large_msgs[0], large_msgs[-1]])
    cfg = ContextBudgetConfig(
        provider_context_windows={"openrouter": min_needed + 150},
        max_completion_tokens=50,
        safety_margin_tokens=50,
    )

    gw_small = LLMGateway(
        transports={"openrouter": _ok_openai_transport(captured_small)},
        env_override={"OPENROUTER_API_KEY": "or_test_key"},
        context_budget_config=cfg,
    )
    gw_large = LLMGateway(
        transports={"openrouter": _ok_openai_transport(captured_large)},
        env_override={"OPENROUTER_API_KEY": "or_test_key"},
        context_budget_config=cfg,
    )

    async def run_concurrent():
        return await asyncio.gather(
            gw_small.complete_structured_json(small_msgs, _parse_json_dict, max_tokens=50),
            gw_large.complete_structured_json(large_msgs, _parse_json_dict, max_tokens=50),
        )

    (_, meta_small), (_, meta_large) = asyncio.run(run_concurrent())
    assert meta_small.context_reduced is False
    assert meta_large.context_reduced is True
    assert captured_small[0]["messages"] == small_msgs
    assert captured_large[0]["messages"][-1]["content"] == "Destination: Leh"
