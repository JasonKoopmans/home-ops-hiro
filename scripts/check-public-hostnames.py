#!/usr/bin/env python3
"""Fail when the rendered cluster publishes a hostname that is not on the allowlist.

The Cloudflare tunnel sends *.${SECRET_DOMAIN} to the envoy-external Gateway, so attaching a
route to that Gateway publishes it to the internet. FreshRSS was public for months this way
without anyone meaning it. Background and how to add a hostname: docs/public-exposure.md.

Usage: check-public-hostnames.py <rendered.yaml> [allowlist.yaml]
Exit:  0 all listed, 1 unlisted or stale entries, 2 the check could not do its job
Tests: scripts/check-public-hostnames.test.py (run them after a change)
"""
import sys

import yaml

GATEWAY = "envoy-external"
GATEWAY_NAMESPACE = "network"
TUNNEL = "cloudflare-tunnel"
TUNNEL_SERVICE = f"https://{GATEWAY}.{GATEWAY_NAMESPACE}.svc.cluster.local:443"
DOMAIN = "${SECRET_DOMAIN}"
# flux-local has no SOPS key, so it renders the variable as this text.
RENDERED_DOMAIN = "..PLACEHOLDER_SECRET_DOMAIN.."
PROTECTIONS = {"cloudflare-access", "signed-webhook", "app-login", "none"}


class CannotCheck(Exception):
    pass


def ident(obj):
    meta = obj["metadata"]
    return f"{meta.get('namespace', '')}/{meta['name']}"


def is_redirect_only(route):
    """An HTTP to HTTPS redirect serves no app, so it needs no entry."""
    rules = route["spec"].get("rules") or []
    return bool(rules) and all(
        not rule.get("backendRefs")
        and any(f.get("type") == "RequestRedirect" for f in rule.get("filters") or [])
        for rule in rules
    )


def on_public_gateway(route):
    namespace = route["metadata"].get("namespace")
    return any(
        ref.get("kind", "Gateway") == "Gateway"
        and ref.get("name") == GATEWAY
        and ref.get("namespace", namespace) == GATEWAY_NAMESPACE
        for ref in route["spec"].get("parentRefs") or []
    )


def published(docs):
    """Yield (hostname, route) for everything reachable through the public Gateway."""
    for obj in docs:
        group = obj.get("apiVersion", "").split("/")[0]
        kind = obj.get("kind", "")
        if group == "gateway.networking.k8s.io" and kind.endswith("Route"):
            if on_public_gateway(obj) and not is_redirect_only(obj):
                # No hostnames means the route answers for every hostname.
                for host in obj["spec"].get("hostnames") or ["*"]:
                    yield host.replace(RENDERED_DOMAIN, DOMAIN), ident(obj)
        elif group == "serving.knative.dev" and kind in ("Service", "DomainMapping"):
            # Knative creates the route at runtime, so it is never in the render.
            meta = obj["metadata"]
            if (meta.get("labels") or {}).get("networking.knative.dev/visibility") == "cluster-local":
                continue
            if kind == "Service":
                yield f"{meta['name']}.{meta.get('namespace', 'default')}.{DOMAIN}", ident(obj)
            else:
                yield meta["name"].replace(RENDERED_DOMAIN, DOMAIN), ident(obj)


def tunnel_problems(docs):
    """The tunnel must only reach the public Gateway, or this check looks in the wrong place."""
    configs = [
        d for d in docs
        if d.get("kind") == "ConfigMap" and ident(d) == f"{GATEWAY_NAMESPACE}/{TUNNEL}"
    ]
    if len(configs) != 1:
        raise CannotCheck(f"expected one {TUNNEL} ConfigMap in the render, found {len(configs)}")
    ingress = yaml.safe_load(configs[0]["data"]["config.yaml"]).get("ingress") or []
    if not any(rule.get("service") == TUNNEL_SERVICE for rule in ingress):
        raise CannotCheck(f"the tunnel no longer points at {TUNNEL_SERVICE}; update this script")
    return [
        f"the tunnel sends {rule.get('hostname', '*')} to {rule.get('service')}, bypassing {GATEWAY}"
        for rule in ingress
        if rule.get("service") != TUNNEL_SERVICE
        and not str(rule.get("service", "")).startswith("http_status:")
    ]


def load_allowlist(text):
    allowed = set()
    for entry in (yaml.safe_load(text) or {}).get("hostnames") or []:
        missing = [k for k in ("host", "route", "protection", "why") if not entry.get(k)]
        if missing:
            raise CannotCheck(f"allowlist entry {entry} lacks {', '.join(missing)}")
        if entry["protection"] not in PROTECTIONS:
            raise CannotCheck(f"{entry['host']}: protection must be one of {sorted(PROTECTIONS)}")
        allowed.add((entry["host"], entry["route"]))
    return allowed


def check(rendered, allowlist):
    docs = [d for d in yaml.safe_load_all(rendered) if isinstance(d, dict) and d.get("metadata")]
    allowed = load_allowlist(allowlist)
    found = set(published(docs))
    if not found:
        raise CannotCheck("no public route in the render; the render or this script is broken")
    problems = tunnel_problems(docs)
    problems += [f"{h} ({r}) would be public but is not on the allowlist" for h, r in sorted(found - allowed)]
    problems += [f"{h} ({r}) is on the allowlist but nothing publishes it; remove the entry" for h, r in sorted(allowed - found)]
    return found, problems


def main(argv):
    if len(argv) not in (2, 3):
        print(__doc__, file=sys.stderr)
        return 2
    allowlist_path = argv[2] if len(argv) == 3 else ".github/public-hostnames.yaml"
    try:
        with open(argv[1]) as rendered, open(allowlist_path) as allowlist:
            found, problems = check(rendered.read(), allowlist.read())
    except (CannotCheck, OSError, yaml.YAMLError) as error:
        print(f"::error::public hostname check could not run: {error}")
        return 2
    for problem in problems:
        print(f"::error::{problem}")
    if problems:
        print(f"Private app? Use envoy-internal. Meant to be public? Add it to {allowlist_path}")
        print("after reading docs/public-exposure.md.")
        return 1
    print(f"OK: {len(found)} public hostnames, all on the allowlist")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
