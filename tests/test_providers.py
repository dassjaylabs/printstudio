import pytest

from printstudio import providers


def test_ids_unique_and_presets_valid():
    for step, opts in providers.STEPS.items():
        ids = [o.id for o in opts]
        assert len(ids) == len(set(ids)), step
    for name, (_, ch) in providers.PRESETS.items():
        assert set(ch) == set(providers.STEPS)
        for step, oid in ch.items():
            providers.option(step, oid)


def test_missing_keys_make_cloud_unavailable():
    assert providers.option("brief", "claude").check()[0] is False
    assert providers.option("mesh", "tripo-v3.5").check()[0] is False
    with pytest.raises(RuntimeError):
        providers.require("mesh", "tripo-v3.5")
    assert providers.option("brief", "none").check()[0] is True


def test_defaults_fall_back_to_available_and_persist():
    d = providers.defaults()
    assert d["brief"] == "none" and d["qa"] == "skip"
    providers.save_defaults({**d, "design": "photo"})
    assert providers.defaults()["design"] == "photo"


def test_never_low_poly_tripo():
    from printstudio.providers import tripo
    assert not any(v[1].lower().startswith("p") for v in tripo.MODELS.values())
    with pytest.raises(ValueError):
        tripo.submit("x.png", "P2-20260101")
