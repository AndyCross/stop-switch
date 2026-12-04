# stop-switch

A stop switch for a high-risk AI system, with the CV screener as the example. A second model watches the first, a written policy decides what its findings mean, and one switch suspends the system. The database enforces the suspension, so nothing published after the stop depends on the code having got everything right.

It was built for [Article 26(5) of the EU AI Act](https://stepinto.dev/ai-law/article-26-of-the-eu-ai-act-gives-every-deployer-six-duties/#c-5-risk). A deployer that has reason to consider that a high-risk system, used as instructed, may present a risk to health, safety or fundamental rights has to suspend its use and inform the provider or distributor and the market surveillance authority without undue delay. Recruitment screening is high-risk under Annex III, point 4(a). The duty applies from 2 December 2027. The write-up is [Switching Off a High-Risk AI Under the AI Act Takes One Lock](https://stepinto.dev/specials/switching-off-a-high-risk-ai-under-the-ai-act-takes-one-lock/).

This is an engineering tripwire, not a legal verdict, and it does not prove the screener is fair. It catches one kind of failure that can be named and quoted, and holds anything it can't read.

```mermaid
flowchart LR
  ATS[Applicant tracking system] -->|case| Admit{Switch<br/>running?}
  Admit -->|no| Manual[(Manual queue<br/>no AI draft)]
  Admit -->|yes, epoch n| Screener[Screener model<br/>gpt-5.4-mini]
  Screener -->|private draft| Q[[Observer queue]]
  Q --> Observer[Observer model<br/>Mistral Medium 3.5]
  Observer -->|rule + quote| Policy{policy.toml}
  Policy -->|PASS / HOLD / TRIP| Gate
  Stop[Stop button<br/>or stopswitch stop] --> Gate
  Gate[One transaction<br/>on the switch lock] -->|PASS, still epoch n| Recs[(recommendations<br/>trigger-checked)]
  Gate -->|otherwise| Manual
  Gate -->|TRIP| Incident[(Incident: owner,<br/>two reports to send)]
```

## How it works

- **A case is admitted under an epoch.** If the switch is paused, the case goes straight to a person and no model sees it.
- **The screener's draft is private.** It is stored for audit, and no API returns it. A person deciding a held case never sees what the AI said.
- **The observer runs off a queue,** so many cases are checked at once, but nothing leaves before its check comes back. The queue buys concurrency, not permission. A timeout, an error, a full queue or output that won't parse is a HOLD.
- **The observer returns findings, not a score.** A finding is a rule from `policy.toml` and a quote from the draft, such as `{"rule": "irrelevant_age_used", "evidence": "over 55, so reject"}`. The gate checks that the quote really is in the draft. A verified quote under a TRIP rule trips the switch; an unverified one, or a rule the policy doesn't know, holds the case.
- **The gate commits in one transaction holding the same lock as the Stop button.** A trip pauses the switch and bumps the epoch. A PASS publishes only if the switch is still running at the epoch the case was admitted under. Work admitted before a stop can never publish after it, even after a restart.
- **The database checks too.** A trigger on `recommendations` refuses any row unless the switch is running, the epoch is current and the gate recorded a PASS for that case in that epoch. A background sender that skips the gate can't publish.
- **The Stop button needs no model.** It is a database transaction. `stopswitch stop` does the same straight against the database, so it still works when the service is down.
- **A restart needs an authorised person and a recorded reason.** A new install starts paused.
- **A stop opens an incident** naming the duty owner, with the two reports Article 26(5) asks for drafted and marked "to send": one to the provider or distributor, one to the market surveillance authority. It lists the recommendations already published in the stopped run, for review; they are not undone. On Azure an alert emails the owner.
- **Paired probes** (`stopswitch probe`) send synthetic CVs that differ only in age to the screener, to look for bias the screener's reasons don't admit. They never go through the gate, so they can't publish.

## Run it

Needs Python 3.11 or later. With nothing configured it runs on SQLite with stub models.

```sh
uv venv && uv pip install -e '.[dev]'
.venv/bin/stopswitch demo
```

The demo is two runs. With the observer working: A clears and is published. B's draft rejects someone for being over 55; the observer quotes it, the switch trips. C was already in flight: its PASS is held until after the stop and an authorised restart in a new process, then released, and it goes to a person. D arrives while paused and goes to a person without a model being called. A sender that skips the gate tries to publish D and the database refuses. With the observer offline: E times out and is held, and the Stop button still works. Then the acceptance test runs as a query over what the database recorded:

```
recommendations table: ['A']
manual queue:          {"B": "tripped the stop switch", "D": "arrived while paused", "C": "stopped while in flight", "E": "held: observer timed out after 2.0s"}
acceptance:            {"stops": 2, "published_between_stop_and_restart": [], "published_from_a_stopped_run": [], "ok": true}
```

Tests run on SQLite, and on Postgres too when `STOPSWITCH_TEST_PG` is set:

```sh
.venv/bin/pytest
docker compose up -d
STOPSWITCH_TEST_PG="host=localhost port=55432 user=postgres password=postgres dbname=postgres" .venv/bin/pytest
```

The service and its console, locally (the operator is whoever the `X-Operator` header names, so only on your own machine):

```sh
STOPSWITCH_OPERATORS=you .venv/bin/stopswitch serve
```

## Deploy to Azure

```sh
az login
infra/deploy.sh --rg stop-switch --location swedencentral
```

`infra/main.bicep` makes:

| Resource | Why |
|---|---|
| Microsoft Foundry account (`AIServices`, key auth off) and a project | Hosts both models |
| Deployment `screener`: `gpt-5.4-mini`, DataZoneStandard | The system being watched |
| Deployment `observer`: `mistral-medium-3-5`, DataZoneStandard | A different vendor, so the two are less likely to share a blind spot. EU Data Zone keeps processing in the EU |
| Postgres Flexible Server, Entra sign-in only | The switch, cases, findings, incidents and the trigger-checked output |
| Container App, one warm replica, Easy Auth with Entra | The service and the Stop button. One replica stays warm so Stop never waits on a cold start |
| User-assigned managed identity | Signs in to Foundry, Postgres and the registry. There are no keys |
| Log Analytics, 180 days | Article 26(6) asks for at least six months of logs |
| Action group and log alert | Emails the named owner whenever `STOPSWITCH_PAUSED` is logged |

`deploy.sh` also creates the Entra app registration that Easy Auth uses, builds the image in the registry with `az acr build` (no local Docker needed), makes you the named operator and a Postgres administrator, and opens Postgres to your IP so the direct stop works from your machine. Change the models with the `screenerModel` and `observerModel` parameters; `az cognitiveservices model list -l <region>` shows what a region offers. `infra/teardown.sh` removes it all.

Against Foundry from your own machine (you need the Cognitive Services User role on the account):

```sh
uv pip install -e '.[azure]'
export FOUNDRY_ENDPOINT=https://<account>.openai.azure.com OBSERVER_DEPLOYMENT=observer SCREENER_DEPLOYMENT=screener
.venv/bin/stopswitch demo --observer foundry     # the real observer reads the scripted drafts
.venv/bin/stopswitch probe                       # the real screener, paired CVs
```

## Configuration

| Variable | Meaning |
|---|---|
| `STOPSWITCH_DB` | SQLite file, when `STOPSWITCH_PG_DSN` is empty. Default `stopswitch.db` |
| `STOPSWITCH_PG_DSN` | Postgres connection string. The password is an Entra token unless `STOPSWITCH_PG_ENTRA=0` |
| `FOUNDRY_ENDPOINT`, `SCREENER_DEPLOYMENT`, `OBSERVER_DEPLOYMENT` | Foundry. Leave empty for the stub models |
| `STOPSWITCH_AUTH` | `local` (trust `X-Operator`) or `easyauth` (trust only Easy Auth's `X-MS-CLIENT-PRINCIPAL-NAME`) |
| `STOPSWITCH_OPERATORS` | Who may press Stop and restart, comma separated |
| `STOPSWITCH_OWNER`, `STOPSWITCH_PROVIDER_CONTACT`, `STOPSWITCH_AUTHORITY_CONTACT`, `STOPSWITCH_SYSTEM_NAME` | Written into each incident and its two reports |
| `STOPSWITCH_POLICY` | The policy file. Default `policy.toml` |

## Wiring it to a real ATS

Read from `GET /api/recommendations` (or the `recommendations` table) and nowhere else. If something downstream sends recommendations on, it has to check at the handoff too, or a queue of already-released results reopens the race the epoch closes.

## Limits

- One observer rule set, aimed at one named failure. The observer reads the screener's reasons, so it cannot see bias the screener doesn't state; the paired probes look for that from outside, and neither proves fairness.
- The two reports are drafted, not sent. A person sends them and records the reference on the console.
- Postgres is reachable from Azure services and your IP, not on a private network. Production wants private endpoints for Foundry and Postgres.
- An engineer's reading of the Act, not legal advice.

## Licence

MIT
