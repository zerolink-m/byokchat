"""Stage two: explain immutable v2 scores using only request-local evidence."""

import json
from collections import defaultdict
from copy import deepcopy

from byokchat.analysis.explanation_contract import (
    build_explanation_prompt, eligible_scores, empty_explanations, parse_explanations,
)
from byokchat.analysis.explanation_merge import merge_observations
from byokchat.analysis.explanation_quotes import build_refs, iter_part_fragments, validate_quote
from byokchat.generation.context import TokenBudget


def validate_explanations(text, requested, refs, **limits) -> dict:
    """Keep deliberate nulls and verified metrics. Missing keys are retryable."""
    accepted = {}
    for key, value in parse_explanations(text, requested, **limits).items():
        if value is None:
            accepted[key] = None
            continue
        citations = []
        for citation in value['citations']:
            span = validate_quote(citation, refs, limits.get('quote_max_chars', 200))
            if span and span not in citations:
                citations.append(span)
        if citations:
            accepted[key] = dict(description=value['description'], citations=citations)
    return accepted


def _messages(prompt, requested, scores, fragments):
    transcript, refs = build_refs(fragments)
    parents = {key.split('.')[1] for key in requested if key.startswith('subcategories.')}
    data = dict(requested=requested,
                parent_scores={name: scores['groups.' + name] for name in sorted(parents)},
                transcript=transcript)
    return [dict(role='system', content=prompt),
            dict(role='user', content=json.dumps(data, ensure_ascii=False, separators=(',', ':')))], refs


def _windows(prompt, requested, scores, fragments, budget):
    """Partition without overlap. Plan before filtering out checkpointed metrics."""
    messages, _ = _messages(prompt, requested, scores, fragments)
    if budget.total(messages) <= budget.maximum:
        yield requested, fragments
        return
    if len(requested) > 1:
        # Split targets before evidence only if the targets themselves crowd out context.
        prefix, _ = _messages(prompt, requested, scores, [])
        if budget.total(prefix) > budget.maximum * .8:
            items = list(requested.items())
            mid = len(items) // 2
            for subset in (items[:mid], items[mid:]):
                yield from _windows(prompt, dict(subset), scores, fragments, budget)
            return
    if len(fragments) == 1:
        fragment = fragments[0]
        end = len(fragment.content)
        mid = end // 2
        if not mid:
            raise ValueError('Insufficient explanation input budget')
        fragments = [fragment.slice(0, mid), fragment.slice(mid, end)]
    mid = len(fragments) // 2
    for subset in (fragments[:mid], fragments[mid:]):
        yield from _windows(prompt, requested, scores, subset, budget)


def _observation(part, key, scores, tokens, value, sources):
    citations = []
    if value:
        for span in value['citations']:
            text = sources[span['message_id']]
            citations.append(dict(span, quote=text[span['start_offset']:span['end_offset']]))
    item = dict(part_number=part['part_number'], tokens=tokens, score=scores.get(key, 0),
                description=value and value['description'], citations=citations)
    if key.startswith('subcategories.'):
        item['parent_score'] = scores.get('groups.' + key.split('.')[1], 0)
    return item


async def generate_explanations(*, entries, analysis_result, parts, settings, budget: TokenBudget,
                                generate, checkpoint, save_checkpoint):
    """Caller owns active-branch/revision checks, lease, provider limits and retries.

    Checkpoints belong to this exact run/configuration. Only verified offsets, descriptions
    and explicit nulls survive a retry; provider and lease exceptions propagate.
    """
    targets = eligible_scores(analysis_result)
    result = dict(empty_explanations(), eligible_count=len(targets), explained_count=0)
    if not targets:
        return result, 'completed'
    limits = dict(description_max_chars=settings.analysis_description_max_chars,
                  max_citations=settings.analysis_max_citations,
                  quote_max_chars=settings.analysis_quote_max_chars)
    prompt = build_explanation_prompt(language=settings.analysis_explanation_language, **limits)
    # Estimate typical compact output. Actual provider output remains hard-capped by the caller.
    per_metric = 80 + limits['description_max_chars'] + limits['max_citations'] * (30 + limits['quote_max_chars'])
    size = max(1, (settings.analysis_explanation_output_tokens - 64) // per_metric)
    state = deepcopy(checkpoint or {})
    state.setdefault('batches', {})
    state.setdefault('merged', {})
    retry_sizes = state.setdefault('retry_sizes', {})
    sources = {entry['id']: entry['content'] for entry in entries}
    evidence = defaultdict(list)
    pending = set()
    seen = set()
    mapped = iter_part_fragments(entries, parts, budget)
    for part, fragments in zip(parts, mapped, strict=True):
        scores = eligible_scores(part['result'])
        weight = part['source_token_end'] - part['source_token_start']
        # A zero contributes to the final score, but must never trigger a request.
        for key in targets.keys() - scores.keys():
            evidence[key].append(_observation(part, key, scores, weight, None, sources))
        items = sorted((key, scores[key]) for key in targets if key in scores)
        for start in range(0, len(items), size):
            batch = dict(items[start:start + size])
            windows = _windows(prompt, batch, scores, fragments, budget)
            for index, (requested, window) in enumerate(windows):
                identifier = f"{part['part_number']}.{start}.{index}"
                accepted = state['batches'].setdefault(identifier, {})
                # Freeze this attempt's plan. Only the next worker attempt uses a smaller
                # batch; no immediate retry loop, even for malformed singleton responses.
                remaining = [key for key in requested if key not in accepted]
                width = retry_sizes.get(identifier, len(requested))
                for offset in range(0, len(remaining), width):
                    missing = {key: requested[key] for key in remaining[offset:offset + width]}
                    messages, refs = _messages(prompt, missing, scores, window)
                    if budget.total(messages) > budget.maximum:
                        raise ValueError('Insufficient explanation input budget')
                    answer = await generate(messages)
                    try:
                        verified = validate_explanations(answer, missing, refs, **limits)
                    except ValueError:
                        verified = {}
                    accepted.update(verified)
                    unverified = len(missing) - len(verified)
                    if unverified and len(missing) > 1:
                        retry_sizes[identifier] = min(retry_sizes.get(identifier, width), (unverified + 1) // 2)
                    if verified or unverified > 1:
                        await save_checkpoint(deepcopy(state))
                pending.update(requested.keys() - accepted.keys())
                seen.update(requested)
                tokens = weight if window is fragments else sum(budget.text(f.content) for f in window)
                for key in requested:
                    if key in accepted:
                        evidence[key].append(_observation(part, key, scores, tokens, accepted[key], sources))

    pending.update(targets.keys() - seen)
    for key, observations in evidence.items():
        if not any(item['citations'] for item in observations):
            continue
        if key in state['merged']:
            value = state['merged'][key]
        elif len(observations) == 1:
            item = observations[0]
            value = dict(description=item['description'], citations=[
                {k: v for k, v in span.items() if k != 'quote'} for span in item['citations']
            ])
        else:
            try:
                value = await merge_observations(metric=key, score=targets[key], observations=observations,
                                                 settings=settings, budget=budget, generate=generate)
            except ValueError:
                pending.add(key)
                continue
            if key not in pending:
                state['merged'][key] = value
                await save_checkpoint(deepcopy(state))
        if value:
            *path, leaf = key.split('.')
            node = result
            for name in path:
                node = node[name]
            node[leaf] = value
            result['explained_count'] += 1
    if not pending:
        return result, 'completed'
    return result, 'partial' if result['explained_count'] or targets.keys() - pending else 'failed'
