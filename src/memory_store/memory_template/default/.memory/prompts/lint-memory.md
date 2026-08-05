# Validate memory

Run `mem validate --vault <vault>`.

Review findings for:

- required vault files and folders;
- supported frontmatter fields and values;
- vault-relative source and link targets;
- denied paths;
- status, sensitivity, and review-date rules;
- known secret-pattern matches in UTF-8 text;
- staged changes to existing raw files.

The fixed secret patterns can miss credentials and can match non-secret text.
Validation writes a generated report by default. It does not edit durable
Markdown.

Run `mem graph lint` separately for entity and relationship findings.
