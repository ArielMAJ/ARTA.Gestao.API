import tomllib
from pathlib import Path

from src.config.env import Config


def test_the_version_is_the_same_in_both_places():
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    assert project["version"] == Config.VERSION
