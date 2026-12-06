"""Commit the recoverable harness for a confirmed member handover."""

from dataclasses import replace

from mobe.kernel import HarnessLaunchSpec, MemberLaunchKey

from ..documents import _resource_map


def expire_staged_handovers(state):
    staged = [r for r in state.lifecycle_resources if r.domain == 'harness' and 'handoverAttempt' in r.payload]
    if not staged:
        return state
    rows = {f'harness:{row.harness}:{row.member or row.name}': row for row in state.harnesses}
    resources = _resource_map(state)
    for resource in staged:
        row = rows.get(resource.resource_key)
        resources[('harness', resource.resource_key)] = replace(
            resource, active=resource.active and row is not None, payload={} if row is None else row.to_json(),
        )
    return replace(state, lifecycle_resources=tuple(resources[key] for key in sorted(resources)))


class _MemberHandoverStoreMixin:
    def confirm_member_handover(self, name, member, harness, attempt_token, resource_token, sources) -> bool:
        with self._lock:
            state = self.load()
            resources = _resource_map(state)
            target_key = ('harness', f'harness:{harness}:{member}')
            target = resources.get(target_key)
            if (target is None or not target.active or target.resource_token != resource_token
                    or target.payload.get('handoverAttempt') != attempt_token):
                return False
            winner = HarnessLaunchSpec.from_json(target.payload, 'handover.harness')
            if (winner.name, winner.member or winner.name, winner.harness) != (name, member, harness):
                return False
            rows = {MemberLaunchKey(row.member or row.name, row.harness): row for row in state.harnesses}
            observed = dict(sources)
            for key, row in rows.items():
                if key.member != member or key.harness == harness or row.name != name:
                    continue
                resource = resources.get(('harness', f'harness:{key.harness}:{member}'))
                token = resource.resource_token if resource is not None else None
                if key.harness not in observed or token != observed[key.harness]:
                    return False
                rows[key] = stopped = replace(row, status='stopped')
                if resource is not None:
                    resources[('harness', resource.resource_key)] = replace(resource, payload=stopped.to_json())
            rows[MemberLaunchKey(member, harness)] = winner
            resources[target_key] = replace(target, payload=winner.to_json())
            self.save(replace(state, harnesses=tuple(rows[key] for key in sorted(rows)),
                              lifecycle_resources=tuple(resources[key] for key in sorted(resources))))
            return True
