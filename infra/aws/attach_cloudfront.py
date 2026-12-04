"""Route a path of an existing CloudFront distribution to the assistant.

    python infra/aws/attach_cloudfront.py --profile P --distribution-id E... \
        --origin-domain <function_url_domain> --oac-id <origin_access_control_id> \
        --viewer-function-arn <viewer_address_function_arn>

    python infra/aws/attach_cloudfront.py --profile P --distribution-id E... --detach

The site keeps its distribution, its domain and its content security policy:
the assistant becomes one more path of the same origin, so the widget talks to
``/assistant`` and nothing is cross-origin.

The distribution belongs to the site, not to this project, so it is edited in
place rather than imported into Terraform: one origin and one cache behavior
are added (or brought up to date) and nothing else is touched. The configuration as it was is saved
under infra/aws/backups/ first. Running it twice changes nothing.
"""

from __future__ import annotations

import argparse
import copy
import json
import time
from pathlib import Path

import boto3

ORIGIN_ID = "repository-assistant"
# AWS managed policies.
CACHING_DISABLED = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"
ALL_VIEWER_EXCEPT_HOST_HEADER = "b689b0a8-53d0-40ab-baf2-68738e2966ac"
SECURITY_HEADERS = "67f7725c-6f97-4210-82d7-5512b31e9d03"
BACKUPS = Path(__file__).resolve().parent / "backups"


def origin(domain: str, oac_id: str) -> dict:
    return {
        "Id": ORIGIN_ID,
        "DomainName": domain,
        "OriginPath": "",
        "CustomHeaders": {"Quantity": 0},
        "CustomOriginConfig": {
            "HTTPPort": 80,
            "HTTPSPort": 443,
            "OriginProtocolPolicy": "https-only",
            "OriginSslProtocols": {"Quantity": 1, "Items": ["TLSv1.2"]},
            "OriginReadTimeout": 60,
            "OriginKeepaliveTimeout": 5,
        },
        "ConnectionAttempts": 3,
        "ConnectionTimeout": 10,
        "OriginShield": {"Enabled": False},
        "OriginAccessControlId": oac_id,
    }


def behavior(pattern: str, viewer_function_arn: str, response_headers_policy: str | None) -> dict:
    item = {
        "PathPattern": pattern,
        "TargetOriginId": ORIGIN_ID,
        "TrustedSigners": {"Enabled": False, "Quantity": 0},
        "TrustedKeyGroups": {"Enabled": False, "Quantity": 0},
        "ViewerProtocolPolicy": "https-only",
        "AllowedMethods": {
            "Quantity": 7,
            "Items": ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"],
            "CachedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]},
        },
        "SmoothStreaming": False,
        "Compress": True,
        "LambdaFunctionAssociations": {"Quantity": 0},
        # Writes the visitor's address into a header the visitor cannot forge.
        "FunctionAssociations": {
            "Quantity": 1,
            "Items": [{"FunctionARN": viewer_function_arn, "EventType": "viewer-request"}],
        },
        "FieldLevelEncryptionId": "",
        # Answers are per question and the function keeps its own cache. The
        # Host header must be the function's own or its URL rejects the request.
        "CachePolicyId": CACHING_DISABLED,
        "OriginRequestPolicyId": ALL_VIEWER_EXCEPT_HOST_HEADER,
    }
    if response_headers_policy:
        item["ResponseHeadersPolicyId"] = response_headers_policy
    return item


def without(collection: dict, key: str, value: str) -> dict:
    items = [item for item in collection.get("Items", []) if item[key] != value]
    result = {"Quantity": len(items)}
    if items:
        result["Items"] = items
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--distribution-id", required=True)
    parser.add_argument("--origin-domain")
    parser.add_argument("--oac-id")
    parser.add_argument("--viewer-function-arn")
    parser.add_argument(
        "--response-headers-policy-id",
        help="response headers policy for the assistant's path; default: the one the site's default behavior uses."
        " A site that sets its headers with a function has none; pass a policy such as AWS's managed"
        f" SecurityHeadersPolicy ({SECURITY_HEADERS})",
    )
    parser.add_argument("--path", default="/assistant", help="path prefix routed to the assistant")
    parser.add_argument("--detach", action="store_true", help="remove the route and the origin again")
    args = parser.parse_args()
    if not args.detach and not (args.origin_domain and args.oac_id and args.viewer_function_arn):
        parser.error("--origin-domain, --oac-id and --viewer-function-arn are required unless --detach is given")

    cloudfront = boto3.Session(profile_name=args.profile).client("cloudfront")
    current = cloudfront.get_distribution_config(Id=args.distribution_id)
    before, etag = current["DistributionConfig"], current["ETag"]
    config = copy.deepcopy(before)
    pattern = f"{args.path.rstrip('/')}/*"

    config["Origins"] = without(config["Origins"], "Id", ORIGIN_ID)
    config["CacheBehaviors"] = without(config.get("CacheBehaviors", {}), "PathPattern", pattern)
    if not args.detach:
        # The site's own security headers apply to the assistant's path as well.
        headers_policy = args.response_headers_policy_id or config["DefaultCacheBehavior"].get("ResponseHeadersPolicyId")
        if not headers_policy:
            print("warning: no response headers policy; the assistant's path gets no security headers from CloudFront")
        config["Origins"]["Items"].append(origin(args.origin_domain, args.oac_id))
        config["Origins"]["Quantity"] += 1
        behaviors = config["CacheBehaviors"]
        behaviors["Items"] = [behavior(pattern, args.viewer_function_arn, headers_policy), *behaviors.get("Items", [])]
        behaviors["Quantity"] = len(behaviors["Items"])

    if config == before:
        print("nothing to change")
        return

    BACKUPS.mkdir(exist_ok=True)
    backup = BACKUPS / f"{args.distribution_id}-{time.strftime('%Y%m%dT%H%M%S')}.json"
    backup.write_text(json.dumps({"ETag": etag, "DistributionConfig": before}, indent=2, default=str), encoding="utf-8")
    print(f"previous configuration saved to {backup}")

    cloudfront.update_distribution(Id=args.distribution_id, IfMatch=etag, DistributionConfig=config)
    print(f"{'detached' if args.detach else 'attached'} {pattern}; waiting for the distribution to deploy")
    cloudfront.get_waiter("distribution_deployed").wait(Id=args.distribution_id)
    print("deployed")


if __name__ == "__main__":
    main()
