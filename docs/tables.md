# Tables

`tables` maps records to rows. `from` finds the records, and each becomes a row. `key` identifies a row: a record with the same key
as an existing row updates it, any other is inserted. Rows that haven't changed aren't written.

- [Columns](#columns)
- [Column formats](#column-formats)
- [Nested records](#nested-records)
- [Rows that are gone](#rows-that-are-gone)
- [Empty and incomplete records](#empty-and-incomplete-records)
- [More about tables](#more-about-tables)

This table has every kind of column:

```json
{
  "tables": {
    "product": {
      "from": "products",
      "key": "id",
      "columns": {
        "id":    { "from": "id", "format": "int" },
        "price": { "from": "price.amount", "format": "decimal" },
        "tags":  { "from": "tags", "format": "list of text" },
        "sizes": {
          "from": "sizes",
          "format": "list of records",
          "columns": {
            "name":   { "from": "label", "format": "text" },
            "weight": { "from": "kg", "format": "float" }
          }
        },
        "shop": { "from": "shop", "link": "shop.slug" },
        "seen": { "from": "last_seen", "format": "time", "cut_to": "hour" },
        "maker": {
          "from": "maker",
          "table": "maker",
          "key": "name",
          "columns": {
            "name":    { "from": "name", "format": "text" },
            "country": { "from": "country", "format": "text" }
          }
        },
        "since": { "from": "$run.date", "format": "date", "once": true },
        "gone":  { "from": false, "format": "bool" }
      },
      "vanished": { "gone": true }
    }
  }
}
```

## Columns

| Column | Holds |
|---|---|
| `id`, `price` | A value |
| `tags` | A list of values, as JSON |
| `sizes` | A list of records, as JSON (`record`: a single one) |
| `shop` | A foreign key to the row of `shop` with this `slug`. If there is none, that is reported, unless the column has `"can_be_empty": true` |
| `maker` | A foreign key to a row of `maker`, which is upserted along with this one |
| `seen` | A time, truncated to the hour (or `"minute"`, `"second"`) in UTC. Equal times take less space in a compressed database |
| `since` | The value from when the row was inserted (`once`) |
| `gone` | The same value for every row |

For a number that the database gives each row, use `"id": { "format": "auto" }`.

## Column formats

| Format | Is |
|---|---|
| `text`, `bool` | A text; true or false |
| `int`, `float`, `decimal` | A number, also one written as a text. `decimal` is exact, e.g. for money. Inside of JSON, and in SQLite, it is stored as a text |
| `date`, `time` | ISO 8601, or a `pattern` with [Python's codes](https://docs.python.org/3/library/datetime.html#format-codes) |
| `time in s`, `time in ms` | A Unix timestamp |
| `list of …`, `map of …` | Several of any of these, as JSON |
| `json` | Anything, as it is |

Times are stored in UTC. One that is written without a time zone needs a `zone`, e.g. `"Europe/Berlin"`. If the clock shows that time
twice, at the end of summer time, it is read as the first of the two.

There is no silent conversion. A value of another type, such as a number for a `text`, is reported, and the column left empty. Convert
it in the expression if you want to: `$string(zip)`.

## Nested records

`tables` inside of a table is for its nested records, such as an order's lines. `parent` is the foreign key to the outer row:

```json
{
  "tables": {
    "shop_order": {
      "from": "orders",
      "key": "id",
      "columns": { "id": { "from": "id", "format": "int" } },
      "tables": {
        "order_line": {
          "from": "lines",
          "parent": { "order_id": "id" },
          "key": ["order_id", "position"],
          "columns": {
            "position": { "from": "$position", "format": "int" },
            "item":     { "from": "item", "format": "text" }
          },
          "vanished": "delete"
        }
      }
    }
  }
}
```

If an outer row is deleted, its nested rows go with it.

## Rows that are gone

`vanished` says what happens to a row that the source no longer has:

| | |
|---|---|
| `"vanished": "keep"` | Nothing, which is the default |
| `"vanished": "delete"` | It is deleted |
| `"vanished": { "gone": true }` | These columns are set |

When Thence looks for them:

- **For a whole table,** once every request of the run has succeeded.
- **With `within`,** after each response, among the rows with the same values in these columns. With one request per shop,
  `"within": "shop"` keeps each shop up to date even if the request for another one fails.
- **For nested records,** after each response, among the rows of the outer records in it.

Thence would rather keep a row too long than delete one by mistake. It takes no row as gone, and reports why, if

- **a record's key can't be read,** as with a renamed `id`. If your source always has records without a key, filter them out in `from`:
  `items[$exists(id)]`.
- **no outer record has any nested records,** as `from` could be wrong. If that is normal, set `"can_be_empty": true`. An empty JSON
  list is always taken at its word.

A record that is skipped because it lacks a `required` value still counts as there.

## Empty and incomplete records

- **A response without any records** is a failure, unless the table has `"can_be_empty": true`.
- **A record without a value in its key** is skipped and reported. So is one without a value in a column with `required`.
- **Two records with the same key** in one run: the first is kept, and the other reported.

## More about tables

- **History:** put every column that can change into the `key`, and each version of a record is kept as a row of its own.
- **Several sources** can fill the same table if they agree on its key. Each writes its own columns, and its `vanished` can only set
  those. To delete rows, it needs a `within` that says which are its own.
- **Tables from your migrations:** with `"existing": true`, Thence only writes rows and never creates or changes the table.
- **Indexes:** `"indexes": [["name"]]`, each a list of columns. The key always has one.
- **Changes to a file:** new columns are added to a table that is already there. After giving a column another format, or a table
  another key, change the table yourself or drop it.
