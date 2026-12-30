# n8n: what Git does not hold, and how to test a workflow

> **Status:** reference. n8n runs in `default` (`kubernetes/apps/default/n8n/`), on `3.7.5` (checked 2026-12-30). The testing
> gotchas below were found on `2.44.3` and have not been re-checked on 3.x: check one before relying on it.
> How the 2.x to 3.x upgrade went: [n8n-3-upgrade-history](n8n-3-upgrade-history.md).

**Every n8n workflow and credential lives in n8n's SQLite database on the `n8n` Longhorn PVC, not in Git.** Nothing under
`kubernetes/apps/default/n8n/` describes a workflow, an unwanted edit has no `git revert` (recovery is a Longhorn restore), and a
workflow that matters ships as a file outside the repository. That is deliberate: this repository holds what Flux applies, and
Flux does not apply a workflow. The MCP server for n8n therefore ships with deletes disabled
([mcp-onboarding](mcp-onboarding.md)).

Workflows delivered as files for this repository's data: the calendar ingest and apply flows ([lifeos-calendar](lifeos-calendar.md))
and the queue puller ([event-gateway](event-gateway.md)).

## The database: upgrades are one-way

The SQLite file is migrated forward on start, and 2.x is not expected to read a migrated file (not verified). Take a Longhorn
backup before merging an n8n bump (`scripts/longhorn-backup-all.sh --volume n8n --keep`; the prune task
then leaves it alone, so delete it yourself once the new version has proved itself); Renovate never automerges it (`.renovaterc.json5`). Flux rolls a failed upgrade back by
default, which would start the old image on the new schema. For an upgrade with a risky migration, switch rollback off first
([gotchas-flux-helm](gotchas-flux-helm.md#guarding-one-helmrelease-against-rollback)).

- **Never read `execution_data.data` on the live database** (`length(data)` included). SQLite loads each blob whole, and on
  2026-12-06 such a query got n8n `OOMKilled`. Counts over `execution_entity` are safe.
- **Do not run the `n8n` CLI inside the live pod.** On 2026-12-09 `n8n export:credentials` hung for over three minutes (cause
  not confirmed) and had to be killed. Use a copy.
- **An export carries credential ids, and credentials are encrypted with the key in `~/.n8n/config`.** Keep both outside Git.

### Compaction on restart

`DB_SQLITE_VACUUM_ON_STARTUP: "true"` returns free pages to the volume on every restart (image bump, drain, config change), so
no CronJob touches the file. It took the database from 7.06 GB to 77 MB on 2026-12-07; one workflow's large execution payloads
were the cause.

- **No liveness or startup probe, on purpose:** it would kill a long vacuum, which would then start again. So the pod and the
  HelmRelease read Ready while n8n is not listening yet: judge a restart by the editor answering.
- `VACUUM` writes a copy to `/tmp` (node ephemeral storage) and then through the WAL on the PVC. Cost follows the live data,
  so keep history small; a workflow with big payloads should not save successful executions.
- The file shrinks a minute or two after start, when the WAL is checkpointed. n8n logs nothing at `warn`: check the file size or
  `PRAGMA freelist_count`.

### Rehearsing an upgrade on a copy

> **The copy must have no way out.** It holds the real workflows, credentials and encryption key, and n8n activates every
> published workflow on start. Use a Docker network created with `--internal`, and before the first start prove from a container
> on it that `1.1.1.1:443` and a LAN address fail and `api.telegram.org` does not resolve.

1. Restore a Longhorn backup to a throwaway `Volume` (`spec.fromBackup`, one replica), never copy from the live pod. Mount it in a
   busybox pod and stream it into a Docker volume:
   `kubectl exec <pod> -- tar cf - -C /data . | docker run --rm -i --user 0 -v <volume>:/d --entrypoint sh <n8n image> -c 'tar xf - -C /d && chown -R 1000:1000 /d'`.
2. Start the target image with the HelmRelease's env, but `N8N_PORT=5678`, `N8N_PROTOCOL=http`, `N8N_SECURE_COOKIE=false` and
   `N8N_LOG_LEVEL=info`. Time it until `/healthz/readiness` answers.
3. Compare workflow, active, credential and execution counts, and read `workflow_publication_trigger_status`. A scheduled run
   that fails on DNS shows that triggers fire.
4. Run a probe workflow with `n8n execute` (give the CLI its own `N8N_PORT` and `N8N_RUNNERS_BROKER_PORT`).
5. For the editor, publish the port through a forwarder container on the default bridge (`127.0.0.1` only) that is also connected
   to the internal network.
6. Delete the containers, network, volumes (the Docker one holds the key), namespace and Longhorn volume.

### The Readwise community package

`n8n-nodes-readwise` supplies a Reader node and the `readwiseApi` credential type, and four active workflows depended on one or
the other (checked 2026-12-07). `N8N_UNVERIFIED_PACKAGES_ENABLED` is left unset: on 3.4.5 the installed package still loads. If
it stops loading, or must be reinstalled or updated, set it to `"true"`. The label workflow below, added 2026-12-27, also uses the
credential type.

### The FreshRSS label to Readwise workflow

"FreshRSS label to Readwise" (live since 2026-12-27) sends an article to Readwise Reader when it is labelled in FreshRSS. It polls every
15 minutes. The label shows the state:

| Label | Meaning |
|---|---|
| `readwise` | waiting to be sent; add it by hand |
| `readwise-added` | saved to the Reader inbox, and marked read in FreshRSS |
| `readwise-failed` | Reader refused it after three tries; add `readwise` again to retry |

- **It depends on** `mcp/mcp-freshrss` and the `readwiseApi` credential. Marking an article read takes two calls in one MCP session:
  read the tool traps under *mcp-freshrss* in [mcp-onboarding](mcp-onboarding.md) before changing it or bumping that image.
- **If the save works but the FreshRSS update fails** (by design, not tested), `readwise` stays on and the next run sends the article again, with one alert per
  run until it clears. Saving the same URL twice succeeded in testing.
- **Tested:** a real article, a refused URL and a mixed batch, all started by hand; scheduled runs succeed. Not confirmed: that its
  failure message reaches Telegram.
- **Why a label and not a star:** stars stay free for their normal use. **Why only the URL is sent:** Reader then fetches the full page,
  where a feed often carries an excerpt.
- **Not chosen:** the KumoStash extension (its repository was days old, and FreshRSS mounts only `data`, so it would need an extensions
  mount). No dedicated Readwise extension was found (2026-12-26).
- **Without n8n:** FreshRSS's built-in *wallabag* share type (v1, not v2) with the URL `https://wise.readwise.io/save` builds a Readwise
  save link. The link format was checked while logged out; a real save was not tested.

## The catch-all Error Workflow

A catch-all Error Workflow (Error Trigger to the shared Telegram bot and chat) sends one message per failed execution. Like every
workflow it exists only in n8n, and its design is deliberately not recorded in this repository (the owner keeps app-internal
configuration in the app). What the cluster side needs to know:

- **n8n OSS has no instance-wide default Error Workflow.** Assignment is per workflow (Settings, Error Workflow), so a new workflow
  silently misses it. Wire every new workflow, and never assign the Error Workflow to itself: n8n will not stop you and it loops.
- `N8nWorkflowFailed` in `prometheusrule-n8n.yaml` is the metrics-side backstop for workflows nobody wired. It was dead until the
  Alertmanager matcher fix ([gotchas-observability](gotchas-observability.md#alert-routing)). Checked 2026-11-07: three workflows
  fired it in the previous 90 days (latest that day), and every Alertmanager Telegram send in the windows after those firings
  succeeded, but no single message was matched to the alert. It is `severity: warning`, so it goes out in the `telegram-warnings`
  digest, 5 to 35 minutes after the failure. `sum by (workflow_id)` leaves only `workflow_id` and `workflow_name` as labels, so the
  digest template has a `workflow_name` branch (HTML-escaped); before it was added the line named the alert and nothing else.
- Bulk assignment is possible through the public API (`GET /api/v1/workflows`, then `PUT` each with `settings.errorWorkflow` merged
  in), but that PUT rewrites the workflow through the public update schema, so **export everything first**.

## Testing a workflow offline

Used for the calendar ingest and apply workflows; reuse it for any workflow that touches the warehouse.

1. Keep Code-node sources as plain files and unit-test them in Node (`new Function('$', '$input', src)` with a stubbed `$`).
2. Assemble the workflow JSON from those files with a builder script.
3. Run it on `ghcr.io/n8n-io/n8n:<the cluster's tag>` with `postgres:18-alpine` (the cluster is PostgreSQL 18) and a small node mock
   of the external API, on a user-defined Docker network.
4. Drive it with `n8n import:credentials`, `n8n import:workflow` and `n8n execute --id=...` through `docker exec` into a long-lived
   container (`--entrypoint sleep ... infinity`, `--tmpfs /home/node/.n8n`).

Put Postgres's data directory on `--tmpfs /var/lib/postgresql` if the Docker VM disk is tight (initdb fails with "No space left
on device" otherwise), and run `docker image inspect` first: `docker run` on a pruned image silently re-pulls it (about 1 GB for
n8n) and looks like a hang. The Bash sandbox must be off for docker.

### n8n 2.x gotchas found by running it

- `n8n execute` only starts a workflow that has an **Execute Workflow Trigger** ("Missing node to start execution"). Add it to a
  test-only copy; keep the production file schedule-only. `n8n import:workflow` needs a top-level `id`.
- Code nodes run in a task runner with no `require('crypto')` here (no `NODE_FUNCTION_ALLOW_BUILTIN`). A pure-JS SHA-256 matched
  Postgres `sha256()`.
- An error thrown from a Code node surfaces only its **first line** (what the error workflow sees), as `message [line N]`. Keep
  alert text on one line, or use the **Stop and Error** node for an exact one.
- Postgres node `queryReplacement` as `={{ [ JSON.stringify($json.doc) ] }}` binds ONE parameter even when the JSON contains commas.
  `queryBatching: independently` with `onError: continueRegularOutput` and `pairedItem` maps results back to inputs.
- A failed Postgres node's error text **quotes the failing row**, payload text included, and execution history is kept 14 days
  (`EXECUTIONS_DATA_MAX_AGE: 336`). Workflows that handle sensitive text set `saveDataSuccessExecution` and
  `saveDataErrorExecution` to `none`.
- **HTTP Request:** if `sendBody` is an expression, n8n hides the body settings and sends **no body**. Keep `sendBody: true`
  static; for a conditional body use `contentType: raw` with an expression body (empty string for DELETE/GET) and an expression
  `rawContentType`. Pagination `updateAParameterInEachRequest` with a `qs` page-token parameter and `completeExpression` works,
  each page one output item.
- **`retryOnFail` retries the whole node**, re-sending items that already succeeded. Never use it on non-idempotent writes
  (inserts); design the workflow to re-plan on the next run instead.
- Workflow static data (`$getWorkflowStaticData('global')`) persists across scheduled production runs, including runs that end in
  error, so an alert throttle works. It is not saved by `n8n execute`.
- Activate from the CLI with `n8n publish:workflow --id=X` (`update:workflow` is deprecated), then `n8n start`.
- A test OAuth2 credential (`googleCalendarOAuth2Api` with `oauthTokenData: {access_token, refresh_token, token_type}` and no
  expiry) never tries to refresh; the HTTP node sends `Authorization: Bearer`.
- A new workflow that reuses an existing credential's id and name binds to it automatically on import.

### Found building an AI workflow through the n8n MCP (2026-12)

- **Newer Claude models return more than one content block.** The Anthropic node's output for Sonnet 5.5 had two blocks in
  `content`; a Code node that reads `content[0].text` saw an empty string and the run failed with `briefing text is empty`. Join
  the blocks whose `type` is `text`. Haiku 4.5 returns one block, so the bug stays hidden until the model changes.
- **Editing a published workflow through the API changes the live version at once** (no draft step). Build the change in a copy,
  validate it, then activate the copy and deactivate the old one; deactivate rather than delete, so there is a way back.
- **The n8n MCP server can run a workflow** (checked 2026-12-24): `n8n_test_workflow` with `method: pinned` and pinned data for the
  trigger only runs every other node for real. The workflow needs *Available in MCP* in its settings. Read the run afterwards with
  `n8n_executions`, `mode: filtered` and node names; an unfiltered read of a run that carries article text or images exceeds the
  tool's size limit.
- **The MCP server's node versions can be newer than the installed n8n.** It suggested Form Trigger 2.8 while 3.4.5 has up to 2.7,
  and the test run then reported the trigger as `not found`.
- **A long test run outlives the client that started it.** The MCP call gives up after 300 seconds without output ("sent no response or
  progress for 300s"), but n8n keeps running. Do not start it again: a second run repeats every write. `action: list` did not show the
  running execution; `action: get` with the next execution number did. Batches of about 20 items with two LLM calls each stay under
  the limit (2026-12-27).
- **A run that vanishes may have succeeded.** With `saveDataSuccessExecution: none`, n8n deletes the record when the run succeeds:
  `action: get` answers `running`, then `NOT_FOUND` (seen 2026-12-30). Read the workflow's `settings`; if errors are saved and
  `action: list` shows no new failed run, it finished without an error. Its output is gone, so only the person at the form can see it.
- **Give a workflow that writes a rehearsal switch.** `method: pinned` runs every node after the trigger for real, writes included. Read
  a flag such as `dryRun` from the trigger data and let it block the write branch and the message. The schedule never sets the flag, so
  scheduled runs are live. Rehearse first, then do one real item and read it back before the rest.

## The daily Todoist inbox triage

Runs every day at 05:30 Chicago time (live since 2026-12-27). It files Facebook and YouTube links from the Todoist inbox: it picks a
project, writes a title and sends a Telegram summary. What someone working on the cluster needs to know:

- **Two homes, neither in Git.** The workflow is in n8n ("Todoist Inbox Triage (daily, automatic)", with a manual preview twin). The
  sorting rules are in the Obsidian note `Meta/Todoist Triage Rules.md`, read on every run. Each links to the other.
- **It depends on** the `obsidian` Service in `default` (port 27124), the LLM on the Mac Pro ([local-llm](local-llm.md)) and the shared
  Telegram bot. By design, not yet seen in a real outage: without Obsidian the run fails and the Error Workflow reports it; without
  the LLM the items stay in the inbox, the summary says so, and the next run tries again.
- **Captions need no login and no video download.** A plain GET of a Facebook share link returned the caption in `og:title` for 14 of 18
  links; `yt-dlp` worked for the same 14 (2026-12-27). Extract it in the Code node that fetches it: a page is about 500 KB and would
  otherwise land in the execution history.
- **YouTube's oEmbed gives only a title and a channel.** Leave the channel out of the prompt: the model mixed it into the new title and
  the choice of project.
- **Not chosen:** a scheduled Claude job, because the local model was good enough, and downloading and transcribing videos, because most
  captions say enough. Look at transcription again if too many items stay behind for lack of text.

## Forms

- **A form is served from the webhook host, not the editor host:** `https://workflow-hook.${SECRET_DOMAIN}/form/<path>`. n8n builds the
  address of the next page and the result page (`/form-waiting/<execution>`) from `WEBHOOK_URL`, so the `webhooks` route publishes
  `/form` and `/form-waiting` beside `/webhook`. The editor host serves forms too.
- **A result page cannot be opened by guessing its execution number.** n8n puts a token in the address (`signature`) and answers 401
  without it (checked on 3.4.5, 2026-12-24, against waiting runs).
- **Every form is public.** Set *Authentication* on the Form Trigger; the default is none.
- **Edit Image, version 2:** in *Multi Step* the font must be set on each text step. The node-level font option was ignored and the
  text came out in regular Arial (3.4.5, 2026-12-24).
- **Edit Image crashes all of n8n on a node without AVX** (3.7.5, 2026-12-29). The run ends as `crashed` and the person's form page is never
  told. n8n's node affinity prevents it: [gotchas-cluster](gotchas-cluster.md#two-nodes-hide-avx-from-their-pods).
- **A form that spins forever while its run says `waiting` has usually finished.** The run waits for the browser to collect the result
  page. The page polls `/form-waiting/<execution>/n8n-execution-status` at growing intervals, and one failed poll ends the polling for
  good (3.7.5, 2026-12-30). Look in the `envoy-external` access log for the last poll. A `503` with flag `UC` is the idle-connection
  race that `backendtrafficpolicy.yaml` in the n8n app is there to prevent
  ([gotchas-cluster](gotchas-cluster.md#a-rare-503-with-flag-uc-the-app-closed-an-idle-connection-first)). If the
  polls just stop, the page was probably closed or the computer slept. The output is still in the execution until the wait expires.

## Calling Gotenberg and Tika NER from n8n

Both sleep at 0 replicas ([ephemeral-apps-keda](ephemeral-apps-keda.md)). Only the `-wake` address starts them; the app's own Service
(`gotenberg:3000`, `tika-ner:9998`) fails while it sleeps, and the pod cannot resolve the `<app>.<domain>` hostnames.

| App | Base URL | HTTP Request timeout (measured 2026-12-24) |
|---|---|---|
| Gotenberg | `http://gotenberg-wake.default.svc.cluster.local:8080` | 300s: about 6s to wake, up to 120s to convert |
| Tika NER | `http://tika-ner-wake.default.svc.cluster.local:8080` | at least 10 minutes: 88.5s to wake, 525s at worst |

Send Tika NER large texts in pieces: 400 KB hit its own limit of 120s without progress.

## Calling local Ollama from n8n

`default/ollama` ([ollama-oom-rca](ollama-oom-rca.md), [spike-local-llm-hosting](spike-local-llm-hosting.md)) is parked at 0
replicas (2026-12-23, [local-llm](local-llm.md)). When running it is reachable in-cluster
at `http://ollama.default.svc.cluster.local:11434` from the n8n pod only (NetworkPolicy; a blocked caller sees a hang, then a timeout).

- **Use the native route, not HTTP Request.** The Text Classifier node takes any chat model sub-node, so replace the Anthropic Chat
  Model with an **Ollama Chat Model**. Its credential holds just the base URL above (no key). The model name must match what the
  pod serves exactly ([ollama-oom-rca](ollama-oom-rca.md) has the current one and why).
- **Thinking and length.** Set `think: false` and a small `numPredict` as that doc says; Qwen3's reasoning text otherwise breaks the
  classifier's JSON and takes minutes per item on CPU. Check `ollama ps` after any model change.
- **The classifier parses JSON out of a prompt, not a schema.** A small model sometimes returns malformed output. The node's
  `onError: continueErrorOutput` only helps if that output goes somewhere harmless that leaves the item for the next run.
- **A smoke test without a node dependency:** a manual workflow that GETs `/api/tags`, then POSTs a few sample summaries to
  `/api/chat` with `think: false` and a JSON-schema `format`, and scores the labels against the expected ones. Keep it in n8n.

Gaps seen in the exported "Readwise Flows" workflow (export of 2026-10-30; re-check in n8n, it may have changed). Like every
workflow it is not in Git, and an export carries credential ids, so do not commit one:

- The `Format` node uses `hh` (12-hour, no AM/PM), so afternoon timestamps shift 12 hours earlier and the feed window is wider than intended.
- The classifier's fallback (`other`) and error outputs, and the first Switch's fallback, connect to nothing. Those items are never
  marked seen and are looked at again on every run.
