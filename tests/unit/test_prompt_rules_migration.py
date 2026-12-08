from pathlib import Path
from runpy import run_path


revision = run_path(str(Path(__file__).resolve().parents[2] / "alembic/versions/0006_prompt_rules.py"))
remove_legacy_paragraphs = revision["remove_legacy_paragraphs"]
LEGACY_PARAGRAPHS = revision["LEGACY_PARAGRAPHS"]


def test_standard_paragraphs_are_removed_as_complete_paragraphs():
    assert remove_legacy_paragraphs("\r\n\r\n".join(sorted(LEGACY_PARAGRAPHS))) is None
    for paragraph in LEGACY_PARAGRAPHS:
        wrapped = paragraph.replace(" ", " \t\r\n", 1)
        prompt = f"  Write about fog.\r\n \r\n{wrapped}\r\n\r\nUse short names.  "
        assert remove_legacy_paragraphs(prompt) == "  Write about fog.\r\n\r\nUse short names.  "


def test_custom_prompts_and_edited_defaults_are_preserved_exactly():
    for paragraph in LEGACY_PARAGRAPHS:
        for custom in (f"{paragraph} Always end in a question.", f"\tMy own rule.\n{paragraph}\n"):
            assert remove_legacy_paragraphs(custom) == custom
