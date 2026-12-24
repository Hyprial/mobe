"""The identity of one verified member terminal launch."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class MemberCarrierBinding:
    actor: str
    member: str
    launch_id: str
    session_ref: str
    process_pid: int
    process_identity: str

    def __post_init__(self):
        if (
            not all(
                isinstance(s, str) and s
                for s in (
                    self.actor,
                    self.member,
                    self.launch_id,
                    self.session_ref,
                    self.process_identity,
                )
            )
            or type(self.process_pid) is not int
            or self.process_pid <= 1
        ):
            raise ValueError("Incomplete member launch identity")
