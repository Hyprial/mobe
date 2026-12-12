import type { ConversationsRecapsListResult, ConversationsRecapStatusResult } from '../../../../client/generated/types';

export type Recap = ConversationsRecapsListResult['recaps'][number];

export interface RecapShareTarget {
  readonly org: string | null;
  readonly name: string;
}

export interface RecapItemModel {
  readonly record: Recap;
  readonly operation?: 'tagging' | 'sharing' | 'share-unknown';
  readonly notice?: string;
  readonly shareError?: string;
}

export interface SummarizeModel {
  readonly enabled: boolean;
  readonly pending: boolean;
  readonly unknown: boolean;
  readonly notice: string | null;
}

export interface RecapActions {
  readonly onDeclined?: (subject: string) => void;
  readonly onSummarize?: () => void;
  readonly onConfirmSummarize?: () => void;
  readonly onAddTag?: (recapId: string, tag: string) => Promise<boolean>;
  readonly onShare?: (recapId: string, org: string | null) => Promise<'close' | 'stay'>;
  readonly onConfirmShare?: (recapId: string) => void;
  readonly onClearShareError?: (recapId: string) => void;
  readonly onViewPost?: (postId: string) => void;
}

export function summarizeReason(reason: unknown, running?: ConversationsRecapStatusResult['running']): string | null {
  switch (reason) {
    case 'too-few-new-messages': return '有两条有效新消息后可总结';
    case 'running': return running?.agent.displayName
      ? `${running.agent.displayName} 正在整理新消息…` : '正在整理新消息…';
    case 'no-agent-member': return '群里没有 Agent，暂时无法总结';
    default: return null;
  }
}

export function publishedLine(recap: Recap): string {
  return recap.publishedBy && !recap.publishedBy.self
    ? `${recap.publishedBy.displayName} 已分享到动态` : '已分享到动态';
}
