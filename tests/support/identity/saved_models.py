"""Historical records used by grant, rotation, and launch tests."""

import json

from mobe.identity import SecretResolver
from mobe.kernel import write_private_file_atomic


def _seed(home, entry_id, field_name, value, version, route):
    path = home / "secrets" / "providers" / f"{entry_id}.json"
    if not path.exists():
        path = SecretResolver(home, None).create_user_provider(entry_id, {})
    previous = json.loads(path.read_bytes())
    values = previous["values"] if "$schema" in previous else previous
    if value is not None:
        values[field_name] = value
    assert field_name in values
    document = {"$schema": f"mobe-model-secret/v{version}", "values": values,
                "routes": {**previous.get("routes", {}), field_name: route}}
    write_private_file_atomic(path, json.dumps(document).encode())
    return path


def seed_model_service(home, entry_id, *, field_name, endpoint, value=None,
                       protocol="openai-completions", vendor_id="deepseek"):
    route = {"endpoint": endpoint, "protocol": protocol, "vendorId": vendor_id}
    return _seed(home, entry_id, field_name, value, 1, route)


def seed_model_connection(home, entry_id, *, field_name, connection, value=None, revision=1):
    route = {"preset": {"id": "custom", "version": 1}, **connection,
             "connectionRef": "0123456789abcdef0123456789abcdef", "configRevision": revision}
    return _seed(home, entry_id, field_name, value, 2, route)
