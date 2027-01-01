# Native Linux maintenance diagnostic

This directory contains a frozen profile14 experiment. The pull request workflow
rebuilds an independent Linux x86-64 host, evaluator and compiler for a scripted
provider. The archive and its SIGIL revision are private to the experiment.
Product builds still use the application sources and `SIGIL_REV` at repository root.
The diagnostic never promotes a release or changes the production runtime.

Run `python3 qualification/native-maintenance/prepare.py /path/to/new-directory`
to verify the archive and inventory before unpacking into a new directory.
Repeat with `--verify` to check the extracted sources. CI installs the repository's
hash-locked development dependencies with the frozen versions as constraints.
It retains the 330-minute aggregate budget and a 350-minute outer job limit.

Changes to this directory or its workflow trigger the diagnostic on pull requests.
The workflow checks 30 cases, including 512 turns followed by another 64 after
reopening the same state. Inspect the uploaded build logs and `result.json`
alongside the raw observations. The performance bounds, exact cases and frozen
inputs remain part of the experiment. The result covers this specific host and
scripted workload only.

## Retained-history cost

[R5 on the updated base](https://github.com/nxrobins/sigil-pi/actions/runs/53117294148)
completed all 576 turns. The last four handoffs took 1.628 times as long
as the first four by median, above the frozen limit of 1.5.

R6 keeps each SIGIL decision and its verified snapshot. During exclusive startup
the diagnostic host can commit up to four independent retirements together.
Each group shares one current-root check, preparation and confirmation. Four
decisions then require seven full scans instead of sixteen. A dependent read
or reservation forces a flush before evaluation. Batch limits still apply and
the earliest producer deadline governs admission. An invalid final member
rolls back the whole group. Uncertain commits still require recovery.

[The source diff](r6-changes.patch) is relative to the R5 archive at
`b4b099e9`. Applying it to an unpacked R5 tree reproduces the R6 files.
Only five native source and test files changed. The same workload, provider,
criteria, compiler and evidence checks apply.
