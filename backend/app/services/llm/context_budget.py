"""Deterministic context-window budget estimation and priority-based prompt reduction.

Note on token estimation:
    Because no provider-native tokenizer (such as tiktoken or SentencePiece) is
    installed in this environment, token counts are computed using a conservative,
    deterministic heuristic (`max(ceil(chars / 3.2), ceil(words * 1.35))` plus
    per-message framing overhead). This is an *estimate*, not an exact provider
    tokenizer count, and must always be paired with a configurable safety margin.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from pydantic import BaseModel, ConfigDict, Field

MESSAGE_FRAMING_TOKENS = 4
REPLY_PRIMING_TOKENS = 3
ALLOWED_MESSAGE_ROLES = frozenset({"system", "user", "assistant", "developer"})
TRUNCATION_MARKER = "\n[... truncated for context budget]"

_ESSENTIAL_LINE_PREFIXES: Tuple[str, ...] = (
    "[essential]",
    "destination:",
    "origin:",
    "source:",
    "dates:",
    "departure:",
    "return:",
    "duration:",
    "travelers:",
    "currency:",
    "user target budget:",
    "budget:",
    "must-visit",
    "transport:",
    "travel preferences:",
)

_OPTIONAL_CONTEXT_PREFIXES: Tuple[str, ...] = (
    "[optional]",
    "forecast summary:",
    "suggested accommodation base:",
    "transport context:",
    "unconverted quotes",
    "notes:",
    "context:",
)


class ContextMessageValidationError(ValueError):
    """Raised when caller-supplied LLM messages fail structural or type validation."""


class ContextBudgetConfig(BaseModel):
    """Immutable configuration for per-provider LLM context budgeting."""

    model_config = ConfigDict(frozen=True)

    safety_margin_tokens: int = Field(default=512, ge=0)
    max_input_tokens_cap: Optional[int] = Field(default=None, ge=1)
    provider_context_windows: Dict[str, int] = Field(
        default_factory=lambda: {
            "openrouter": 131_072,
            "gemini": 1_048_576,
            "groq": 131_072,
        }
    )
    default_context_window: int = Field(default=32_768, ge=1)
    max_completion_tokens: int = Field(default=1200, ge=0)

    def get_available_input_budget(
        self,
        provider_id: Optional[str] = None,
        *,
        completion_tokens: Optional[int] = None,
    ) -> int:
        """Compute available input-token budget after completion and safety reservations."""
        key = (provider_id or "").strip().lower()
        window = self.provider_context_windows.get(key, self.default_context_window)
        effective_window = (
            min(window, self.max_input_tokens_cap)
            if self.max_input_tokens_cap is not None
            else window
        )
        reserved_completion = (
            self.max_completion_tokens
            if completion_tokens is None
            else max(0, int(completion_tokens))
        )
        return max(0, effective_window - reserved_completion - self.safety_margin_tokens)


@dataclass(frozen=True)
class ContextBudgetResult:
    """Immutable result of context-budget evaluation and optional priority reduction."""

    messages: Tuple[Dict[str, str], ...]
    original_estimated_tokens: int
    final_estimated_tokens: int
    available_input_budget: int
    context_reduced: bool
    overflowed: bool
    reduction_reason: Optional[str]
    omitted_content_categories: Tuple[str, ...]

    def to_messages(self) -> List[Dict[str, str]]:
        """Return a fresh mutable list of copied message dicts for provider submission."""
        return [dict(m) for m in self.messages]


def estimate_text_tokens(text: str) -> int:
    """Conservative deterministic token estimate for arbitrary text.

    This is a heuristic estimate (not an exact provider tokenizer count) that
    takes the maximum of character-density (`len / 3.2`) and word-density
    (`words * 1.35`) estimates so dense JSON, Unicode, and URLs are not
    under-counted.
    """
    if not text:
        return 0
    char_est = math.ceil(len(text) / 3.2)
    word_est = math.ceil(len(text.split()) * 1.35)
    return max(char_est, word_est)


def estimate_message_tokens(message: Mapping[str, Any]) -> int:
    """Estimate tokens for a single chat message including role/framing overhead."""
    content = str(message.get("content", ""))
    return MESSAGE_FRAMING_TOKENS + estimate_text_tokens(content)


def estimate_messages_tokens(messages: Sequence[Mapping[str, Any]]) -> int:
    """Estimate total input tokens across an ordered message sequence."""
    if not messages:
        return 0
    return sum(estimate_message_tokens(m) for m in messages) + REPLY_PRIMING_TOKENS


def validate_and_copy_messages(messages: Any) -> List[Dict[str, str]]:
    """Validate message list structure without mutating caller inputs."""
    if isinstance(messages, (str, bytes)) or not isinstance(messages, Sequence):
        raise ContextMessageValidationError("messages must be a non-empty sequence of message objects.")
    if len(messages) == 0:
        raise ContextMessageValidationError("messages must contain at least one message.")

    copied: List[Dict[str, str]] = []
    has_non_empty_content = False
    for idx, item in enumerate(messages):
        if not isinstance(item, Mapping):
            raise ContextMessageValidationError(f"Message at index {idx} must be a mapping.")
        role = item.get("role")
        content = item.get("content")
        if not isinstance(role, str) or not role.strip():
            raise ContextMessageValidationError(f"Message at index {idx} has an invalid or missing role.")
        norm_role = role.strip().lower()
        if norm_role not in ALLOWED_MESSAGE_ROLES:
            raise ContextMessageValidationError(
                f"Message at index {idx} has unsupported role '{role}'."
            )
        if not isinstance(content, str):
            raise ContextMessageValidationError(
                f"Message at index {idx} must have string content."
            )
        if content.strip():
            has_non_empty_content = True
        copied.append({"role": norm_role, "content": content})

    if not has_non_empty_content:
        raise ContextMessageValidationError("messages must contain at least one non-empty message.")
    return copied


def _is_essential_line(line: str, extra_essential_prefixes: Iterable[str] = ()) -> bool:
    stripped = line.strip().lower()
    if not stripped:
        return False
    return stripped.startswith(_ESSENTIAL_LINE_PREFIXES) or any(
        stripped.startswith(p.strip().lower()) for p in extra_essential_prefixes if p.strip()
    )


def _is_optional_context_line(line: str) -> bool:
    stripped = line.strip().lower()
    if not stripped:
        return False
    return stripped.startswith(_OPTIONAL_CONTEXT_PREFIXES)


def _truncate_text_to_token_limit(text: str, max_tokens: int) -> str:
    """Deterministically truncate text to fit within `max_tokens` with an explicit marker."""
    if max_tokens <= 0:
        return ""
    if estimate_text_tokens(text) <= max_tokens:
        return text

    marker = TRUNCATION_MARKER.strip()
    marker_tokens = estimate_text_tokens(TRUNCATION_MARKER)
    if max_tokens <= marker_tokens:
        return marker if max_tokens >= estimate_text_tokens(marker) else ""

    target_body_tokens = max_tokens - marker_tokens
    # Binary search on character length so both char and word estimates fit cleanly.
    lo, hi = 0, len(text)
    best = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = text[:mid].rstrip()
        if estimate_text_tokens(candidate) <= target_body_tokens:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1

    prefix = text[:best].rstrip()
    if not prefix:
        return marker
    return f"{prefix}{TRUNCATION_MARKER}"


def _reduce_latest_user_message(
    content: str,
    *,
    other_messages_tokens: int,
    budget: int,
    extra_essential_prefixes: Iterable[str] = (),
) -> Tuple[str, bool, bool]:
    """Reduce optional structured lines first, then non-essential prose, preserving essential lines.

    Returns (new_content, removed_optional_context, truncated_user_tail).
    """
    lines = content.splitlines()
    if not lines:
        return content, False, False

    essential_lines: List[str] = []
    optional_indices: List[int] = []
    for idx, line in enumerate(lines):
        if _is_essential_line(line, extra_essential_prefixes):
            essential_lines.append(line)
        elif _is_optional_context_line(line):
            optional_indices.append(idx)

    working_lines = list(lines)
    removed_optional = False

    # Phase 2: Drop optional structured context lines from bottom up.
    for opt_idx in reversed(optional_indices):
        if (
            other_messages_tokens
            + MESSAGE_FRAMING_TOKENS
            + estimate_text_tokens("\n".join(working_lines))
            <= budget
        ):
            break
        working_lines[opt_idx] = ""
        removed_optional = True

    if removed_optional:
        working_lines = [ln for ln in working_lines if ln != ""]

    current_total = (
        other_messages_tokens
        + MESSAGE_FRAMING_TOKENS
        + estimate_text_tokens("\n".join(working_lines))
    )
    if current_total <= budget:
        return "\n".join(working_lines), removed_optional, False

    # Phase 3: Preserve all essential lines verbatim; truncate only non-essential text.
    non_essential_lines = [
        ln for ln in working_lines if not _is_essential_line(ln, extra_essential_prefixes)
    ]
    if not non_essential_lines:
        # Only essential lines remain and they still exceed budget -> do NOT strip them.
        return "\n".join(working_lines), removed_optional, False

    essential_block = "\n".join(essential_lines)
    essential_tokens = estimate_text_tokens(essential_block) if essential_block else 0
    remaining_for_non_essential = (
        budget
        - other_messages_tokens
        - MESSAGE_FRAMING_TOKENS
        - essential_tokens
        - (1 if essential_block else 0)
    )
    if remaining_for_non_essential <= 0:
        # Even dropping all non-essential text leaves essential content; keep essential block only
        # if essential block itself fits, otherwise return untouched essential-only block (overflow).
        return (
            essential_block if essential_block else "\n".join(working_lines),
            removed_optional,
            True,
        )

    non_essential_text = "\n".join(non_essential_lines)
    truncated_tail = _truncate_text_to_token_limit(
        non_essential_text, remaining_for_non_essential
    )
    parts = [p for p in (essential_block, truncated_tail) if p]
    return "\n".join(parts), removed_optional, True


def prepare_messages_for_budget(
    messages: Sequence[Mapping[str, Any]],
    *,
    config: Optional[ContextBudgetConfig] = None,
    provider_id: Optional[str] = None,
    completion_tokens: Optional[int] = None,
    extra_essential_prefixes: Iterable[str] = (),
) -> ContextBudgetResult:
    """Validate and prepare messages to fit within the configured provider input budget."""
    cfg = config or ContextBudgetConfig()
    working = validate_and_copy_messages(messages)
    budget = cfg.get_available_input_budget(
        provider_id, completion_tokens=completion_tokens
    )
    original_tokens = estimate_messages_tokens(working)

    if original_tokens <= budget:
        return ContextBudgetResult(
            messages=tuple(dict(m) for m in working),
            original_estimated_tokens=original_tokens,
            final_estimated_tokens=original_tokens,
            available_input_budget=budget,
            context_reduced=False,
            overflowed=False,
            reduction_reason=None,
            omitted_content_categories=(),
        )

    omitted_categories: List[str] = []
    reasons: List[str] = []

    # Identify protected system/developer messages and the latest user request.
    last_user_idx = max(
        (i for i, m in enumerate(working) if m["role"] == "user"),
        default=None,
    )

    # Phase 1: Drop oldest conversation history turns before `last_user_idx`.
    history_indices = [
        i
        for i, m in enumerate(working)
        if m["role"] in ("user", "assistant") and (last_user_idx is None or i < last_user_idx)
    ]
    dropped_history = False
    drop_set: set[int] = set()
    for h_idx in history_indices:
        candidate = [m for idx, m in enumerate(working) if idx not in drop_set]
        if estimate_messages_tokens(candidate) <= budget:
            break
        drop_set.add(h_idx)
        dropped_history = True

    if dropped_history:
        working = [m for idx, m in enumerate(working) if idx not in drop_set]
        omitted_categories.append("conversation_history")
        reasons.append("Dropped oldest conversation history turns to fit context budget.")
        last_user_idx = max(
            (i for i, m in enumerate(working) if m["role"] == "user"),
            default=None,
        )

    current_tokens = estimate_messages_tokens(working)
    if current_tokens > budget and last_user_idx is not None:
        other_tokens = current_tokens - estimate_message_tokens(working[last_user_idx])
        new_content, removed_opt, truncated_tail = _reduce_latest_user_message(
            working[last_user_idx]["content"],
            other_messages_tokens=other_tokens,
            budget=budget,
            extra_essential_prefixes=extra_essential_prefixes,
        )
        working[last_user_idx] = {
            "role": working[last_user_idx]["role"],
            "content": new_content,
        }
        if removed_opt:
            omitted_categories.append("optional_structured_context")
            reasons.append("Pruned optional structured context lines.")
        if truncated_tail:
            omitted_categories.append("user_request_tail")
            reasons.append("Truncated non-essential user text while preserving essential details.")

    final_tokens = estimate_messages_tokens(working)
    overflowed = final_tokens > budget
    if overflowed:
        reasons.append(
            "Protected system or essential travel content still exceeds available input budget."
        )

    return ContextBudgetResult(
        messages=tuple(dict(m) for m in working),
        original_estimated_tokens=original_tokens,
        final_estimated_tokens=final_tokens,
        available_input_budget=budget,
        context_reduced=bool(omitted_categories),
        overflowed=overflowed,
        reduction_reason=" ".join(reasons) if reasons else None,
        omitted_content_categories=tuple(omitted_categories),
    )
