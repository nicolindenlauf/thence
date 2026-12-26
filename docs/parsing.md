# Parsing

`answer` is the format of the response, and decides which language the expressions are in:

| `answer` | Is | Expressions |
|---|---|---|
| `json`, `ndjson` | JSON, or a JSON value per line | JSONata |
| `csv` | A table with a header line. Several columns of the same name become a list | JSONata |
| `html`, `xml` | A web page, or a document | XPath |
| `lua` | A Lua table, as the data modules of wikis are | JSONata |
| `text` | Plain text | JSONata |

An object has more options, e.g. for a zipped CSV file with semicolons:
`"answer": { "as": "csv", "delimiter": ";", "encoding": "iso-8859-1", "unpack": "zip" }`

| Option | Is |
|---|---|
| `encoding` | The character encoding. By default: what the server says, or UTF-8 |
| `unpack` | `gzip`, or `zip` with a single file in it |
| `delimiter`, `header` | For `csv`: the character between columns, and the column names if there is no header line |
| `namespaces` | For `xml`: the prefixes used in expressions, each with its namespace |

An empty text counts as no value, except in JSON and Lua, which have their own way to say that.

For anything else, such as Excel files, add [an adapter](adapters.md).

## Expressions

An expression says where something is in the response. [JSONata](https://docs.jsonata.org) is for data what
[XPath](https://www.w3.org/TR/1999/REC-xpath-19991116/) is for pages, and both can calculate:

| To find | JSONata | XPath |
|---|---|---|
| A field | `price` | `price` or `@price` |
| A nested field | `price.amount` | `price/amount` |
| Every item of a list | `items` | `//li` |
| Every value of a map | `items.*` | |
| Some of them | `items[type = 'fruit']` | `//li[@class = 'fruit']` |
| The first one | `items[0]` | `//li[1]` |
| A fallback for an empty field | `name ? name : title` | |
| A part of a text | `$match(size, /(\d+) kg/).groups[0]` | `re:match(size, "(\d+) kg")[2]` |

Expressions in a table start at the record. They also know:

| | Is |
|---|---|
| `$asked` | The current item of [`each`](requests.md#several-requests), e.g. `$asked.id` |
| `$run` | The run's `date` and `time` |
| `$parent` | The outer record, for nested records |
| `$position` | The record's number, from 1 |
| `$answer` | The whole response |

A JSON value that isn't a text is no expression but the value itself, e.g. `false`. A constant text needs quotes: `"'shop'"`.

## Scraping a web page

With `html`, a table's `from` finds the elements that are records, and its columns look inside of them:

```jsonc
{
  "id": "books",
  "request": {
    "url": "https://example.com/books",
    "pages": { "url": "//a[@rel = 'next']/@href" }
  },
  "answer": "html",
  "tables": {
    "book": {
      "from": "//li[@class = 'book']",
      "key": "address",
      "columns": {
        "address": { "from": "a/@href", "format": "text" },
        "title":   { "from": "a", "format": "text" },
        "price":   { "from": "re:match(span, '[\\d.]+')", "format": "decimal" }  // of "£12.50"
      }
    }
  }
}
```

An element's text is what it has inside, with single spaces.

Pages that only show their data after JavaScript has run need [a browser](adapters.md#example-a-page-that-needs-a-browser).
