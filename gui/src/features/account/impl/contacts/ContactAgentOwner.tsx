import { TruncatedText } from '../../../../components/primitives';
import { useAgentDirectory, type AgentsApi } from '../../../agents';
import { localAgentAccount } from './contact-targets';

export function ContactAgentOwner({ agents, agentId }: { agents?: AgentsApi; agentId: string }) {
  const directory = useAgentDirectory(agents);
  if (directory.status !== 'ready' || directory.error !== undefined || !agentId) return null;
  const row = directory.rows.find(entry => (entry.agentId ?? entry.actor) === agentId);
  const account = row && localAgentAccount(row, directory.rows);
  return account ? <TruncatedText>{`所属账号 · @${account}`}</TruncatedText> : null;
}
