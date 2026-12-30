"""Optional signed member identities for the MCP HTTP resource server."""

import json
import os
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

import jwt


READ_ROLES = {
    "care_reader": frozenset({"pet:read", "care:read"}),
    "knowledge_reader": frozenset({"knowledge:read"}),
    "household_reader": frozenset(
        {"pet:read", "care:read", "knowledge:read", "map:read"}
    ),
}


@dataclass(frozen=True)
class MemberIdentity:
    subject: str
    household_id: str
    permissions: frozenset[str]


http_member: ContextVar[MemberIdentity | None] = ContextVar(
    "mcp_http_member", default=None
)


class MemberTokenVerifier:
    def __init__(self, *, key, issuer: str, audience: str, members: dict) -> None:
        self.key = key
        self.issuer = issuer
        self.audience = audience
        self.members = members

    @classmethod
    def from_environment(cls):
        issuer = os.getenv("PETCARE_MCP_JWT_ISSUER")
        audience = os.getenv("PETCARE_MCP_JWT_AUDIENCE")
        public_key = os.getenv("PETCARE_MCP_JWT_PUBLIC_KEY_FILE")
        member_config = os.getenv("PETCARE_MCP_MEMBERS_JSON")
        if not any((issuer, audience, public_key, member_config)):
            return None
        if not all((issuer, audience, public_key, member_config)):
            raise ValueError(
                "MCP JWT requires an issuer, audience, public key file and member mappings."
            )
        rows = json.loads(member_config)
        if not isinstance(rows, dict):
            raise ValueError("MCP members must be mapped by token subject.")
        members = {}
        for subject, row in rows.items():
            if (
                not subject
                or not isinstance(row, dict)
                or not isinstance(row.get("household_id"), str)
                or not row["household_id"].strip()
                or not isinstance(row.get("role"), str)
                or row["role"] not in READ_ROLES
            ):
                raise ValueError("Invalid MCP member mapping.")
            members[subject] = MemberIdentity(
                subject, row["household_id"], READ_ROLES[row["role"]]
            )
        key = jwt.get_algorithm_by_name("RS256").prepare_key(
            Path(public_key).read_bytes()
        )
        if getattr(key, "key_size", 0) < 2048 or hasattr(key, "private_numbers"):
            raise ValueError(
                "Configure an RSA public key of at least 2048 bits for MCP JWT."
            )
        return cls(key=key, issuer=issuer, audience=audience, members=members)

    def verify(self, token: str) -> MemberIdentity | None:
        if not token or len(token) > 8192:
            return None
        try:
            claims = jwt.decode(
                token,
                self.key,
                algorithms=["RS256"],
                issuer=self.issuer,
                audience=self.audience,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.InvalidTokenError:
            return None
        subject = claims.get("sub")
        return self.members.get(subject) if isinstance(subject, str) else None
