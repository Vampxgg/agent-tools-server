import pytest


@pytest.fixture(autouse=True)
def isolated_configuration(monkeypatch, tmp_path):
    """Keep CI and customer-side regression runs independent of deployment credentials."""
    from app.agent_tools.knowledge.config import KnowledgeSettings, get_knowledge_settings
    from app.settings import Settings, settings
    monkeypatch.chdir(tmp_path)
    for key in Settings.model_fields:
        monkeypatch.delenv(key.upper(), raising=False)
    for key in KnowledgeSettings.model_fields:
        monkeypatch.delenv("KB_" + key.upper(), raising=False)
    settings.cache_clear()
    get_knowledge_settings.cache_clear()
    yield
    settings.cache_clear()
    get_knowledge_settings.cache_clear()

