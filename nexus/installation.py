"""Human-owned installation paths, kept outside the model's workspace."""
import json
from pathlib import Path

from .state import Blocked

ROOT = Path(__file__).resolve().parent.parent


def defaults(root=ROOT):
    profile = root / 'config/install.local.json'
    if not profile.exists():
        return {'state': '.nexus', 'workspace': 'sandbox'}
    if profile.stat().st_size > 4096:
        raise Blocked('설치 경로 설정 크기 제한')
    value = json.loads(profile.read_text(encoding='utf-8-sig'))
    if (not isinstance(value, dict) or set(value) != {'state', 'workspace'}
        or any(not isinstance(v, str) or not Path(v).is_absolute() for v in value.values())):
        raise Blocked('설치 경로는 state/workspace 절대 경로로 지정하세요')
    return value
