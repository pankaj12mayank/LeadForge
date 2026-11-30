"""Automated ops alert probe. Exit 0 = healthy, 1 = alerts, 2 = DB error."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db import SessionLocal  # noqa: E402
from app.services import observability  # noqa: E402


def main() -> int:
    db = SessionLocal()
    try:
        result = observability.alert_probe(db)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    finally:
        db.close()
    print(json.dumps(result, default=str))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
