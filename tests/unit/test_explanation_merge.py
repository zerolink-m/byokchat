import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from byokchat.analysis.explanation_merge import merge_observations
from byokchat.generation.context import ContextError, TokenBudget


SETTINGS = SimpleNamespace(analysis_explanation_language="ru", analysis_description_max_chars=100,
                           analysis_max_citations=2, analysis_quote_max_chars=200)


def part(n):
    return {"part_number": n, "tokens": 10 * n, "parent_score": 20 if n % 2 else 40,
            "score": 10 * n, "description": f"part {n}", "citations": [
                {"message_id": 987600 + n, "start_offset": 3, "end_offset": 10, "quote": f"quote {n}"}
            ]}


async def merge(items, generate, budget=TokenBudget(10000), metric="subcategories.relationships.jealousy"):
    return await merge_observations(metric=metric, score=25, observations=items, settings=SETTINGS,
                                    budget=budget, generate=generate)


async def test_ordered_hierarchy_keeps_weights_and_reassigns_local_ids():
    calls = []
    budget = TokenBudget(900)

    async def generate(messages):
        assert budget.total(messages) <= budget.maximum
        assert "98760" not in str(messages) and "offset" not in str(messages)
        data = json.loads(messages[1]["content"])
        assert data["score"] == 25
        nodes = data["observations"]
        calls.append(nodes)
        assert [c["id"] for n in nodes for c in n["citations"]] == [1, 2]
        return json.dumps({"description": "Итог", "citation_ids": [2]})

    result = await merge([part(i) for i in (4, 1, 3, 2)], generate, budget)
    assert len(calls) == 3
    first, second = calls[-1]
    assert (first["part_number"], first["through_part"], first["tokens"]) == (1, 2, 30)
    assert first["weight"] == 1000 and first["score"] == 18
    assert second["weight"] == 2200
    assert second["citations"] == [{"id": 2, "quote": "quote 4"}]
    assert result == {"description": "Итог", "citations": [
        {"message_id": 987604, "start_offset": 3, "end_offset": 10}
    ]}


async def test_null_summary_retains_weight_but_drops_citations():
    generate = AsyncMock(side_effect=["null", '{"description":"ok","citation_ids":[1]}'])
    result = await merge([part(1), part(2), part(3)], generate, TokenBudget(900), "groups.relationships")
    nodes = json.loads(generate.await_args.args[0][1]["content"])["observations"]
    assert nodes[0]["weight"] == 30 and nodes[0]["citations"] == []
    assert result["citations"][0]["message_id"] == 987603


async def test_no_evidence_and_impossible_budgets():
    generate = AsyncMock(return_value="null")
    assert await merge([], generate) is None
    for limit in (1, 740):
        with pytest.raises(ContextError):
            await merge([part(1), part(2)], generate, TokenBudget(limit))
    generate.assert_not_awaited()
    assert await merge([part(1)], generate) is None


@pytest.mark.parametrize("raw", [
    "private malformed", "[]", None, '{"description":"private","citation_ids":[1],"score":1}',
    '{"description":"private","citation_ids":[8],"citation_ids":[1]}',
    *(json.dumps({"description": text, "citation_ids": [1]})
      for text in (1, " ", "None", "null", "x" * 101, "\ud800")),
    *(json.dumps({"description": "private", "citation_ids": ids})
      for ids in ([], [1, 1], [True], [1.0], ["1"], [0], [2], [987601], [{}], None)),
])
async def test_invalid_response_is_sanitized(raw):
    with pytest.raises(ValueError, match="^Invalid explanation synthesis response.$"):
        await merge([part(1)], AsyncMock(return_value=raw))
