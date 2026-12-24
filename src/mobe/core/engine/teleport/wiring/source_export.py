"""Export a quiesced agent home and its carried organization exclusions."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mobe.core.engine.teleport.source import ExportedStream, SourceAgent

BUNDLE_DIRNAME = "bundle"
STREAM_NAME = "bundle.tar"


def export_agent_stream(
    app: Any,
    agent: SourceAgent,
    *,
    spec,
    binding,
    workdir: Path,
) -> ExportedStream:
    from mobe.core.domain.cells.kinds.org.network.member_agents.exclusions import (
        TRANSFER_EXCLUSIONS_RELPATH,
        export_agent_exclusions_bytes,
    )
    from mobe.core.engine.teleport.stream import pack_bundle
    from mobe.core.engine.teleport.stream.sessions import export_transcript, locate_transcript
    from mobe.core.engine.teleport.stream.launches import check_launches, launch_models
    from mobe.core.runtime.agent.interface import LogicalConfiguration
    from mobe.core.runtime.ports.interface import claude_project_dir_name
    from mobe.core.engine.transfer.archive.bundle import (
        MANIFEST_DIGEST_FIELD,
        export_bundle,
    )

    if agent.home is None:
        raise RuntimeError(f"agent {agent.name!r} has no home to export")
    record = app.agents.require(agent.name)
    home = Path(agent.home)
    if record.uri != agent.uri or spec.name != agent.name or spec.harness != agent.harness:
        raise ValueError("Source agent changed before export")
    identity = {}
    extra_files = {}
    stays = check_launches(home)
    excluded = set(stays)
    if binding is not None:
        config = binding.configuration
        if binding.agent_id != record.agent_id or not isinstance(config, LogicalConfiguration):
            raise ValueError("Teleport requires a committed logical selection")
        location, extra_files = export_transcript(spec, home)
        if spec.session_ref:
            excluded.add(locate_transcript(spec, home)[0].relative_to(home).as_posix())
        location["launches"] = launch_models(spec, home)
        location["project"] = claude_project_dir_name(spec.cwd or str(home / "workspace"))
        selection = {"model": config.model, "harness": config.harness, "transcript": location}
        if binding.member_id != record.uri:
            selection["member"] = binding.member_id
        identity["selection"] = selection
    exclusions_bytes = export_agent_exclusions_bytes(
        Path(app.mobe_home), record.agent_id, agent_home=home
    )
    replace_files: dict[str, tuple[bytes, int]] = {}
    if exclusions_bytes is not None:
        replace_files[TRANSFER_EXCLUSIONS_RELPATH] = (exclusions_bytes, 0o600)
    bundle_dir = workdir / BUNDLE_DIRNAME
    manifest = export_bundle(
        home,
        bundle_dir,
        owner=str(app.owner),
        actor=agent.name,
        source_machine=str(app.node_id),
        created_at=datetime.now(UTC).astimezone().isoformat(timespec="seconds"),
        session_refs=(spec.session_ref,) if spec.session_ref else (),
        source_epoch=record.entity_token,
        identity=identity,
        extra_files=extra_files,
        exclude_paths=excluded,
        replace_files=replace_files,
    )
    if check_launches(home) != stays:
        raise RuntimeError("The model folders changed while they were exported")
    packed = pack_bundle(bundle_dir, workdir / STREAM_NAME)
    return ExportedStream(
        path=packed.path,
        total=packed.total,
        sha256=packed.sha256,
        manifest_digest=str(manifest.as_dict()[MANIFEST_DIGEST_FIELD]),
        session_ref=spec.session_ref,
    )
