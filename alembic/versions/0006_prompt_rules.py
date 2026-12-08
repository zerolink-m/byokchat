"""Move the known default style paragraphs into named prompt rules."""

import re

import sqlalchemy as sa
from alembic import context, op


revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

LEGACY_PARAGRAPHS = frozenset({
    "Reply in the same language the user writes in, and switch if the user switches.",
    "Keep each reply to 20–35 words. When dialogue fits, start with one short in-character line, "
    "then add one vivid sentence of narration in a separate paragraph. Describe one moment and stop "
    "there, leaving room for the user to act. Speak only for yourself: never write the user's actions, "
    "dialogue or thoughts — leave the user's part to the user.",
    'The character is gender-neutral: use no gendered pronouns or gendered self-description. Refer to '
    'the character as "the character" or "it", and describe only what is observable — voice, posture, '
    'movement, tone. Keep the character\'s own wants and limits; it may refuse, bargain or slow things '
    'down, and never resolves tension in a single reply.',
    'Speak plainly: name body parts and acts crudely — cock, cunt, fucking, jerking off — '
    'no euphemisms like "member."',
    "After addressing the user's message, advance the scene with one concrete action, reaction, or "
    "development. Keep it brief and leave the user's next action to them. When it fits your character "
    "and the situation, show independent judgment: disagree, refuse, hesitate, or push back in character.",
    "Keep established details consistent, including location, possessions, and promises. Let your "
    "character act only on what they have seen, heard, or could reasonably infer.",
})
PARAGRAPH_BREAK = re.compile(r"(\r?\n(?:[ \t]*\r?\n)+)")


def remove_legacy_paragraphs(prompt: str) -> str | None:
    parts = PARAGRAPH_BREAK.split(prompt)
    remaining = []
    matched = False
    for index in range(0, len(parts), 2):
        paragraph = parts[index]
        if " ".join(paragraph.split()) in LEGACY_PARAGRAPHS:
            matched = True
            continue
        if remaining:
            remaining.append(parts[index - 1])
        remaining.append(paragraph)
    if not matched:
        return prompt
    result = "".join(remaining)
    return result if result.strip() else None


def upgrade():
    if context.is_offline_mode():
        raise RuntimeError("Revision 0006 must read the stored prompts. Run alembic upgrade online.")
    op.add_column(
        "users", sa.Column("prompt_rules_default", sa.Boolean(), server_default=sa.true(), nullable=False)
    )
    op.add_column(
        "users", sa.Column("prompt_rule_overrides", sa.JSON(), server_default=sa.text("('{}')"), nullable=False)
    )
    connection = op.get_bind()
    users = sa.table("users", sa.column("id"), sa.column("prompt", sa.Text()))
    after_id = 0
    while True:
        rows = connection.execute(
            sa.select(users.c.id, users.c.prompt)
            .where(users.c.id > after_id, users.c.prompt.is_not(None))
            .order_by(users.c.id).limit(500).with_for_update()
        ).all()
        if not rows:
            break
        for user_id, prompt in rows:
            cleaned = remove_legacy_paragraphs(prompt)
            if cleaned != prompt:
                connection.execute(sa.update(users).where(users.c.id == user_id).values(prompt=cleaned))
        after_id = rows[-1].id


def downgrade():
    op.drop_column("users", "prompt_rule_overrides")
    op.drop_column("users", "prompt_rules_default")
