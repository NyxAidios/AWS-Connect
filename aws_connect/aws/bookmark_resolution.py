"""Resolve a saved resource in its own account and region without changing the UI."""

import subprocess
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING

from botocore.exceptions import ClientError

from ..bookmarks import DRILL_LEVELS, Bookmark, Row, account_in_row, row_identity
from ..constants import strings
from .s3 import S3Client
from .s3_listing import s3_row

if TYPE_CHECKING:
    from ..app import AWSConnectAppQt


@dataclass(slots=True)
class BookmarkListings:
    root: list[Row] | None = None
    drill: dict[str, list[Row]] = field(default_factory=dict)
    s3: dict = field(default_factory=dict)


@dataclass(slots=True)
class ResolvedBookmark:
    bookmark: Bookmark
    row: Row
    account_id: str = ""
    levels: tuple[list[Row], ...] = ()
    ancestors: tuple[Row, ...] = ()
    bucket: str | None = None
    prefix: str = ""
    s3_listing: list | tuple | None = None
    s3_client: S3Client | None = None

    @property
    def context(self):
        return self.bookmark.context

    @property
    def base(self):
        return self.row.get("base", {})


class BookmarkNotFound(RuntimeError):
    def __init__(self):
        super().__init__(strings.BOOKMARK_NOT_FOUND)


def bookmark_target_missing(error: Exception) -> bool:
    if isinstance(error, BookmarkNotFound):
        return True
    if isinstance(error, ClientError):
        return error.response.get("Error", {}).get("Code") in {
            "ClusterNotFoundException",
            "ResourceNotFoundException",
            "InvalidInstanceID.NotFound",
            "DBInstanceNotFound",
            "NoSuchBucket",
            "NoSuchKey",
        }
    if isinstance(error, subprocess.CalledProcessError) and error.stderr:
        stderr = error.stderr.decode(errors="replace") if isinstance(error.stderr, bytes) else error.stderr
        return (
            stderr.lstrip().startswith("Error from server (NotFound):")
            or "(ResourceNotFoundException) when calling the DescribeCluster operation:" in stderr
        )
    return False


def cached_connection_target(bookmark: Bookmark, cached: BookmarkListings) -> ResolvedBookmark | None:
    try:
        return _resolve_rows(None, bookmark, cached)
    except BookmarkNotFound:
        return None


def resolve_bookmark(
    app: "AWSConnectAppQt", bookmark: Bookmark, cached: BookmarkListings, *, verify_account: bool
) -> ResolvedBookmark:
    if bookmark.resource == "s3":
        target = _resolve_s3(app, bookmark, cached)
    else:
        target = _resolve_rows(app, bookmark, cached)
    owner = target.account_id
    if bookmark.account_id and not owner and verify_account:
        session = (
            target.s3_client.session if target.s3_client is not None else app._create_aws_session(*bookmark.context)
        )
        owner = session.client("sts").get_caller_identity().get("Account", "")
    if bookmark.account_id and (owner or verify_account) and bookmark.account_id != owner:
        raise RuntimeError(strings.BOOKMARK_ACCOUNT_CHANGED)
    target.account_id = owner or bookmark.account_id
    return target


def _resolve_rows(app: "AWSConnectAppQt | None", ref: Bookmark, cached: BookmarkListings) -> ResolvedBookmark:
    resource, kind = ref.resource, ref.kind
    rows = cached.root
    fetch = partial(_root_rows, app, ref) if app is not None else None
    levels = []
    selected = []
    position = 0
    for level in DRILL_LEVELS.get(resource, (kind,)):
        span = 2 if (resource, level) == ("eks", "pod") else 1
        identity = ref.path[position : position + span]
        row = _matching_row(resource, level, rows, identity) if rows is not None else None
        if row is None and fetch is not None:
            # Refresh only a missing listing or one that lacks the requested row.
            rows = fetch()
            row = _matching_row(resource, level, rows, identity)
        if row is None or rows is None:
            raise BookmarkNotFound()
        levels.append(rows)
        selected.append(row)
        if level == kind:
            owner = next((owner for item in reversed(selected) if (owner := account_in_row(item))), "")
            return ResolvedBookmark(ref, row, owner, tuple(levels), tuple(selected[:-1]))
        position += span
        base = row["base"]
        key = base["ARN"] if resource == "ecs" or level == "cluster" else base["_cache_key"]
        rows = cached.drill.get(key)
        fetch = partial(_children, app, ref, level, base) if app is not None else None
    raise BookmarkNotFound()


def _matching_row(resource, level, rows, identity):
    return next((item for item in rows if row_identity(resource, level, item) == identity), None)


def _root_rows(app, ref):
    resource = ref.resource
    if resource == "eks":
        return app._fetch_eks_clusters_data(*ref.context, required_name=ref.path[0].rsplit("/", 1)[-1])
    if resource == "ecs":
        return app._fetch_ecs_clusters_data(*ref.context)
    return getattr(app, f"_fetch_{resource}_items")(*ref.context)


def _children(app, ref, level, base):
    if ref.resource == "eks":
        return _eks_children(app, ref, level, base)
    if level == "cluster":
        return app.populate_services(base["ARN"], *ref.context)
    if level == "service":
        return app.populate_tasks(base["ARN"], ref.path[0], *ref.context)
    return app.populate_containers(base["ARN"], ref.path[0], *ref.context, base.get("_containers"))


def _eks_children(app, ref, level, base):
    name = base["EKS Resources"]
    if level == "cluster":
        return app.populate_eks_namespaces(name, base["ARN"], *ref.context)
    scope = base["Context"], base["Kubeconfig"]
    if level == "namespace":
        return app.populate_eks_deployments(name, *scope)
    if level == "deployment":
        return app.populate_eks_pods(base["Namespace"], base.get("_selector"), *scope)
    return app._eks_container_items(base, base["_cache_key"])


def _resolve_s3(app: "AWSConnectAppQt", ref: Bookmark, cached: BookmarkListings) -> ResolvedBookmark:
    bucket = ref.path[0] if ref.kind != "bucket" else None
    if bucket is None:
        prefix = ""
    else:
        key = ref.path[1]
        parent = key.removesuffix("/") if ref.kind == "folder" else key
        prefix = parent[: parent.rfind("/") + 1]
    client = None
    listing = cached.s3.get((bucket, prefix))
    row = _find_s3_row(ref, bucket, listing) if listing is not None else None
    if row is None:
        client = S3Client(*ref.context, aws_bin=app._ensure_aws_cli_path(prompt=False))
        if bucket is None:
            listing = client.list_buckets_in_region(ref.region)
        else:
            listing = client.list_prefix(bucket, prefix)
        row = _find_s3_row(ref, bucket, listing)
    if row is None:
        raise BookmarkNotFound()
    return ResolvedBookmark(ref, row, bucket=bucket, prefix=prefix, s3_listing=listing, s3_client=client)


def _find_s3_row(ref, bucket, listing):
    if bucket is None:
        rows = (s3_row("bucket", item) for item in listing)
    else:
        folders, files = listing
        entries = folders if ref.kind == "folder" else files
        rows = (s3_row(ref.kind, item) for item in entries)
    return _matching_row("s3", ref.kind, rows, (ref.path[-1],))
