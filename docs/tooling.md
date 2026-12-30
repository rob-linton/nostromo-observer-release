# Tooling and operational boundaries

The [tool directory](../bin/) contains validation programs, maintenance commands and programs that used to run alongside the application. The snapshot also includes the setup and startup scripts, remote helpers and service definitions. These files record how the components were exercised together.

## Where to start

| Source | What to examine |
| --- | --- |
| [Browser checks](../bin/flagbridge-gate.mjs) | Follow the browser state, rendering assertions, scrolling and inbox handling. Look at the expected failure paths as well as the successful responses. |
| [Fleet viewer tests](../flagbridge/viewer/test/) and [comparison report](../flagbridge/viewer/tools/emit-divergences.mjs) | Inspect the local fixtures and how the report identifies differences. The report writer remains available to the local tests. |
| [Deployment test harness](../bin/flagbridge-first-deploy-rig.sh) | Trace service health, identity, pairing and rejection of an invalid request. The negative case uses a malformed header without a credential. |
| [Host health checks](../bin/check-host-health.sh) | Inspect how CPU measurements and thresholds influence a host report. A missing sample cannot establish that a machine is healthy. |
| [Terminal fixture generator](../term/fixtures/capture.sh) | Examine the data collection path. The generator is retained, and the review carries no recorded operator terminal stream. |
| [Remote helper](../tools/nostromo-remote/) | Follow the local directory mapping, remote command and session handling. The example configuration has no active destinations. |
| [Setup](../setup.sh), [startup](../startup.sh) and [server preparation](../server-bootstrap/) | Review process ordering and platform dependencies. These commands can change installed software and account state. |
| [Fleet services](../flagbridge/systemd/) and [maintenance timers](../ops/systemd/) | Inspect process limits, restart policies and scheduled work. Keep units uninstalled during evaluation. |

## What can run

Start with the offline examples and verification commands in the [repository overview](../README.md). A filename beginning with `test` or `check` does not imply isolation. Some of these programs exercise services, invoke external tools, modify files or deliver input to a terminal.

The setup and startup scripts, [cloud inventory check](../bin/check-demo-windows-surface.sh) and [manifest runner](../bin/nostromo-rerun-manifest-gates.sh) check `NOSTROMO_LIVE_OPT_IN=1` before doing work. Other helpers can inspect the host or write local records without this check. Opting in allows real side effects. It does not isolate the process. Leave it unset during offline review. A system service checks the service manager environment. Do not enable these units on a working host. Any integration test should use a disposable account, fictional test directories and synthetic traffic. Never point a generator at personal sessions or provide production credentials.

Account transfer, live account fixtures and credential bootstrap commands are disabled. The private exception list has been cleared. Operator messages and remote configuration examples use synthetic values. The remote and service examples require isolated configuration before they can be exercised. Commands may depend on a particular operating system, terminal, browser or service version.

## Interpreting the evidence

Python helpers include syntax that needs a current Python interpreter. For shell inspection use modern Bash. Historical helpers can depend on files and systems that were excluded from the review. A successful syntax check establishes that the retained text parses. It cannot establish the behavior of a live deployment, a particular operator environment or the removed credential integrations.
