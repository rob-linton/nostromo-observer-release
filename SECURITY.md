# Security and handling

Security fixes target the current main branch, which includes a passive event collector and an active terminal control plane. Use the [offline observer](examples/observer/) to evaluate it with synthetic data. The demo does not launch a coding agent or attach to a terminal.

## What can affect a real system

The full broker and bridge can expose terminal contents or send input. The observer can receive file paths and tool arguments. Hook setup writes configuration, worker launches create processes, and account management can read or modify files. Activation can cause network activity and billable usage. Use a disposable user profile and test data only. Keep service definitions uninstalled.

The Rust entry points check `NOSTROMO_LIVE_OPT_IN`. The two desktop entry points use a compile-time define of the same name. The account poller, worker launch paths, machine identity and messaging integration have additional opt-ins. The build and unit checks require none of these. Default state paths point at review directories. The [tooling guide](docs/tooling.md) explains which helpers can change a host.

These checks reduce accidental activation. They provide no sandbox for a caller that imports a library, runs an old command, enables a service or points an override at an existing data directory. Do not supply personal tokens, use a working checkout as the test directory or connect to a production broker. Earlier revisions and the [historical security model](docs/original-security.md) document different behavior.

## Safeguards in this edition

- The hook payloads, OAuth samples and terminal redraw sequence used by the tests are synthetic. The configuration example disables automatic switching. The worker example carries a tool deny list.
- Private machine names, addresses, accounts, deployment details, configuration and operator records were removed or replaced. Some historical documents refer to artifacts that are intentionally absent.
- The earlier review example is isolated in its own directory. The full application retains the protocol implementations, including security-sensitive code for review. Test vectors and field names can resemble secrets.

## Report a security issue

Use **Security → Report a vulnerability** on GitHub when it is available. Otherwise contact Rob Linton privately. If you need a private channel, ask for one without describing the issue in public.

Include the revision, affected component and a minimal example using synthetic data. Keep credentials, personal data, captures and private logs out of public issues. Revoke any exposed credential at its issuer.
