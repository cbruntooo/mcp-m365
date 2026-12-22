"""Verified caller identity. Constructed by the HTTP authentication boundary."""
from __future__ import annotations
from dataclasses import dataclass
from uuid import UUID


def object_id(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("An identity must be a nonzero UUID.")
    parsed = UUID(value)
    if not parsed.int:
        raise ValueError("An identity must be a nonzero UUID.")
    return str(parsed)


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    object_id: str
    client_id: str
    roles: frozenset[str]

    def __post_init__(self) -> None:
        for name in ("tenant_id", "object_id", "client_id"):
            object.__setattr__(self, name, object_id(getattr(self, name)))
        if not isinstance(self.roles, (set, frozenset)) or any(not isinstance(r, str) for r in self.roles):
            raise ValueError("Invalid principal roles.")
        object.__setattr__(self, "roles", frozenset(self.roles))

    @property
    def key(self) -> str:
        return f"{self.tenant_id}:{self.object_id}"

    def as_dict(self) -> dict:
        return {"tenant_id": self.tenant_id, "object_id": self.object_id, "client_id": self.client_id}
