/**
 * Decision record (GUI rework F, 2026-12-08; owner slice P2):
 * - P2 owns this file: the agent pages, the agent object panel, their ports and availability go here.
 * - A placeholder offers no entry (coordinator ruling, critic-486 m8, 2026-12-09): `agent-create` stays
 *   `available: () => false` until P2 layer 10 opens it, so the shell's ＋ menu lists no 创建 Agent item meanwhile.
 * Decision record (GUI rework P2 layer 4, 2026-12-09; P2-plan §2.1, §1.1, §1.5, F §9.1, §9.9):
 * - Ports are `{agents, avatar}`: `createAgentPorts` and the shared avatar loader's ports, from the same connection.
 * - `agent-edit` is available when connected and the catalog serves `agent.cell.get`. The create page is wired to the
 *   same view and controller but stays unavailable until layer 10.
 * - The pages pass no `onBack`: the shell's back control returns to the chat and the draft stays in the store.
 * - The controller's shell calls go through a ref to the current `ctx.shell`, so a toast action selected after the page
 *   re-rendered uses the shell of that moment (F §9.9).
 * - 更换头像 opens the avatar page only while that page is available; the edit page shows the loader's current avatar
 *   for `agent:<agentId>`. The create page shows the avatar draft `agent:new` (no look until one is chosen: a seeded
 *   look would change once the daemon assigns the id) and saves it with `expectedRevision: 0` after `agent.create`;
 *   the draft is cleared either way and a failure is reported through the controller's decision #9 path.
 * - 网关账号 opens the device page's provider-key section only while the device page is available; 去通讯录查看 after an
 *   unknown create outcome only while the contacts page is.
 * Decision record (GUI rework P2 layer 5, 2026-12-09; P2-plan §1.7, §1.8, F §8.3, §8.7-1):
 * - `panels.agent` renders the Agent object panel for its subject's `agentId`, keyed by it so another agent starts
 *   fresh. It needs no availability of its own: without the `agent.list` port the panel says it cannot read the list.
 * - Every way out of the panel closes it first: 编辑 and the members row open `agent-edit` (the members tab) only while
 *   that page is available, 网关账号 the device page's provider keys only while the device page is, and the recap link
 *   the feed filtered to the open conversation only on a chat route with a conversation while the feed is available.
 * - After a deletion from the panel, an open edit page of that agent goes back to chat. The edit page offers
 *   「删除 Agent」 with the same dialog when both destroy ports exist; deleting there goes to chat and toasts.
 * Decision record (GUI rework P2 layer 7, 2026-12-09; P2-plan §1.9, §2.1, v2.10):
 * - The avatar page replaces the placeholder. It serves the user and groups as well as agents, so its availability
 *   follows the avatar methods (2026-12-09): connected and the catalog serves both `avatar.list` and `avatar.set`;
 *   upload and image controls follow the avatar ports. It is keyed by subject so another subject starts fresh.
 * - The user subject's owner is the signed-in account's owner (as the device module keys the user avatar); the draft
 *   store, toast and navigation go through a ref to the current shell. Back follows `avatarPageBack`; a group with a
 *   conversation goes back to the chat with `backToChat()`.
 * Decision record (GUI rework P2 layer 10, 2026-12-09; P2-plan §2.1, v2.11):
 * - `agent-create` opens: it is available when connected and the catalog serves `agent.create`, so the shell's ＋ menu
 *   lists 创建 Agent. The later steps (`agent.cell.get` / `agent.cell.update`, start, avatar) follow their own ports
 *   inside the page; a failed second step lands on the edit page per decision #9.
 * Decision record (DEV-UI-05, 2026-12-12):
 * - `avatar` route is available for an authenticated principal with connected ports even when `avatar.*` methods are
 *   declined, so the shared avatar editor opens for local shape/colour preview and reports missing upload/save via
 *   `useNotifyUnavailable` without fake save; unauthenticated principals and absent ports stay hidden.
 * - `AgentPanel` and `AvatarPage` wire `useNotifyUnavailable()` into their controllers.
 * Decision record (#1502 with #1529, 2026-12-21): the 「添加本机模型账号」 dialog mounts `LocalModelAccounts`, the
 *   same per-provider list as Settings → 本机 and the device page. It carries no harness choice; which harness to use
 *   stays on the Agent's own form.
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { ConfirmDialog, Dialog } from '../../components/primitives';
import { LocalModelAccounts, createProviderAccountsApi, type ProviderAccountsApi } from '../../features/model';
import { useNotifyUnavailable } from '../../components/notifications';
import {
  AgentEditView,
  AgentPanelView,
  DeleteAgentDialog,
  agentDirectoryOf,
  confirmedRow,
  createAgentPorts,
  readTrialEntry,
  useAgentEditController,
  useAgentPanelController,
  useAgentRun,
  type AgentEditControllerInput,
  type AgentEditViewModel,
  type AgentEditShell,
  type AgentPanelShell,
  type AgentPorts,
} from '../../features/agents';
import { prepareTrialChat, useSharedConnectedChat } from '../../features/chat';
import { useAccountSettings } from '../../features/account';
import { AgentOrgPanel, useOrgDomain } from '../../features/org';
import {
  AvatarPageView,
  avatarFailureMessage,
  avatarKey,
  avatarPageBack,
  createAvatarPorts,
  useAvatar,
  useAvatarImage,
  useAvatarPageController,
  type AvatarPorts,
} from '../../features/avatar';
import type { AvatarPageSubject, GuiRoute } from '../../state/routes';
import { usePageAvailable } from '../page-availability';
import { defineRouteModule, type RouteContext, type ShellApi } from './types';

interface AgentsModulePorts {
  readonly agentProviders?: ProviderAccountsApi | undefined;
  readonly agents: AgentPorts;
  readonly avatar: AvatarPorts;
}

type Ctx = RouteContext<AgentsModulePorts>;
type AgentEditRoute = Extract<GuiRoute, { page: 'agent-edit' }>;

const NEW_AGENT_AVATAR = 'agent:new';

function useShellRef(shell: ShellApi) {
  const ref = useRef(shell);
  ref.current = shell;
  const facade = useMemo<AgentEditShell>(() => ({
    navigate: (route) => ref.current.navigate(route),
    toast: (message, action) => ref.current.toast(message, action),
    notify: (input) => ref.current.notify(input),
  }), []);
  return { ref, facade };
}

function useOwnerName(ctx: Ctx): string {
  const session = useAccountSettings(ctx.capabilities.account);
  const account = session.snapshot.account;
  return account.status === 'authenticated' ? account.username ?? account.owner ?? '' : '';
}

function useSharedInput(ctx: Ctx, ref: { readonly current: ShellApi }) {
  const deviceShown = usePageAvailable('device');
  return {
    ports: ctx.ports?.agents.edit,
    modelPorts: ctx.ports?.agents.model,
    drafts: ctx.ports?.agents.drafts,
    sessionIdentity: ctx.state.sessionIdentity,
    ownerName: useOwnerName(ctx),
    ...(deviceShown ? { onOpenDevice: () => ref.current.navigate({ page: 'device', section: 'provider-keys' }) } : {}),
  } satisfies Partial<AgentEditControllerInput>;
}

function useAgentSetup(ctx: Ctx, model: AgentEditViewModel) {
  const [open, setOpen] = useState(false);
  const api = ctx.ports?.agentProviders;
  if (!api?.tools || !ctx.authenticated) return {};
  const engine = model.editor?.kind === 'harness' ? model.editor.harness : model.members.harness[0]?.kind;
  const initial = engine === 'pi' || engine === 'codex' || engine === 'claude' ? engine : undefined;
  if (!initial && model.mode !== 'create') return { action: { providerTools: api.tools } };
  const onOpenDevice = () => setOpen(true);
  return {
    action: { onOpenDevice, providerTools: api.tools },
    shortcut: model.mode === 'create' ? onOpenDevice : undefined,
    dialog: open && <Dialog open title="添加本机模型账号" onClose={() => setOpen(false)}
      actions={[{ label: '返回 Agent', onClick: () => setOpen(false) }]}>
      <LocalModelAccounts api={api} />
    </Dialog>,
  };
}

function AgentEditSession({ ctx, route }: { readonly ctx: Ctx; readonly route: AgentEditRoute }) {
  const identity = ctx.state.sessionIdentity;
  const [session, setSession] = useState({ identity, epoch: 0 });
  if (identity !== session.identity) {
    const firstRead = session.identity === undefined || session.identity === '';
    setSession({ identity, epoch: firstRead ? session.epoch : session.epoch + 1 });
  }
  return <AgentEditPage key={session.epoch} ctx={ctx} route={route} />;
}

function AgentEditPage({ ctx, route }: { readonly ctx: Ctx; readonly route: AgentEditRoute }) {
  const { ref, facade } = useShellRef(ctx.shell);
  const shared = useSharedInput(ctx, ref);
  const avatarShown = usePageAvailable('avatar');
  const avatar = useAvatar(ctx.ports?.avatar, avatarKey({ kind: 'agent', agentId: route.agentId }));
  const agentId = route.agentId;
  const liveRun = useAgentRun(ctx.capabilities.agents, agentId);
  const [creation, setCreation] = useState(() => {
    const result = shared.drafts?.creation;
    return route.focusTitle && result?.agentId === agentId ? result : undefined;
  });
  const [problem, setProblem] = useState<string>();
  const [opening, setOpening] = useState(false);
  const contacts = usePageAvailable('contacts');
  const chatAvailable = usePageAvailable('chat-new') && Boolean(ctx.capabilities.chatTargets
    && ctx.capabilities.messageRead && ctx.capabilities.chatSend && ctx.capabilities.chatSession?.actor);
  useEffect(() => {
    if (shared.drafts) delete shared.drafts.creation;
    if (!route.focusTitle) setCreation(undefined);
  }, [route.focusTitle, shared.drafts]);
  const [deleting, setDeleting] = useState(false);
  const [openingTrial, setOpeningTrial] = useState(false);
  const chat = useSharedConnectedChat(ctx.capabilities);
  const unavailable = useNotifyUnavailable();
  const epoch = useRef(0);
  useEffect(() => {
    setOpeningTrial(false);
    setOpening(false);
    return () => { epoch.current += 1; };
  }, [agentId, chat, creation, chatAvailable, deleting]);
  async function openCreatedChat() {
    const list = shared.ports?.list;
    if (opening || !chat || !list || !creation || !chatAvailable) return;
    const turn = ++epoch.current;
    setOpening(true);
    setProblem(undefined);
    try {
      const rows = await list();
      if (turn !== epoch.current) return;
      if (!confirmedRow(rows, creation)) {
        setCreation(undefined);
        setProblem('Agent 已移除或无法确认身份，请核对通讯录。');
        return;
      }
      if (chat.getSnapshot().status === 'error') await chat.retry();
      else await chat.refreshTargets();
      if (turn !== epoch.current) return;
      const state = chat.getSnapshot();
      const targets = state.targets.filter(row => row.id === creation.uri || row.agentId === agentId);
      const target = targets[0];
      if (state.status !== 'ready' || state.targetRefresh || state.recoveryPending
          || Object.values(state.entries).some(entry => entry.operation?.status === 'in-flight')
          || targets.length !== 1 || target.kind !== 'agent' || target.agentId !== agentId || target.id !== creation.uri) {
        setProblem('暂时无法核对聊天对象或对话权限，请稍后重试。');
        return;
      }
      ref.current.navigate({ page: 'chat', targetUri: target.id });
    } catch {
      if (turn === epoch.current) setProblem('读取 Agent 列表失败，请检查权限或稍后重试。');
    } finally {
      if (turn === epoch.current) setOpening(false);
    }
  }
  async function tryChat() {
    if (openingTrial) return;
    if (!chat || !ctx.capabilities.chatSend || !ctx.capabilities.chatSession?.actor) {
      unavailable('试聊');
      return;
    }
    const turn = ++epoch.current;
    const active = () => epoch.current === turn;
    setOpeningTrial(true);
    try {
      const targetUri = await prepareTrialChat(chat, agentId, active, () => readTrialEntry(shared.ports, agentId));
      if (!active()) return;
      if (targetUri) ref.current.navigate({ page: 'chat', targetUri });
      else unavailable('试聊');
    } finally {
      if (active()) setOpeningTrial(false);
    }
  }
  const previewDestroy = ctx.ports?.agents.panel.previewDestroy;
  const destroy = ctx.ports?.agents.panel.destroy;
  const loadPreview = useMemo(() => (previewDestroy ? () => previewDestroy(agentId) : null), [previewDestroy, agentId]);
  const { model, actions, directoryDialog } = useAgentEditController({
    ...shared,
    liveRun,
    mode: { kind: 'edit', agentId, ...(route.tab ? { tab: route.tab } : {}), ...(route.chooseModel ? { chooseModel: true } : {}) },
    chatAfterStart: targetUri => {
      const last = ref.current.lastChat;
      if (last?.conversationId) {
        const matches = chat?.getSnapshot().sessions.filter(row =>
          row.documentId === last.conversationId || row.conversationId === last.conversationId);
        if (matches?.length === 1 && matches[0].peer === targetUri) {
          return { page: 'chat', conversationId: matches[0].documentId };
        }
      } else if (last?.targetUri === targetUri && last.draftId && chat?.tabDrafts.ids(targetUri).includes(last.draftId)) {
        return { page: 'chat', targetUri, draftId: last.draftId };
      }
      return { page: 'chat', targetUri };
    },
    shell: facade,
    avatar: { look: avatar.look, image: avatar.image },
    ...(avatarShown ? {
      onChangeAvatar: () => ref.current.navigate({ page: 'avatar', subject: { kind: 'agent', agentId } }),
    } : {}),
    ...(loadPreview && destroy ? { onDelete: () => setDeleting(true) } : {}),
  });
  const name = model.basics.displayName || agentId;
  const setup = useAgentSetup(ctx, model);
  const gone = model.status === 'gone';
  const result = creation && !gone ? creation : undefined;
  const onContacts = contacts ? () => ref.current.navigate({ page: 'contacts' }) : undefined;
  const entry = result || problem || (creation && gone) ? {
    result,
    problem,
    opening,
    onContacts,
    onChat: result?.stable && result.uri && chatAvailable && chat && shared.ports?.list ? openCreatedChat : undefined,
    onManage: result && shared.ports?.list && model.status === 'ready'
      ? () => ref.current.openPanel({ kind: 'agent', agentId }) : undefined,
    dismiss: () => {
      epoch.current += 1;
      setCreation(undefined);
      setProblem(undefined);
    },
  } : undefined;
  return (
    <>
      <AgentEditView model={model} actions={{ ...actions, ...setup.action, onTryChat: tryChat, openingTrial }}
        entry={entry} focusTitle={route.focusTitle === true} />
      {directoryDialog ? <ConfirmDialog {...directoryDialog} /> : null}
      {setup.dialog}
      {deleting && loadPreview && destroy ? (
        <DeleteAgentDialog
          name={name}
          load={loadPreview}
          confirm={destroy}
          onCancel={() => setDeleting(false)}
          onDeleted={() => {
            setDeleting(false);
            ref.current.navigate({ page: 'chat' });
            ref.current.toast(`已删除 ${name}`);
          }}
        />
      ) : null}
    </>
  );
}

function AgentPanel({ ctx, agentId }: { readonly ctx: Ctx; readonly agentId: string }) {
  const ref = useRef(ctx.shell);
  ref.current = ctx.shell;
  const notifyUnavailable = useNotifyUnavailable();
  const notifyUnavailableRef = useRef(notifyUnavailable);
  notifyUnavailableRef.current = notifyUnavailable;
  const shell = useMemo<AgentPanelShell>(() => ({
    toast: (message) => ref.current.toast(message),
    notify: (input) => ref.current.notify(input),
    notifyUnavailable: (subject, detail) => notifyUnavailableRef.current(subject, detail),
    close: () => ref.current.openPanel(null),
  }), []);
  const avatar = useAvatar(ctx.ports?.avatar, avatarKey({ kind: 'agent', agentId }));
  const editShown = usePageAvailable('agent-edit');
  const deviceShown = usePageAvailable('device');
  const feedShown = usePageAvailable('feed');
  const leave = (next: GuiRoute) => () => {
    ref.current.openPanel(null);
    ref.current.navigate(next);
  };
  const route = ctx.shell.route;
  const conversationId = route.page === 'chat' ? route.conversationId : undefined;
  const liveRun = useAgentRun(ctx.capabilities.agents, agentId);
  const { model, actions, deleteDialog, resetDialog, directoryDialog } = useAgentPanelController({
    agentId,
    liveRun,
    ports: ctx.ports?.agents.panel,
    sessionIdentity: ctx.state.sessionIdentity,
    onRuntimeChange: agentDirectoryOf(ctx.capabilities.agents)?.reload,
    shell,
    avatar: { look: avatar.look, image: avatar.image },
    ...(editShown ? {
      onEdit: leave({ page: 'agent-edit', agentId, tab: 'basics' }),
      onOpenMembers: leave({ page: 'agent-edit', agentId, tab: 'members' }),
    } : {}),
    ...(deviceShown ? { onOpenCredential: leave({ page: 'device', section: 'provider-keys' }) } : {}),
    ...(conversationId && feedShown ? {
      onOpenRecap: leave({ page: 'feed', filter: { kind: 'conversation', conversationId } }),
    } : {}),
    onDeleted: () => {
      const current = ref.current.route;
      if (current.page === 'agent-edit' && current.agentId === agentId) ref.current.navigate({ page: 'chat' });
    },
  });
  return (
    <>
      <AgentPanelView
        agentId={agentId}
        model={model}
        actions={actions}
        deleteDialog={deleteDialog}
        resetDialog={resetDialog}
        orgSections={ctx.capabilities.orgSource ? (
          <AgentOrgPanel agentId={agentId} agentName={model.title} dispatch={ctx.dispatch} onListingSaved={shell.toast} />
        ) : null}
      />
      {directoryDialog ? <ConfirmDialog {...directoryDialog} /> : null}
    </>
  );
}

function AgentCreatePage({ ctx }: { readonly ctx: Ctx }) {
  const { managedAgents, gateway } = useOrgDomain();
  const directory = ctx.shell.route.page === 'agent-create' ? ctx.shell.route.directory : undefined;
  const { ref, facade } = useShellRef(ctx.shell);
  const shared = useSharedInput(ctx, ref);
  const avatarShown = usePageAvailable('avatar');
  const contactsShown = usePageAvailable('contacts');
  const editAvailable = usePageAvailable('agent-edit');
  const draft = ctx.shell.avatarDraft.get(NEW_AGENT_AVATAR);
  const image = useAvatarImage(ctx.ports?.avatar, draft?.imageId ?? null);
  const set = ctx.ports?.avatar.set;
  const saveCreatedAvatar = async (agentId: string): Promise<string | null> => {
    const chosen = ref.current.avatarDraft.get(NEW_AGENT_AVATAR);
    ref.current.avatarDraft.clear(NEW_AGENT_AVATAR);
    if (!chosen || (chosen.look === null && chosen.imageId === null)) return null;
    if (!set) return '头像没有保存。';
    try {
      await set(avatarKey({ kind: 'agent', agentId }), {
        ...(chosen.look ? { look: chosen.look } : {}),
        ...(chosen.imageId !== null ? { imageId: chosen.imageId } : {}),
        expectedRevision: 0,
      });
      return null;
    } catch (error) {
      return `头像没有保存：${avatarFailureMessage(error).text}`;
    }
  };
  const { model, actions, directoryDialog, unconfirmed } = useAgentEditController({
    ...shared,
    editAvailable,
    mode: { kind: 'create' },
    shell: facade,
    avatar: { look: draft?.look ?? null, image, ...(draft?.imageId ? { imageChange: 'uploaded' as const } : {}) },
    saveCreatedAvatar,
    ...(directory ? {
      verifyCreatedListing: async (agentId: string, uri?: string) => {
        const listed = await managedAgents?.verifyCreated(directory, agentId, uri);
        if (listed) void gateway.refresh(directory.id);
        return listed === true;
      },
    } : {}),
    ...(avatarShown ? {
      onChangeAvatar: () => ref.current.navigate({
        page: 'avatar',
        subject: { kind: 'agent', agentId: null, ...(directory ? { directory } : {}) },
      }),
    } : {}),
    ...(contactsShown ? { onOpenContacts: () => ref.current.navigate({ page: 'contacts' }) } : {}),
  });
  const discard = actions.onDiscard;
  const setup = useAgentSetup(ctx, model);
  const onDiscard = discard && (() => {
    ref.current.avatarDraft.clear(NEW_AGENT_AVATAR);
    discard();
  });
  return (
    <>
      <AgentEditView model={model} onSetup={setup.shortcut} actions={{ ...actions, ...setup.action, onDiscard }} unconfirmed={unconfirmed} />
      {setup.dialog}
      {directoryDialog ? <ConfirmDialog {...directoryDialog} /> : null}
    </>
  );
}

function avatarPageKey(subject: AvatarPageSubject): string {
  if (subject.kind === 'agent') return `agent:${subject.agentId ?? 'new'}`;
  if (subject.kind === 'group') return `group:${subject.conversationId ?? 'new'}`;
  return 'user';
}

function AvatarPage({ ctx, subject }: { readonly ctx: Ctx; readonly subject: AvatarPageSubject }) {
  const ref = useRef(ctx.shell);
  ref.current = ctx.shell;
  const notifyUnavailable = useNotifyUnavailable();
  const session = useAccountSettings(ctx.capabilities.account);
  const account = session.snapshot.account;
  const owner = account.status === 'authenticated'
    ? account.owner ?? account.username ?? null
    : ctx.authenticated && ctx.state.sessionIdentity
      ? ctx.state.sessionIdentity
      : null;
  const drafts = useMemo(() => ({
    get: (key: string) => ref.current.avatarDraft.get(key),
    set: (key: string, draft: Parameters<ShellApi['avatarDraft']['set']>[1]) => ref.current.avatarDraft.set(key, draft),
    clear: (key: string) => ref.current.avatarDraft.clear(key),
  }), []);
  const { model, actions } = useAvatarPageController({
    subject,
    owner,
    ports: ctx.ports?.avatar,
    drafts,
    notify: (input) => ref.current.notify(input),
    notifyUnavailable,
    onBack: () => {
      const back = avatarPageBack(subject);
      if (back.route) ref.current.navigate(back.route);
      else ref.current.backToChat();
    },
  });
  return <AvatarPageView model={model} actions={actions} />;
}

export const agentsModule = defineRouteModule<AgentsModulePorts>({
  id: 'agents',
  createPorts: (input) => ({
    agents: createAgentPorts(input), avatar: createAvatarPorts(input), agentProviders: createProviderAccountsApi(input),
  }),
  pages: {
    'agent-create': (ctx) => <AgentCreatePage key={ctx.state.sessionIdentity} ctx={ctx} />,
    'agent-edit': (ctx) => <AgentEditSession key={JSON.stringify([ctx.capabilities.chatSession?.generation, ctx.route.agentId])}
      ctx={ctx} route={ctx.route} />,
    avatar: (ctx) => <AvatarPage key={avatarPageKey(ctx.route.subject)} ctx={ctx} subject={ctx.route.subject} />,
  },
  panels: {
    agent: (ctx) => (ctx.subject.kind === 'agent'
      ? <AgentPanel key={ctx.subject.agentId} ctx={ctx} agentId={ctx.subject.agentId} />
      : null),
  },
  available: {
    'agent-create': (ctx) => ctx.ports !== undefined && ctx.canCall('agent.create'),
    'agent-edit': (ctx) => ctx.ports !== undefined && ctx.canCall('agent.cell.get'),
    avatar: (ctx) => ctx.authenticated && ctx.ports !== undefined,
  },
});
