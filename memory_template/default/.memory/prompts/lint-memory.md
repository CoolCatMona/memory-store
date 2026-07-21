# Lint Memory

Run validation before trusting or committing vault changes.

Check:

- required files, folders, and frontmatter;
- source references and denied paths;
- sensitivity labels and obvious secret patterns;
- raw-source immutability;
- stale review dates;
- likely duplicate entities and relationship warnings when graph linting is enabled.

Report findings as review items. Do not silently fix durable memory.
