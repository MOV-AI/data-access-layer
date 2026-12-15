"""Tests of the cache of parsed configuration YAML."""

from dal.models.configuration import ConfigurationCache


def test_yaml_load_parses_a_configuration_again_when_its_text_changes():
    """
    Test that an edited configuration is parsed again, in a process that is not told when a
    configuration changes, like the backend.
    """
    cache = ConfigurationCache()
    cache.clean_config("test_configuration_cache_edited")

    first = cache.yaml_load("test_configuration_cache_edited", "robots:\n  sim: value\n")
    edited = cache.yaml_load(
        "test_configuration_cache_edited",
        "robots:\n  sim: value\nsim:\n  properties: other value\n",
    )

    assert first == {"robots": {"sim": "value"}}
    assert edited == {"robots": {"sim": "value"}, "sim": {"properties": "other value"}}


def test_yaml_load_reuses_the_parsed_value_while_the_text_is_unchanged():
    """
    Test that a configuration whose text did not change is not parsed again.
    """
    cache = ConfigurationCache()
    cache.clean_config("test_configuration_cache_unchanged")

    first = cache.yaml_load("test_configuration_cache_unchanged", "key: value\n")
    second = cache.yaml_load("test_configuration_cache_unchanged", "key: value\n")

    assert second is first
