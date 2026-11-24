import pytest

from oncall.llm import LLMConfig, LLMConfigError, make_client


def test_from_env_reads_all_three_vars():
    cfg = LLMConfig.from_env(
        {"LLM_BASE_URL": "http://x/v1", "LLM_API_KEY": "k", "LLM_MODEL": "m"}
    )
    assert (cfg.base_url, cfg.api_key, cfg.model) == ("http://x/v1", "k", "m")


def test_from_env_names_every_missing_var():
    with pytest.raises(LLMConfigError) as exc:
        LLMConfig.from_env({"LLM_BASE_URL": "http://x/v1", "LLM_API_KEY": "  "})
    assert "LLM_API_KEY" in str(exc.value) and "LLM_MODEL" in str(exc.value)


def test_repr_hides_key():
    cfg = LLMConfig("http://x/v1", "secret-key", "m")
    assert "secret-key" not in repr(cfg)


def test_make_client_uses_config():
    client = make_client(LLMConfig("http://x/v1", "k", "m"), max_retries=0)
    assert str(client.base_url).startswith("http://x/v1")
    assert client.max_retries == 0
