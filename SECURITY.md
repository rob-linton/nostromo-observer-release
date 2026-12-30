# Safety and data handling

Use the default synthetic observer, dashboard and terminal for evaluation. They do not need a working installation or a credential. Keep review data fictional.

## Trust boundaries

- The observer binds to IPv4 loopback and stores a new temporary SQLite database. It accepts unauthenticated local requests. Other processes on the machine can reach it. Do not forward its port or connect it to real transcripts.
- The event projection retains session and tool identifiers, event and notification names, timestamps, the final directory name and status flags. Treat all visible metadata as potentially identifying. Unknown keys, raw prompt text, transcript paths and tool input and output are excluded. A forced exit may leave temporary files behind.
- The broker reports a synthetic host and login and uses a process-local instance ID. Account import, switching and usage access are disabled. Its state directory can contain live credentials once configured. Use a fresh review directory outside the checkout.
- Desktop previews use synthetic state. A connected terminal can expose the selected directory, terminal contents and process output. Explicit live-agent options can launch real commands, use installed credentials, change files and incur charges. These options are unnecessary for the review.
- The bridge and fleet console require their own configuration. Pairing, control sessions, network access, the messaging adapter and the external driver are outside the offline walkthrough. Enabling them can transmit data. Never supply existing production settings to a review instance.

## Reporting

Use GitHub private vulnerability reporting if it is enabled. Otherwise contact the maintainer privately. Do not post secrets, terminal captures, raw event bodies or unredacted connection details in a public issue. Include the reviewed revision and a minimal synthetic reproduction.
