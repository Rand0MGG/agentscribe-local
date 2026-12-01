"""Per-recipient cloud consent. Legacy booleans only ever grant the original DeepSeek endpoint."""
import re

from ..model_routes import LEGACY_ROUTE
from .schemas import fingerprint


def recipient(route):
    return fingerprint([route.connection_id, route.provider, route.base_url]) if route else ''


LEGACY_RECIPIENT = recipient(LEGACY_ROUTE)


def allowed(record, field, target):
    if not record or not target:
        return False
    if target == LEGACY_RECIPIENT:
        return record.get(field) is True
    grants = record.get('cloud_grants')
    fields = grants.get(target) if isinstance(grants, dict) else None
    return isinstance(fields, list) and field in fields


def set_grants(record, target, **flags):
    if target == LEGACY_RECIPIENT:
        record.update(flags)
        return
    grants = record.get('cloud_grants', {})
    if not isinstance(grants, dict):
        raise ValueError('已保存的上传许可格式无效，原许可保留。')
    fields = [name for name, enabled in flags.items() if enabled]
    if fields:
        grants[target] = fields
    else:
        grants.pop(target, None)
    if grants:
        record['cloud_grants'] = grants
    else:
        record.pop('cloud_grants', None)


def migrate_grants(record, marker, *fields):
    """Earlier tagged records used the legacy booleans for one specified recipient."""
    target = record[marker]
    flags = {field: record.get(field) is True for field in fields}
    if (not isinstance(target, str) or not re.fullmatch('[0-9a-f]{64}', target)
            and (target or any(flags.values()))):
        raise ValueError('原上传许可缺少有效的接收方，无法确认授权。')
    if target != LEGACY_RECIPIENT:
        set_grants(record, target, **flags)
        record.update(dict.fromkeys(fields, False))
    del record[marker]
