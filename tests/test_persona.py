from dataclasses import fields

from admin.app.user_page import PERSONA_FIELDS
from shared.persona import (
    PersonaProfile,
    build_persona_rules_text,
    default_persona,
    load_persona_profile,
)


def test_every_field_can_be_changed_and_reaches_the_prompt():
    names = [field.name for field in fields(PersonaProfile)]
    assert sorted(field for field, *_ in PERSONA_FIELDS) == sorted(names)
    changed = load_persona_profile({f"persona_{name}": f"new {name}" for name in names})
    text = build_persona_rules_text(changed)
    # The city is written in the form of city_in.
    assert [name for name in names if f"new {name}" not in text.replace("new city_in", "")] == [
        "city",
        "city_in",
    ]
    assert "new city_in" in text


def test_a_rule_with_a_comma_stays_one_rule():
    persona = load_persona_profile({"persona_extra_rules": "Коротко, без точек\nБез эмодзи"})
    assert "- Коротко, без точек\n- Без эмодзи\n" in build_persona_rules_text(persona)


def test_a_new_city_or_job_drops_what_was_said_about_the_old_one():
    persona = load_persona_profile({"persona_city": "Казань", "persona_job": "повар"})
    text = build_persona_rules_text(persona)
    assert "твой город: Казань, повар" in text
    assert default_persona().city_in not in text
    assert "Коротко о тебе" not in text


def test_an_empty_value_means_the_default():
    assert load_persona_profile({"persona_name": " "}) == default_persona()
