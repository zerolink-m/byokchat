"""Interactively import a text transcript using the configured database connection."""

import asyncio
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from byokchat.db.metadata import metadata
from byokchat.db.session import create_database
from byokchat.settings import Settings
from byokchat.statistics.service import record


User = metadata.tables["users"]
Provider = metadata.tables["providers"]
Bot = metadata.tables["bots"]
Conversation = metadata.tables["conversations"]
Message = metadata.tables["messages"]
SEPARATOR = re.compile(r"(?m)^[ \t]*==\+_-_\+==[ \t]*$")
HEADER = re.compile(r"(?P<speaker>Пользователь|Бот [^\r\n]+):[ \t]*")


@dataclass(frozen=True)
class Entry:
    role: str
    content: str


def parse_transcript(text: str) -> tuple[str | None, list[Entry]]:
    entries = []
    bot_label = None
    for number, block in enumerate(SEPARATOR.split(text), 1):
        if not block.strip():
            continue
        header, _, content = block.strip("\n").partition("\n")
        match = HEADER.fullmatch(header)
        if not match or not content.strip():
            raise ValueError(f"Блок {number}: нужен заголовок и непустой текст сообщения.")
        if len(content.encode("utf-8")) > 16_777_215:
            raise ValueError(f"Блок {number}: сообщение превышает лимит базы.")
        speaker = match["speaker"]
        if speaker == "Пользователь":
            entries.append(Entry("user", content))
        else:
            label = speaker.removeprefix("Бот ").strip()
            if bot_label is not None and label != bot_label:
                raise ValueError(f"Блок {number}: в одном диалоге ожидается один бот.")
            bot_label = label
            entries.append(Entry("assistant", content))
    if not entries:
        raise ValueError("В файле нет сообщений.")
    return bot_label, entries


async def import_transcript(factory, *, user_id, provider_id, model, memory, entries, bot_id=None):
    async with factory.begin() as db:
        account_mode = await db.scalar(select(User.c.nsfw_mode).where(User.c.id == user_id))
        if account_mode is None:
            raise ValueError("Пользователь больше не существует.")
        provider_owner = await db.scalar(select(Provider.c.user_id).where(Provider.c.id == provider_id))
        if provider_owner != user_id:
            raise ValueError("Провайдер должен принадлежать выбранному пользователю.")
        bot = None
        if bot_id is not None:
            bot = (await db.execute(select(Bot).where(
                Bot.c.id == bot_id,
                (Bot.c.user_id == user_id) | (Bot.c.visibility == "public"),
            ))).mappings().one_or_none()
            if bot is None:
                raise ValueError("Выбранный бот больше не доступен.")

        result = await db.execute(Conversation.insert().values(
            user_id=user_id, provider_id=provider_id, model=model, memory=memory,
            nsfw_mode=account_mode, bot_id=bot_id, origin_bot_id=bot_id,
            system_prompt=bot["system_prompt"] if bot else None,
            generation_settings_snapshot=bot["generation_settings"] if bot else None,
        ))
        conversation_id = result.inserted_primary_key[0]
        attribution = dict(user_id=user_id, bot_id=bot_id, conversation_id=conversation_id, source="import")
        record(db, "conversation_imported", **attribution, key=conversation_id)
        last_user_id = None
        for index, entry in enumerate(entries):
            greeting = index == 0 and entry.role == "assistant"
            result = await db.execute(Message.insert().values(
                conversation_id=conversation_id, role=entry.role, content=entry.content,
                kind="greeting" if greeting else "text",
                reply_to_id=last_user_id if entry.role == "assistant" else None,
                is_current=True,
            ))
            message_id = result.inserted_primary_key[0]
            if not greeting:
                record(db, "message_imported", **attribution, message_id=message_id, role=entry.role,
                       key=f"{conversation_id}:{index}")
            if entry.role == "user":
                last_user_id = message_id
            elif not greeting:
                await db.execute(Message.update().where(Message.c.id == message_id)
                                 .values(variant_group_id=message_id))
        return conversation_id


def choose_id(rows, prompt, *, allow_empty=False):
    available = {row["id"]: row for row in rows}
    while True:
        value = input(prompt).strip()
        if not value and allow_empty:
            return None
        if value.isascii() and value.isdecimal() and len(value) <= 20:
            if (selected := available.get(int(value))) is not None:
                return selected
        print("Введите ID из списка.")


async def interactive(factory):
    async with factory() as db:
        users = (await db.execute(select(User.c.id, User.c.email).order_by(User.c.id))).mappings().all()
    if not users:
        raise ValueError("В базе нет пользователей.")
    for user in users:
        print(f'{user["id"]} — {user["email"]}')
    user_id = choose_id(users, "1. ID пользователя: ")["id"]

    async with factory() as db:
        providers = (await db.execute(select(Provider.c.id, Provider.c.base_url, Provider.c.models)
                                      .where(Provider.c.user_id == user_id).order_by(Provider.c.id))).mappings().all()
    if not providers:
        raise ValueError("У выбранного пользователя нет провайдеров.")
    for provider in providers:
        print(f'{provider["id"]} — {urlsplit(provider["base_url"]).hostname}')
    provider = choose_id(providers, "2. ID провайдера: ")
    models = sorted(provider["models"])
    for index, model in enumerate(models, 1):
        print(f"{index}. {model}")
    model = input("3. Номер из списка или точный ID модели: ").strip()
    if model not in models and model.isascii() and model.isdecimal() and len(model) <= 5:
        index = int(model)
        if 1 <= index <= len(models):
            model = models[index - 1]
    if not model or len(model) > 64 or any(char.isspace() or not char.isprintable() for char in model):
        raise ValueError("Укажите ID модели длиной до 64 символов без пробелов.")
    if model not in models:
        print("Модель будет записана в историю. Для генерации добавьте её в каталог провайдера.")

    memory = input("4. Память диалога (Enter — пустая): ")
    if len(memory.encode("utf-8")) > 65_535:
        raise ValueError("Память превышает лимит базы.")
    raw_path = input("5. Путь к файлу (UTF-8): ").strip()
    if len(raw_path) >= 2 and raw_path[0] == raw_path[-1] and raw_path[0] in ('"', "'"):
        raw_path = raw_path[1:-1]
    label, entries = parse_transcript(Path(raw_path).expanduser().read_text(encoding="utf-8-sig"))

    bot_id = None
    if label:
        async with factory() as db:
            bots = (await db.execute(select(Bot.c.id, Bot.c.name).where(
                (Bot.c.user_id == user_id) | (Bot.c.visibility == "public"),
            ).order_by(Bot.c.id))).mappings().all()
        matches = [bot for bot in bots if bot["name"] == label]
        if len(matches) == 1:
            bot_id = matches[0]["id"]
        elif bots:
            print(f'Бот в файле: {label}')
            for bot in bots:
                print(f'{bot["id"]} — {bot["name"]}')
            selected = choose_id(bots, "ID бота (Enter — импортировать без привязки): ", allow_empty=True)
            bot_id = selected["id"] if selected else None

    conversation_id = await import_transcript(
        factory, user_id=user_id, provider_id=provider["id"], model=model,
        memory=memory, entries=entries, bot_id=bot_id,
    )
    print(f"Создан диалог #{conversation_id}. Импортировано сообщений: {len(entries)}.")


async def run():
    engine, factory = create_database(Settings().database_url)
    try:
        await interactive(factory)
    finally:
        await engine.dispose()


def main():
    try:
        asyncio.run(run())
    except (EOFError, KeyboardInterrupt):
        print("\nИмпорт отменён.", file=sys.stderr)
        return 130
    except (ValueError, OSError, SQLAlchemyError) as error:
        if isinstance(error, (SQLAlchemyError, ValidationError)):
            print("Не удалось импортировать. Проверьте подключение из .env и миграции.", file=sys.stderr)
        else:
            print(f"Не удалось импортировать: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
