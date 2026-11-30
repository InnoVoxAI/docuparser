from __future__ import annotations

import os
import sys
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SERVICE_ROOT.parent
sys.path.insert(0, str(SERVICE_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "contracts"))
sys.path.insert(0, str(PROJECT_ROOT / "shared"))

# AR-64: sem token e em ambiente de teste as rotas internas ficam abertas. A
# string vazia impede o _load_project_env de puxar o token do .env de dev.
os.environ["DOCUPARSE_INTERNAL_SERVICE_TOKEN"] = ""
os.environ["DEPLOYMENT_ENVIRONMENT"] = "test"
os.environ.pop("DOCUPARSE_INTERNAL_TOKEN_MODE", None)
