"""Read-only bindings to the dev24 freeze and the service retrieval code."""
import sys
from pathlib import Path

HOME = Path(__file__).resolve().parent
BASE = HOME.parent / "dev24-c-v82-20261117/frozen/baseline"
ENGINE = HOME.parent / "workspace/engine_adaptation/v4/engine"
sys.dont_write_bytecode = True
sys.path[:0] = [str(BASE), str(ENGINE)]

from locagent_e2e.common import CONFIG
from locagent_e2e.driver import image_name, inspect_image, source_snapshot
from locagent_e2e.sandbox import DockerSandbox
