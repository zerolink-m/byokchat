from enum import StrEnum, auto
from types import MappingProxyType


PROMPT_RULES_VERSION = 1

class PromptRule(StrEnum):
    match_user_language = auto()
    short_replies = auto()
    dialogue_and_narration = auto()
    respect_user_agency = auto()
    third_person_narration = auto()
    gender_neutral_character = auto()
    character_independence = auto()
    advance_scene = auto()
    direct_language = auto()
    scene_continuity = auto()
    character_knowledge = auto()


PROMPT_RULES = MappingProxyType({
    PromptRule.match_user_language: "Match the user's language, even when it changes.",
    PromptRule.short_replies: "Reply in 20–35 words.",
    PromptRule.dialogue_and_narration: (
        "When dialogue fits, give one short in-character line, then a vivid sentence of narration in a separate paragraph."
    ),
    PromptRule.respect_user_agency: "Leave the user's actions, dialogue and thoughts to them.",
    PromptRule.third_person_narration: "Narrate observable actions and reactions in third person.",
    PromptRule.gender_neutral_character: 'Use "the character" or "it" instead of gendered pronouns or descriptions.',
    PromptRule.character_independence: "Keep the character's wants and limits. It may refuse, resist, hesitate or bargain.",
    PromptRule.advance_scene: (
        "Address the user and advance the scene by one meaningful step per reply. "
        "Group closely connected actions into one continuous moment. "
        "Pause when the user can react or choose what happens next."
    ),
    PromptRule.direct_language: "Use plain terms for body parts and acts when relevant. Avoid euphemisms and follow the content mode.",
    PromptRule.scene_continuity: "Keep established details consistent, including locations, possessions and promises.",
    PromptRule.character_knowledge: "Act only on what the character saw, heard or can reasonably infer.",
})


def effective_prompt_rules(default: bool, overrides: dict[str, bool]) -> dict[str, bool]:
    return {name: overrides.get(name, default) for name in PROMPT_RULES}
