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
