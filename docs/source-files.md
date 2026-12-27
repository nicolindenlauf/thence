# Source files

Each source is a JSON file in one folder, `sources/` by default:

| Key | Says |
|---|---|
| `id` | What the source is run by |
| `name` | A name for people to read (optional) |
| `request` | [What to request](requests.md) |
| `answer` | [What format the response has](parsing.md) |
| `tables` | [Which tables to write](tables.md), and what goes into them |

Everything in a file is checked before anything runs. All mistakes, in all files, are listed at once with their place.

## Comments

Files that end in `.jsonc` are JSON with comments, `//` to the end of the line or `/* … */`. Editors such as VS Code know the
format by that ending:

```jsonc
{
  "id": "sales",
  "request": { "url": "https://example.com/sales" },
  "answer": "json",
  "tables": {
    "sale": {
      "from": "sales[status != 'draft']",  // drafts have no price yet
      "key": "id",
      "columns": { "id": { "from": "id", "format": "int" } }
    }
  }
}
```

Trailing commas are still a mistake, as in JSON.

## Completion in your editor

Add this line to a file, and your editor completes every key, explains it on hover and marks mistakes:

```json
{ "$schema": "https://raw.githubusercontent.com/nicolindenlauf/thence/v0.2.1/schema.json" }
```

VS Code first asks you to trust that address.

You can also use a local copy, which `thence schema` prints. With `--adapters`, it includes the names of
[your own adapters](adapters.md). Save it outside of the folder with your sources, as every JSON file in there is read as a source.
