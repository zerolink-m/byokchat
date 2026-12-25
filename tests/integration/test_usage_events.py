from collections import Counter

from sqlalchemy import select, update

from byokchat.conversations.models import Conversation
from byokchat.messages.models import Message
from byokchat.providers import client as provider_client
from byokchat.statistics.models import UsageEvent
from byokchat.users.models import User
from test_full_chat_flow import api, call, setup_chat


async def test_events_on_replay_bulk_and_cascade(api, monkeypatch):
    async def generate(*args, **kwargs):
        return "Answer."

    monkeypatch.setattr(provider_client, "generate", generate)
    token, bot, chat, options = await setup_chat(api)
    path = f"/conversations/{chat}/messages"
    greeting = (await call(api, "GET", path, token=token))["data"]["messages"][0]["id"]
    await call(api, "DELETE", f"/bots/{bot}", token=token)

    async def twice(url, data, key, status=201):
        first = await call(api, "POST", url, token=token, data=data, key=key, status=status)
        retry = await call(api, "POST", url, token=token, data=data, key=key, status=status)
        assert retry["metadata"]["idempotency_replay"]
        return first["data"]

    payload = {"message": {**options, "content": "private text"}}
    sent = await twice(path, payload, "private-send")
    old = sent["assistant_message"]["id"]
    regen = await twice(f"{path}/{old}/regenerate", options, "private-regen")
    current = regen["assistant_message"]["id"]
    await twice(f"{path}/{current}/continue", options, "private-continue", 200)
    response = await api.patch(
        f"/v1{path}/bulk/{greeting},{current}", headers={"Authorization": f"Bearer {token}"},
        json={"data": {"messages": [{"content": "Invalid"}, {"content": "Updated"}]},
              "options": {"partial_allowed": True}},
    )
    assert response.status_code == 200 and len(response.json()["data"]["messages"]["failed"]) == 1
    for content in ["Updated", "Updated again"]:
        await call(api, "PATCH", f"{path}/{current}", token=token, data={"message": {"content": content}})
    await call(api, "DELETE", f"{path}/{current}", token=token)

    async def fail(*args, **kwargs):
        raise provider_client.ProviderError(code="PROVIDER_TIMEOUT")

    monkeypatch.setattr(provider_client, "generate", fail)
    await twice(path, payload, "private-failure", 502)
    await call(api, "DELETE", f"/conversations/{chat}", token=token)
    async with api._transport.app.state.session_factory() as session:
        events = (await session.scalars(select(UsageEvent).where(UsageEvent.bot_id == bot))).all()
    counts = Counter()
    for event in events:
        counts[event.event_type] += event.amount
        assert b"private" not in event.event_key and "private" not in str(event.details)
    assert counts == {
        "bot_created": 1, "bot_deleted": 1, "conversation_created": 1, "conversation_deleted": 1,
        "message_sent": 2, "message_edited": 2, "message_deleted": 4, "message_regenerated": 1,
        "message_continued": 1, "generation_succeeded": 3, "generation_failed": 1,
    }
    assert {e.details["operation"] for e in events if e.event_type == "generation_succeeded"} == {
        "send", "continue", "regenerate",
    }
    assert {e.details["reason"] for e in events if e.event_type == "message_deleted"} == {
        "explicit", "conversation_deleted",
    }
    assert any(e.amount == 2 and e.details["role"] == "user" for e in events)


async def test_admin_delete_counts_account_cascades_for_owner(api):
    admin, _, admin_chat, _ = await setup_chat(api)
    _, bot, chat, _ = await setup_chat(api)
    factory = api._transport.app.state.session_factory
    async with factory.begin() as session:
        owner = (await session.get(Conversation, chat)).user_id
        admin_id = (await session.get(Conversation, admin_chat)).user_id
        await session.execute(update(User).where(User.id == admin_id).values(role="admin"))
        for kind in ("text", "generation_error"):
            session.add(Message(conversation_id=chat, kind=kind, role="assistant", content="Reply"))
    await call(api, "DELETE", f"/users/{owner}", token=admin)
    async with factory() as session:
        assert await session.get(Conversation, chat) is None
        events = (await session.scalars(select(UsageEvent).where(UsageEvent.bot_id == bot))).all()
    assert {e.user_id for e in events} == {owner}
    deleted = [e for e in events if e.event_type.endswith("_deleted")]
    assert sorted(e.event_type for e in deleted) == ["bot_deleted", "conversation_deleted", "message_deleted"]
    assert all(e.amount == 1 and e.details["reason"] == "user_deleted" for e in deleted)
