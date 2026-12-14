import asyncio
import copy

import pytest

from app.services.llm.context_budget import (
    ContextBudgetConfig,
    ContextMessageValidationError,
    TRUNCATION_MARKER,
    estimate_messages_tokens,
    estimate_text_tokens,
    prepare_messages_for_budget,
)


def test_normal_prompt_passes_unmodified():
    msgs = [
        {"role": "system", "content": "Return JSON only."},
        {"role": "user", "content": "Destination: Goa\nDates: 2026-12-20 to 2026-12-24"},
    ]
    cfg = ContextBudgetConfig(
        default_context_window=4096,
        max_completion_tokens=500,
        safety_margin_tokens=200,
    )
    res = prepare_messages_for_budget(msgs, config=cfg)

    assert res.context_reduced is False
    assert res.overflowed is False
    assert res.reduction_reason is None
    assert res.omitted_content_categories == ()
    assert res.original_estimated_tokens == res.final_estimated_tokens
    assert res.to_messages() == msgs


def test_exact_budget_boundary_and_one_token_above_budget():
    sys_msg = {"role": "system", "content": "Sys."}
    user_msg = {"role": "user", "content": "Hello world"}
    msgs = [sys_msg, user_msg]
    exact_tokens = estimate_messages_tokens(msgs)

    # Exact budget boundary -> no reduction
    cfg_exact = ContextBudgetConfig(
        default_context_window=exact_tokens + 100,
        max_completion_tokens=50,
        safety_margin_tokens=50,
    )
    res_exact = prepare_messages_for_budget(msgs, config=cfg_exact)
    assert res_exact.available_input_budget == exact_tokens
    assert res_exact.context_reduced is False
    assert res_exact.overflowed is False

    # One token above budget (available = exact_tokens - 1) -> reduction/overflow triggered
    cfg_one_over = ContextBudgetConfig(
        default_context_window=exact_tokens + 99,
        max_completion_tokens=50,
        safety_margin_tokens=50,
    )
    res_over = prepare_messages_for_budget(
        [
            sys_msg,
            {"role": "user", "content": "Earlier turn"},
            {"role": "assistant", "content": "Earlier reply"},
            user_msg,
        ],
        config=cfg_one_over,
    )
    assert res_over.context_reduced is True
    assert res_over.overflowed is False
    assert res_over.final_estimated_tokens <= res_over.available_input_budget
    assert "conversation_history" in res_over.omitted_content_categories


def test_oversized_conversation_history_drops_oldest_first():
    msgs = [
        {"role": "system", "content": "Be concise."},
        {"role": "user", "content": "Oldest question " + ("alpha " * 80)},
        {"role": "assistant", "content": "Oldest answer " + ("beta " * 80)},
        {"role": "user", "content": "Recent follow-up about Goa beaches."},
    ]
    small_window = estimate_messages_tokens([msgs[0], msgs[-1]]) + 120
    cfg = ContextBudgetConfig(
        default_context_window=small_window,
        max_completion_tokens=50,
        safety_margin_tokens=50,
    )
    res = prepare_messages_for_budget(msgs, config=cfg)

    assert res.context_reduced is True
    assert res.overflowed is False
    assert "conversation_history" in res.omitted_content_categories
    out = res.to_messages()
    assert out[0]["content"] == "Be concise."
    assert out[-1]["content"] == "Recent follow-up about Goa beaches."
    assert len(out) < len(msgs)
    assert res.final_estimated_tokens <= res.available_input_budget


def test_oversized_optional_structured_context_and_essential_preservation():
    user_text = "\n".join(
        [
            "Destination: Jaipur",
            "Origin: Delhi",
            "Dates: 2026-12-20 to 2026-12-23 (4 days)",
            "Travelers: 2",
            "Must-visit places: Hawa Mahal, Amber Fort",
            "Forecast summary: " + ("Sunny 26C; " * 120),
            "Transport context: " + ("Flight option; " * 120),
        ]
    )
    msgs = [
        {"role": "system", "content": "Return JSON."},
        {"role": "user", "content": user_text},
    ]
    essential_only = "\n".join(user_text.splitlines()[:5])
    budget_needed = estimate_messages_tokens([msgs[0], {"role": "user", "content": essential_only}]) + 20
    cfg = ContextBudgetConfig(
        default_context_window=budget_needed + 100,
        max_completion_tokens=50,
        safety_margin_tokens=50,
    )
    res = prepare_messages_for_budget(msgs, config=cfg)

    assert res.context_reduced is True
    assert res.overflowed is False
    assert "optional_structured_context" in res.omitted_content_categories
    final_user = res.to_messages()[-1]["content"]
    assert "Destination: Jaipur" in final_user
    assert "Origin: Delhi" in final_user
    assert "Dates: 2026-12-20 to 2026-12-23 (4 days)" in final_user
    assert "Travelers: 2" in final_user
    assert "Must-visit places: Hawa Mahal, Amber Fort" in final_user
    assert "Forecast summary:" not in final_user


def test_user_tail_truncation_uses_marker_while_preserving_essential_details():
    user_text = (
        "Destination: Manali\n"
        "Dates: 2026-12-25 to 2026-12-28\n"
        + ("Please suggest scenic spots and cozy cafes along the river. " * 60)
    )
    msgs = [{"role": "system", "content": "JSON only."}, {"role": "user", "content": user_text}]
    cfg = ContextBudgetConfig(
        default_context_window=220,
        max_completion_tokens=50,
        safety_margin_tokens=20,
    )
    res = prepare_messages_for_budget(msgs, config=cfg)

    assert res.context_reduced is True
    assert res.overflowed is False
    assert "user_request_tail" in res.omitted_content_categories
    final_user = res.to_messages()[-1]["content"]
    assert "Destination: Manali" in final_user
    assert "Dates: 2026-12-25 to 2026-12-28" in final_user
    assert TRUNCATION_MARKER.strip() in final_user
    assert res.final_estimated_tokens <= res.available_input_budget


def test_oversized_protected_system_prompt_reports_overflow():
    msgs = [
        {"role": "system", "content": "CRITICAL RULE " * 200},
        {"role": "user", "content": "Destination: Goa"},
    ]
    cfg = ContextBudgetConfig(
        default_context_window=200,
        max_completion_tokens=50,
        safety_margin_tokens=50,
    )
    res = prepare_messages_for_budget(msgs, config=cfg)

    assert res.overflowed is True
    assert res.final_estimated_tokens > res.available_input_budget
    assert res.to_messages()[0]["content"] == msgs[0]["content"]


@pytest.mark.parametrize(
    "bad_messages",
    [
        [],
        "not a list",
        [{"role": "user"}],
        [{"role": "unknown_role", "content": "hi"}],
        [{"role": "user", "content": 123}],
        [{"role": "user", "content": "   "}],
    ],
)
def test_empty_and_malformed_messages_rejected(bad_messages):
    with pytest.raises(ContextMessageValidationError):
        prepare_messages_for_budget(bad_messages)  # type: ignore[arg-type]


def test_unicode_json_heavy_and_empty_string_estimation():
    assert estimate_text_tokens("") == 0
    unicode_text = "यात्रा योजना मुंबई → दिल्ली ₹15,000 ✈️🏨"
    json_text = '{"days":[{"day_number":1,"activities":["Red Fort","India Gate"]}]}'
    assert estimate_text_tokens(unicode_text) > 0
    assert estimate_text_tokens(json_text) >= len(json_text) // 4


def test_input_immutability():
    original = [
        {"role": "system", "content": "Rules"},
        {"role": "user", "content": "Old message " * 100},
        {"role": "user", "content": "Destination: Kochi\nLatest question"},
    ]
    snapshot = copy.deepcopy(original)
    cfg = ContextBudgetConfig(
        default_context_window=250,
        max_completion_tokens=50,
        safety_margin_tokens=50,
    )
    res = prepare_messages_for_budget(original, config=cfg)
    assert original == snapshot
    assert res.context_reduced is True


def test_concurrent_independent_requests():
    cfg = ContextBudgetConfig(
        default_context_window=300,
        max_completion_tokens=50,
        safety_margin_tokens=50,
    )
    small_msgs = [{"role": "user", "content": "Destination: Goa"}]
    large_msgs = [
        {"role": "system", "content": "JSON only."},
        {"role": "user", "content": "History " * 150},
        {"role": "user", "content": "Destination: Leh"},
    ]

    async def run_both():
        return await asyncio.gather(
            asyncio.to_thread(prepare_messages_for_budget, small_msgs, config=cfg),
            asyncio.to_thread(prepare_messages_for_budget, large_msgs, config=cfg),
        )

    r_small, r_large = asyncio.run(run_both())
    assert r_small.context_reduced is False
    assert r_small.to_messages()[-1]["content"] == "Destination: Goa"
    assert r_large.context_reduced is True
    assert r_large.to_messages()[-1]["content"] == "Destination: Leh"
