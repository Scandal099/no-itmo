"""Entry point for Amvera native Python (pip) runtime when Docker builder is unavailable."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parent
# Поддерживаем импорт `server.api:app` как из /app (Docker), так и из /app где файлы лежат в корне (Amvera Python pip).
if (ROOT / "api.py").is_file() and ROOT.name != "server":
    # Делаем пакет-обёртку в sys.modules, чтобы относительные импорты (.db, .router, .bot) работали из корня.
    import importlib.util
    import types

    pkg = types.ModuleType("server")
    pkg.__path__ = [str(ROOT)]  # type: ignore[attr-defined]
    sys.modules["server"] = pkg
elif str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))


def main() -> None:
    port = int(os.getenv("PORT", "7860") or 7860)
    uvicorn.run("server.api:app", host="0.0.0.0", port=port, workers=1, timeout_keep_alive=65)


if __name__ == "__main__":
    main()
