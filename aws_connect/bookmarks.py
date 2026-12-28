"""Stable, local references to AWS resource rows and search filters."""

import logging
from dataclasses import asdict, dataclass
from typing import Literal, TypeGuard, get_args

from .aws.s3_listing import split_s3_address
from .constants import strings

ProfileRegion = tuple[str, str]
Resource = Literal["ec2", "ecs", "rds", "eks", "s3"]
Row = dict

DRILL_LEVELS = {
    "ecs": ("cluster", "service", "task", "container"),
    "eks": ("cluster", "namespace", "deployment", "pod", "container"),
}
STANDALONE = "<standalone>"
PATH_LENGTHS = {
    "ec2": {"instance": 1},
    "rds": {"instance": 1},
    "ecs": {"cluster": 1, "service": 2, "task": 3, "container": 4},
    "eks": {"cluster": 1, "namespace": 2, "deployment": 3, "pod": 5, "container": 6},
    "s3": {"bucket": 1, "folder": 2, "file": 2},
}

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Bookmark:
    resource: Resource
    kind: str
    profile: str
    region: str
    path: tuple[str, ...]
    name: str
    account_id: str = ""

    @property
    def context(self) -> ProfileRegion:
        return self.profile, self.region

    @property
    def key(self):
        return (self.resource, self.kind, self.profile, self.region, self.path)

    @property
    def ephemeral(self) -> bool:
        return (self.resource, self.kind) in {
            ("ecs", "task"),
            ("ecs", "container"),
            ("eks", "pod"),
            ("eks", "container"),
        }

    @property
    def connectable(self) -> bool:
        return (self.resource, self.kind) == ("ec2", "instance") or self.kind == "container"

    @property
    def is_search(self) -> bool:
        return self.kind == "search"

    @property
    def details(self) -> str:
        return self._format_details(self.name, self.path)

    @property
    def target(self) -> str:
        return self._format_target(self.path)

    @property
    def tooltip(self) -> str:
        if self.is_search or self.resource == "s3":
            return self.details
        return self._format_details(_arn_tail(self.name), tuple(map(_arn_tail, self.path)))

    def _format_details(self, name: str, path: tuple[str, ...]) -> str:
        account = f"{self.profile} ({self.account_id})" if self.account_id else self.profile
        identity = self._format_target(path)
        return f"{name}\n{self.resource.upper()} · {self.kind.capitalize()}\n{account} · {self.region}\n{identity}"

    def _format_target(self, path: tuple[str, ...]) -> str:
        if self.is_search:
            return "\n".join(reversed(path))
        if self.resource == "s3":
            return "s3://" + "/".join(path)
        return " → ".join(path)

    def record(self) -> dict:
        data = asdict(self)
        data["path"] = list(self.path)
        return data

    @classmethod
    def from_record(cls, data: object) -> "Bookmark":
        if not isinstance(data, dict):
            raise ValueError("expected a bookmark object")
        resource, kind = data.get("resource"), data.get("kind")
        if not _valid_resource(resource) or not isinstance(kind, str):
            raise ValueError("resource and kind must be strings")
        size = 1 if kind == "search" else PATH_LENGTHS[resource].get(kind)
        sizes = (1, 2) if (resource, kind) == ("s3", "search") else (size,)
        path = data.get("path")
        if not _valid_path(path) or len(path) not in sizes:
            raise ValueError("invalid resource identity")
        if (resource, kind) == ("s3", "folder") and not path[-1].endswith("/"):
            raise ValueError("folder identity must end in a slash")
        profile, region, name = (data.get(field) for field in ("profile", "region", "name"))
        if not _valid_text(profile) or not _valid_text(region) or not _valid_text(name):
            raise ValueError("required bookmark fields are missing")
        account_id = data.get("account_id", "")
        if not isinstance(account_id, str) or (account_id and not _is_account_id(account_id)):
            raise ValueError("invalid AWS account ID")
        if kind == "search":
            address = path[1] if len(path) == 2 else None
            return bookmark_for_search(
                resource, (profile, region), path[0], name, account_id=account_id, s3_address=address
            )
        return cls(resource, kind, profile, region, tuple(path), name, account_id)


def _arn_tail(value: str) -> str:
    parts = value.split(":", 5)
    if len(parts) == 6 and parts[0] == "arn":
        return parts[5].rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return value


def _valid_text(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value) and "\0" not in value


def _valid_path(value: object) -> TypeGuard[list[str] | tuple[str, ...]]:
    return isinstance(value, (list, tuple)) and all(map(_valid_text, value))


def _valid_resource(value: object) -> TypeGuard[Resource]:
    return value in get_args(Resource)


def _is_account_id(value) -> bool:
    return isinstance(value, str) and len(value) == 12 and value.isascii() and value.isdecimal()


def bookmark_for_search(
    resource: Resource,
    context: ProfileRegion,
    query: str,
    name: str,
    *,
    account_id: str = "",
    s3_address: str | None = None,
) -> Bookmark:
    if not _valid_text(query) or not query.strip() or not _valid_text(name):
        raise ValueError(strings.BOOKMARK_SEARCH_INVALID)
    if s3_address is not None:
        if resource != "s3":
            raise ValueError(strings.INVALID_ADDRESS)
        split_s3_address(s3_address)
    path = (query,) if s3_address is None else (query, s3_address)
    return Bookmark(resource, "search", *context, path, name, account_id if _is_account_id(account_id) else "")


def account_in_row(row: Row) -> str:
    base = row.get("base", {})
    arn = (base.get("ARN") or "").split(":", 5)
    account = base.get("_account_id") or (arn[4] if len(arn) == 6 and arn[0] == "arn" else "")
    return account if _is_account_id(account) else ""


def read_bookmarks(records) -> list[Bookmark]:
    if not isinstance(records, list):
        logger.warning("Invalid bookmarks.items in settings: expected a list")
        return []
    entries = {}
    for number, record in enumerate(records, 1):
        try:
            entry = Bookmark.from_record(record)
        except ValueError as error:
            logger.warning("Invalid bookmark at position %d in settings: %s", number, error)
        else:
            entries.setdefault(entry.key, entry)
    return list(entries.values())


def row_identity(resource: Resource, kind: str, row: Row) -> tuple[str, ...]:
    if resource == "s3":
        field = {"bucket": "name", "folder": "prefix", "file": "key"}[kind]
        return (row.get(field, ""),) if row.get("type") == kind else ()
    base = row.get("base", {})
    if resource == "ec2":
        return (base.get("Instance ID", ""),)
    if resource == "rds":
        return (base.get("_resource_id") or base.get("ARN") or base.get("DB identifier", ""),)
    if resource == "ecs":
        field = "ECS Resources" if kind == "container" else "ARN"
        return (base.get(field, ""),)
    if kind == "deployment" and base.get("_standalone"):
        return (STANDALONE,)
    if kind == "pod":
        return (base.get("EKS Resources", ""), base.get("_pod_uid", ""))
    return (base.get("ARN" if kind == "cluster" else "EKS Resources", ""),)


def bookmark_for_row(
    resource: Resource,
    kind: str,
    context: ProfileRegion,
    row: Row,
    *,
    parents: tuple[Row, ...] = (),
    bucket: str = "",
    account_id: str = "",
) -> Bookmark | None:
    if kind not in PATH_LENGTHS[resource] or not row:
        return None
    identity = row_identity(resource, kind, row)
    if not identity or identity == (STANDALONE,):
        return None
    base = row.get("base", {})
    if resource == "s3":
        ancestors = (bucket,) if kind != "bucket" else ()
        name = row.get("name") or identity[0]
    else:
        ancestors = tuple(
            part
            for level, parent in zip(DRILL_LEVELS.get(resource, ()), parents)
            for part in row_identity(resource, level, parent)
        )
        name = base.get({"ec2": "Name", "rds": "DB identifier"}.get(resource, f"{resource.upper()} Resources"))
        if not name or name == "N/A":
            name = identity[0]
    path = (*ancestors, *identity)
    if len(path) != PATH_LENGTHS[resource][kind] or not all(map(_valid_text, path)):
        return None
    owner = account_in_row(row) or next((value for parent in parents if (value := account_in_row(parent))), account_id)
    return Bookmark(resource, kind, *context, path, name, owner if _is_account_id(owner) else "")
