"""Creator-only group settings. Unknown versions supersede old choices without granting reception."""

from dataclasses import dataclass
from typing import Any

from mobe.kernel import parse_agent_uri

EVENT_RECEPTION = "reception-changed"


@dataclass(frozen=True, slots=True)
class ReceptionSetting:
    previous: str
    org: str | None = None
    address: str | None = None
    join: str | None = None
    authority: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {"version": 1, "previous": self.previous, "org": self.org, "address": self.address,
                "join": self.join, "authority": self.authority}

    @classmethod
    def parse(cls, value: object) -> "ReceptionSetting | None":
        if (not isinstance(value, dict) or type(value.get("version")) is not int or value["version"] != 1
                or set(value) != {"version", "previous", "org", "address", "join", "authority"}
                or not isinstance(value["previous"], str) or not value["previous"]):
            return None
        fields = [value[key] for key in ("org", "address", "join", "authority")]
        if all(field is None for field in fields):
            return cls(value["previous"])
        if not all(isinstance(field, str) and field.strip() for field in fields):
            return None
        return cls(value["previous"], *fields)

    def valid(self, read, entry) -> bool:
        manager = read.state.member(entry.sender)
        if (read.pending or not read.root_writer or read.root_writer != entry.writer
                or entry.sender != read.state.created_by or not manager or not manager.manager):
            return False
        target = entry.system.member_id
        if self.address is None:
            return target == entry.sender
        member = read.state.member(target)
        return bool(
            member and member.kind == "agent" and member.address == self.address
            and dict(read.state.join_ids).get(target) == self.join
            and parse_agent_uri(self.address) == (entry.sender.removeprefix("user:"), entry.writer, target)
        )


def reception_setting(read) -> tuple[str, ReceptionSetting | None]:
    for entry in reversed(read.entries):
        if entry.system and entry.system.event == EVENT_RECEPTION:
            choice = entry.system.reception
            if choice and choice.address and choice.valid(read, entry):
                return entry.entry_id, choice
            return entry.entry_id, None
    return "off", None


def check_change(read, entry) -> bool:
    choice = entry.system.reception
    version, _ = reception_setting(read)
    return bool(
        choice and choice.previous == version and choice.valid(read, entry)
        and all(row.order < entry.order for row in read.entries if row.system)
    )
