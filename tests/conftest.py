import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components"))


@pytest.fixture
def hass_stub():
    return SimpleNamespace()
