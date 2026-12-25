import pytest
from sqlalchemy import select

from byokchat.db.session import create_database
from byokchat.statistics.models import UsageEvent
from byokchat.import_chat import Bot, Conversation, Message, Provider, User, interactive, metadata, parse_transcript


TRANSCRIPT = """Бот _bot_example:
Привет!

==+_-_+==
Пользователь:
Продолжай

==+_-_+==
Бот _bot_example:
Первый абзац.

Второй абзац.

==+_-_+==
"""


async def test_interactive_import_preserves_order_and_reply_links(tmp_path, monkeypatch, capsys):
    engine, factory = create_database("sqlite+aiosqlite://")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(metadata.create_all)
        async with factory.begin() as db:
            await db.execute(User.insert().values(id=1, email="import@example.test", password="unused"))
            await db.execute(Provider.insert().values(
                id=2, user_id=1, base_url="https://example.test/v1", models={"chat": {}},
            ))
            await db.execute(Bot.insert().values(
                id=3, user_id=1, name="_bot_example", description="", greeting="Template greeting",
                system_prompt="Character instructions",
            ))
        transcript = tmp_path / "chat.txt"
        transcript.write_text(TRANSCRIPT, encoding="utf-8-sig")
        answers = iter(["1", "2", "1", "Память", str(transcript)])
        monkeypatch.setattr("builtins.input", lambda _: next(answers))
        await interactive(factory)
        assert "Импортировано сообщений: 3" in capsys.readouterr().out

        async with factory() as db:
            events = (await db.scalars(select(UsageEvent).order_by(UsageEvent.id))).all()
            chat = (await db.execute(select(Conversation))).mappings().one()
            greeting, user, reply = (await db.execute(select(Message).order_by(Message.c.id))).mappings().all()
        assert (chat.bot_id, chat.provider_id, chat.model, chat.memory) == (3, 2, "chat", "Память")
        assert chat.origin_bot_id == 3
        assert [(e.event_type, e.message_id) for e in events] == [
            ("conversation_imported", None), ("message_imported", user.id), ("message_imported", reply.id),
        ]
        assert all((e.user_id, e.bot_id, e.conversation_id) == (1, 3, chat.id) for e in events)
        assert chat.system_prompt == "Character instructions"
        assert chat.memory_through_id is None
        assert greeting.kind == "greeting" and greeting.content == "Привет!"
        assert user.role == "user" and reply.reply_to_id == user.id
        assert reply.variant_group_id == reply.id and reply.is_current
        assert reply.content == "Первый абзац.\n\nВторой абзац."
    finally:
        await engine.dispose()


def test_transcript_rejects_malformed_blocks():
    with pytest.raises(ValueError, match="Блок 4"):
        parse_transcript(TRANSCRIPT + "\nНеизвестный:\nТекст\n")
