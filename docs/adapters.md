# Adapters

If a source needs something that isn't built in, write it in Python, give it a name, and use that name in your files:

| To | In the file | In your app |
|---|---|---|
| send a request | `"by": "shop"` in `request` | A function that takes the request, and returns a text, bytes, a [response](https://pydantic.dev/docs/httpx2/api/api/#response), or `None` if there is no data |
| authenticate | `"auth": { "as": "aws", "with": { "region": "eu-central-1" } }` in `request` | `Auth(function)`. The function takes what is under `with`, and returns an [httpx2 authentication](https://pydantic.dev/docs/httpx2/advanced/authentication/) |
| parse a response | `"answer": "excel"` | `Reader(function)`. The function turns the response's bytes into lists and dicts |
| store a type of value | `"format": "colour"` | `Format(type, function)`: a SQLAlchemy type, and a function that converts a value to it, or raises a `ValueError` |

Pass them to `Sources(…, adapters={"shop": shop})`, or on the command line as `--adapters module:NAME`, where `NAME` is such a dict.
Everything else works as with built-in ones: `each`, pauses, pagination, tables and reports.

## Example: a page that needs a browser

This shop only shows its prices after a click:

```json
{
  "id": "prices",
  "request": {
    "url": "https://example.com/${asked.region}",
    "each": { "region": ["eu", "us"] },
    "by": "shop",
    "with": { "button": "Show all prices" }
  },
  "answer": "html",
  "tables": {
    "price": {
      "from": "//table[@class = 'prices']//tr[td]",
      "key": ["region", "product"],
      "columns": {
        "region":  { "from": "$asked.region", "format": "text" },
        "product": { "from": "td[1]", "format": "text" },
        "price":   { "from": "td[2]", "format": "decimal" }
      }
    }
  }
}
```

The adapter opens the page with [Playwright](https://playwright.dev/python/), clicks, and returns the HTML:

```python
from playwright.sync_api import sync_playwright
from thence import Sources


def shop(request, button):
    with sync_playwright() as playwright:
        page = playwright.chromium.launch().new_page()
        page.goto(str(request.url))
        page.get_by_text(button).click()
        page.wait_for_selector("table.prices")
        return page.content()


sources = Sources("sources", adapters={"shop": shop})
```

## Details

- **Arguments:** what is under `with` is passed by name, with placeholders filled in. `request`, `auth`, `answer` and columns can have a
  `with`.
- **Setup and cleanup:** an adapter that is a context manager, i.e. a class with `__enter__` and `__exit__`, is opened when a run first
  needs it and closed at the end. That way, all pages can share one browser.
- **Errors:** raise `Failed("why")` (from `thence`) to put a reason into the report. Of any other error, the report only has the type, as
  the message could contain a secret.
- **Authentication** is created once per run, so it can cache a token. A `login` can have a `by` too.
- **Ready-made authentication** for httpx2 works as it is. So does that for its predecessor httpx, if it only signs requests: e.g.
  [Authlib](https://docs.authlib.org/) for OAuth 1, or [httpx-aws-auth](https://pypi.org/project/httpx-aws-auth/) for AWS. Authlib only
  signs a `form` body by default; for `json` and `text`, its `OAuth1Auth` needs `force_include_body=True`.
- **Text and XPath:** `Reader(function, text=True)` gets the response as a text. `language="xpath of html"` is for a function that returns
  [lxml](https://lxml.de/) elements.
- **Lists and maps:** a `Format` named `colour` also gives you `list of colour` and `map of colour`.
