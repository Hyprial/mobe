import { useLayoutEffect, useRef, useState } from 'react';
import type { OrgDomainValue } from '../domain/context';
import { listedRequestOrg, resolveRequestOrg, sameMembershipSnapshot } from '../domain/membership';
import type { OrgDomainSnapshot, OrgSummary } from '../domain/types';

type Review = 'required' | 'refreshing' | 'failed' | { readonly snapshot: OrgDomainSnapshot; readonly checking: boolean };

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
  const checking = review === 'refreshing' || active?.checking;
  const conflict = !!receipt && !resolveRequestOrg(snapshot, receipt);
  const current = (before: OrgDomainSnapshot) => !!target && readable
    && refusal('verifyMembership', target) === null
    && sameMembershipSnapshot(before, currentSnapshot(), target.orgId);

  useLayoutEffect(() => {
    const changed = previous.current !== gateway;
    previous.current = gateway;
    if (!receipt) setReview(null);
    else if (changed || !deviceReady || (review === null && conflict) || (review === 'refreshing' && !readable)
      || (active && (!readable || !sameMembershipSnapshot(active.snapshot, snapshot, receipt.id)))) {
      round.current++;
      setReview('required');
    }
  }, [receipt, deviceReady, gateway, readable, snapshot, active, review, conflict]);

  useLayoutEffect(() => () => { round.current++; }, [receipt, owner]);

  const canSwitch = () => !!receipt && !!owner && deviceReady && !!resolveRequestOrg(currentSnapshot(), receipt)
    && (review === null || (!!active && !active.checking && current(active.snapshot)));
  const verify = async () => {
    if (!receipt || !owner || !gateway.verifyMembership || !readable || checking) return;
    const id = ++round.current;
    let before = currentSnapshot();
    let listed = resolveRequestOrg(before, receipt);
    if (!listed) {
      setReview('refreshing');
      const refreshed = await gateway.refresh(receipt.id, { listOnly: true }).then(result => result.kind === 'ok', () => false);
      if (round.current !== id) return;
      before = currentSnapshot();
      listed = refreshed ? resolveRequestOrg(before, receipt) : null;
      if (refreshed && !listed && current(before) && !before.leftOrgs?.includes(receipt.id) && listedRequestOrg(before.orgs, receipt)) {
        const loaded = await gateway.loadOrgDetail(receipt.id).then(result => result.kind === 'ok', () => false);
        if (round.current !== id) return;
        before = currentSnapshot();
        listed = loaded ? resolveRequestOrg(before, receipt) : null;
      }
      if (!listed) {
        setReview('failed');
        return;
      }
    }
    const isCurrent = () => id === round.current && current(before);
    setReview({ snapshot: before, checking: true });
    const org = listed.namePending && listed.spaceId && listed.id === 'group-' + listed.spaceId
      ? { requestedSpaceId: listed.spaceId } : listed;
    const verified = await gateway.verifyMembership(org, owner, isCurrent).then(result => result.kind === 'ok', () => false);
    if (round.current !== id) return;
    setReview(verified && isCurrent() ? { snapshot: before, checking: false } : 'failed');
  };

  const notice = !receipt || canSwitch() ? null
    : !deviceReady ? '加入请求已提交。当前设备状态未确认。设备恢复后，请核实成员资格再切换组织。'
    : checking ? '加入请求已提交。正在核实当前成员资格。'
    : conflict ? '加入请求已提交。当前名册未确认你的成员资格，请核实后再切换组织。'
    : review === 'failed' || !readable ? '加入请求已提交。暂时无法核实当前成员资格，请稍后再试。'
    : '加入请求已提交。请核实当前成员资格后再切换组织。';
  return { notice, canSwitch, verify: readable && !checking ? verify : undefined };
}
