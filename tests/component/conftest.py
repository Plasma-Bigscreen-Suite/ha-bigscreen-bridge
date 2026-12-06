import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Home Assistant loads custom_components/bigscreen_bridge in every component test."""
    yield
