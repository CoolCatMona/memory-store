# Work Vault Guide

The work profile is one preset for employer-approved work notes, project context, decisions, meeting summaries, and operational knowledge.

Default sensitivity is `internal`. Work profile defaults also deny restricted, credential, HR, legal, and compensation paths.

Create one with:

```sh
mem init --profile work --path ~/memory/work-memory --name "Work Memory"
```

Keep personal data out of this vault and follow employer policy before storing work material locally. For other domains, use `--profile general --scope <domain>`.
