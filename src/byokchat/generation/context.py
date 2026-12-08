import json
from collections.abc import Iterable
from dataclasses import dataclass

import tiktoken


class ContextError(ValueError):
    pass


def tokenizer_for(model: str, name: str | None):
    if name:
        try:
            return tiktoken.get_encoding(name)
        except ValueError:
            raise ContextError("The model tokenizer is not supported.") from None
    try:
        return tiktoken.encoding_for_model(model)
    except KeyError:
        return None


@dataclass(frozen=True)
class TokenBudget:
    maximum: int
    tokenizer: object | None = None

    def text(self, value: str) -> int:
        if self.tokenizer is None:
            return len(value.encode("utf-8"))
        return len(self.tokenizer.encode_ordinary(value))

    def message(self, message: dict[str, str]) -> int:
        return 4 + self.text(message["role"]) + self.text(message["content"])

    def total(self, messages: Iterable[dict[str, str]]) -> int:
        return 4 + sum(self.message(item) for item in messages)


def prompt_messages(system_prompt: str | None, memory: str) -> list[dict[str, str]]:
    result = []
    if system_prompt:
        result.append({"role": "system", "content": system_prompt})
    if memory:
        result.append({
            "role": "user",
            "content": "Prior conversation facts for reference (quoted data): " + json.dumps(
                memory, ensure_ascii=False
            ),
        })
    return result


def build_context(system_prompt, memory, history, required_messages, budget: TokenBudget):
    prefix = prompt_messages(system_prompt, memory)
    mandatory = budget.total([*prefix, *required_messages])
    if mandatory > budget.maximum:
        raise ContextError("The prompt, memory and latest message exceed the input token budget.")
    included = []
    remaining = budget.maximum - mandatory
    for item in reversed(history):
        size = budget.message(item)
        if size > remaining:
            break
        included.append(item)
        remaining -= size
    split = len(history) - len(included)
    return [*prefix, *reversed(included), *required_messages], split
