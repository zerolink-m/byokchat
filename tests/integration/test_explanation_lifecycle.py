import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from cursedapi.fastapi import CursedAPI
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from byokchat.analysis import engine, explanation_worker, worker
from byokchat.analysis.models import AnalysisExplanation
from byokchat.analysis.routes import register as analysis
from byokchat.api.codes import register_application_codes
from byokchat.conversations.models import Conversation
from byokchat.conversations.routes import register as conversations
from byokchat.db.metadata import metadata
from byokchat.db.session import create_database
from byokchat.messages.models import Message
from byokchat.messages.routes import register as messages
from byokchat.providers import client
from byokchat.providers.models import Provider
from byokchat.service_settings import ServiceSettings
from byokchat.users.models import User


SETTINGS = '/admin/settings/analysis'
CHAT = '/conversations/1'
ANALYZE = CHAT + '/analyze'
EXPLAIN = CHAT + '/analysis/explain'
DETAIL = CHAT + '/analysis/explanations'
ADMIN = {'x-id': '3'}
OTHER = {'x-id': '2'}
QUOTE = 'закрытая реплика'
TEXT = f'Ответ: {QUOTE}.'
DESCRIPTION = 'Обсуждается тема для взрослых.'
OPTIONS = {
    'analysis_explanations_enabled': True, 'analysis_explanation_output_tokens': 4096,
    'analysis_description_max_chars': 250, 'analysis_max_citations': 1,
    'analysis_quote_max_chars': 100, 'analysis_explanation_language': 'ru',
}


def classification():
    return json.dumps({
        'schema_version': 2,
        'absolute_scores': {'adult_content': 80, 'explicit_sexual_content': 10},
        'categories': {group: {'score': 0, 'categories': dict.fromkeys(keys, 0)}
                       for group, keys in engine.CATEGORIES.items()},
    })


async def explain(provider, model, messages, options, **kwargs):
    assert (provider.id, model, options['max_output_tokens']) == (3, 'classifier', 4096)
    data = json.loads(messages[1]['content'])
    assert data['requested'] == {'absolute_scores.adult_content': 80, 'absolute_scores.explicit_sexual_content': 10}
    fragment, = data['transcript']
    assert fragment['content'] == TEXT and fragment['role'] == 'assistant'
    return json.dumps({
        'schema_version': 1, 'groups': {}, 'subcategories': {},
        'absolute_scores': {
            'adult_content': {'description': DESCRIPTION, 'citations': [{'ref': fragment['ref'], 'quote': QUOTE}]},
            'explicit_sexual_content': None,
        },
    })


async def patch(api, changes):
    response = await api.patch(SETTINGS, headers=ADMIN, json={'data': changes})
    assert response.status_code == 200, response.text
    return response.json()['data']['settings']


async def read(api, path=DETAIL, headers=None):
    response = await api.get(path, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()['data']['explanations' if path == DETAIL else 'conversation']


async def queue(api, path):
    response = await api.post(path, headers=ADMIN)
    assert response.status_code == 202, response.text
    assert response.json()['data']['analysis']['status'] == 'pending'


def assert_private(data):
    text = json.dumps(data, ensure_ascii=False)
    assert QUOTE not in text and DESCRIPTION not in text


@pytest.fixture
async def lifecycle(tmp_path, monkeypatch):
    generate = AsyncMock(return_value=classification())
    monkeypatch.setattr(client, 'generate', generate)
    database, sessions = create_database(f"sqlite+aiosqlite:///{tmp_path / 'explanations.sqlite'}")
    try:
        async with database.begin() as conn:
            await conn.run_sync(metadata.create_all)
        async with sessions.begin() as db:
            for uid in (1, 2, 3):
                db.add(User(id=uid, email=f'{uid}@example.test', password='hash', role='admin' if uid == 3 else 'user'))
            await db.flush()
            db.add(ServiceSettings())
            db.add(Provider(id=3, user_id=3, base_url='https://provider.invalid/v1', models={
                'classifier': {'context_window': 32768, 'max_input_tokens': 24576, 'max_output_tokens': 8192},
            }))
            db.add(Conversation(id=1, user_id=1))
            await db.flush()
            db.add(Message(id=42, conversation_id=1, role='assistant', content=TEXT, variant_group_id=42))

        async def principal(request: Request):
            uid = int(request.headers.get('x-id', 1))
            return SimpleNamespace(id=uid, role='admin' if uid == 3 else 'user')

        app = CursedAPI(session_factory=sessions, principal=principal)
        register_application_codes(app)
        resource = conversations(app)
        messages(app, resource)
        analysis(app, resource)
        async with AsyncClient(transport=ASGITransport(app=app.app), base_url='http://test') as api:
            settings = await patch(api, {
                'analysis_enabled': True, 'analysis_provider_id': 3, 'analysis_model': 'classifier',
                'analysis_max_attempts': 1,
            })
            assert settings['analysis_explanations_enabled'] is False
            yield api, sessions, generate, settings
    finally:
        await database.dispose()


async def test_manual_explanations_after_opt_in_and_provider_failure(lifecycle):
    api, sessions, generate, initial = lifecycle
    await queue(api, ANALYZE)
    await worker.process_queue(sessions)
    original = await read(api, CHAT)
    assert original['analysis_is_current'] and original['real_nsfw']
    assert (await read(api))['status'] == 'disabled'
    assert (await api.post(EXPLAIN, headers=ADMIN)).status_code == 400
    generate.assert_awaited_once()
    generate.reset_mock()

    enabled = await patch(api, OPTIONS)
    assert OPTIONS.items() <= enabled.items()
    assert enabled['analysis_config_version'] == initial['analysis_config_version']
    assert enabled['explanation_config_version'] > initial['explanation_config_version']
    generate.side_effect = explain
    await explanation_worker.process_explanation_queue(sessions)
    assert (await read(api))['status'] == 'completed'
    generate.assert_awaited_once()
    await patch(api, {'analysis_description_max_chars': 240})
    assert (await read(api))['status'] == 'stale'
    await explanation_worker.process_explanation_queue(sessions)
    await explanation_worker.process_explanation_queue(sessions)
    assert generate.await_count == 2
    assert (await read(api))['status'] == 'completed'
    assert (await read(api, CHAT))['analysis_result'] == original['analysis_result']
    generate.reset_mock()
    for path in (ANALYZE, EXPLAIN):
        assert (await api.post(path)).status_code == 403
    await queue(api, EXPLAIN)
    assert (await read(api))['status'] == 'pending'
    assert (await api.post(EXPLAIN, headers=ADMIN)).status_code == 409
    generate.assert_not_awaited()

    generate.side_effect = client.ProviderError('private upstream text')
    await explanation_worker.process_explanation_queue(sessions)
    failed = await read(api)
    assert failed['status'] == 'failed' and 'private upstream text' not in str(failed)
    chat = await read(api, CHAT)
    assert chat['analysis_status'] == 'completed' and chat['analysis_is_current'] and chat['real_nsfw']
    assert chat['analysis_result'] == original['analysis_result']
    assert chat['analysis_explanation_status'] == 'failed' and not chat['analysis_explanations_available']

    generate.side_effect = explain
    await queue(api, EXPLAIN)
    await explanation_worker.process_explanation_queue(sessions)
    assert (await read(api))['status'] == 'completed'
    assert (await read(api, CHAT))['analysis_result'] == original['analysis_result']
    assert generate.await_count == 2


async def test_published_citations_are_private_and_invalidated_by_edit(lifecycle):
    api, sessions, generate, _ = lifecycle
    await patch(api, OPTIONS)
    await worker.process_queue(sessions)
    generate.assert_awaited_once()
    generate.side_effect = explain
    await explanation_worker.process_explanation_queue(sessions)
    detail = await read(api)
    assert detail == await read(api, headers=ADMIN)
    assert detail['status'] == 'completed' and detail['is_current'] and detail['schema_version'] == 1
    assert (detail['eligible_count'], detail['explained_count']) == (2, 1)
    assert detail['absolute_scores']['explicit_sexual_content'] is None
    entry = detail['absolute_scores']['adult_content']
    assert entry['description'] == DESCRIPTION
    citation, = entry['citations']
    assert citation['message_id'] == 42 and citation['quote'] == QUOTE and citation['role'] == 'assistant'
    assert TEXT[citation['start_offset']:citation['end_offset']] == QUOTE
    assert detail['nsfw_decision']['adult_content'] == {'score': 80, 'threshold': 70, 'triggered': True}
    assert not detail['nsfw_decision']['explicit_sexual_content']['triggered']
    chat = await read(api, CHAT)
    assert chat['analysis_explanations_available'] and chat['analysis_explanation_status'] == 'completed'
    assert detail['source_revision'] == chat['analysis_source_revision']
    assert_private(chat)
    listing = await api.get('/conversations')
    assert listing.status_code == 200 and listing.json()['data']['conversations']
    assert_private(listing.json())
    for path in (CHAT, DETAIL):
        assert (await api.get(path, headers=OTHER)).status_code == 404

    async with sessions() as db:
        row = (await db.scalars(select(AnalysisExplanation))).one()
        assert row.run_id == (await db.get(Conversation, 1)).analysis_run_id
        assert QUOTE not in json.dumps(row.result, ensure_ascii=False)
        span, = row.result['absolute_scores']['adult_content']['citations']
        assert span['message_id'] == 42 and TEXT[span['start_offset']:span['end_offset']] == QUOTE
    await explanation_worker.process_explanation_queue(sessions)
    assert generate.await_count == 2  # Neither GET nor the explicit null schedules a retry.

    edited = await api.patch(CHAT + '/messages/42', json={'data': {'message': {'content': 'Новый ответ.'}}})
    assert edited.status_code == 200, edited.text
    stale = await read(api)
    assert not stale['is_current'] and not (await read(api, CHAT))['analysis_explanations_available']
    assert_private(stale)
    assert (await api.post(EXPLAIN, headers=ADMIN)).status_code == 409
    await explanation_worker.process_explanation_queue(sessions)
    assert generate.await_count == 2


@pytest.mark.parametrize('fence', ['lease', 'config', 'run'])
async def test_late_provider_response_cannot_publish_after_fence_change(lifecycle, fence):
    api, sessions, generate, _ = lifecycle
    await patch(api, OPTIONS)
    await worker.process_queue(sessions)
    async with sessions() as db:
        original = await db.get(Conversation, 1)
        run_id = original.analysis_run_id
        assert run_id is not None

    async def lose_ownership(*args, **kwargs):
        # The provider is in flight: a second sweep must not acquire the live lease.
        generate.side_effect = AssertionError('duplicate generation')
        await explanation_worker.process_explanation_queue(sessions)
        if fence == 'lease':
            async with sessions.begin() as db:
                row = (await db.scalars(select(AnalysisExplanation))).one()
                assert row.status == 'processing' and row.lease_token and row.lease_until
                row.lease_token = b'x' * 16
        elif fence == 'config':
            await patch(api, {'analysis_quote_max_chars': 90})
        else:
            generate.side_effect = None
            await queue(api, ANALYZE)
            await worker.process_queue(sessions)
            async with sessions() as db:
                current = await db.get(Conversation, 1)
                assert current.analysis_source_revision == original.analysis_source_revision
                assert current.analysis_run_id not in (None, run_id)
        return await explain(*args, **kwargs)

    generate.side_effect = lose_ownership
    await explanation_worker.process_explanation_queue(sessions)
    assert generate.await_count == (3 if fence == 'run' else 2)
    assert_private(await read(api))
    chat = await read(api, CHAT)
    assert chat['analysis_is_current'] and not chat['analysis_explanations_available']
    async with sessions() as db:
        for row in await db.scalars(select(AnalysisExplanation)):
            assert row.status != 'completed' and row.result is None
            if fence == 'lease':
                assert row.status == 'processing' and row.lease_token == b'x' * 16
