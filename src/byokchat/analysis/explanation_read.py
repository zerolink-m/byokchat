"""Resolve stored Unicode offsets against the authorized, current transcript only."""

from sqlalchemy import select

from byokchat.analysis.models import AnalysisExplanation, AnalysisRun
from byokchat.analysis.schemas import AnalysisExplanationsRead, CitationRead, ExplanationRead, ThresholdDecision
from byokchat.messages.models import Message


async def published_run(session, chat):
    if not chat.analysis_is_current or chat.analysis_run_id is None or not chat.analysis_result:
        return None
    return await session.scalar(select(AnalysisRun).where(
        AnalysisRun.id == chat.analysis_run_id, AnalysisRun.conversation_id == chat.id,
        AnalysisRun.source_revision == chat.analysis_source_revision,
        AnalysisRun.config_version == chat.analysis_config_version, AnalysisRun.state == "completed",
        AnalysisRun.schema_version == 2,
    ))


def _decision(scores, rules):
    if not isinstance(scores, dict) or not isinstance(rules, dict):
        return None
    result = {}
    for key in ("adult_content", "explicit_sexual_content"):
        score, threshold = scores.get(key), rules.get(key)
        if any(type(n) not in (int, float) or not 0 <= n <= 100 for n in (score, threshold)):
            return None
        result[key] = ThresholdDecision(score=score, threshold=threshold, triggered=score >= threshold)
    return result


def _references(item):
    if not isinstance(item, dict) or not isinstance(item.get("citations"), list):
        return
    for ref in item["citations"]:
        if not isinstance(ref, dict):
            continue
        mid, start, end = (ref.get(key) for key in ("message_id", "start_offset", "end_offset"))
        if all(type(n) is int for n in (mid, start, end)) and 0 < mid < 2**64 and 0 <= start < end:
            yield mid, start, end


async def read_explanations(session, chat, settings):
    data = AnalysisExplanationsRead(status=chat.analysis_explanation_status,
                                    source_revision=chat.analysis_source_revision)
    run = await published_run(session, chat)
    if not run or run.config_version != settings.analysis_config_version:
        if data.status != "disabled":
            data.status = "stale"
        return data
    data.nsfw_decision = _decision(chat.analysis_result.get("absolute_scores"), run.budget.get("real_nsfw_rules"))
    if not chat.analysis_explanations_available:
        return data
    result = await session.scalar(select(AnalysisExplanation.result).where(
        AnalysisExplanation.conversation_id == chat.id, AnalysisExplanation.run_id == run.id,
        AnalysisExplanation.source_revision == run.source_revision, AnalysisExplanation.config_version == run.config_version,
        AnalysisExplanation.explanation_config_version == settings.explanation_config_version,
        AnalysisExplanation.schema_version == data.schema_version, AnalysisExplanation.status == data.status,
    ))
    if not isinstance(result, dict) or result.get("schema_version") != data.schema_version:
        data.status = "stale"
        return data

    groups = result["groups"]
    absolute = result["absolute_scores"]
    subcategories = result["subcategories"]
    ids = {mid for mapping in (groups, absolute, *subcategories.values())
           for item in mapping.values() for mid, _, _ in _references(item)}
    messages = {}
    if ids:
        rows = await session.execute(select(Message.id, Message.role, Message.content).where(
            Message.id.in_(ids), Message.conversation_id == chat.id, Message.is_current.is_(True),
            Message.kind.in_(("text", "greeting")),
        ))
        messages = {row.id: row for row in rows}

    def resolve(item):
        citations = []
        for mid, start, end in _references(item):
            message = messages.get(mid)
            if not message or end > len(message.content) or end - start > settings.analysis_quote_max_chars:
                continue
            quote = message.content[start:end]
            if quote.strip():
                citations.append(CitationRead(message_id=mid, role=message.role, start_offset=start,
                                              end_offset=end, quote=quote))
            if len(citations) >= settings.analysis_max_citations:
                break
        if not citations:
            return None
        data.explained_count += 1
        return ExplanationRead(description=item["description"], citations=citations)

    data.groups = {k: resolve(v) for k, v in groups.items()}
    data.absolute_scores = {k: resolve(v) for k, v in absolute.items()}
    data.subcategories = {group: {k: resolve(v) for k, v in mapping.items()}
                          for group, mapping in subcategories.items()}
    data.eligible_count = result["eligible_count"]
    data.is_current = True
    if data.explained_count < result["explained_count"]:
        data.status = "partial"
    return data
