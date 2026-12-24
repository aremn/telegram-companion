from typing import get_args

import pytest
from pydantic import ValidationError

from bot.llm.response_model import Action, Response


def test_each_action_type_is_selected_by_a_unique_literal():
    literals = [get_args(a.model_fields["type"].annotation)[0] for a in get_args(Action)]
    assert len(literals) == len(set(literals)) == 18


def test_valid_action_is_parsed():
    parsed = Response.model_validate({"actions": [{"type": "delete_last_message"}]})
    assert parsed.actions[0].type == "delete_last_message"


@pytest.mark.parametrize("action", [{"type": "run_shell"}, {"type": "schedule_task"}, {}])
def test_unknown_or_incomplete_action_is_rejected(action):
    with pytest.raises(ValidationError):
        Response.model_validate({"actions": [action]})
