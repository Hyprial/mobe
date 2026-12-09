/**
 * GUI rework P2 (2026-12-09; P2-plan §2.5): the shared avatar loader.
 * Keys map to daemon subjects, keys asked in one tick share one `avatar.list` of at most 100 subjects, missing
 * ports and failures fall back without errors, each image id is read once, a write updates every reader and a
 * revision conflict makes the next read fetch again. The test doubles stand in for the generated client only.
 * 2026-12-09: the doubles serve a real 1×1 PNG because reads now refuse bytes that are not a JPG or PNG; one case
 * runs against the Contract Mock, whose example image decodes to the sentinel and must leave the default look.
 */
import { act, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { DomainError, type MethodAccess } from '../../../src/client';
import type { GeneratedClient } from '../../../src/client/generated';
import { defaultMobeLook } from '../../../src/components/avatar';
import { connectContractMock } from '../../../src/dev/contract-mock/index.ts';
import {
  avatarKey,
  createAvatarPorts,
  useAvatar,
  useAvatars,
  type AvatarKey,
  type AvatarPorts,
} from '../../../src/features/avatar';

const WORKER = 'a.workeraaaaaaaaaaaaaaaaaaaa';
const REVIEWER = 'a.revieweraaaaaaaaaaaaaaaaaa';
const GROUP = 'g.5nwm5tv7i6fkxiryphjufinzvu';
const IMAGE = 'im.alicepictureaaaaaaaaaaaaaa';
const PICTURE = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';
const PICTURE_SHA = '497790947d4666760ce38f3c00e852c71fdb66cae849bae8e9ede352719e1581';
const PICTURE_BYTES = 70;

type Record = {
  subject: string;
  look: null | { shape: 'oval' | 'triangle' | 'bean' | 'droplet'; hue: 'amber' | 'blue' | 'purple' | 'pink' };
  image: null | { imageId: string; contentType: 'image/png'; bytes: number; sha256: string; updatedAtMs: number };
  revision: number;
};

const allow: MethodAccess = () => ({ available: true });

function unset(subject: string): Record {
  return { subject, look: null, image: null, revision: 0 };
}

function fakeClient(records: ReadonlyMap<string, Record>) {
  const calls = { list: [] as string[][], read: [] as string[], set: [] as unknown[] };
  const client = {
    avatar: {
      list: vi.fn(async ({ subjects }: { subjects: string[] }) => {
        calls.list.push(subjects);
        return { avatars: subjects.map((subject) => records.get(subject) ?? unset(subject)) };
      }),
      set: vi.fn(async (params: { subject: string; look?: Record['look']; expectedRevision: number }) => {
        calls.set.push(params);
        const current = records.get(params.subject) ?? unset(params.subject);
        if (params.expectedRevision !== current.revision) {
          throw new DomainError('AVATAR_REVISION_CONFLICT', 'changed', { avatar: current }, {
            method: 'avatar.set', requestId: null, status: 200, dispatch: 'dispatched',
            catalogDigest: null, attempts: 1, startedAt: 0, durationMs: 0,
          });
        }
        return { avatar: { ...current, look: params.look ?? current.look, revision: current.revision + 1 } };
      }),
      image: {
        read: vi.fn(async ({ imageId }: { imageId: string }) => {
          calls.read.push(imageId);
          return { contentType: 'image/png', dataBase64: PICTURE, offset: 0, sha256: PICTURE_SHA, totalBytes: PICTURE_BYTES };
        }),
        upload: { begin: vi.fn(), append: vi.fn(), commit: vi.fn() },
      },
    },
  };
  return { client: client as unknown as GeneratedClient, calls };
}

function aliceAndWorker(): Map<string, Record> {
  return new Map<string, Record>([
    ['user:alice', {
      subject: 'user:alice', look: null, revision: 3,
      image: { imageId: IMAGE, contentType: 'image/png', bytes: PICTURE_BYTES, sha256: PICTURE_SHA, updatedAtMs: 1 },
    }],
    [WORKER, { subject: WORKER, look: { shape: 'bean', hue: 'blue' }, image: null, revision: 1 }],
  ]);
}

function Probe({ ports, keyOf }: { ports: AvatarPorts | undefined; keyOf: AvatarKey }) {
  const avatar = useAvatar(ports, keyOf);
  return (
    <output data-testid={keyOf}>
      {`${avatar.source}|${avatar.look ? `${avatar.look.shape}-${avatar.look.hue}` : 'none'}|${avatar.image ?? 'no-image'}|r${avatar.revision}`}
    </output>
  );
}

function Many({ ports, keys }: { ports: AvatarPorts | undefined; keys: readonly AvatarKey[] }) {
  const avatars = useAvatars(ports, keys);
  return <output data-testid="many">{keys.map((key) => avatars.get(key)?.source).join(',')}</output>;
}

let urls = 0;
beforeEach(() => {
  urls = 0;
  vi.spyOn(URL, 'createObjectURL').mockImplementation(() => `blob:test/${++urls}`);
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
});
afterEach(() => { vi.restoreAllMocks(); });

describe('avatar keys', () => {
  it('builds the four key shapes from their subjects', () => {
    expect(avatarKey({ kind: 'user', owner: 'alice' })).toBe('user:alice');
    expect(avatarKey({ kind: 'agent', agentId: WORKER })).toBe(`agent:${WORKER}`);
    expect(avatarKey({ kind: 'group', conversationId: GROUP })).toBe(`group:${GROUP}`);
    expect(avatarKey({ kind: 'org', org: 'acme' })).toBe('org:acme');
  });
});

describe('useAvatar without ports', () => {
  it('falls back to the stable mobé of the daemon subject and sends nothing', () => {
    render(<Probe ports={undefined} keyOf={`agent:${WORKER}`} />);
    const look = defaultMobeLook(WORKER);
    expect(screen.getByTestId(`agent:${WORKER}`).textContent).toBe(`default|${look.shape}-${look.hue}|no-image|r0`);
  });

  it('gives organisations no look', () => {
    render(<Probe ports={undefined} keyOf="org:acme" />);
    expect(screen.getByTestId('org:acme').textContent).toBe('default|none|no-image|r0');
  });
});

describe('createAvatarPorts', () => {
  it('gives no port the method access refuses and returns one object per client and access', () => {
    const { client } = fakeClient(new Map());
    const refuse: MethodAccess = (method) => (method === 'avatar.set'
      ? { available: false, code: 'METHOD_NOT_FOUND' }
      : { available: true });
    const ports = createAvatarPorts({ client, methodAccess: refuse });
    expect(ports.set).toBeUndefined();
    expect(ports.list).toBeTypeOf('function');
    expect(ports.upload).toBeTypeOf('function');
    expect(createAvatarPorts({ client, methodAccess: refuse })).toBe(ports);
  });

  it('gives no upload port when one of the three upload methods is refused', () => {
    const { client } = fakeClient(new Map());
    const refuse: MethodAccess = (method) => ({ available: method !== 'avatar.image.upload.append' });
    expect(createAvatarPorts({ client, methodAccess: refuse }).upload).toBeUndefined();
  });
});

describe('useAvatar with ports', () => {
  it('merges keys from one tick into one avatar.list and reads the image once', async () => {
    const { client, calls } = fakeClient(aliceAndWorker());
    const ports = createAvatarPorts({ client, methodAccess: allow });
    render(
      <>
        <Probe ports={ports} keyOf="user:alice" />
        <Probe ports={ports} keyOf={`agent:${WORKER}`} />
        <Probe ports={ports} keyOf={`agent:${REVIEWER}`} />
        <Probe ports={ports} keyOf="agent:new" />
        <Probe ports={ports} keyOf="org:acme" />
        <Probe ports={ports} keyOf="user:alice" />
      </>,
    );
    await waitFor(() => expect(screen.getAllByTestId('user:alice')[0]!.textContent).toContain('blob:test/1'));
    expect(calls.list).toEqual([['user:alice', WORKER, REVIEWER]]);
    expect(calls.read).toEqual([IMAGE]);
    const alice = defaultMobeLook('user:alice');
    expect(screen.getAllByTestId('user:alice')[1]!.textContent).toBe(`daemon|${alice.shape}-${alice.hue}|blob:test/1|r3`);
    expect(screen.getByTestId(`agent:${WORKER}`).textContent).toBe('daemon|bean-blue|no-image|r1');
    const reviewer = defaultMobeLook(REVIEWER);
    expect(screen.getByTestId(`agent:${REVIEWER}`).textContent).toBe(`default|${reviewer.shape}-${reviewer.hue}|no-image|r0`);
  });

  it('does not ask again for a key that is already cached', async () => {
    const { client, calls } = fakeClient(aliceAndWorker());
    const ports = createAvatarPorts({ client, methodAccess: allow });
    const view = render(<Probe ports={ports} keyOf={`agent:${WORKER}`} />);
    await waitFor(() => expect(screen.getByTestId(`agent:${WORKER}`).textContent).toBe('daemon|bean-blue|no-image|r1'));
    view.rerender(<><Probe ports={ports} keyOf={`agent:${WORKER}`} /><Many ports={ports} keys={[`agent:${WORKER}`]} /></>);
    await act(async () => {});
    expect(screen.getByTestId('many').textContent).toBe('daemon');
    expect(calls.list).toEqual([[WORKER]]);
  });

  it('splits more than 100 keys into calls of at most 100 subjects', async () => {
    const { client, calls } = fakeClient(new Map());
    const ports = createAvatarPorts({ client, methodAccess: allow });
    const keys = Array.from({ length: 205 }, (_, index) => `user:u${index}` as AvatarKey);
    render(<Many ports={ports} keys={keys} />);
    await waitFor(() => expect(calls.list.length).toBe(3));
    expect(calls.list.map((subjects) => subjects.length)).toEqual([100, 100, 5]);
  });

  it('falls back silently when avatar.list fails', async () => {
    const { client } = fakeClient(new Map());
    (client.avatar.list as unknown as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error('offline'));
    const ports = createAvatarPorts({ client, methodAccess: allow });
    render(<Probe ports={ports} keyOf={`agent:${WORKER}`} />);
    await waitFor(() => expect(client.avatar.list).toHaveBeenCalledTimes(1));
    await act(async () => {});
    expect(screen.getByTestId(`agent:${WORKER}`).textContent).toMatch(/^default\|/);
  });

  it('updates every reader after set and reads again after a revision conflict', async () => {
    const records = aliceAndWorker();
    const { client, calls } = fakeClient(records);
    const ports = createAvatarPorts({ client, methodAccess: allow });
    render(<Probe ports={ports} keyOf={`agent:${WORKER}`} />);
    await waitFor(() => expect(screen.getByTestId(`agent:${WORKER}`).textContent).toBe('daemon|bean-blue|no-image|r1'));

    await act(async () => {
      await ports.set!(`agent:${WORKER}`, { look: { shape: 'droplet', hue: 'amber' }, expectedRevision: 1 });
    });
    expect(calls.set).toEqual([{ subject: WORKER, look: { shape: 'droplet', hue: 'amber' }, expectedRevision: 1 }]);
    expect(screen.getByTestId(`agent:${WORKER}`).textContent).toBe('daemon|droplet-amber|no-image|r2');

    const conflict = await ports.set!(`agent:${WORKER}`, { look: { shape: 'oval', hue: 'pink' }, expectedRevision: 0 })
      .then(() => null, (error: unknown) => error);
    expect(conflict).toBeInstanceOf(DomainError);
    expect((conflict as DomainError).code).toBe('AVATAR_REVISION_CONFLICT');
    await waitFor(() => expect(calls.list).toEqual([[WORKER], [WORKER]]));
    expect(screen.getByTestId(`agent:${WORKER}`).textContent).toBe('daemon|bean-blue|no-image|r1');
  });

  it('keeps the default look when the Contract Mock example image is not a picture', async () => {
    const { connection } = await connectContractMock({ scenario: 'success' });
    const contractPorts = createAvatarPorts({ client: connection.client, methodAccess: connection.methodAccess })!;
    const readImage = vi.fn(contractPorts.readImage!);
    const ports: AvatarPorts = { ...contractPorts, readImage };
    render(<Probe ports={ports} keyOf="user:alice" />);
    await waitFor(() => expect(readImage).toHaveBeenCalledWith(IMAGE));
    await act(async () => {
      await expect(readImage.mock.results[0]!.value).rejects.toThrow('not a JPG or PNG');
    });
    const alice = defaultMobeLook('user:alice');
    expect(screen.getByTestId('user:alice').textContent).toBe(`daemon|${alice.shape}-${alice.hue}|no-image|r3`);
    expect(URL.createObjectURL).not.toHaveBeenCalled();
  });

  it('releases blob URLs when another client takes over', async () => {
    const first = fakeClient(aliceAndWorker());
    const ports = createAvatarPorts({ client: first.client, methodAccess: allow });
    const view = render(<Probe ports={ports} keyOf="user:alice" />);
    await waitFor(() => expect(screen.getByTestId('user:alice').textContent).toContain('blob:test/1'));
    view.unmount();
    createAvatarPorts({ client: fakeClient(new Map()).client, methodAccess: allow });
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:test/1');
  });
});
