"""Write docs/settings.schema.json from the Settings model."""

import json
from pathlib import Path

from secretarybird.settings import Settings

FILE = Path(__file__).resolve().parents[1] / "docs" / "settings.schema.json"


def text() -> str:
    return json.dumps(Settings.model_json_schema(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    FILE.write_text(text(), encoding="utf-8")
