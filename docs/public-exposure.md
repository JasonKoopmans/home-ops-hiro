# Making an app public

**Attaching a route to `envoy-external` publishes it to the whole internet.** The Cloudflare tunnel sends `*.${SECRET_DOMAIN}` to that
Gateway, and external-dns creates the public DNS record. No second step asks whether you meant it.

FreshRSS shows why there is a check. It was attached to `envoy-external` from its first commit (2026-08-09) while its owner believed it
was internal. Broken external-dns hid that until 2026-12-20, when fixing DNS made it public. It moved to `envoy-internal` in #1377.

## The check

Flux Local Test renders the cluster and compares what would be public with
[`.github/public-hostnames.yaml`](../.github/public-hostnames.yaml), using `scripts/check-public-hostnames.py`. It fails a PR when:

- a route on `envoy-external` has a hostname that is not listed, or has no hostname (it then answers for all of them);
- a Knative Service is not listed (they are public by default; the label `networking.knative.dev/visibility: cluster-local` keeps one private);
- a listed hostname is no longer published, so the list stays a true inventory;
- the tunnel sends a hostname anywhere other than `envoy-external`.

## Publishing an app

1. **Try not to.** Use `envoy-internal`; away from home, Tailscale reaches it. Publish only for a device that cannot run Tailscale, or a
   machine caller such as a webhook.
2. **Choose the protection**, strongest that works:

   | `protection` | Use for |
   |---|---|
   | `cloudflare-access` | Anything a person opens in a browser. The default choice. Most native phone apps and webhooks cannot pass it |
   | `signed-webhook` | Machine callers that send a secret or signature the receiver verifies. Publish only the webhook path |
   | `app-login` | Last resort: every flaw in that login page is reachable by anyone |
   | `none` | Smoke tests that hold no data |

   A host that serves both people and machine callers gets the weaker label: `workflow-hook` carries signed webhooks and n8n forms, so
   it is `app-login`. A form's login is set in n8n, where this repo cannot check it ([n8n](n8n.md#forms)).

3. **For Cloudflare Access, create the Access application before merging the route.** The steps are in
   [runbook-guacamole-cloudflare-access](runbook-guacamole-cloudflare-access.md). In the other order the app is open in between.
4. **Add the entry** in the same PR as the route, with a `why`.
5. **After the merge, test from outside**: a phone on mobile data must land on the Cloudflare sign-in page, not the app.

An agent does not decide that an app is public. If the check fails on a hostname the owner did not ask to publish, change the route.

## What the check cannot see

- **Cloudflare.** `cloudflare-access` in the list is a claim, not proof. Nothing fails if the Access application is deleted.
- **Anything outside this repo**, such as a tunnel run elsewhere on the network or a firewall port forward.
- **Routes a controller creates at runtime**, except Knative's, which it works out from the Service.
- **An admin merge that bypasses the required check.**

## Running it locally

Render with the command in [runbook-local-render](runbook-local-render.md), then, with `$OUT` as in that runbook:

```sh
docker run --rm -v "$PWD:/w:ro" -v "$OUT:/out:ro" -w /w --entrypoint python3 \
  ghcr.io/allenporter/flux-local:v8.4.0 scripts/check-public-hostnames.py /out/rendered.yaml
```

Run `scripts/check-public-hostnames.test.py` the same way after changing the script.
