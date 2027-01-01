"""Alias ambiguity sorting across mixed-depth version ids (#181279).

``mimo-v2.5.0`` against ``mimo-v2.5-pro`` used to raise ``TypeError`` from the ambiguity
sort: the variable-length numeric version tuple was flattened into the leading sort key, so
a later index compared the integer suffix rank against a suffix string.
"""

import pytest

import hermes_cli.model_switch as ms
from hermes_cli import models
from hermes_cli.model_switch import _model_sort_key


def _sorted(ids, prefix):
    return sorted(ids, key=lambda m: _model_sort_key(m, prefix))


@pytest.mark.parametrize("version", ["2.5.0", "2.5.1", "2.5"])
def test_resolve_alias_ambiguous_mixed_depth(monkeypatch, version):
    ids = ["mimo-v" + version, "mimo-v2.5-pro"]
    monkeypatch.setattr(ms, "_external_process_catalog", lambda provider: ([], {}))
    monkeypatch.setattr(ms, "match_direct_alias", lambda *a: None)
    monkeypatch.setattr(ms, "list_provider_models", lambda p: ids.copy())
    monkeypatch.setattr(ms, "is_aggregator", lambda p: False)
    monkeypatch.setattr(models, "static_catalog", lambda p: [])
    with pytest.raises(ms.AmbiguousAliasError) as exc:
        ms.resolve_alias("mimo", "synthetic")
    assert set(exc.value.candidates) == set(ids)


def test_point_release_and_suffix_ordering():
    assert _sorted(["mimo-v2.5", "mimo-v2.5.1", "mimo-v2.5-pro"], "mimo") == [
        "mimo-v2.5.1", "mimo-v2.5-pro", "mimo-v2.5"]


def test_versionless_models_sort_last():
    assert _sorted(["mimo-omni", "mimo-v2.5", "mimo-v2"], "mimo") == [
        "mimo-v2.5", "mimo-v2", "mimo-omni"]


def test_trailing_zero_patch_ties_the_unpadded_version():
    assert _sorted(["mimo-v2.5.0", "mimo-v2.5-pro"], "mimo") == [
        "mimo-v2.5-pro", "mimo-v2.5.0"]


def test_v0_stays_versioned():
    assert _sorted(["mimo-omni", "mimo-v0"], "mimo") == ["mimo-v0", "mimo-omni"]
