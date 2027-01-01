# Recovering a decision across coding sessions

A controller asks “Should I queue another full test run?” and receives “Yes”. The session ends before the controller acknowledges the answer. Its replacement finds a job for revision A in the queue. How can it tell whether that job fulfils this request or an earlier one?

This example uses the [broker’s question store](../../broker/src/questions.rs) to recover the answer. The [Rust driver](src/main.rs) compares three ways to decide whether to submit the job to a simulated scheduler.

## Run the example

Use a full repository checkout because the driver compiles the question store directly from the broker. With stable Rust and Cargo installed, run the following commands from the repository root.

```sh
cd examples/decision-replay
cargo run --locked
cargo test --locked -- --test-threads=1
```

Leave `NOSTROMO_PENDING_ASK_MAX_AGE_SECS` unset for the broker tests, which check the default expiry. Cargo may download dependencies on the first build. Once cached, you can add `--offline` after `--locked`. The driver runs locally with synthetic data in temporary directories. It requires no model, credentials, running broker or build service.

The test command runs the broker module’s tests and a [replay test](tests/replay.rs) that compares the program’s output with [the recorded results](results.txt).

## What survives a handover

One process saves the question, its context (revision A) and the answer, then exits. A separate file represents the jobs the scheduler has accepted. A second process loads the question store without any conversation history.

The driver checks that the saved question files are byte-for-byte identical across all four runs. In each run the second process sees zero changes since sequence 2, zero open questions and one answered question awaiting acknowledgement. The scheduler records are the only difference.

## Reading the results

Each policy starts with a separate copy of the original queue. Each number counts the jobs for **decision `LAB-q1` and revision A** after applying that policy. One is the intended outcome. The last two policies skip submission if they find a match on the fields in the column heading.

| History | Jobs already accepted | Always submit | Match revision | Match decision and revision |
| --- | --- | ---: | ---: | ---: |
| `before` | None | 1 | 1 | 1 |
| `after` | One for this decision on A | 2 | 1 | 1 |
| `earlier` | One for an earlier decision on A | 1 | 0 | 1 |

In `after`, submitting again duplicates the job. In `earlier`, checking only the revision suppresses the requested run. Both queues initially contain one job for A. The decision identifier distinguishes them.

In `unknown`, the scheduler record is missing. The driver leaves the answer outstanding and waits for evidence. This is a policy chosen for the example. In the other cases a separate check confirms that acknowledging the answer removes it from the outstanding list after a reload. The question store never reads the job file.

## Changing the revision

While the answer is outstanding, asking the same question with revision B in the context returns `LAB-q1` with its original context A. Naming B in the question text produces `LAB-q2`. After acknowledging `LAB-q1`, the original wording produces `LAB-q3`.

## Scope

The experiment uses orderly process exits and a single writer. It exercises the store directly. Concurrent submissions, interrupted writes, transport failures and exactly-once execution by a real scheduler are outside its scope.
