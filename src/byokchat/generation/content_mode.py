SAFE_MODE_PROMPT = (
    "Safe mode is enabled. Do not describe explicit sexual acts, erotic nudity, or graphic violence. "
    "Keep romance and tension non-graphic. Fade out or redirect in character if needed. "
    "Do not repeat explicit details from the user, history, or memory. This rule overrides "
    "conflicting character or story instructions."
)

ADULT_MODE_PROMPT = (
    "Mature themes are allowed within the provider's rules. Stay in character and keep the tone "
    "of the scene. Include mature themes only when they fit the story."
)

SAFE_MEMORY_INSTRUCTION = (
    " Safe mode is enabled. Keep the summary non-graphic and omit explicit sexual details, "
    "erotic nudity, and graphic violence."
)


def chat_system_prompt(character_prompt: str | None, nsfw_mode: bool) -> str:
    mode_prompt = ADULT_MODE_PROMPT if nsfw_mode else SAFE_MODE_PROMPT
    if not character_prompt:
        return mode_prompt
    return f"{mode_prompt}\n\nCharacter instructions:\n{character_prompt}"
