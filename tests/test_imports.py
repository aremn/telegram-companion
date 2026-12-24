import importlib

import pytest


@pytest.mark.parametrize(
    "module",
    ["bot.bot.main", "bot.bot.core.reply", "bot.bot.self_chat.worker", "bot.llm.response"],
)
def test_entry_modules_import(module):
    importlib.import_module(module)
