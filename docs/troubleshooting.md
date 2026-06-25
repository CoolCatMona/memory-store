# Troubleshooting

## `mem` Is Not Found

Install the package in editable mode:

```sh
python -m pip install -e .
```

You can also run the CLI module directly while developing:

```sh
PYTHONPATH=src python -m memory_store.cli validate --vault .
```

## Validation Fails For Missing Sources

Durable active pages need source paths when the vault policy requires sources. Add a valid raw source path or keep the page in `draft` or `candidate` status.

## Search Finds Nothing

Run:

```sh
mem index rebuild --vault <vault>
```

Then search again.

## Git Hook Cannot Find `mem`

Install the CLI into the same environment used by Git hooks, or edit the hook to call the desired Python interpreter and module explicitly.
