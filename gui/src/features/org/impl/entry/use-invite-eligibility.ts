import { useLayoutEffect, useRef, useState } from 'react';
import type { OrgDomainValue } from '../domain/context';
import { sameMembershipSnapshot } from '../domain/membership';
import type { OrgDomainSnapshot, OrgSummary } from '../domain/types';

type Review = 'required' | 'failed' | { readonly snapshot: OrgDomainSnapshot; readonly checking: boolean };

export function useInviteEligibility(
  domain: OrgDomainValue, receipt: OrgSummary | null, owner: string | null, deviceReady: boolean,
) {
  const { gateway, snapshot, currentSnapshot, refusal } = domain;
  const previous = useRef(gateway);
  const round = useRef(0);
  const [review, setReview] = useState<Review | null>(null);
  const target = receipt && { orgId: receipt.id, spaceId: receipt.spaceId };
  const readable = !!target && !!owner && deviceReady && !!gateway.verifyMembership
    && refusal('verifyMembership', target) === null;
  const active = review && typeof review === 'object' ? review : null;
  const current = (before: OrgDomainSnapshot) => !!target && readable
    && refusal('verifyMembership', target) === null
    && sameMembershipSnapshot(before, currentSnapshot(), target.orgId);

  useLayoutEffect(() => {
    const changed = previous.current !== gateway;
    previous.current = gateway;
    if (!receipt) setReview(null);
    else if (changed || !deviceReady || (active && (!readable || !sameMembershipSnapshot(active.snapshot, snapshot, receipt.id)))) {
      round.current++;
      setReview('required');
    }
  }, [receipt, deviceReady, gateway, readable, snapshot, active]);

  useLayoutEffect(() => () => { round.current++; }, [receipt, owner]);

  const canSwitch = () => !!owner && deviceReady && (review === null || (!!active && !active.checking && current(active.snapshot)));
  const verify = async () => {
    if (!receipt || !owner || !gateway.verifyMembership || !readable || active?.checking) return;
    const id = ++round.current;
    const isCurrent = () => id === round.current && current(snapshot);
    setReview({ snapshot, checking: true });
    const org = receipt.namePending && receipt.spaceId && receipt.id === 'group-' + receipt.spaceId
      ? { requestedSpaceId: receipt.spaceId } : receipt;
    const verified = await gateway.verifyMembership(org, owner, isCurrent).then(result => result.kind === 'ok', () => false);
    if (round.current !== id) return;
    setReview(verified && isCurrent() ? { snapshot, checking: false } : 'failed');
  };

  const notice = !receipt || canSwitch() ? null
    : !deviceReady ? '加入请求已提交。当前设备状态未确认。设备恢复后，请核实成员资格再切换组织。'
    : active?.checking ? '加入请求已提交。正在核实当前成员资格。'
    : review === 'failed' || !readable ? '加入请求已提交。暂时无法核实当前成员资格，请稍后再试。'
    : '加入请求已提交。请核实当前成员资格后再切换组织。';
  return { notice, canSwitch, verify: readable && !active?.checking ? verify : undefined };
}
