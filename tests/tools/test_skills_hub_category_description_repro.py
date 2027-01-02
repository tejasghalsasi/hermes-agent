"""#169639: installing an official/hub skill must make its category DESCRIPTION describe the installed members."""
from __future__ import annotations

import pytest

import tools.skills_hub as hub
from tools.skills_hub_install import install_from_quarantine, quarantine_bundle
from tools.skills_hub_models import SkillBundle


@pytest.fixture
def hub_dirs(tmp_path, monkeypatch):
    skills_dir = tmp_path / "skills"
    hub_dir = skills_dir / ".hub"
    for name, value in {
        "SKILLS_DIR": skills_dir, "HUB_DIR": hub_dir, "LOCK_FILE": hub_dir / "lock.json",
        "QUARANTINE_DIR": hub_dir / "quarantine", "AUDIT_LOG": hub_dir / "audit.log",
        "TAPS_FILE": hub_dir / "taps.json", "INDEX_CACHE_DIR": hub_dir / "index-cache",
    }.items():
        monkeypatch.setattr(hub, name, value, raising=False)
    return skills_dir


def _bundle(name: str, description: str, category: str = "media") -> SkillBundle:
    return SkillBundle(
        name=name,
        files={"SKILL.md": f"---\nname: {name}\ndescription: \"{description}\"\n---\n\n# {name}\n"},
        source="official", identifier=f"official/{category}/{name}", trust_level="builtin",
    )


def _install(name: str, description: str, category: str = "media"):
    bundle = _bundle(name, description, category)
    q_path = quarantine_bundle(bundle)
    result = type("Scan", (), {"verdict": "safe", "scan_provenance": None})()
    return install_from_quarantine(q_path, name, category, bundle, result)


def test_media_installs_refresh_the_category_description_and_keep_earlier_members(hub_dirs):
    media = hub_dirs / "media"
    media.mkdir(parents=True)
    (media / "DESCRIPTION.md").write_text(
        "---\ndescription: Skills for working with media content — YouTube transcripts and summaries.\n---\n",
        encoding="utf-8",
    )
    (media / "youtube-content").mkdir()
    (media / "youtube-content" / "SKILL.md").write_text(
        "---\nname: youtube-content\ndescription: \"YouTube transcripts to summaries, threads, blogs.\"\n---\n",
        encoding="utf-8",
    )

    _install("gif-search", "Search/download GIFs from Tenor via curl + jq.")
    desc = (media / "DESCRIPTION.md").read_text(encoding="utf-8")
    assert "youtube-content" in desc and "YouTube transcripts" in desc
    assert "gif-search" in desc and "Search/download GIFs" in desc

    _install("songsee", "Audio spectrograms/features (mel, chroma, MFCC) via CLI.")
    desc = (media / "DESCRIPTION.md").read_text(encoding="utf-8")
    assert "gif-search" in desc and "songsee" in desc and "Audio spectrograms" in desc
    assert desc.count("gif-search") == 1, "re-merging must not duplicate members"

    # Reinstalling an existing member leaves the merged description unchanged.
    _install("gif-search", "Search/download GIFs from Tenor via curl + jq.")
    assert (media / "DESCRIPTION.md").read_text(encoding="utf-8") == desc


def test_install_creates_description_for_an_optional_only_category(hub_dirs):
    _install("minecraft-server", "Set up and manage a Minecraft server.", category="gaming")
    desc = (hub_dirs / "gaming" / "DESCRIPTION.md").read_text(encoding="utf-8")
    assert "minecraft-server" in desc and "Minecraft server" in desc
