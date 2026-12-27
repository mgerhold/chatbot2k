"""Rules for the overlay renderer's sources (`frontend/overlay/`)."""

import re
from pathlib import Path
from typing import Final

_RENDERER: Final = Path(__file__).resolve().parents[2] / "frontend" / "overlay"


def test_the_renderer_never_calls_math_random() -> None:
    """#574: randomness comes from the stage's seeded generator (random.js), so frames are reproducible."""
    sources: Final = sorted(_RENDERER.glob("*.js"))
    assert sources
    offenders: Final = [path.name for path in sources if re.search(r"Math\s*\.\s*random", path.read_text())]
    assert offenders == []
