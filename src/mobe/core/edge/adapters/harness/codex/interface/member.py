"""A daemon connection to a terminal-owned Codex app-server; never a process owner."""

from __future__ import annotations

import stat
import time
from pathlib import Path

from mobe.kernel import private_metadata_violation, secure_private_directory
from ..app_server import CodexInteractiveAppServer, CodexInteractiveResumePending, _thread_payload
from ..process import CodexAppServerRpcError
from ..transport import open_app_server_connection


def generation_socket(directory: Path) -> Path:
    directory = Path(directory)
    if not directory.is_absolute() or directory.resolve(strict=True) != directory:
        raise ValueError('Codex generation directory must be an absolute non-symlink path')
    return secure_private_directory(directory) / 'app.sock'


class CodexMemberClient(CodexInteractiveAppServer):
    def __init__(self, generation_dir, *, cwd, expected_home, plugin_names=frozenset(), policy=None, **kwargs):
        super().__init__(generation_socket(generation_dir), cwd=cwd, **kwargs)
        self._expected_home = Path(expected_home)
        self._plugin_names = plugin_names
        self._policy = policy
        self._socket_identity: tuple[int, int] | None = None

    def start(self) -> None:
        raise RuntimeError('Only the terminal owner can launch a member app-server')

    def _open_connection(self):
        endpoint = generation_socket(self.socket_path.parent).resolve(strict=True)
        secure_private_directory(endpoint.parent)
        info = endpoint.stat()
        if not stat.S_ISSOCK(info.st_mode) or private_metadata_violation(
            endpoint, info, mode=0o600 if endpoint != self.socket_path else None
        ):
            raise ValueError('Codex generation endpoint is not an account-private socket')
        identity = (info.st_dev, info.st_ino)
        if self._socket_identity is not None and self._socket_identity != identity:
            raise ConnectionError('Codex generation socket changed since first connection')
        client = open_app_server_connection(endpoint, timeout=self.request_timeout_seconds,
                                            handshake_timeout=min(3.0, self.request_timeout_seconds))
        self._socket_identity = identity
        return client

    def _on_reconnect(self, initialize: dict[str, object]) -> None:
        home = initialize.get('codexHome')
        if not isinstance(home, str) or Path(home) != self._expected_home:
            raise ValueError('Codex generation does not report the expected native home')
        if self.native_load_evidence is None:
            self._validate_connected_load(initialize, member_plugin_names=self._plugin_names, member_policy=self._policy)

    def connect(self) -> None:
        """Attach to the existing generation. No spawn, unlink or lifecycle mutation."""
        deadline = time.monotonic() + self.startup_timeout_seconds
        with self._rpc_lock:
            self._stopped = False
        while True:
            try:
                self._reconnect_observation()
                return
            except (FileNotFoundError, ConnectionRefusedError):
                if time.monotonic() >= deadline:
                    raise TimeoutError('Codex generation endpoint was not ready') from None
                time.sleep(0.05)

    def disconnect(self) -> None:
        self._stopped = True
        client = self._socket
        if client is not None:
            client.close(graceful=False)
        with self._rpc_lock:
            self._socket = None
            with self._listener_lock:
                for detach in self._notification_listeners.values():
                    detach()
                self._notification_listeners.clear()

    stop = disconnect

    def member_thread(self, expected: str | None = None) -> str:
        """Accept only the unique thread loaded on this generation, never a historical list."""
        loaded = self.request('thread/loaded/list', {})
        ids = loaded.get('data')
        if ids == []:
            raise CodexInteractiveResumePending('Waiting for the Codex TUI to open its thread')
        if not isinstance(ids, list) or len(ids) != 1 or loaded.get('nextCursor'):
            raise ConnectionError('Codex generation does not identify one unique loaded thread')
        thread_id = ids[0]
        if (not isinstance(thread_id, str) or not thread_id or expected not in (None, thread_id)
                or self._discovered_thread_id not in (None, thread_id)):
            raise ConnectionError('Codex generation has a different native thread')
        thread = self._verified(self.request('thread/read', {'threadId': thread_id, 'includeTurns': False}), thread_id)
        if thread.get('canAcceptDirectInput') is not True:
            raise CodexInteractiveResumePending('Waiting for a direct-input Codex TUI thread')
        self._discovered_thread_id = thread_id
        return thread_id

    def _verified(self, result, expected):
        thread = _thread_payload(result)
        if thread.get('id') != expected or thread.get('cwd') != str(self.cwd.resolve()):
            raise ConnectionError('Codex reported a different native thread or workspace')
        return thread

    def subscribe_thread(self) -> dict[str, object]:
        thread_id = self._require_discovered_thread()
        self._reconnect_observation()
        self.member_thread(expected=thread_id)
        return self._verified(self.request('thread/resume', {'threadId': thread_id}), thread_id)

    def read_thread_snapshot(self) -> dict[str, object]:
        thread_id = self._require_discovered_thread()
        try:
            return self._verified(self.request('thread/read', {'threadId': thread_id, 'includeTurns': True}), thread_id)
        except CodexAppServerRpcError as error:
            if str(error) != 'list_turns is not supported yet':
                raise
            thread = self._verified(self.request('thread/read', {'threadId': thread_id, 'includeTurns': False}), thread_id)
            if thread.get('status') != {'type': 'idle'}:
                raise
            return {key: value for key, value in thread.items() if key != 'turns'}

    def read_turn(self, turn_id: str) -> dict[str, object]:
        snapshot = self.read_thread_snapshot()
        for turn in snapshot.get('turns', []):
            if isinstance(turn, dict) and turn.get('id') == turn_id:
                return turn
        raise CodexAppServerRpcError('Codex thread did not confirm the requested native turn')


def connect_codex_member(generation_dir: Path, *, cwd: Path, native_root: Path) -> CodexMemberClient:
    client = CodexMemberClient(generation_dir, cwd=cwd, expected_home=native_root)
    client.connect()
    return client
