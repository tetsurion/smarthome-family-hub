"""Общие заготовки тестов."""

import pytest


@pytest.fixture(autouse=True)
def _custom(enable_custom_integrations):
    """Разрешить загрузку custom_components."""
