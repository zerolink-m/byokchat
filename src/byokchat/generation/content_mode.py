from byokchat.generation.prompt_rules import PROMPT_RULES, PromptRule


SAFE_MODE_PROMPT = (
    "Safe mode is enabled. Do not describe explicit sexual acts, erotic nudity, or graphic violence. "
    "Keep romance and tension non-graphic. Fade out or redirect in character if needed. "
    "Do not repeat explicit details from the user, history, or memory. This rule overrides "
    "conflicting account, character, or story instructions."
)

ADULT_MODE_PROMPT = (
    "Mature themes are allowed within the provider's rules. Stay in character and keep the tone "
    "of the scene. Include mature themes only when they fit the story."
)

SAFE_MEMORY_INSTRUCTION = (
    " Safe mode is enabled. Keep the summary non-graphic and omit explicit sexual details, "
    "erotic nudity, and graphic violence."
)


def chat_system_prompt(
    character_prompt: str | None, nsfw_mode: bool, account_prompt: str | None,
    rules: dict[str, bool], *, continuing: bool = False, request_prompt: str | None = None,
) -> str:
    parts = [ADULT_MODE_PROMPT if nsfw_mode else SAFE_MODE_PROMPT]
    if continuing:
        parts.append(
            "Continue your last assistant reply. Output only the new text, without repeating the existing reply."
        )
    if request_prompt:
        parts.append(
            "Instructions for this response (subject to the content mode and the requested action, "
            "above account, style and character instructions):\n" + request_prompt
        )
    style = [
        "Write 20–35 new words for this continuation." if continuing and name == PromptRule.short_replies else rule
        for name, rule in PROMPT_RULES.items() if rules[name]
    ]
    if style:
        parts.append("\n".join(style))
    if account_prompt:
        parts.append(
            "Account instructions (below content mode, above style and character):\n"
            + account_prompt
        )
    if character_prompt:
        parts.append(f"Character instructions:\n{character_prompt}")
    return "\n\n".join(parts)
