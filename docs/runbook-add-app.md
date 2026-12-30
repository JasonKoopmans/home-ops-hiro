# Runbook: adding a new application

Copy a similar existing app rather than writing one from scratch: `default/echo` is the cleanest app-template example,
`monitoring/loki` the cleanest upstream chart. The layout, the canonical `ks.yaml` and the naming rules are in
`.github/copilot-instructions.md`; this is the checklist. Verify with the steps in `CLAUDE.md`
(*Verifying changes before pushing*), and let the **Flux Local** check on the PR be the final gate.

1. **Determine the namespace group.** Check `kubernetes/apps/` for an existing group that fits. Create a new group only if nothing fits.

2. **Create the app directory:**
   ```
   kubernetes/apps/<namespace-group>/<app-name>/
   ├── ks.yaml
   └── app/
       ├── kustomization.yaml
       ├── helmrelease.yaml
       ├── ocirepository.yaml   # or helmrepository.yaml for classic Helm repos
       ├── pvc.yaml             # if persistent storage is needed
       └── secret.sops.yaml     # if secrets are needed
   ```

3. **Create `ks.yaml`** using the canonical template in `.github/copilot-instructions.md`.

4. **Create the chart source + HelmRelease** (OCIRepository named after the app + `chartRef`, or HelmRepository + `spec.chart`). Include Renovate hints where applicable (see the Renovate section of `.github/copilot-instructions.md`). **In `helmrepository.yaml`, state `metadata.namespace`, equal to `sourceRef.namespace` in the HelmRelease:** without it Renovate skips the chart and says nothing ([runbook-renovate-prs](runbook-renovate-prs.md), *Is Renovate tracking this?*). Give the workload a priority class ([priority-classes](priority-classes.md)). Leave the node to the scheduler unless the app needs a CPU feature or must avoid etcd ([node-placement](node-placement.md)). The weekly rightsizer job measures the new app without any setup; a `# rightsize:` comment, which lets it propose changes to this file, can wait until the app has real data ([plan-rightsizing](plan-rightsizing.md), *Which YAML to edit*).

5. **Create `app/kustomization.yaml`** — list every file with a `./` prefix (tooling depends on the exact `./helmrelease.yaml` string):
   ```yaml
   ---
   apiVersion: kustomize.config.k8s.io/v1beta1
   kind: Kustomization
   resources:
     - ./helmrelease.yaml
     - ./ocirepository.yaml
     # - ./pvc.yaml
     # - ./secret.sops.yaml
   ```

   **Routes go on `envoy-internal`.** `envoy-external` publishes the app to the internet and needs the owner's decision and an
   allowlist entry: [public-exposure](public-exposure.md).

   **Has a web page?** Give its HTTPRoute the `gethomepage.dev/*` annotations so it shows on the dashboard: the list is in
   `.github/copilot-instructions.md` (*Ingress & Networking*), ordering and stale-page behaviour in [homepage](homepage.md).

   **Used only now and then?** Let KEDA scale it to zero instead of parking it by hand: copy an app named in
   [ephemeral-apps-keda](ephemeral-apps-keda.md) (*Next candidates*). It needs a real readiness probe first.

6. **Register the app** in the parent group's `kustomization.yaml`:
   ```yaml
   resources:
     - ./namespace.yaml
     - ./<existing-app>/ks.yaml
     - ./<app-name>/ks.yaml        # ← add this line
   ```

7. **If creating a new namespace group**, create `namespace.yaml` (with `kustomize.toolkit.fluxcd.io/prune: disabled` annotation) and a group `kustomization.yaml` that sets `namespace:`, includes `components: [../../components/sops]`, and lists `./namespace.yaml` plus the app `ks.yaml` files. **No registration in `kubernetes/flux/` is needed** — discovery is automatic.

## Routing a server outside the cluster

For a VM or device on the LAN that should get an HTTPS hostname. Copy `default/home-assistant` (plain) or `default/llm` (adds per-app
keys). There is no HelmRelease: the app is a Service, a hand-written `EndpointSlice` and an HTTPRoute on `envoy-internal`. Envoy Gateway
cannot resolve `ExternalName` backends.

Do it in this order, so nothing breaks before the route is proven:

1. **Fix the address.** It is written in Git, so the machine needs a DHCP reservation on the router.
2. **Check that the server accepts a proxy, from a pod.** It sees the address of the node the Envoy pod runs on, not the client's. Some
   apps refuse `X-Forwarded-For` from an address they do not trust; Home Assistant answers 400. A test from a LAN machine misleads: on
   2026-12-27 it got 400 while pods on all five nodes got 200, so nothing needed changing.
   ```sh
   kubectl -n <ns> exec <pod> -- wget -S -O /dev/null --header 'X-Forwarded-For: 192.168.1.50' \
     --header 'X-Forwarded-Proto: https' http://<server>:<port>/
   ```
3. **Merge the route.** If the router already holds the name, LAN clients see no change yet.
4. **Test through the gateway before DNS moves:** `curl --resolve <name>:443:192.168.25.101 https://<name>/`, and a WebSocket if the app
   uses one.
5. **Move DNS last,** if the router holds the name: [k8s-gateway](k8s-gateway.md) (*A name the router holds beats the forward*). The
   gateway does not listen on the server's own port, so `<name>:<port>` stops working. Give the machine a second name for direct access
   (`haos` for `ha`) and move whatever used the old URL first.

**Why not link to the port instead** (Home Assistant, 2026-12-27): no HTTPS, and the plain hostname stays broken.
