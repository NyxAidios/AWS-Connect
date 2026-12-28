"""AWS tag helper functions."""

import logging

from botocore.exceptions import ClientError, NoCredentialsError

logger = logging.getLogger(__name__)


def tags_to_dict(tags):
    """Convert a list of AWS tag dicts ({Key, Value} or {key, value}) to a plain dict."""
    result = {}
    for tag in tags or []:
        key = tag.get("Key") or tag.get("key")
        if not key:
            continue
        value = tag.get("Value") if "Value" in tag else tag.get("value")
        if value is None:
            value = ""
        result[str(key)] = str(value)
    return result


def parse_tags_response(response):
    """Extract tags from an AWS tag-list response into a plain dict."""
    return tags_to_dict(response.get("Tags") or response.get("tags") or response.get("TagList") or [])


def fetch_rds_tags(rds, arn):
    """Fetch tags for an RDS resource ARN; returns {} on error."""
    try:
        response = rds.list_tags_for_resource(ResourceName=arn)
    except (ClientError, NoCredentialsError):
        logger.debug("Unable to load RDS tags for %s", arn)
        return {}
    return parse_tags_response(response)


def fetch_ecs_tags(ecs, arn):
    """Fetch tags for an ECS resource ARN; returns {} on error."""
    try:
        response = ecs.list_tags_for_resource(resourceArn=arn)
    except (ClientError, NoCredentialsError):
        logger.debug("Unable to load ECS tags for %s", arn)
        return {}
    return parse_tags_response(response)
