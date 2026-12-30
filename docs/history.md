# Development history and review scope

The source snapshot contains 1,265 commits from 20 April through 30 December 2026 across all visible branch and tag histories. Its default branch contains 1,132 commits, ending on 29 December. The repository retains all original parent relationships, including 24 merges. Original Git author and committer times include their recorded time zone offsets. Dates describe when the original work was recorded. The review, redactions and integration were carried out later.

## How to read the history

- Main follows the source default branch. The review merges in two dated preparation commits for the standalone observer. The original 19 observer revisions are already represented in the application history.
- The other 124 branch tips and six original tag tips are reachable through neutral lightweight tags under `history/`. Their names are archival labels. They make no statement about release quality.
- The filter kept approved application paths and removed raw captures, private tooling, identity configuration, installation and deployment records. A revision that changed only excluded material still has its own timestamp and parents. Its tree may match its parent. Some older trees contain only the parts that could be released safely.
- Historical subjects describe visible component changes. Original free-form messages, branch labels and personal addresses were excluded. Author and contributor credits use public aliases or pseudonyms. Commit IDs changed and original signatures do not apply to the new objects.

The [observer milestones](../backend/docs/history.md) record the original backend work. The [build guide](verification.md) describes the current review version.

## What is intentionally absent

Captured terminal bytes, transcripts, prompts, account fixtures, deployment inventories, private automation instructions, operator reports, account rotation and real environment settings are outside this edition. Test inputs are synthetic. The original application's operational environment cannot be reconstructed from this copy. The tests describe the retained interfaces, including the limits of what the demonstration exercises.
